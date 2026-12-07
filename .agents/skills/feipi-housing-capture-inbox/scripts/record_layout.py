#!/usr/bin/env python3
"""可读命名、引用迁移和最终附件发布；原始提取批次留在忽略目录。"""
import json
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import quote, unquote
import inbox_tool as inbox
import frame_review as retention


PLATFORMS = {"bilibili": "Bilibili", "b23.tv": "Bilibili", "xiaohongshu": "小红书", "youtube": "YouTube"}


def clean_title(value):
    value = re.sub(r"https?://\S+", "", value).strip()
    value = re.sub(r"^收件\s*-\s*", "", value)
    value = re.sub(r"^(?:装修\s*)+", "", value) if re.match(r"^(?:装修\s+)+", value) else value
    value = value.strip(" 【】[]-—")
    value = re.sub(r"[-_](?:哔哩哔哩|bilibili|Bilibili)$", "", value)
    value = re.sub(r'[/\\:*?"<>|\x00-\x1f]', "-", value)
    value = re.sub(r"\s+", " ", value).strip(" .-")
    if not value or value in {"装修", "住宅"}:
        return "待核验的装修素材"
    if not re.search(r"[\u4e00-\u9fff]", value):
        value = "资料：" + value
    return value[:80]


def filename(day, title, platform):
    label = PLATFORMS.get(platform.lower(), platform)
    suffix = " - " + label if label and label != "用户输入" else ""
    suffix = re.sub(r'[/\\:*?"<>|\x00-\x1f]', "-", suffix)
    return f"{day} - {clean_title(title)}{suffix}.md"


def unique_path(target, current=None):
    reserved = set()
    if target.suffix == ".md" and target.parent.parent.name == "00-Inbox":
        root = target.parent.parent.parent
        for note in target.parent.parent.glob("*/*.md"):
            if note == current:
                continue
            aliases = inbox.read_scalar(note.read_text(), "历史路径")
            if aliases:
                reserved.update(root / value for value in json.loads(aliases))
    number = 2
    result = target
    while (result.exists() and result != current) or result in reserved:
        result = target.with_name(f"{target.stem}（{number}）{target.suffix}")
        number += 1
    return result


def rewrite_links(root, mapping):
    """只修改资料笔记引用；保留校验绑定的原始快照字节。"""
    changed = []
    pairs = sorted(mapping.items(), key=lambda pair: -len(str(pair[0])))
    for path in root.rglob("*.md"):
        rel = path.relative_to(root)
        if rel.parts[0].startswith(".") or any(x in rel.parts for x in ("tmp", "node_modules")):
            continue
        content = path.read_text(encoding="utf-8")
        def replace_target(raw):
            bracketed = raw.startswith("<") and raw.endswith(">")
            raw = raw[1:-1] if bracketed else raw
            if raw.startswith(("http:", "https:", "#")):
                return "<" + raw + ">" if bracketed else raw
            local, sep, fragment = unquote(raw).partition("#")
            absolute = (path.parent / local).resolve() if not Path(local).is_absolute() else Path(local)
            for old, new in pairs:
                if absolute == old or absolute.is_relative_to(old):
                    destination = new / absolute.relative_to(old) if absolute != old else new
                    result = os.path.relpath(destination, path.parent) + (sep + fragment if sep else "")
                    return "<" + result + ">" if bracketed else result
            return "<" + raw + ">" if bracketed else raw
        updated = re.sub(r"(?<=\]\()([^\n)]+)(?=\))", lambda m: replace_target(m[1]), content)
        updated = re.sub(r"`([^`\n]+)`", lambda m: "`" + replace_target(m[1]) + "`", updated)
        for old, new in pairs:
            old_rel, new_rel = str(old.relative_to(root)), str(new.relative_to(root))
            updated = updated.replace("[[" + old_rel, "[[" + new_rel)
            updated = updated.replace("<!-- housing-redirect:" + old_rel, "<!-- housing-redirect:" + new_rel)
            if old.suffix == ".md":
                updated = updated.replace("[[" + old.stem + "]]", "[[" + new.stem + "]]")
                updated = updated.replace("[[" + old.stem + "|", "[[" + new.stem + "|")
        if updated != content:
            inbox.atomic_write(path, updated)
            changed.append(str(rel))
    return changed


