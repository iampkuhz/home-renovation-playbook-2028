#!/usr/bin/env python3
"""发布前逐帧复核：绑定真实证据，禁止把数量合规当作保留理由。"""
import hashlib
import json

SCHEMA = "feipi-frame-retention-v1"
PURPOSES = {"dimension", "comparison", "method", "diagram", "subtitle_verification", "example"}
GENERIC = {"内容核验", "历史画面保留", "保留历史画面", "按需保留", "关键帧", "核验", "截图"}


def fingerprint(manifest, entries):
    sources = [{"artifact": a, "sha256": hashlib.sha256(data).hexdigest()}
               for a, data in entries if a.get("kind") in {"frame", "ocr", "visual_observation", "asr", "subtitles"}]
    payload = {"source": manifest.get("original_url"), "artifacts": sources}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def validate(manifest, entries, review=None):
    frames = {a["id"]: a for a, _ in entries if a.get("kind") == "frame"}
    if not frames:
        return {"schema": SCHEMA, "source_digest": fingerprint(manifest, entries), "decisions": [], "selected_ids": []}
    opening = [a["id"] for a in frames.values() if a.get("anchor", {}).get("seconds") == 0]
    if len(opening) != 1:
        raise ValueError("截图必须有且仅有一张首帧")
    extras = set(frames) - set(opening)
    digest = fingerprint(manifest, entries)
    if not extras and review is None:
        review = {"schema": SCHEMA, "source_digest": digest, "decisions": []}
    if not isinstance(review, dict) or review.get("schema") != SCHEMA:
        raise ValueError("非首帧缺少逐张保留或排除决定；即使不足6张也不能自动发布")
    if review.get("source_digest") != digest:
        raise ValueError("逐帧复核来源已改变，须重新复核")
    decisions = review.get("decisions")
    if not isinstance(decisions, list) or any(not isinstance(row, dict) for row in decisions):
        raise ValueError("逐帧决定格式无效")
    ids = [row.get("artifact_id") for row in decisions]
    if any(not isinstance(key, str) for key in ids) or len(ids) != len(set(ids)) or set(ids) != extras:
        raise ValueError("每张非首帧必须且只能有一条保留或排除决定")
    evidence = {a["id"]: (a, data) for a, data in entries if a.get("kind") in {"ocr", "visual_observation"}}
    selected = opening[:]
    for row in decisions:
        keep = row.get("retain")
        reason = row.get("reason")
        if type(keep) is not bool or not isinstance(reason, str) or len(reason.strip()) < 4 or reason.strip().rstrip("。") in GENERIC:
            raise ValueError("每张非首帧须有明确决定和具体理由")
        if not keep:
            continue
        frame = frames[row["artifact_id"]]
        if frame.get("read_status") != "read":
            raise ValueError("未实际读取的帧不能保留")
        title = row.get("title")
        if not isinstance(title, str) or not title.strip() or title.strip() in GENERIC or row.get("purpose") not in PURPOSES:
            raise ValueError("保留帧须有具体标题和用途")
        ref = row.get("evidence")
        if not isinstance(ref, dict) or ref.get("artifact_id") not in evidence:
            raise ValueError("保留帧缺少实际OCR或观察依据")
        source, data = evidence[ref["artifact_id"]]
        quote = ref.get("quote")
        if (source.get("source_artifact_id") != row["artifact_id"] or source.get("anchor") != frame.get("anchor")
                or not isinstance(quote, str) or not quote.strip() or quote not in json.loads(data).get("text", "")):
            raise ValueError("保留依据必须来自该帧实际读取的文字或观察")
        if row["purpose"] == "subtitle_verification" and not str(row.get("question", "")).strip():
            raise ValueError("口播字幕核验帧必须说明需要解决的具体疑点")
        selected.append(row["artifact_id"])
    if len(selected) > 6:
        raise ValueError("最多保留首帧与5张有依据的额外帧")
    selected.sort(key=lambda key: frames[key]["anchor"]["seconds"])
    return {"schema": SCHEMA, "source_digest": digest, "decisions": decisions, "selected_ids": selected,
            "verification": "host_visual_review_with_checked_evidence"}
