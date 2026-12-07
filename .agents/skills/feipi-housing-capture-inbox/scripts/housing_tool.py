#!/usr/bin/env python3
"""住宅收件的确定性路由、证据导入与只读全文查找。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.dont_write_bytecode = True
import inbox_tool as inbox
import record_layout as layout
import frame_review as retention


SCHEMA = "feipi-content-extraction-v1"
TEXT_KINDS = {"body", "subtitles", "asr", "ocr", "visual_observation"}
KINDS = TEXT_KINDS | {"source", "image", "frame"}
EXTENSIONS = {".txt", ".md", ".json", ".html", ".srt", ".vtt", ".jpg", ".jpeg", ".png", ".webp", ".gif"}
STATUSES = {"complete", "partial", "blocked", "failed"}
GOOD_STATUSES = {"已摘要", "已提取", "部分提取"}
URL_PATTERN = re.compile(r"https?://[^\s<>\"'，。；！）》】]+")


def output(value: dict) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))


def frontmatter(content: str) -> tuple[str, str]:
    match = re.match(r"\A---\n(.*?)\n---\n", content, re.S)
    if not match:
        raise ValueError("记录缺少可安全更新的 YAML；旧记录可查找，重提取前需先整理为收件模板")
    return match[1], content[match.end():]


def set_field(content: str, name: str, value: str) -> str:
    header, body = frontmatter(content)
    pattern = rf"(?m)^{re.escape(name)}:.*$"
    if re.search(pattern, header):
        header = re.sub(pattern, lambda _: f"{name}: {inbox.quoted(value)}", header, count=1)
    else:
        header += f"\n{name}: {inbox.quoted(value)}"
    return f"---\n{header}\n---\n{body}"


def set_section(content: str, heading: str, body: str) -> str:
    pattern = rf"(?ms)^## {re.escape(heading)}\n.*?(?=^## |\Z)"
    replacement = f"## {heading}\n\n{body.strip()}\n\n"
    if re.search(pattern, content):
        return re.sub(pattern, lambda _: replacement, content, count=1)
    return content.rstrip() + "\n\n" + replacement


def append_section(content: str, heading: str, entry: str) -> str:
    match = re.search(rf"(?ms)^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", content)
    previous = match[1].strip() if match else ""
    if entry in previous:
        return content
    return set_section(content, heading, previous + "\n\n" + entry)


def safe_path(root: Path, path: Path) -> Path:
    root = root.resolve()
    candidate = path if path.is_absolute() else root / path
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("路径越界")
    relative = candidate.absolute().relative_to(root)
    current = root
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise ValueError("受管路径不能是软链接")
    return resolved


def note_paths(root: Path):
    folder = safe_path(root, Path("00-Inbox"))
    for path in sorted(folder.glob("*/*.md")):
        checked = safe_path(root, path)
        if checked.stat().st_size <= 4 * 1024 * 1024:
            yield checked


def record_id(content: str, path: Path, root: Path) -> str:
    found = inbox.read_scalar(content, "记录ID")
    if found:
        if not re.fullmatch(r"[0-9a-f]{16,64}", found):
            raise ValueError("记录ID格式无效")
        return found
    key = inbox.read_scalar(content, "去重键")
    if key.startswith("sha256:"):
        return key[7:23]
    return hashlib.sha256(str(path.relative_to(root)).encode()).hexdigest()[:16]


def read_record(root: Path, selector: str) -> tuple[Path, str]:
    if "/" in selector or selector.endswith(".md"):
        path = safe_path(root, Path(selector))
        if path.parent.parent != safe_path(root, Path("00-Inbox")) or path.suffix != ".md":
            raise ValueError("记录必须位于 00-Inbox/YYYY-MM/*.md")
        candidates = [path] if path.is_file() else []
        if not candidates:
            for item in note_paths(root):
                aliases = inbox.read_scalar(item.read_text(), "历史路径")
                if aliases and str(path.relative_to(root)) in json.loads(aliases):
                    candidates.append(item)
    elif re.fullmatch(r"[0-9a-f]{8,64}", selector):
        candidates = [p for p in note_paths(root) if record_id(p.read_text(), p, root).startswith(selector)]
    else:
        raise ValueError("请提供收件相对路径或至少 8 位记录ID")
    if len(candidates) != 1:
        raise ValueError("记录不存在或ID不唯一")
    path = candidates[0]
    content = path.read_text(encoding="utf-8")
    redirect = re.search(r"<!-- housing-redirect:([^\n]+) -->", content)
    if redirect:
        destination = safe_path(root, Path(redirect[1]))
        if destination == path or not destination.is_file():
            raise ValueError("合并记录指向异常")
        return destination, destination.read_text(encoding="utf-8")
    frontmatter(content)
    return path, content


def receipt(root: Path, path: Path, content: str, **extra) -> dict:
    return {
        "file": str(path), "relative_file": str(path.relative_to(root)),
        "record_id": record_id(content, path, root),
        "processing_status": inbox.read_scalar(content, "  状态"),
        "git_committed": False, **extra,
    }


def merge_keywords(content: str, values: list[str], *, replace_generated: bool = False) -> str:
    header, body = frontmatter(content)
    header += "\n"

    def field_pattern(name):
        return rf"(?m)^{name}:(?: \[\])?\n((?:  - .*\n)*)"

    def read_words(name):
        match = re.search(field_pattern(name), header)
        words = []
        for item in re.findall(r"^  - (.+)$", match[1], re.M) if match else ():
            try:
                words.append(str(json.loads(item)))
            except json.JSONDecodeError:
                words.append(item)
        return words

    def set_words(text, name, words):
        rendered = f"{name}:\n" + "".join(f"  - {inbox.quoted(v)}\n" for v in words) if words else f"{name}: []\n"
        if re.search(field_pattern(name), text):
            return re.sub(field_pattern(name), lambda _: rendered, text, count=1)
        return text + rendered

    old = read_words("关键词")
    managed = set(read_words("整理生成关键词"))
    if not managed and not values:
        return content
    kept = [word for word in old if word not in managed]
    additions = ([] if replace_generated else [word for word in old if word in managed]) + values
    generated = list(dict.fromkeys(word.strip() for word in additions if word.strip() and word.strip() not in kept))
    header = set_words(header, "关键词", kept + generated)
    header = set_words(header, "整理生成关键词", generated)
    return f"---\n{header.rstrip()}\n---\n{body}"


def validate_manifest(path: Path) -> tuple[dict, list[tuple[dict, bytes]]]:
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("提取 manifest 过大")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA or manifest.get("version") != 1:
        raise ValueError("不支持的 extraction manifest")
    if manifest.get("status") not in STATUSES or not isinstance(manifest.get("artifacts"), list):
        raise ValueError("manifest 缺少有效状态或 artifacts")
    if len(manifest["artifacts"]) > 256:
        raise ValueError("提取附件超过 256 个")
    if not isinstance(manifest.get("metadata", {}), dict) or not isinstance(manifest.get("reasons", []), list):
        raise ValueError("manifest 元数据或原因格式无效")
    for field in ("original_url", "canonical_url"):
        if manifest.get(field):
            inbox.normalize_url(manifest[field])
    entries, names, total = [], set(), 0
    for artifact in manifest["artifacts"]:
        if not isinstance(artifact, dict):
            raise ValueError("附件必须为 JSON 对象")
        name = artifact.get("path", "")
        if (artifact.get("kind") not in KINDS or not isinstance(name, str) or not name
                or Path(name).is_absolute() or ".." in Path(name).parts or "\\" in name
                or name in names or Path(name).suffix.lower() not in EXTENSIONS
                or name in {"extraction_manifest.json", "import_receipt.json"}):
            raise ValueError("附件类型、路径或文件名不受支持；不导入完整音视频")
        source = safe_path(path.parent, Path(name))
        if not source.is_file() or source.stat().st_size > 24 * 1024 * 1024:
            raise ValueError(f"附件缺失或过大: {name}")
        data = source.read_bytes()
        total += len(data)
        if total > 96 * 1024 * 1024:
            raise ValueError("本次提取附件超过 96 MiB")
        names.add(name)
        entries.append((artifact, data))
    return manifest, entries


def import_assets(root: Path, identity: str, manifest: dict, entries: list[tuple[dict, bytes]], review_files=None, manifest_bytes=None) -> tuple[Path, str]:
    manifest_bytes = manifest_bytes if manifest_bytes is not None else json.dumps(manifest, ensure_ascii=False, indent=2).encode()
    # 保留被复核的原始清单字节；重新序列化会破坏摘要报告绑定的 SHA-256。
    entries = entries + [({"path": "extraction_manifest.json"}, manifest_bytes)] + [
        ({"path": name}, data) for name, data in (review_files or {}).items()]
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode())
    for artifact, data in entries:
        digest.update(artifact["path"].encode())
        digest.update(data)
    run_id = digest.hexdigest()[:16]
    layout.ensure_ignored(root)
    folder = safe_path(root, Path(".local/housing") / identity)
    folder.mkdir(parents=True, exist_ok=True)
    destination = safe_path(root, folder / run_id)
    if destination.exists():
        if not (destination / "import_receipt.json").is_file():
            raise ValueError("已有附件目录缺少导入回执，停止覆盖")
        for artifact, data in entries:
            target = safe_path(root, destination / artifact["path"])
            if not target.is_file() or hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(data).digest():
                raise ValueError("已有附件与提取证据不一致，停止覆盖")
        return destination, run_id
    staging = Path(tempfile.mkdtemp(prefix=".import-", dir=folder))
    try:
        for artifact, data in entries:
            target = staging / artifact["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        (staging / "import_receipt.json").write_text(json.dumps({
            "record_id": identity, "sha256": digest.hexdigest(),
            "files": {a["path"]: hashlib.sha256(d).hexdigest() for a, d in entries},
        }, ensure_ascii=False, indent=2))
        staging.rename(destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return destination, run_id


def review_summary(args, manifest_path):
    if not args.coverage_file:
        raise ValueError("摘要缺少逐项覆盖复核清单 --coverage-file")
    checker = Path(args.skills_root).expanduser().resolve() / "feipi-video-read-url/scripts/review_summary.py"
    if not checker.is_file():
        raise ValueError("通用摘要复核器未安装，请更新 feipi-video-read-url")
    checked = subprocess.run([sys.executable, str(checker), str(manifest_path),
                              args.summary_file, args.coverage_file], text=True, capture_output=True)
    if checked.returncode:
        raise ValueError("摘要覆盖复核失败: " + checked.stderr.strip()[:1000])
    report = json.loads(checked.stdout)
    if report.get("schema") != "feipi-summary-review-v1" or report.get("status") != "traceability_checked":
        raise ValueError("摘要复核器返回无效报告")
    return {"summary.md": Path(args.summary_file).read_bytes(),
            "summary_coverage.json": Path(args.coverage_file).read_bytes(),
            "summary_review.json": json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2).encode()}


def enrich(args) -> None:
    root = Path(args.repo_root).expanduser().resolve()
    path, content = read_record(root, args.record)
    manifest_path = Path(args.manifest).expanduser().resolve()
    manifest, entries = validate_manifest(manifest_path)
    summary = Path(args.summary_file).read_text(encoding="utf-8").strip() if args.summary_file else ""
    if len(summary) > 100_000:
        raise ValueError("摘要过长")
    if re.search(r"(?m)^#{1,6}\s+(用户原话|提取尝试|提取原文与图片|整理状态)\s*$", summary):
        raise ValueError("summary-file 只能包含摘要内容，不能生成整条收件模板或脚本管理的记录段落")
    # 附件链接由导入器按归档后的真实路径生成；通用摘要快照仍完整保留。
    summary = re.sub(r"(?ms)^## 附件\n.*?(?=^## |\Z)", "", summary).rstrip()
    summary = re.sub(r"(?m)^(#{1,6}) ", lambda m: "#" * min(6, len(m[1]) + 2) + " ", summary)
    evidence = any(a["kind"] in TEXT_KINDS and data.strip() for a, data in entries)
    if summary and (not evidence or manifest["status"] in {"blocked", "failed"}):
        raise ValueError("没有已读取内容证据，不能登记摘要")
    frames_for_budget = [a for a, _ in entries if a["kind"] == "frame"]
    if len(frames_for_budget) > 6 or len({a["anchor"]["seconds"] for a in frames_for_budget}) != len(frames_for_budget):
        raise ValueError("视频仅允许首帧和至多5个额外帧，不允许重复采样")
    if frames_for_budget and not any(a["anchor"]["seconds"] == 0 for a in frames_for_budget):
        raise ValueError("视频缺少首帧")
    review_path = manifest_path.parent / "frame_review.json"
    frame_review = retention.validate(manifest, entries, json.loads(review_path.read_text()) if review_path.is_file() else None)
    review_files = review_summary(args, manifest_path) if summary else {}
    if frames_for_budget:
        review_files["frame_review.json"] = json.dumps(frame_review, ensure_ascii=False, indent=2).encode()
    if any(a["path"] in {"summary.md", "summary_coverage.json", "summary_review.json", "frame_review.json"} for a, _ in entries):
        raise ValueError("提取附件占用了摘要复核保留路径")
    keywords = [x.strip() for x in re.split(r"[,，]", args.keywords) if x.strip()]
    if keywords and not evidence:
        raise ValueError("没有内容证据，不能生成内容关键词")
    original_id = record_id(content, path, root)
    old_key = inbox.read_scalar(content, "去重键")
    original_url = manifest.get("original_url") or inbox.read_scalar(content, "  链接")
    canonical = manifest.get("canonical_url") or original_url
    record_url = inbox.read_scalar(content, "  原始链接") or inbox.read_scalar(content, "  链接")
    if record_url and original_url and inbox.url_identity(record_url) not in {
        inbox.url_identity(original_url), inbox.url_identity(canonical)
    }:
        raise ValueError("提取来源与所选记录不一致")
    identity = inbox.url_identity(canonical) if canonical else ""
    new_key = "sha256:" + hashlib.sha256(identity.encode()).hexdigest() if identity else old_key
    other = inbox.find_existing(root / "00-Inbox", new_key)
    merged_path = None
    if other and other != path:
        other = safe_path(root, other)
        previous = other.read_text(encoding="utf-8")
        frontmatter(previous)
        previous = append_section(previous, "合并收件原文", "\n".join(
            "> " + line for line in (str(path.relative_to(root)) + "\n\n" + content).splitlines()))
        merged_path = path
        path, content = other, previous
    stable_id = record_id(content, path, root)
    content = set_field(content, "记录ID", stable_id)
    before_status = inbox.read_scalar(content, "  状态")
    assets, run_id = import_assets(root, stable_id, manifest, entries, review_files, manifest_path.read_bytes())
    content = set_field(content, "更新日期", args.date)
    content = set_field(content, "去重键", new_key)
    header, body = frontmatter(content)
    alias_match = re.search(r"(?m)^去重别名:\n((?:  - .*\n?)*)", header + "\n")
    aliases = re.findall(r"^  - (.+)$", alias_match[1], re.M) if alias_match else []
    aliases = list(dict.fromkeys(aliases + [inbox.quoted(x) for x in [old_key] if x and x != new_key]))
    if aliases:
        rendered = "去重别名:\n" + "".join("  - " + x + "\n" for x in aliases)
        header += "\n"
        if alias_match:
            header = header[:alias_match.start()] + rendered + header[alias_match.end():]
        else:
            header += rendered
        content = f"---\n{header.rstrip()}\n---\n{body}"
    if manifest.get("content_type") != "unknown":
        kind = "视频" if manifest.get("content_type") in {"video", "video_note"} else "文章"
        content = set_field(content, "信息类型", kind)
    title = (manifest.get("metadata") or {}).get("title")
    if title and (before_status != "已摘要" or not inbox.read_scalar(content, "主题")):
        content = set_field(content, "主题", str(title))
    content = inbox.replace_field(content, "链接", inbox.quoted(canonical), indent="  ")
    content = inbox.replace_field(content, "平台", inbox.quoted(str(manifest.get("platform", ""))), indent="  ")
    if "  原始链接:" not in frontmatter(content)[0]:
        content = content.replace("\n来源:\n", f"\n来源:\n  原始链接: {inbox.quoted(original_url)}\n", 1)
    mapped = {"complete": "已摘要" if summary else "已提取", "partial": "部分提取", "blocked": "提取受限", "failed": "提取失败"}
    processing = mapped[manifest["status"]]
    keep_best = before_status in {"已摘要", "已提取"} and manifest["status"] != "complete"
    if before_status in GOOD_STATUSES and manifest["status"] in {"blocked", "failed"}:
        keep_best = True
    previous_summary = re.search(r"(?ms)^## 内容摘要\n(.*?)(?=^## |\Z)", content)
    if not summary and previous_summary and previous_summary[1].strip() not in {"", "待整理"}:
        keep_best = True
    if keep_best:
        processing = before_status
    if not keep_best:
        content = merge_keywords(content, keywords, replace_generated=bool(summary))
    if summary and not keep_best:
        content = set_section(content, "内容摘要", summary)
    content = inbox.replace_field(content, "状态", inbox.quoted(processing), indent="  ")
    relative_manifest = os.path.relpath(assets / "extraction_manifest.json", path.parent)
    reasons = ", ".join(str(x) for x in manifest.get("reasons", [])) or "无"
    entry = f"- {args.date}：{manifest['status']}；原因：{reasons}；[提取清单 {run_id}]({relative_manifest})"
    frames = [a for a, _ in entries if a["kind"] == "frame"]
    if frames:
        read_count = sum(a.get("read_status") == "read" for a in frames)
        entry += f"；画面采样 {len(frames)} 帧，实际读取 {read_count} 帧，不代表逐帧覆盖"
    if any(a["kind"] == "asr" for a, _ in entries):
        entry += "；文字含自动语音转写，专名、数字和尺寸需复核"
    if "summary_coverage.json" in review_files:
        review_link = os.path.relpath(assets / "summary_coverage.json", path.parent)
        entry += f"；[摘要逐项复核清单]({review_link})（宿主语义复核、脚本核对引用）"
    content = append_section(content, "提取尝试", entry)
    if evidence and not keep_best:
        folder = layout.asset_folder(sys.modules[__name__], root, content)
        coverage = json.loads(review_files["summary_coverage.json"]) if summary else {}
        image_ids = layout.visual_placements(manifest, coverage).keys() if coverage.get("presentation") == "concise" else None
        rows = layout.publish_assets(sys.modules[__name__], root, folder, manifest, entries, frame_review=frame_review,
                                     identity=stable_id, image_ids=image_ids)
        content = set_field(content, "附件目录", str(folder.relative_to(root)))
        links = [f"- [{target.stem}](<{os.path.relpath(target, path.parent)}>)" for _, target in rows]
        links.append(f"- [来源与画面](<{os.path.relpath(folder / '来源与画面.md', path.parent)}>)")
        content = set_section(content, "提取原文与图片", "\n".join(links))
        if summary:
            import delivery_bundle
            content, _ = delivery_bundle.illustrate_note(sys.modules[__name__], root, path, content)
    path, content = layout.rename_record(sys.modules[__name__], root, path, content)
    if merged_path:
        inbox.atomic_write(merged_path, f"<!-- housing-redirect:{path.relative_to(root)} -->\n\n# 收件记录已合并\n\n[查看主记录]({os.path.relpath(path, merged_path.parent)})\n")
    output(receipt(root, path, content, mode="enriched", extraction_status=manifest["status"],
                   reasons=manifest.get("reasons", []), asset_dir=str(assets.relative_to(root)),
                   merged_from=str(merged_path.relative_to(root)) if merged_path else None,
                   summary_updated=bool(summary and not keep_best),
                   summary_review="host_reviewed_traceability_checked" if "summary_coverage.json" in review_files else "not_requested",
                   previous_record_id=original_id))


def evidence_texts(root: Path, path: Path, content: str):
    seen = set()
    current = re.search(r"(?ms)^## 提取原文与图片\n(.*?)(?=^## |\Z)", content)
    links_content = current[1] if current else content
    for raw in re.findall(r"\]\(([^\n)]+)\)", links_content):
        if raw.startswith(("http:", "https:")):
            continue
        try:
            local = safe_path(root, path.parent / raw.strip("<>").split("#", 1)[0])
        except ValueError:
            continue
        if not (local.is_relative_to(root / "40-Assets") or local.is_relative_to(root / ".local/housing")) or not local.is_file():
            continue
        if local.name == "extraction_manifest.json":
            try:
                manifest = json.loads(local.read_text())
                for item in manifest.get("artifacts", []):
                    if item.get("kind") not in TEXT_KINDS:
                        continue
                    source = safe_path(root, local.parent / item["path"])
                    if source in seen or not source.is_file() or source.stat().st_size > 4 * 1024 * 1024:
                        continue
                    seen.add(source)
                    yield str(source.relative_to(root)), source.read_text(encoding="utf-8"), item.get("anchor", {})
            except (ValueError, KeyError, OSError, UnicodeError):
                continue
        elif local.suffix.lower() in {".txt", ".md", ".srt", ".vtt"} and local not in seen and local.stat().st_size <= 4 * 1024 * 1024:
            seen.add(local)
            try:
                yield str(local.relative_to(root)), local.read_text(encoding="utf-8"), {}
            except UnicodeError:
                continue


def search(args) -> None:
    root = Path(args.repo_root).expanduser().resolve()
    tokens = list(dict.fromkeys(x.casefold() for x in re.split(r"[\s,，]+", args.query.strip()) if x))
    if not tokens:
        raise ValueError("查找关键词不能为空")
    if args.month and not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", args.month):
        raise ValueError("month 必须为 YYYY-MM")
    matches = []
    for path in note_paths(root):
        if args.month and path.parent.name != args.month:
            continue
        content = path.read_text(encoding="utf-8")
        if "<!-- housing-redirect:" in content:
            continue
        if args.domain and inbox.read_scalar(content, "领域") != args.domain:
            continue
        sources = [(str(path.relative_to(root)), content, {})] + list(evidence_texts(root, path, content))
        combined = "\n".join(x[1] for x in sources).casefold()
        if not all(token in combined for token in tokens):
            continue
        title = inbox.read_scalar(content, "主题") or path.stem
        score = sum(5 * (token in title.casefold()) + 2 * (token in content.casefold()) for token in tokens)
        hits = []
        for source, text, anchor in sources:
            position = min((text.casefold().find(t) for t in tokens if t in text.casefold()), default=-1)
            if position >= 0:
                snippet = re.sub(r"\s+", " ", text[max(0, position - 45):position + 155]).strip()
                hits.append({"file": source, "anchor": anchor, "snippet": snippet})
        matches.append({"record_id": record_id(content, path, root), "file": str(path.relative_to(root)),
                        "title": title, "score": score, "hits": hits[:4]})
    matches.sort(key=lambda x: (-x["score"], x["file"]))
    output({"mode": "search", "query": args.query, "count": len(matches), "items": matches[:args.limit],
            "writes_performed": False, "git_committed": False})


def retry(args) -> None:
    root = Path(args.repo_root).expanduser().resolve()
    path, content = read_record(root, args.record)
    url = inbox.read_scalar(content, "  原始链接") or inbox.read_scalar(content, "  链接")
    if not url:
        raise ValueError("记录没有可重提取的链接")
    output(receipt(root, path, content, mode="retry", url=url, next_skill=source_skill(url), writes_performed=False))


def source_skill(url: str) -> str | None:
    host = (inbox.urlsplit(url).hostname or "").lower().removeprefix("www.")
    if host in {"xiaohongshu.com", "xhslink.com", "xhslink.cn"}:
        return "feipi-xiaohongshu-read-note"
    if host in {"bilibili.com", "b23.tv", "youtube.com", "youtu.be"}:
        return "feipi-video-read-url"
    return None


def latest_summary_request(content: str) -> str:
    section = re.search(r"(?ms)^## 用户原话\n(.*?)(?=^## |\Z)", content)
    if not section:
        return ""
    blocks = re.split(r"(?m)^- \d{4}-\d{2}-\d{2}[:：][ \t]*", section[1])
    return URL_PATTERN.sub("", blocks[-1]).strip()[:2000]


def run_source(args) -> None:
    """原链接在进程间传递，避免模型把日志中的 *** 当成访问参数。"""
    root = Path(args.repo_root).expanduser().resolve()
    _, content = read_record(root, args.record)
    url = inbox.read_scalar(content, "  原始链接") or inbox.read_scalar(content, "  链接")
    skill = source_skill(url)
    if not skill or inbox.urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("记录没有已适配的原始链接")
    if any(value == "***" for _, value in inbox.parse_qsl(inbox.urlsplit(url).query)):
        raise ValueError("保存的原链接已被脱敏，需要用户提供有效分享链接")
    if args.command == "capture-page":
        if skill != "feipi-xiaohongshu-read-note":
            raise ValueError("页面取证只适用于小红书")
        destination = Path(args.output_file).expanduser().resolve()
        if destination.exists() or destination.is_relative_to(root):
            raise ValueError("页面取证须写入资料库外的本次新文件")
        probe = Path(args.skills_root).expanduser().resolve() / skill / "scripts/xiaohongshu_visible_note.js"
        if not probe.is_file():
            raise ValueError("小红书页面取证脚本未安装；请更新 feipi-xiaohongshu-read-note")
        function = probe.read_text(encoding="utf-8")
        try:
            result = subprocess.run(["openclaw", "browser", "--json", "evaluate", "--target-id", args.target_id,
                                     "--fn", function], capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            raise ValueError("浏览器取证超时；检查同一页面，不重复新开") from None
        if result.returncode:
            raise ValueError("浏览器取证失败；用同一页面检查详情是否可见")
        value = json.loads(result.stdout)
        evidence = value.get("result", value)
        note = evidence.get("note", {})
        identity = note.get("noteId", "")
        known = re.search(r"/(?:explore|discovery/item)/([a-f0-9]{24})", url, re.I)
        if (evidence.get("schema") != "feipi-xiaohongshu-rendered-note-v1"
                or not re.fullmatch(r"[a-f0-9]{24}", identity, re.I)
                or (known and known[1].lower() != identity.lower())
                or source_skill(evidence.get("source_url", "")) != skill
                or identity not in inbox.urlsplit(evidence.get("source_url", "")).path):
            raise ValueError("详情不可见或页面身份与收件不符，不保存取证")
        inbox.atomic_write(destination, json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
        output({"mode": "page_captured", "file": str(destination), "content_id": identity,
                "image_count": len(note.get("imageList", [])), "record_changed": False})
        return
    if args.command == "navigate":
        command = ["openclaw", "browser", "navigate", url, "--target-id", args.target_id]
        timeout = 60
    else:
        skills_root = Path(args.skills_root).expanduser().resolve()
        destination = Path(args.output_dir).expanduser().resolve()
        if destination.is_dir() and any(destination.iterdir()):
            # 任务目录可能已有页面取证或上次失败；通用提取器仍只接收全新目录。
            destination = Path(tempfile.mkdtemp(prefix="extract-", dir=destination))
        if args.plan:
            if not args.base_dir or args.rendered_note:
                raise ValueError("补帧需要 --base-dir 和 --plan，不能同时提供 --rendered-note")
            base = Path(args.base_dir).expanduser().resolve()
            previous = json.loads((base / "extraction_manifest.json").read_text())
            if inbox.url_identity(previous["original_url"]) != inbox.url_identity(url):
                raise ValueError("补帧来源与记录不一致")
            script = skills_root / "feipi-video-read-url/scripts/extract_frames.py"
            source_args = ["-", str(destination), "--base-dir", str(base), "--plan",
                           str(Path(args.plan).expanduser().resolve())]
        else:
            if args.base_dir:
                raise ValueError("--base-dir 必须与 --plan 同时提供")
            script_name = "extract_note.py" if skill == "feipi-xiaohongshu-read-note" else "extract_content.py"
            script = skills_root / skill / "scripts" / script_name
            source_args = [url, str(destination)]
            if args.rendered_note:
                if skill != "feipi-xiaohongshu-read-note":
                    raise ValueError("页面取证只适用于小红书")
                source_args += ["--rendered-note", str(Path(args.rendered_note).expanduser().resolve())]
        if not script.is_file():
            raise ValueError("通用提取 skill 尚未安装")
        command = [sys.executable, str(script), *source_args]
        timeout = 900
    try:
        result = subprocess.run(command, timeout=timeout, capture_output=args.command == "extract",
                                text=args.command == "extract")
    except subprocess.TimeoutExpired:
        raise ValueError("来源工具超时；检查已有输出或同一浏览器页面，不重复新开页面") from None
    if args.command == "extract":
        manifest_path = destination / "extraction_manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text())
            images = [{"id": item["id"], "path": str((destination / item["path"]).resolve()),
                       "kind": item["kind"], "anchor": item.get("anchor", {})}
                      for item in manifest.get("artifacts", []) if item.get("kind") in {"image", "frame"}
                      and item.get("read_status") == "pending"]
            reasons = manifest.get("reasons", [])
            browser_fallback = (
                skill == "feipi-xiaohongshu-read-note"
                and not args.rendered_note
                and not args.plan
                and (
                    manifest.get("status") == "blocked"
                    or not {"note_redirect_not_allowed", "note_data_unavailable"}.isdisjoint(reasons)
                )
            )
            if images:
                next_action = "read_images_then_record_observations"
            elif browser_fallback:
                next_action = "capture_browser_page"
            elif any(item.get("kind") in TEXT_KINDS for item in manifest.get("artifacts", [])):
                next_action = "summarize_and_enrich"
            else:
                next_action = "enrich_status_without_summary"
            output({"mode": "extracted", "manifest_path": str(manifest_path), "status": manifest.get("status"),
                    "reasons": reasons, "extraction_exit_code": result.returncode,
                    "next_action": next_action, "images_to_read": images,
                    "user_summary_request": latest_summary_request(content)})
        elif result.returncode:
            failure = ("extractor_argument_error" if result.returncode == 2 and "unrecognized arguments:" in result.stderr
                       else "extractor_exit_without_manifest")
            output({"mode": "extraction_failed", "failure_code": failure,
                    "extraction_exit_code": result.returncode, "next_action": "stop_and_reply"})
        else:
            sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
    raise SystemExit(result.returncode)


def adopt_legacy(root: Path, url: str, text: str, domain: str, day: str) -> Path | None:
    """再次收件时只补全主来源相同的旧笔记，原正文完整保留。"""
    for path in note_paths(root):
        previous = path.read_text(encoding="utf-8")
        if inbox.read_scalar(previous, "去重键") or "<!-- housing-redirect:" in previous:
            continue
        urls = URL_PATTERN.findall(previous)
        if not urls or inbox.url_identity(urls[0].rstrip(".,;!?)]}`")) != inbox.url_identity(url):
            continue
        canonical_domain, category = inbox.DOMAIN_ALIASES[domain]
        info_type = inbox.infer_type(category, text, url, "自动")
        digest = hashlib.sha256(inbox.url_identity(url).encode()).hexdigest()
        content = inbox.render_note(capture_date=day, month=path.parent.name, domain=canonical_domain,
            category=category, info_type=info_type, title=path.stem,
            keywords=inbox.parse_keywords("", text, category, info_type),
            platform=inbox.infer_platform(url), url=url, summary="",
            processing="待提取" if source_skill(url) else "待核验",
            destination=inbox.suggested_destination(canonical_domain, category, info_type),
            dedupe_key="sha256:" + digest, user_text=text)
        content = set_field(content, "记录ID", record_id(previous, path, root))
        content = content.replace("\n来源:\n", f"\n来源:\n  原始链接: {inbox.quoted(url)}\n", 1)
        content = set_section(content, "原有记录", "\n".join("> " + line for line in previous.splitlines()))
        inbox.atomic_write(path, content)
        return path
    return None


def receive(args) -> None:
    message = Path(args.message_file).read_text(encoding="utf-8") if args.message_file else args.message
    match = re.fullmatch(r"\s*/housing(?:@\w+)?(?:\s+(.*))?\s*", message, re.S)
    # OpenClaw 的原生命令分发可能只提供去掉 /housing 的参数正文。
    # 其他斜杠命令仍拒绝，避免误归档。
    text = (match[1] or "").strip() if match else message.strip()
    if not text or (not match and text.startswith("/")):
        raise ValueError("用法：/housing 装修 原话 [链接]；/housing 查找 关键词；/housing 重新提取 记录ID")
    # 同时支持换行和 Tab 分隔的命令参数。
    parts = text.split(maxsplit=1)
    action, rest = parts[0], parts[1] if len(parts) > 1 else ""
    if action in {"确认", "预览"}:
        raise ValueError("附件确认和预览由 Telegram 私聊入口处理，未创建新收件")
    if action in {"查找", "搜索"}:
        search(argparse.Namespace(repo_root=args.repo_root, query=rest, month=None, domain=None, limit=8))
        return
    if action in {"重新提取", "重试"}:
        retry(argparse.Namespace(repo_root=args.repo_root, record=rest.strip()))
        return
    if action in {"复核", "回顾"}:
        inbox.review(argparse.Namespace(repo_root=args.repo_root, month=rest.strip() or args.date[:7]))
        return
    domain = action if action in inbox.DOMAIN_ALIASES else ("装修" if any(x in text for x in ("装修", "厨房", "卫生间", "灯带", "吊顶", "柜体", "收纳", "设计房子", "室内设计")) else "住宅")
    urls = [x.rstrip(".,;!?)]}`") for x in URL_PATTERN.findall(text)]
    if args.source_url:
        if args.source_url not in urls:
            raise ValueError("指定链接不在原话中")
        url = args.source_url
        extra_urls = []
    else:
        url = urls[0] if urls else ""
        extra_urls = list(dict.fromkeys(item for item in urls if item != url))
    command = [sys.executable, str(Path(__file__).with_name("inbox_tool.py")), "--repo-root", args.repo_root,
               "capture", "--domain", domain, "--date", args.date, "--text", text]
    if url:
        command += ["--url", url]
    root = Path(args.repo_root).expanduser().resolve()
    safe_path(root, Path("00-Inbox"))
    legacy = adopt_legacy(root, url, text, domain, args.date) if url else None
    if legacy:
        content = legacy.read_text(encoding="utf-8")
        output(receipt(root, legacy, content, mode="updated", url=url, next_skill=source_skill(url),
                       extraction_required=bool(source_skill(url)), extra_urls=extra_urls, legacy_preserved=True))
        return
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr.strip())
    value = json.loads(result.stdout)
    path, content = read_record(root, value["relative_file"])
    if url and not inbox.read_scalar(content, "  原始链接"):
        content = content.replace("\n来源:\n", f"\n来源:\n  原始链接: {inbox.quoted(url)}\n", 1)
        inbox.atomic_write(path, content)
    if not inbox.read_scalar(content, "记录ID"):
        content = set_field(content, "记录ID", record_id(content, path, root))
        inbox.atomic_write(path, content)
    next_skill = source_skill(url) if url else None
    if next_skill and inbox.read_scalar(content, "  状态") == "待核验":
        content = inbox.replace_field(content, "状态", inbox.quoted("待提取"), indent="  ")
        inbox.atomic_write(path, content)
    output({**value, **receipt(root, path, content), "mode": value["mode"], "url": url,
            "next_skill": next_skill, "extraction_required": bool(next_skill), "extra_urls": extra_urls})


def prepare_delivery(args):
    import delivery_bundle
    output(delivery_bundle.bundle(sys.modules[__name__], Path(args.repo_root).expanduser().resolve(), args.record, args.output_dir))


def refresh_illustrations(args):
    import delivery_bundle
    root = Path(args.repo_root).expanduser().resolve()
    path, content = read_record(root, args.record)
    updated, count = delivery_bundle.illustrate_note(sys.modules[__name__], root, path, content)
    if updated != content:
        inbox.atomic_write(path, updated)
    output({"file": str(path), "illustration_count": count, "record_changed": updated != content})


def review_frames(args):
    manifest_path = Path(args.manifest).expanduser().resolve()
    manifest, entries = validate_manifest(manifest_path)
    if args.decisions_file:
        proposed = json.loads(Path(args.decisions_file).read_text())
        result = retention.validate(manifest, entries, proposed)
        destination = manifest_path.parent / "frame_review.json"
        inbox.atomic_write(destination, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        output({"review_file": str(destination), "selected_ids": result["selected_ids"]})
    else:
        output({"schema": retention.SCHEMA, "source_digest": retention.fingerprint(manifest, entries),
                "frames_to_review": [{"artifact_id": a["id"], "seconds": a["anchor"]["seconds"], "path": str(manifest_path.parent/a["path"])}
                    for a, _ in entries if a["kind"] == "frame" and a["anchor"]["seconds"] != 0]})


def finalize_summary(args):
    import summary_workflow
    result = summary_workflow.finalize(sys.modules[__name__], args)
    output(result)
    if result.get("ok") is False:
        raise SystemExit(2)


def show_receipt(args):
    import summary_workflow
    output(summary_workflow.record_receipt(sys.modules[__name__], Path(args.repo_root).expanduser().resolve(), args.record))


def default_skills_root():
    sibling = Path(__file__).resolve().parents[2]
    return sibling if (sibling / "feipi-video-read-url/SKILL.md").is_file() else Path.home() / ".openclaw/skills"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    recv = sub.add_parser("receive", help="分流 Telegram 收件、查找、复核和重试")
    group = recv.add_mutually_exclusive_group(required=True)
    group.add_argument("--message")
    group.add_argument("--message-file")
    recv.add_argument("--source-url", help="收件有多个链接时选择其中一条，保留完整原话")
    recv.add_argument("--date", default=date.today().isoformat())
    recv.set_defaults(handler=receive)
    enrich_parser = sub.add_parser("enrich", help="校验并导入提取证据，更新同一条收件")
    enrich_parser.add_argument("--record", required=True)
    enrich_parser.add_argument("--manifest", required=True)
    enrich_parser.add_argument("--summary-file")
    enrich_parser.add_argument("--coverage-file", help="宿主实际逐项复核的 summary_coverage.json")
    enrich_parser.add_argument("--skills-root", default=str(default_skills_root()))
    enrich_parser.add_argument("--keywords", default="")
    enrich_parser.add_argument("--date", default=date.today().isoformat())
    enrich_parser.set_defaults(handler=enrich)
    delivery = sub.add_parser("delivery", help="从当前入库记录生成文字、图片及摘要文件交付清单，不发送")
    delivery.add_argument("--record", required=True)
    delivery.add_argument("--output-dir", required=True)
    delivery.set_defaults(handler=prepare_delivery)
    illustrations = sub.add_parser("illustrate", help="用已复核并入库的画面更新现有摘要排版")
    illustrations.add_argument("--record", required=True)
    illustrations.set_defaults(handler=refresh_illustrations)
    frames = sub.add_parser("review-frames", help="获取来源指纹或核验逐帧保留/排除决定")
    frames.add_argument("--manifest", required=True)
    frames.add_argument("--decisions-file")
    frames.set_defaults(handler=review_frames)
    finish = sub.add_parser("finalize", help="从证据编号草稿生成并导入摘要；最多两次提交，返回真实最终回执")
    finish.add_argument("--record", required=True)
    finish.add_argument("--output-dir", required=True)
    finish.add_argument("--draft-file", required=True)
    finish.add_argument("--skills-root", default=str(default_skills_root()))
    finish.add_argument("--keywords", default="")
    finish.add_argument("--date", default=date.today().isoformat())
    finish.set_defaults(handler=finalize_summary)
    status = sub.add_parser("receipt", help="从实际笔记读取摘要预览与处理状态，不宣称已发送")
    status.add_argument("--record", required=True)
    status.set_defaults(handler=show_receipt)
    find = sub.add_parser("search", help="只读查找记录及提取全文")
    find.add_argument("--query", required=True)
    find.add_argument("--month")
    find.add_argument("--domain", choices=["装修", "住宅选择"])
    find.add_argument("--limit", type=int, choices=range(1, 51), default=8)
    find.set_defaults(handler=search)
    again = sub.add_parser("retry", help="读取重提取所需的原链接，不改记录")
    again.add_argument("--record", required=True)
    again.set_defaults(handler=retry)
    extract = sub.add_parser("extract", help="直接从记录传递原链接给已安装通用提取器")
    extract.add_argument("--record", required=True)
    extract.add_argument("--output-dir", required=True)
    extract.add_argument("--skills-root", default=str(default_skills_root()))
    extract.add_argument("--rendered-note")
    extract.add_argument("--plan", help="字幕编号生成的补帧计划")
    extract.add_argument("--base-dir", help="补帧的既有提取目录")
    extract.set_defaults(handler=run_source)
    navigate = sub.add_parser("navigate", help="用记录原链接导航已有 OpenClaw 浏览器页，沿用正常 SSRF 检查")
    navigate.add_argument("--record", required=True)
    navigate.add_argument("--target-id", required=True)
    navigate.set_defaults(handler=run_source)
    capture_page = sub.add_parser("capture-page", help="将实际可见小红书详情直接保存为页面取证，不经模型抄写")
    capture_page.add_argument("--record", required=True)
    capture_page.add_argument("--target-id", required=True)
    capture_page.add_argument("--output-file", required=True)
    capture_page.add_argument("--skills-root", default=str(default_skills_root()))
    capture_page.set_defaults(handler=run_source)
    args = parser.parse_args()
    try:
        if hasattr(args, "date"):
            date.fromisoformat(args.date)
        args.handler(args)
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
