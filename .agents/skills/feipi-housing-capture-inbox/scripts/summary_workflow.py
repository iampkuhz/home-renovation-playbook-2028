#!/usr/bin/env python3
"""有界摘要交付：只从真实校验、入库结果生成回执，不声明消息已发送。"""
import argparse
import contextlib
import fcntl
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True


def invoke_enrich(housing, args, summary=False):
    values = argparse.Namespace(repo_root=args.repo_root, record=args.record,
        manifest=str(Path(args.output_dir) / "extraction_manifest.json"),
        summary_file=str(Path(args.output_dir) / "summary.md") if summary else None,
        coverage_file=str(Path(args.output_dir) / "summary_coverage.json") if summary else None,
        skills_root=args.skills_root, keywords=args.keywords if summary else "", date=args.date)
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        housing.enrich(values)
    return json.loads(captured.getvalue())


def record_receipt(housing, root, selector, *, error=None, retry=False):
    path, content = housing.read_record(root, selector)
    result = housing.receipt(root, path, content, background_scheduled=False, delivery_status="not_attempted_by_this_command")
    import re
    found = re.search(r"(?ms)^## 内容摘要\n(.*?)(?=^## |\Z)", content)
    summary = found[1].strip() if found else ""
    has_summary = bool(summary and summary != "待整理")
    result["summary_available"] = has_summary
    title = housing.inbox.read_scalar(content, "主题")
    import delivery_bundle
    points = delivery_bundle.preview(summary) if has_summary else []
    image_error = None
    revision = None
    rows = []
    try:
        if has_summary:
            from mobile_review import current
            import nas_media
            view = current(root, path, content, result["record_id"], nas_media.git_limit(root))
            rows, revision = view["rows"], view["revision"]
            summary = delivery_bundle.SUMMARY.search(view["content"])[1]
    except (ValueError, OSError, KeyError) as problem:
        image_error = str(problem)
    lines = [title, "", *["• " + item for item in points]]
    if has_summary:
        git_count = sum(row["storage"] == "git" for row in rows)
        lines = delivery_bundle.reply_lines(title, summary, git_count, len(rows) - git_count)
    else:
        lines += ["摘要尚未通过复核，当前没有可交付的正式摘要。"]
    result["image_confirmation"] = "pending_user" if revision else "not_required"
    if image_error:
        result.update(image_confirmation="blocked", delivery_error=image_error)
        lines = [title, "", *["• " + item for item in points], "", "摘要已保存；图片交付尚未通过校验。"]
    if error:
        lines += ["", "本次摘要处理失败：" + str(error)[:400],
                  "可修正草稿后再提交一次。" if retry else "本次处理已停止，没有后台任务继续运行。"]
    result["reply_text"] = "\n".join(lines)
    return result


def finalize(housing, args):
    root = Path(args.repo_root).expanduser().resolve()
    output_dir = Path(args.output_dir).expanduser().resolve()
    args.output_dir = str(output_dir)
    path, content = housing.read_record(root, args.record)
    identity = housing.record_id(content, path, root)
    manifest = output_dir / "extraction_manifest.json"
    key = identity + ":" + hashlib.sha256(manifest.read_bytes()).hexdigest()
    state_path = housing.safe_path(output_dir, Path(".housing-summary-state.json"))
    lock_path = housing.safe_path(output_dir, Path(".housing-summary.lock"))
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(state_path.read_text()) if state_path.exists() else {"key": key, "attempts": 0}
        if state.get("key") != key:
            raise ValueError("本目录来源或记录已改变；补充证据必须使用新的提取目录")
        if state.get("status") == "imported":
            # 摘要成功与交付打包分开；重试交付不消耗摘要提交次数。
            return finish_delivery(housing, args, root, output_dir, state, state_path)
        if state["attempts"] >= 2:
            result = record_receipt(housing, root, args.record, error="已达到两次摘要提交上限")
            result.update(ok=False, next_action="stop_and_reply", attempts=state["attempts"])
            return result
        state["attempts"] += 1
        state["status"] = "running"
        housing.inbox.atomic_write(state_path, json.dumps(state, ensure_ascii=False, indent=2))
        try:
            housing.validate_manifest(manifest)
            if json.loads(Path(args.draft_file).read_text()).get("schema") != "feipi-summary-draft-v2":
                raise ValueError("新摘要必须使用分层版式 v2，按 summary-packet.md 编写")
            builder = Path(args.skills_root).expanduser().resolve() / "feipi-video-read-url/scripts/summary_packet.py"
            command = [sys.executable, str(builder), "build", str(output_dir), args.draft_file]
            if housing.inbox.read_scalar(content, "领域") == "装修":
                command.append("--concise")
            call = subprocess.run(command, text=True, capture_output=True, timeout=60)
            if call.returncode:
                raise ValueError(call.stderr.strip() or call.stdout.strip() or "摘要构建失败")
            imported = invoke_enrich(housing, args, summary=True)
            state.update(status="imported", import_receipt=imported)
            housing.inbox.atomic_write(state_path, json.dumps(state, ensure_ascii=False, indent=2))
        except (ValueError, OSError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
            state.update(status="failed", error=str(error))
            # 复核不通过不认证草稿；仍归档真实提取证据并保留原有成功摘要。
            try:
                state["evidence_receipt"] = invoke_enrich(housing, args, summary=False)
                note_path, note = housing.read_record(root, args.record)
                note = housing.append_section(note, "提取尝试", f"- {args.date}：摘要复核未通过，第 {state['attempts']} 次；未导入本次草稿。")
                housing.inbox.atomic_write(note_path, note)
            except (ValueError, OSError, KeyError, TypeError) as archive_error:
                state["archive_error"] = str(archive_error)
            retry = state["attempts"] < 2
            result = record_receipt(housing, root, args.record, error=str(error), retry=retry)
            result.update(ok=False, errors=str(error).splitlines(), next_action="repair_draft_once" if retry else "stop_and_reply")
        if state.get("status") == "imported":
            return finish_delivery(housing, args, root, output_dir, state, state_path,
                                   (output_dir / "summary.md").read_text())
        result["attempts"] = state["attempts"]
        state["receipt"] = result
        housing.inbox.atomic_write(state_path, json.dumps(state, ensure_ascii=False, indent=2))
        housing.inbox.atomic_write(output_dir / "housing_reply.txt", result["reply_text"] + "\n")
        return result


def finish_delivery(housing, args, root, output_dir, state, state_path, source_summary=None):
    import delivery_bundle
    result = record_receipt(housing, root, args.record)
    imported = state["import_receipt"]
    if not imported.get("summary_updated", True):
        source_summary = None
    try:
        delivery = delivery_bundle.bundle(housing, root, args.record, output_dir / "delivery", source_summary)
        result.update(delivery, ok=True, next_action="deliver_bundle",
                      summary_review=imported["summary_review"], summary_updated=imported.get("summary_updated", True))
        state["delivery"] = delivery
        state.pop("delivery_error", None)
    except (ValueError, OSError, KeyError, TypeError) as problem:
        state["delivery_error"] = str(problem)
        result.update(ok=False, next_action="repair_delivery", errors=[str(problem)])
        result["reply_text"] = result["reply_text"].split("已整理；")[0].rstrip() + "\n\n摘要已保存；交付包生成失败，尚未发送图片和附件。"
    result.update(attempts=state["attempts"], delivery_status="not_attempted_by_this_command")
    state["receipt"] = result
    housing.inbox.atomic_write(state_path, json.dumps(state, ensure_ascii=False, indent=2))
    housing.inbox.atomic_write(output_dir / "housing_reply.txt", result["reply_text"] + "\n")
    return result