def rename_record(housing, root, path, content):
    day = inbox.read_scalar(content, "采集日期")
    title = clean_title(inbox.read_scalar(content, "主题"))
    target = unique_path(path.parent / filename(day, title, inbox.read_scalar(content, "  平台")), path)
    content = housing.set_field(content, "主题", title)
    content = re.sub(r"(?m)^# (?:收件 - )?.*$", "# " + title, content, count=1)
    if target != path:
        previous = inbox.read_scalar(content, "历史路径")
        aliases = json.loads(previous) if previous else []
        aliases = list(dict.fromkeys(aliases + [str(path.relative_to(root))]))
        header, body = housing.frontmatter(content)
        header = re.sub(r"(?m)^历史路径:.*\n?", "", header)
        content = "---\n" + header.rstrip() + "\n历史路径: " + json.dumps(aliases, ensure_ascii=False) + "\n---\n" + body
        # 原路径不存在之前先把新文件原子落盘，之后全库同步引用。
        inbox.atomic_write(target, content)
        path.unlink()
        rewrite_links(root, {path: target})
        content = target.read_text()
    else:
        inbox.atomic_write(path, content)
    return target, content


def ensure_ignored(root):
    path = root / ".gitignore"
    text = path.read_text() if path.exists() else ""
    if "/.local/" not in text.splitlines():
        inbox.atomic_write(path, text.rstrip() + "\n\n# 本地提取批次、复核回执与迁移备份，不纳入 Git\n/.local/\n")


def asset_folder(housing, root, content):
    known = inbox.read_scalar(content, "附件目录")
    base = root / "40-Assets" / (inbox.read_scalar(content, "采集日期") + "-" + clean_title(inbox.read_scalar(content, "主题")))
    if known:
        folder = housing.safe_path(root, Path(known))
        if not folder.is_relative_to(root / "40-Assets"):
            raise ValueError("附件目录必须位于40-Assets")
        if folder == base or re.fullmatch(re.escape(base.name) + r"（\d+）", folder.name):
            return folder
        destination = unique_path(base)
        if folder.exists():
            folder.rename(destination)
            rewrite_links(root, {folder: destination})
        return destination
    return unique_path(base)


def visual_placements(manifest, coverage):
    artifacts = {item["id"]: item for item in manifest["artifacts"]}
    placements = {}
    for unit in coverage["units"]:
        for evidence in unit["evidence"]:
            item = artifacts.get(evidence["artifact_id"], {})
            if item.get("kind") in {"ocr", "visual_observation"}:
                placements.setdefault(item["source_artifact_id"], (unit["topic"], unit["summary_quote"]))
    return placements


