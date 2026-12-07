#!/usr/bin/env python3
"""从当前入库内容打包交付；图片清单、图注和真实中文文件名由脚本生成。"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile
import record_layout as layout
import nas_media


def plain(text):
    text=re.sub(r"\[\^\d+\]", "", text)
    return text.replace("**", "").strip()


def preview(summary):
    # 明确选择的重点才进入预览；旧记录只取第一段，不拼全部目录和前两条。
    match=re.search(r"(?ms)^#{3,5} 先看重点\n(.*?)(?=^#{2,5} |\Z)",summary)
    if match:
        return [plain(line[2:]) for line in match[1].splitlines() if line.startswith("- ")][:3]
    points = re.findall(r"(?m)^- (\*\*[^\n]+\*\*：[^\n]+)$", summary)
    if points:
        return [plain(point) for point in points[:5]]
    for line in summary.splitlines():
        if line.strip() and not line.startswith(("#",">","- ","[")):
            return [plain(line)[:200]]
    return []


def image_records(root, identity, *, include_opening=False):
    registry=root/".local/housing/published"/(identity+".json")
    if not registry.exists():return []
    value=json.loads(registry.read_text());reviews={x["artifact_id"]:x for x in value.get("frame_review",{}).get("decisions",[]) if x["retain"]}
    rows=[]
    for row in value.get("images",[]):
        if row["kind"] == "frame":
            opening = row["anchor"].get("seconds") == 0
            if (opening and not include_opening) or (not opening and row["artifact_id"] not in reviews):
                continue
        path=root/value["folder"]/row["name"]
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=value["files"][row["name"]]:
            raise ValueError("交付图片与已审核发布文件不一致")
        choice=reviews.get(row["artifact_id"],{})
        second=row["anchor"].get("seconds")
        when=f'{int(second)//60:02d}:{int(second)%60:02d}' if second is not None else f'原图{row["anchor"].get("index",len(rows)+1)}'
        reason=choice.get("reason","来源笔记原图，供复核实际可见内容。")
        rows.append({**row,"path":str(path),"sha256":value["files"][row["name"]],"reason":reason,
                     "observed":choice.get("evidence",{}).get("quote",""),
                     "label":f'{when} · {choice.get("title",Path(row["name"]).stem)}'})
    return rows


SUMMARY = re.compile(r"(?ms)^## 内容摘要\n(.*?)(?=^## |\Z)")
FIGURES = re.compile(r"(?ms)\n\n<!-- housing-figures -->\n.*?^<!-- /housing-figures -->\n\n")


def approved_figures(root, identity, note_path, content):
    """Use the latest reviewed summary and match its images to published bytes."""
    links = re.findall(r"\[摘要逐项复核清单\]\(([^)\n]+)\)", content)
    if not links:
        return []
    coverage = (note_path.parent / links[-1]).resolve()
    if not coverage.is_relative_to(root / ".local/housing" / identity) or not coverage.is_file():
        return []
    manifest = json.loads(coverage.with_name("extraction_manifest.json").read_text())
    items = {item["id"]: item for item in manifest["artifacts"]}
    placements = layout.visual_placements(manifest, json.loads(coverage.read_text()))
    figures = []
    for row in image_records(root, identity, include_opening=True):
        item = items.get(row["artifact_id"])
        if not item or item.get("read_status") != "read":
            continue
        original = (coverage.parent / item["path"]).resolve()
        if not original.is_relative_to(coverage.parent) or not original.is_file():
            continue
        if hashlib.sha256(original.read_bytes()).hexdigest() != row["sha256"]:
            continue
        if item["kind"] == "frame" and row["anchor"].get("seconds") == 0 and row["artifact_id"] not in placements:
            continue
        topic, evidence_quote = placements.get(row["artifact_id"], (None, None))
        figures.append({**row, "topic": topic, "evidence_quote": evidence_quote})
    return figures


def after_evidence_paragraph(summary, start, end, evidence_quote):
    if not evidence_quote:
        return end
    match = summary.find(evidence_quote, start, end)
    if match < 0:
        return end
    line_start = summary.rfind("\n", start, match) + 1
    line_end = summary.find("\n", match, end)
    if line_end < 0:
        return end
    following = summary[line_end + 1:end]
    if summary[line_start:line_end].lstrip().startswith("|"):
        next_block = re.search(r"(?m)^(?![ \t]*\|)", following)
    else:
        next_block = re.search(r"(?m)^(?:[-*+] |\d+\. |>|#{1,6} )", following)
    return line_end + 1 + next_block.start() if next_block else end


def illustrate(summary, figures, destination):
    clean = FIGURES.sub("", summary)
    if not figures:
        return clean
    headings = list(re.finditer(r"(?m)^#{1,6} (.+)$", clean))
    sections = {
        heading[1]: (heading.end(), headings[index + 1].start() if index + 1 < len(headings) else len(clean))
        for index, heading in enumerate(headings)
    }
    fallback = next((heading.start() for heading in headings if heading[1] == "来源状态"), len(clean))
    blocks = {}
    for number, row in enumerate(figures, 1):
        section = sections.get(row["topic"], (0, fallback))
        position = after_evidence_paragraph(clean, *section, row["evidence_quote"])
        block = blocks.setdefault(position, [])
        label = f"图 {number} · {Path(row['name']).stem}"
        caption = row.get("review_caption")
        block.append(f"![{label}](<{quote(destination(row), safe='/')}>)\n\n*{label}*" +
                     (f"\n\n{caption}" if caption else ""))
    for position, fragments in sorted(blocks.items(), reverse=True):
        block = "\n\n".join(fragments)
        clean = (clean[:position] + "\n\n<!-- housing-figures -->\n" + block +
                 "\n<!-- /housing-figures -->\n\n" + clean[position:])
    return clean


def illustrate_note(housing, root, path, content):
    match = SUMMARY.search(content)
    if not match:
        return content, 0
    identity = housing.record_id(content, path, root)
    figures = approved_figures(root, identity, path, content)
    if not figures:
        return content, 0
    body = illustrate(match[1], figures, lambda row: os.path.relpath(row["path"], path.parent))
    return housing.set_section(content, "内容摘要", body), len(figures)


def reply_lines(title, summary, git_count, nas_count):
    points = preview(FIGURES.sub("", summary))
    lines = [title, "", *["• " + point for point in points], ""]
    if git_count or nas_count:
        lines.append(f"待确认 {git_count + nas_count} 张图。拟随笔记提交 {git_count} 张，拟存 NAS 共享 {nas_count} 张。")
        lines.append("下面逐张显示用途，完整摘要见附件。")
    else:
        lines.append("已整理，本次没有待确认配图。完整摘要见附件。")
    return lines


def preview_file(source, target, expected_sha):
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha:
        raise ValueError('生成预览时图片发生变化：' + source.name)
    if len(data) <= 8 * 1024 * 1024 and source.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp'}:
        target.write_bytes(data)
        return target
    target = target.with_suffix('.preview.jpg')
    try:
        with tempfile.TemporaryDirectory(prefix='preview-', dir=target.parent) as directory:
            original = Path(directory) / source.name
            original.write_bytes(data)
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(original), '-frames:v', '1',
                            '-vf', "scale='min(1600,iw)':-2", '-q:v', '4', str(target)],
                           check=True, capture_output=True, timeout=30)
    except subprocess.SubprocessError as error:
        raise ValueError('未能生成 Telegram 图片预览：' + source.name) from error
    return target


def selected_photos(root, identity, path, original, view):
    active = {row["artifact_id"] for row in view["rows"]}
    captions = (view["draft"] or {}).get("captions", {})
    photos = [row for row in image_records(root, identity, include_opening=True) if row["artifact_id"] in active]
    figures = [row for row in approved_figures(root, identity, path, original) if row["artifact_id"] in active]
    figure_names = {row["name"] for row in figures}
    for row in figures + photos:
        row["review_caption"] = captions.get(row["artifact_id"])
    return figures + [row for row in photos if row["name"] not in figure_names], figures


def bundle(housing, root, selector, output_dir, source_summary=None):
    from mobile_review import current
    path,original=housing.read_record(root,selector);identity=housing.record_id(original,path,root)
    view = current(root, path, original, identity, nas_media.git_limit(root))
    content = view["content"]
    match=SUMMARY.search(content)
    if not match or not match[1].strip() or match[1].strip()=="待整理":raise ValueError("当前记录没有可交付摘要")
    # 直接取已入库的同一正文，去掉 Housing 增加的两级标题。
    summary=re.sub(r"(?m)^#{3,6} ",lambda m:m[0][2:],FIGURES.sub("", match[1]).strip())+"\n"
    if source_summary is not None and not view["draft"]:
        saved=re.sub(r"(?ms)^## 附件\n.*?(?=^## |\Z)","",source_summary).strip()
        if saved != summary.strip():raise ValueError("摘要附件与当前入库正文不一致")
        summary=source_summary
    else:
        url=housing.inbox.read_scalar(content,"  链接") or housing.inbox.read_scalar(content,"  原始链接")
        if url:summary += "\n## 附件\n\n[原始来源]("+url+")\n"
    day=housing.inbox.read_scalar(content,"采集日期");title=layout.clean_title(housing.inbox.read_scalar(content,"主题"))
    entries, revision = view["rows"], view["revision"]
    assets = {Path(row["path"]).name: row for row in entries}
    photos, figures = selected_photos(root, identity, path, original, view)
    if set(assets) != {photo["name"] for photo in photos}:
        raise ValueError('预览图片与待提交清单不一致')
    output=Path(output_dir).resolve()
    if output.is_relative_to(root):raise ValueError("交付包须写入资料库外的任务目录")
    output.mkdir(parents=True,exist_ok=True)
    document=output/f"{day}-{title}-摘要.md"
    embed = figures and sum(assets[row["name"]]["bytes"] for row in figures) <= 20 * 1024 * 1024
    if embed:
        summary = illustrate(summary, figures, lambda row: "配图/" + row["name"])
    housing.inbox.atomic_write(document,summary)
    messages=[]
    git_count = sum(row["storage"] == "git" for row in entries)
    lines = reply_lines(title, match[1], git_count, len(entries) - git_count)
    messages.append({"kind":"text","text":"\n".join(lines)})
    for number, photo in enumerate(photos, 1):
        row = assets[photo["name"]]
        if row["sha256"] != photo["sha256"]:
            raise ValueError('预览与待提交图片指纹不同')
        target = preview_file(Path(photo["path"]), output / photo["name"], row["sha256"])
        quote_text = plain(photo.get("evidence_quote") or "")[:260]
        if photo["review_caption"]:
            context = "说明：" + photo["review_caption"]
        elif quote_text:
            context = "对应要点：" + quote_text
        elif photo["observed"]:
            context = "画面可核查：" + plain(photo["observed"])[:260]
        else:
            context = "用途：保留来源画面，无单独对应的摘要要点。"
        role = "NAS 共享" if row["storage"] == "nas" else "Git 随笔记提交"
        caption = f"图 {number} · {photo['label']}\n{context}\n保留理由：{photo['reason'][:180]}\n拟保存：{role} · {row['bytes'] / 1024**2:.2f} MiB"
        messages.append({"kind":"photo","path":str(target),"caption":caption[:700],"artifact_id":photo["artifact_id"],"sha256":photo["sha256"]})
    attachment = document
    if embed:
        attachment = document.with_name(document.stem + "-图文.zip")
        with ZipFile(attachment, "w", ZIP_DEFLATED) as archive:
            archive.write(document, document.name)
            for row in figures:
                relative = "配图/" + row["name"]
                target = output / relative
                target.parent.mkdir(exist_ok=True)
                data = Path(row["path"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != row["sha256"]:
                    raise ValueError("配图与已审核发布文件不一致")
                target.write_bytes(data)
                archive.writestr(relative, data)
    messages.append({"kind":"document","path":str(attachment),"filename":attachment.name,"sha256":hashlib.sha256(attachment.read_bytes()).hexdigest()})
    review = None
    if revision:
        review = {"record": identity, "revision": revision, "code": revision[:12]}
        messages.append({"kind":"text","text":f"{title}\n直接回复摘要或任一张图，用语音或文字告诉我怎么改。审核通过后，回复「可以提交」，或在修改意见末尾说「改完直接提交」。\n桌面端也可发 /housing 确认 {review['code']}。"})
    result={"schema":"feipi-housing-delivery-v1","record_id":identity,"record_file":str(path),"summary_attachment_path":str(document),
            "illustration_count":len(figures),
            "reply_text":messages[0]["text"],"messages":messages,"image_confirmation":"pending_user" if revision else "not_required",
            "attachment_review":review,
            "delivery_status":"not_sent","note_sha256":hashlib.sha256(content.encode()).hexdigest()}
    manifest=output/"delivery_manifest.json";housing.inbox.atomic_write(manifest,json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    return {**result,"delivery_manifest_path":str(manifest)}
