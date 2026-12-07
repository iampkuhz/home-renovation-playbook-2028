#!/usr/bin/env python3
"""迁移旧收件命名与批次位置；先计划，完整备份后执行，校验快照保持原字节。"""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys

sys.dont_write_bytecode = True
import housing_tool as h
import record_layout as layout


def migrate(root, selections, apply=False):
    root = Path(root).resolve()
    notes = []
    known = {}
    for path in h.note_paths(root):
        content = path.read_text()
        if not h.inbox.read_scalar(content, "采集日期"):
            continue
        identity = h.record_id(content, path, root)
        known[identity] = path
        notes.append((identity, path, content))
    folders = sorted((root / "40-Assets").glob("housing-*"))
    mapping = {}
    chosen = {}
    for folder in folders:
        identity = folder.name.removeprefix("housing-")
        if identity not in known:
            raise ValueError("旧附件缺少对应主记录: " + folder.name)
        destination = root / ".local/housing" / identity
        if destination.exists():
            raise ValueError("目标批次目录已存在，停止以免合并冲突: " + str(destination))
        mapping[folder] = destination
        content = known[identity].read_text()
        manifests = re.findall(r"\]\(([^)]+/extraction_manifest.json)\)", content)
        candidates = []
        for raw in manifests:
            path = (known[identity].parent / raw.strip("<>")).resolve()
            if path.is_file() and path.is_relative_to(folder):
                manifest, entries = h.validate_manifest(path)
                if manifest["status"] in {"complete", "partial"} and entries:
                    candidates.append((path, manifest, entries))
        if candidates:
            best = next((x for x in reversed(candidates) if x[1]["status"] == "complete"), candidates[-1])
            option = selections.get(identity, {})
            checked = layout.retention.validate(best[1], best[2], option.get("frame_review"))
            option = {"frame_review": checked, "selected_ids": checked["selected_ids"]}
            chosen[identity] = (best, option)
    # 旧手工提取目录中的音频、日志、状态标记及元数据也属于过程材料。
    for file in sorted((root / "40-Assets").rglob("*")):
        if not file.is_file() or any(file.is_relative_to(folder) for folder in folders):
            continue
        if file.suffix.lower() not in {".json", ".log", ".wav", ".mp3", ".m4a"} and file.name not in {".network-ready", "network-ready"}:
            continue
        destination = root / ".local/legacy" / file.relative_to(root / "40-Assets")
        if destination.exists():
            raise ValueError("历史过程材料迁移目标已存在")
        mapping[file] = destination
    plan = {"renames": [], "archives": {str(a.relative_to(root)): str(b.relative_to(root)) for a,b in mapping.items()},
            "selected_frames": {key: option.get("selected_ids") for key, (_, option) in chosen.items()}}
    for identity, path, content in notes:
        target = path.parent / layout.filename(h.inbox.read_scalar(content,"采集日期"), h.inbox.read_scalar(content,"主题"), h.inbox.read_scalar(content,"  平台"))
        if target != path: plan["renames"].append({"old": str(path.relative_to(root)), "new": str(target.relative_to(root))})
    if not apply:
        return plan
    layout.ensure_ignored(root)
    backup = root / ".local/migrations" / datetime.now().strftime("%Y%m%d-%H%M%S")
    backup.mkdir(parents=True)
    for _, path, _ in notes:
        dest = backup / path.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    hashes = {}
    for old, new in mapping.items():
        for file in (old.rglob("*") if old.is_dir() else [old]):
            if file.is_file():
                hashes[str(file.relative_to(root))] = hashlib.sha256(file.read_bytes()).hexdigest()
        destination = backup / old.relative_to(root)
        if old.is_dir():
            shutil.copytree(old, destination)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(old, destination)
    (backup / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2))
    (backup / "source-sha256.json").write_text(json.dumps(hashes, ensure_ascii=False, indent=2))
    for old, new in mapping.items():
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)
    layout.rewrite_links(root, mapping)
    results = []
    for identity, path, original in notes:
        content = path.read_text()
        if identity in chosen:
            (old_manifest, manifest, entries), option = chosen[identity]
            view = manifest
            folder = layout.asset_folder(h, root, content)
            rows = layout.publish_assets(h, root, folder, view, entries, frame_review=option["frame_review"], identity=identity)
            content = h.set_field(content, "附件目录", str(folder.relative_to(root)))
            links = [f"- [{target.stem}](<{os.path.relpath(target,path.parent)}>)" for _, target in rows]
            links.append(f"- [来源与画面](<{os.path.relpath(folder/'来源与画面.md',path.parent)}>)")
            content = h.set_section(content, "提取原文与图片", "\n".join(links))
            content = h.append_section(content, "提取尝试", "- 存储整理：旧批次和完整复核证据保留在本地忽略目录；上方历史帧数是原取证数量，最终附件仅保留选定画面。")
        path, content = layout.rename_record(h, root, path, content)
        results.append({"record_id": identity, "file": str(path.relative_to(root))})
    for old_name, digest in hashes.items():
        old = root / old_name
        parent = next(p for p in mapping if old.is_relative_to(p))
        new = mapping[parent] / old.relative_to(parent) if old != parent else mapping[parent]
        if hashlib.sha256(new.read_bytes()).hexdigest() != digest:
            raise ValueError("迁移后原始证据哈希不一致")
    for folder in sorted((root / "40-Assets").rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    result = {**plan, "backup": str(backup), "records": results, "preserved_file_count": len(hashes)}
    (backup / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--selections", help="全部历史非首帧的保留/排除决定及实际观察依据JSON")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    selections = json.loads(Path(args.selections).read_text()) if args.selections else {}
    print(json.dumps(migrate(Path(args.repo_root).resolve(), selections, args.apply), ensure_ascii=False, indent=2))


if __name__ == "__main__": main()
