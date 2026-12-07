#!/usr/bin/env python3
"""Deterministic capture and review tool for the housing inbox."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


DOMAIN_ALIASES = {
    "装修": ("装修", "装修"),
    "住宅": ("住宅选择", "住宅"),
    "住宅选择": ("住宅选择", "住宅选择"),
    "置换": ("住宅选择", "置换"),
    "学区": ("住宅选择", "学区"),
    "小区": ("住宅选择", "小区"),
    "房源": ("住宅选择", "房源"),
}
INFORMATION_TYPES = {
    "需求", "视频", "文章", "房源", "学区政策", "小区", "商品", "报价", "问题", "笔记", "方案", "链接"
}
TRACKING_KEYS = {
    "spm_id_from", "from", "share_source", "share_medium", "share_plat", "share_session_id",
    "share_tag", "timestamp", "unique_k", "vd_source",
}
VIDEO_HOSTS = ("bilibili.com", "b23.tv", "youtu.be", "youtube.com")


def url_identity(url: str) -> str:
    """链接身份用于去重，访问所需的原始参数仍保留在来源中。"""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    if host == "bilibili.com" or host.endswith(".bilibili.com"):
        match = re.search(r"/video/(BV[0-9A-Za-z]+)", parts.path)
        if match:
            page = dict(parse_qsl(parts.query)).get("p", "1")
            return f"bilibili:{match[1]}:p{page}"
    if host == "xiaohongshu.com":
        match = re.search(r"/(?:explore|discovery/item)/([0-9a-fA-F]{24})(?:/|$)", parts.path)
        if match:
            return f"xiaohongshu:{match[1].lower()}"
    return f"url:{normalize_url(url)}"


def emit(payload: dict, exit_code: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    raise SystemExit(exit_code)


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def normalize_url(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("链接必须是完整的 http 或 https URL")
    query = []
    for key, item in parse_qsl(parts.query, keep_blank_values=True):
        if key.startswith("utm_") or key in TRACKING_KEYS:
            continue
        query.append((key, item))
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(sorted(query)), ""))


def quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def safe_filename(title: str, capture_day: str, platform: str = "") -> str:
    from record_layout import filename
    return filename(capture_day, title, platform)


def infer_platform(url: str) -> str:
    if not url:
        return "用户输入"
    host = urlsplit(url).netloc.lower().removeprefix("www.")
    if "bilibili.com" in host or host == "b23.tv":
        return "bilibili"
    if "youtube.com" in host or host == "youtu.be":
        return "youtube"
    if host in {"xiaohongshu.com", "xhslink.com", "xhslink.cn"}:
        return "xiaohongshu"
    return host


def infer_type(category: str, text: str, url: str, requested: str) -> str:
    if requested != "自动":
        if requested not in INFORMATION_TYPES:
            raise ValueError(f"不支持的信息类型: {requested}")
        return requested
    if category == "学区":
        return "学区政策" if url else "需求"
    if category == "小区":
        return "小区" if url else "需求"
    if category == "房源":
        return "房源"
    host = urlsplit(url).netloc.lower() if url else ""
    if url and any(item in host for item in VIDEO_HOSTS):
        return "视频"
    if url:
        return "链接"
    if text.endswith(("?", "？")):
        return "问题"
    return "需求"


def suggested_destination(domain: str, category: str, info_type: str) -> str:
    if domain == "装修":
        if info_type in {"需求", "问题", "笔记"}:
            return "20-Renovation/22-Requirements"
        if info_type == "方案":
            return "20-Renovation/23-Options"
        return "20-Renovation/21-Research"
    if category == "学区":
        return "30-Knowledge/Housing/School-Districts"
    if category == "小区":
        return "30-Knowledge/Housing/Communities"
    if category == "房源":
        return "30-Knowledge/Housing/Properties"
    return "10-Housing-Selection/11-Requirements"


def parse_keywords(raw: str, text: str, category: str, info_type: str) -> list[str]:
    values = [normalize_text(item) for item in re.split(r"[,，]", raw) if normalize_text(item)]
    values.extend(re.findall(r"(?<!\w)#([\w\u4e00-\u9fff-]+)", text))
    values.extend((category, info_type))
    unique = []
    for value in values:
        if value and value not in unique:
            unique.append(value)
    return unique[:12]


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def find_existing(inbox_root: Path, dedupe_key: str, url: str = "") -> Path | None:
    marker = f"去重键: {quoted(dedupe_key)}"
    if not inbox_root.exists():
        return None
    for path in sorted(inbox_root.glob("*/*.md")):
        try:
            content = path.read_text(encoding="utf-8")
            aliases = re.search(r"(?m)^去重别名:\n((?:  - .*\n)*)", content)
            if marker in content or (aliases and quoted(dedupe_key) in aliases[1]):
                return path
            previous_url = read_scalar(content, "  链接")
            if url and previous_url and url_identity(previous_url) == url_identity(url):
                return path
        except OSError:
            continue
    return None


def render_note(
    *, capture_date: str, month: str, domain: str, category: str, info_type: str,
    title: str, keywords: list[str], platform: str, url: str, summary: str,
    processing: str, destination: str, dedupe_key: str, user_text: str,
) -> str:
    user_text = user_text.replace("\n", "\n  ")
    keyword_lines = "\n".join(f"  - {quoted(item)}" for item in keywords)
    verification = "- 外部链接内容、时效与适用条件待后续整理时核验。" if url else "- 用户原话已记录；正式归档位置和约束强度待后续整理时确认。"
    source_line = f"- [{platform}]({url})" if url else f"- 用户输入（{capture_date}）"
    return f"""---