def publish_assets(housing, root, folder, manifest, entries, *, frame_review=None, identity=None,
                   image_ids=None):
    """只发布原文与最终画面；快照和每图JSON不进入公开附件区。"""
    labels = {"body": "笔记正文", "subtitles": "字幕原文", "asr": "语音转写"}
    reviewed = retention.validate(manifest, entries, frame_review)
    selected = set(reviewed["selected_ids"])
    choices = {row["artifact_id"]: row for row in reviewed["decisions"] if row["retain"]}
    rows, published, images = [], {}, {}
    for a, data in entries:
        kind = a["kind"]
        if kind in {"image", "frame"} and image_ids is not None and a["id"] not in image_ids:
            continue
        if kind in labels:
            name = labels[kind] + ("-" + a["id"] if sum(b["kind"] == kind for b, _ in entries) > 1 else "") + ".txt"
        elif kind == "image":
            name = f"图片-{a['anchor'].get('index', len(images)+1):02d}" + Path(a["path"]).suffix
        elif kind == "frame" and a["id"] in selected:
            second = a["anchor"]["seconds"]
            info = choices.get(a["id"], {})
            title = "首帧" if second == 0 else clean_title(info["title"])
            name = f"{int(second)//60:02d}分{second%60:06.3f}秒-{title}" + Path(a["path"]).suffix
        else:
            continue
        if name in published:
            raise ValueError("最终附件命名冲突")
        published[name] = data
        rows.append((a, name))
        if kind in {"frame", "image"}:
            images[a["id"]] = name
    rows.sort(key=lambda pair: (0 if pair[0]["kind"] in labels else 1, pair[0].get("anchor", {}).get("seconds", pair[0].get("anchor", {}).get("index", 0))))
    coverage = (f"- 本页保留 {len(images)} 张视频画面，仅覆盖列出的时间点。"
                if manifest.get("content_type") in {"video", "video_note"} else f"- 本页保留 {len(images)} 张原图，按来源顺序排列。")
    details = ["# 来源与画面", "", "- 来源：" + manifest.get("canonical_url", ""), coverage, ""]
    for a, name in rows:
        details += [f"## {name}", "", f"[{name}](<{name}>)", ""]
        if a["kind"] == "frame":
            info = choices.get(a["id"], {})
            reason = ("对应摘要要点的首帧。" if image_ids is not None else "保留片头。") if a["anchor"]["seconds"] == 0 else info["reason"]
            details += ["选取理由：" + reason, ""]
        uncertainties = []
        for observation, data in entries:
            if observation.get("source_artifact_id") == a["id"] and observation["kind"] in {"ocr", "visual_observation"}:
                value = json.loads(data)
                details += [("可见文字：" if observation["kind"] == "ocr" else "画面观察：") + value.get("text", ""), ""]
                uncertainties.extend(value.get("uncertainties", []))
        if uncertainties:
            details += ["待核验：" + "；".join(dict.fromkeys(uncertainties)), ""]
    published["来源与画面.md"] = "\n".join(details).encode()
    ensure_ignored(root)
    registry = root / ".local/housing/published" / ((identity or hashlib.sha256(str(folder).encode()).hexdigest()[:16]) + ".json")
    previous = json.loads(registry.read_text()) if registry.exists() else {"files": {}}
    for name, digest in previous["files"].items():
        existing = folder / name
        if existing.is_file() and hashlib.sha256(existing.read_bytes()).hexdigest() != digest:
            raise ValueError("已发布附件被本地修改，停止覆盖: " + name)
    for name, data in published.items():
        existing = folder / name
        if existing.exists() and name not in previous["files"] and existing.read_bytes() != data:
            raise ValueError("发布路径已有用户附件，停止覆盖: " + name)
    folder.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".publish-", dir=folder.parent))
    try:
        for name, data in published.items():
            (staging / name).write_bytes(data)
        if folder.exists():
            # 只允许覆盖本工具发布过且可识别的文件，保护用户额外附件。
            for existing in folder.iterdir():
                if existing.name not in published and existing.name not in previous["files"]:
                    if existing.is_dir():
                        shutil.copytree(existing, staging / existing.name)
                    else:
                        shutil.copyfile(existing, staging / existing.name)
            backup = folder.with_name("." + folder.name + ".previous")
            if backup.exists():
                raise ValueError("存在未清理的附件发布备份")
            folder.rename(backup)
            try:
                staging.rename(folder)
            except OSError:
                backup.rename(folder)
                raise
            shutil.rmtree(backup)
        else:
            staging.rename(folder)
    finally:
        if staging.exists(): shutil.rmtree(staging)
    inbox.atomic_write(registry, json.dumps({"folder": str(folder.relative_to(root)), "frame_review": reviewed, "images": [{"artifact_id": a["id"], "name": name, "anchor": a.get("anchor", {}), "kind": a["kind"]} for a, name in rows if a["kind"] in {"image", "frame"}], "files": {
        name: hashlib.sha256(data).hexdigest() for name, data in published.items()}}, ensure_ascii=False, indent=2) + "\n")
    return [(a, folder / name) for a, name in rows]