类型: 收件
领域: {quoted(domain)}
分类: {quoted(category)}
信息类型: {quoted(info_type)}
采集日期: {capture_date}
更新日期: {capture_date}
月份: {month}
状态: 原始
主题: {quoted(title)}
关键词:
{keyword_lines}
来源:
  平台: {quoted(platform)}
  链接: {quoted(url)}
处理:
  状态: {quoted(processing)}
  建议归档: {quoted(destination)}
关联:
  正式笔记: []
去重键: {quoted(dedupe_key)}
---

# 收件 - {title}

## 用户原话

- {capture_date}：{user_text}

## 内容摘要

{summary or "待整理"}

## 待核验

{verification}

## 来源

{source_line}

## 整理状态

- 当前仅保存在收件箱；建议归档到 `{destination}/`。
- 未转为正式需求、对象档案、方案或决定。
"""


def replace_field(content: str, field: str, value: str, indent: str = "") -> str:
    pattern = rf"(?m)^{re.escape(indent + field)}:.*$"
    return re.sub(pattern, f"{indent}{field}: {value}", content, count=1)


def update_note(path: Path, *, capture_date: str, user_text: str, summary: str, processing: str,
                keywords: list[str] | None = None) -> str:
    content = path.read_text(encoding="utf-8")
    updated = content
    user_line = f"- {capture_date}：" + user_text.replace("\n", "\n  ")
    if user_line not in updated:
        anchor = "\n\n## 内容摘要"
        if anchor not in updated:
            raise ValueError(f"现有收件条目结构无法安全更新: {path}")
        updated = updated.replace(anchor, f"\n{user_line}{anchor}", 1)
    if summary:
        updated = re.sub(
            r"(?s)(## 内容摘要\n\n).*?(\n\n## 待核验)",
            lambda match: f"{match.group(1)}{summary}{match.group(2)}",
            updated,
            count=1,
        )
    if keywords:
        match = re.search(r"(?m)^关键词:\n((?:  - .*\n)*)", updated)
        if match:
            previous = []
            for item in re.findall(r"^  - (.+)$", match[1], re.M):
                try:
                    previous.append(json.loads(item))
                except json.JSONDecodeError:
                    previous.append(item)
            merged = list(dict.fromkeys(previous + keywords))
            updated = updated[:match.start()] + "关键词:\n" + "".join(
                f"  - {quoted(item)}\n" for item in merged
            ) + updated[match.end():]
    if updated != content:
        updated = replace_field(updated, "更新日期", capture_date)
        if not summary and read_scalar(content, "  状态") in {"已摘要", "部分提取"}:
            processing = read_scalar(content, "  状态")
        updated = replace_field(updated, "状态", quoted(processing), indent="  ")
        atomic_write(path, updated)
        return "updated"
    return "unchanged"


def capture(args: argparse.Namespace) -> None:
    try:
        canonical_domain, category = DOMAIN_ALIASES[args.domain]
    except KeyError as exc:
        raise ValueError(f"不支持的领域: {args.domain}") from exc
    user_text = args.text.strip()
    if not user_text:
        raise ValueError("text 不能为空")
    try:
        capture_day = datetime.strptime(args.date, "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ValueError("date 必须使用 YYYY-MM-DD") from exc
    normalized_url = normalize_url(args.url)
    info_type = infer_type(category, user_text, normalized_url, args.kind)
    destination = suggested_destination(canonical_domain, category, info_type)
    summary = args.summary.strip()
    if args.processing_status:
        processing = normalize_text(args.processing_status)
    elif summary:
        processing = "已摘要"
    elif info_type == "视频":
        processing = "待提取"
    elif normalized_url:
        processing = "待核验"
    else:
        processing = "已记录"
    platform = normalize_text(args.source_platform) or infer_platform(normalized_url)
    base = url_identity(normalized_url) if normalized_url else f"text:{canonical_domain}:{normalize_text(user_text)}"
    digest = hashlib.sha256(base.encode("utf-8")).hexdigest()
    dedupe_key = f"sha256:{digest}"
    from record_layout import clean_title, unique_path
    title = clean_title(normalize_text(args.title) or user_text)
    keywords = parse_keywords(args.keywords, user_text, category, info_type)

    repo_root = Path(args.repo_root).expanduser().resolve()
    inbox_root = repo_root / "00-Inbox"
    existing = find_existing(inbox_root, dedupe_key, normalized_url)
    if existing:
        mode = update_note(
            existing,
            capture_date=capture_day,
            user_text=user_text,
            summary=summary,
            processing=processing,
            keywords=keywords,
        )
        target = existing
        processing = read_scalar(target.read_text(encoding="utf-8"), "  状态")
    else:
        month = capture_day[:7]
        target = unique_path(inbox_root / month / safe_filename(title, capture_day, platform))
        content = render_note(
            capture_date=capture_day,
            month=month,
            domain=canonical_domain,
            category=category,
            info_type=info_type,
            title=title,
            keywords=keywords,
            platform=platform,
            url=normalized_url,
            summary=summary,
            processing=processing,
            destination=destination,
            dedupe_key=dedupe_key,
            user_text=user_text,
        )
        atomic_write(target, content)
        mode = "created"
    emit({
        "mode": mode,
        "file": str(target),
        "relative_file": str(target.relative_to(repo_root)),
        "domain": canonical_domain,
        "category": category,
        "information_type": info_type,
        "processing_status": processing,
        "suggested_destination": destination,
        "git_committed": False,
    })


def read_scalar(content: str, label: str) -> str:
    match = re.search(rf"(?m)^{re.escape(label)}: (.+)$", content)
    if not match:
        return ""
    value = match.group(1).strip()
    try:
        decoded = json.loads(value)
        return decoded if isinstance(decoded, str) else value
    except json.JSONDecodeError:
        return value


def review(args: argparse.Namespace) -> None:
    if not re.fullmatch(r"\d{4}-\d{2}", args.month):
        raise ValueError("month 必须使用 YYYY-MM")
    repo_root = Path(args.repo_root).expanduser().resolve()
    month_root = repo_root / "00-Inbox" / args.month
    items = []
    destinations: Counter[str] = Counter()
    for path in sorted(month_root.glob("*.md")) if month_root.exists() else []:
        content = path.read_text(encoding="utf-8")
        destination = read_scalar(content, "  建议归档")
        destinations[destination] += 1
        items.append({
            "file": str(path.relative_to(repo_root)),
            "domain": read_scalar(content, "领域"),
            "category": read_scalar(content, "分类"),
            "information_type": read_scalar(content, "信息类型"),
            "topic": read_scalar(content, "主题"),
            "processing_status": read_scalar(content, "  状态"),
            "suggested_destination": destination,
        })
    emit({
        "mode": "review",
        "month": args.month,
        "count": len(items),
        "items": items,
        "destination_counts": dict(sorted(destinations.items())),
        "writes_performed": False,
        "git_committed": False,
    })


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="住宅与装修零散信息的收件箱工具")
    result.add_argument(
        "--repo-root",
        default=str(Path(__file__).resolve().parents[4]),
        help="仓库根目录；默认由脚本位置推导",
    )
    sub = result.add_subparsers(dest="command", required=True)

    capture_parser = sub.add_parser("capture", help="记录或去重更新一条收件信息")
    capture_parser.add_argument("--domain", required=True)
    capture_parser.add_argument("--text", required=True)
    capture_parser.add_argument("--url", default="")
    capture_parser.add_argument("--title", default="")
    capture_parser.add_argument("--kind", default="自动")
    capture_parser.add_argument("--date", default=date.today().isoformat())
    capture_parser.add_argument("--keywords", default="")
    capture_parser.add_argument("--summary", default="")
    capture_parser.add_argument("--source-platform", default="")
    capture_parser.add_argument("--processing-status", default="")
    capture_parser.set_defaults(handler=capture)

    review_parser = sub.add_parser("review", help="只读汇总指定月份的收件信息")
    review_parser.add_argument("--month", default=date.today().strftime("%Y-%m"))
    review_parser.set_defaults(handler=review)
    return result


def main() -> None:
    args = parser().parse_args()
    try:
        args.handler(args)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
