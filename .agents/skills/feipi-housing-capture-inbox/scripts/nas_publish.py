#!/usr/bin/env python3
"""Snapshot a single housing record and publish it through an isolated NAS Git index."""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import unquote

import housing_tool as housing
import nas_media

NAS_URL = "git@nas-gitea:iampkuhz/home-renovation-playbook-2028.git"
NAS_REF = "refs/heads/main"
RECORD = re.compile(r"[0-9a-f]{16,64}\Z")
PICTURE = re.compile(r"(?:图片-\d+|\d+分\d+(?:\.\d+)?秒-[^/]+)\.(?:jpe?g|png|webp|gif|avif|heic)\Z", re.I)
LINK = re.compile(r"(!?)\[([^\]\n]+)\]\(<?([^\n)>]+)>?\)")


@contextlib.contextmanager
def lock(file, *, wait=True):
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def write_json(file, data):
    housing.inbox.atomic_write(file, json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")


def git(directory, *args, index=None, data=None, timeout=25):
    # Ignore ambient Git remotes, config redirects, hooks, and callers' staging indexes.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
        GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=yes",
        GIT_AUTHOR_NAME="Housing Inbox", GIT_AUTHOR_EMAIL="housing-inbox@localhost",
        GIT_COMMITTER_NAME="Housing Inbox", GIT_COMMITTER_EMAIL="housing-inbox@localhost",
    )
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    result = subprocess.run(
        ["git", "-C", str(directory), "-c", "core.hooksPath=" + os.devnull, *args],
        env=env, input=data, capture_output=True, timeout=timeout, check=True,
    )
    return result.stdout.decode()


def configuration(root):
    storage = root / "storage.json"
    if not storage.is_file():
        return None
    policy = json.loads(storage.read_text()).get("git_policy", {})
    settings = policy.get("housing_nas_sync", {})
    if not settings.get("enabled"):
        return None
    if (settings.get("remote"), settings.get("branch"), settings.get("url")) != (
        "nas-backup", "main", NAS_URL
    ):
        raise ValueError("装修自动同步只接受已配置的私有 NAS 仓库")
    if not re.fullmatch(r"[a-f0-9]{40}", settings.get("base_commit", "")):
        raise ValueError("装修 Git 初始同步提交无效")
    origin = git(root, "remote", "get-url", "--push", "nas-backup").strip()
    if origin != NAS_URL:
        raise ValueError("nas-backup 与已授权的 NAS 目标不一致")
    limit = policy["max_new_blob_bytes"]
    if type(limit) is not int or not 0 < limit <= 10 * 1024 * 1024:
        raise ValueError("装修 Git 文件大小限制无效")
    return settings, limit


def bounded_bytes(file, limit):
    with file.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("笔记或配图超过 Git 单文件限制")
    return data


def attachment_plan(root, content, record, limit):
    folder = housing.inbox.read_scalar(content, "附件目录")
    if not folder:
        return [], None
    registry = root / ".local/housing/published" / (record + ".json")
    if not registry.is_file():
        raise ValueError("有附件的笔记缺少最终发布清单")
    original = registry.read_bytes()
    published = json.loads(original)
    relative = Path(folder)
    if (published["folder"] != folder or len(relative.parts) != 2
            or relative.parts[0] != "40-Assets" or housing.safe_path(root, relative) != root / relative):
        raise ValueError("配图目录与当前收件不符")
    files = []
    for image in published["images"]:
        name = image["name"]
        if not PICTURE.fullmatch(name):
            raise ValueError("发布清单包含意外的配图路径")
        picture = relative / name
        file = housing.safe_path(root, picture)
        if file != root / picture:
            raise ValueError("配图必须是仓库内的原始相对路径")
        row = nas_media.entry(root, picture)
        if row["sha256"] != published["files"][name]:
            raise ValueError("配图已变化，待下一次核对")
        files.append({**row, "storage": "nas" if nas_media.nas_only(picture, row["bytes"], limit) else "git",
                      "artifact_id": image.get("artifact_id", name)})
    if registry.read_bytes() != original:
        raise ValueError("发布清单已变化，待下一次核对")
    revision = None
    if files:
        persisted = [{key: value for key, value in row.items() if key != "artifact_id"} for row in files]
        revision = hashlib.sha256(content.encode() + b"\0" + original + b"\0" + nas_media.encode(persisted)).hexdigest()
    return files, revision


def nas_markdown(root, note, content, pictures, large=(), pointer=None):
    """Keep note text and picture references readable on a standalone NAS clone."""
    def replace(match):
        url = unquote(match[3])
        if re.match(r"^[a-z][a-z0-9+.-]*:|^#", url, re.I):
            return match[0]
        target = (note.parent / url.split("#", 1)[0]).resolve()
        if target.is_relative_to(root / "40-Assets"):
            relative = target.relative_to(root).as_posix()
            if relative in large:
                return f"[{match[2]}]({match[3] if ' ' not in match[3] else '<' + match[3] + '>'})（NAS 共享）"
            if relative not in pictures and match[1]:
                raise ValueError("笔记引用了发布清单以外的插图")
            if relative not in pictures:
                return match[2] + "（本机附件）"
        if target.is_relative_to(root / ".local"):
            return match[2] + "（本机审计）"
        return match[0]
    result = LINK.sub(replace, content)
    if pointer:
        from urllib.parse import quote
        link = quote(os.path.relpath(root / pointer, note.parent))
        result += f"\n\n## NAS 大附件\n\n[媒体清单]({link}) · 用仓库的 NAS 媒体同步命令拉取。\n"
    return result.encode("utf-8")


def enqueue(root, state, record, event, limit, base, approval=None):
    from mobile_review import current, draft_file
    if not RECORD.fullmatch(record) or not re.fullmatch(r"[0-9a-f]{24}", event):
        raise ValueError("收件 ID 或消息批次无效")
    identity = f"{event}-{record}"
    pending = state / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    with lock(state / "enqueue.lock"), lock(draft_file(root, record).with_name("draft.lock")):
        if (state / "events" / (identity + ".json")).exists() or next(pending.glob("*-" + identity), None):
            return {"status": "queued_or_done"}
        note, original = housing.read_record(root, record)
        relative = note.relative_to(root)
        if (len(relative.parts) != 3 or relative.parts[0] != "00-Inbox"
                or not re.fullmatch(r"\d{4}-\d{2}", relative.parts[1])
                or note.suffix != ".md" or housing.record_id(original, note, root) != record):
            raise ValueError("同步仅接受本条收件笔记")
        view = current(root, note, original, record, limit)
        content, rows, revision = view["content"], view["rows"], view["revision"]
        if revision is not None and approval is None:
            return {"status": "awaiting_approval"}
        if approval is not None and approval != revision:
            return {"status": "stale_review", "reason": "笔记或附件已变化，请查看新预览再确认"}
        pictures = {}
        large = []
        for row in rows:
            if row["storage"] == "nas":
                large.append({key: row[key] for key in ("path", "bytes", "sha256")})
                continue
            data = bounded_bytes(root / row["path"], limit)
            if hashlib.sha256(data).hexdigest() != row["sha256"]:
                raise ValueError("配图在准备提交时发生变化")
            pictures[row["path"]] = data
        pointer = (Path(large[0]["path"]).parent / "nas-media.json").as_posix() if large else None
        note_bytes = nas_markdown(root, note, content, pictures, {row["path"] for row in large}, pointer)
        if len(note_bytes) > limit:
            raise ValueError("笔记超过 Git 单文件限制")
        if note.read_text() != original:
            raise ValueError("笔记已变化，待下一次核对")
        files = {relative.as_posix(): note_bytes, **pictures}
        if pointer:
            files[pointer] = nas_media.encode(large)
        with tempfile.TemporaryDirectory(prefix="snapshot-", dir=state) as temp:
            staged = Path(temp) / "snapshot"
            staged.mkdir()
            manifest = {}
            for number, (path, data) in enumerate(files.items()):
                name = str(number)
                (staged / name).write_bytes(data)
                manifest[path] = name
            for row in large:
                target = staged / "media" / row["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / row["path"], target)
                if nas_media.digest(target) != row["sha256"]:
                    raise ValueError("大附件在准备提交时发生变化")
            write_json(staged / "job.json", {
                "record": record, "event": identity, "base": base, "files": manifest,
                "approval": approval, "nas_media": large,
            })
            staged.rename(pending / f"{time.time_ns():020d}-{identity}")
    return {"status": "queued", "file_count": len(files)}


def stage_record(repo, directory, job, prior, remote, index):
    git(repo, "read-tree", remote, index=index)
    current_paths = set(job["files"])
    previous_paths = set(prior.get("paths", []))
    touched = sorted(current_paths | previous_paths)
    removed = sorted(previous_paths - current_paths)
    if removed:
        entries = "".join(f"0 {'0' * 40}\t{path}\0" for path in removed)
        git(repo, "update-index", "-z", "--index-info", data=entries.encode(), index=index)
    for path, file in job["files"].items():
        data = (directory / file).read_bytes()
        blob = git(repo, "hash-object", "-w", "--stdin", data=data).strip()
        git(repo, "update-index", "--add", "--cacheinfo", "100644", blob, path, index=index)
    tree = git(repo, "write-tree", index=index).strip()
    previous_tree = git(repo, "rev-parse", remote + "^{tree}").strip()
    if tree == previous_tree:
        return None
    base = prior.get("commit", job["base"])
    # A forward update by another person is safe when it did not touch this record.
    changed = git(repo, "--literal-pathspecs", "diff", "--name-only", "-z", base, remote, "--", *touched)
    if changed:
        raise ValueError("NAS 上同一记录已有独立修改，保留队列待合并")
    return tree


def drain(state, *, url=NAS_URL, ref=NAS_REF):
    pending = state / "pending"
    if not pending.is_dir():
        return {"status": "idle"}
    with lock(state / "drain.lock", wait=False) as locked:
        if not locked:
            return {"status": "busy"}
        blocked = set()
        for directory in sorted(pending.iterdir()):
            job = json.loads((directory / "job.json").read_text())
            record, event = job["record"], job["event"]
            done = state / "events" / (event + ".json")
            if done.exists():
                shutil.rmtree(directory)
                continue
            # Old queue items were created before approvals existed. Hold them for a fresh preview.
            if not job.get("approval") and any(path.startswith("40-Assets/") for path in job["files"]):
                continue
            if record in blocked:
                continue
            retry = directory / "retry.json"
            if retry.exists() and json.loads(retry.read_text())["after"] > time.time():
                blocked.add(record)
                continue
            repo = state / "git"
            repo.mkdir(exist_ok=True)
            try:
                if job.get("nas_media"):
                    share = nas_media.project_share(state.parent.parent)
                    payload = {"schema": nas_media.SCHEMA, "files": job["nas_media"]}
                    nas_media.transfer(directory / "media", payload, "push", share=share)
                if not (repo / "HEAD").is_file():
                    git(repo, "init", "--bare", "--quiet")
                git(repo, "fetch", "--no-tags", url, ref, timeout=45)
                remote = git(repo, "rev-parse", "--verify", "FETCH_HEAD").strip()
                ledger = state / "records" / (record + ".json")
                prior = json.loads(ledger.read_text()) if ledger.exists() else {}
                with tempfile.TemporaryDirectory(prefix="index-", dir=state) as staging:
                    index = Path(staging) / "index"
                    tree = stage_record(repo, directory, job, prior, remote, index)
                result = "unchanged"
                if tree:
                    commit = git(repo, "commit-tree", tree, "-p", remote,
                                 "-m", "housing: update inbox record " + record).strip()
                    git(repo, "push", "--porcelain", url, commit + ":" + ref, timeout=45)
                    remote = commit
                    result = "pushed"
                write_json(ledger, {"paths": sorted(job["files"]), "commit": remote})
                write_json(done, {"status": result, "commit": remote})
                if job.get("approval"):
                    from mobile_review import promote
                    root = state.parent.parent
                    try:
                        promote(root, record, job["approval"], nas_media.git_limit(root))
                    except (OSError, ValueError, TypeError, KeyError):
                        pass  # The NAS receipt is durable even when the local note changed.
                shutil.rmtree(directory)
                return {"status": result, "commit": remote, "record_id": record}
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError) as error:
                reason = str(error) if isinstance(error, ValueError) else "NAS Git 暂不可用"
                write_json(retry, {"after": time.time() + 120, "reason": reason})
                return {"status": "retry", "reason": reason, "record_id": record}
        return {"status": "idle"}


def status(state, record, event):
    if not RECORD.fullmatch(record) or not re.fullmatch(r"[0-9a-f]{24}", event):
        raise ValueError("收件 ID 或消息批次无效")
    identity = f"{event}-{record}"
    receipt = state / "events" / (identity + ".json")
    if receipt.is_file():
        return json.loads(receipt.read_text())
    pending = next((state / "pending").glob("*-" + identity), None)
    if pending:
        retry = pending / "retry.json"
        if retry.is_file():
            return {"status": "retry", "reason": json.loads(retry.read_text())["reason"]}
        return {"status": "queued"}
    return {"status": "unknown"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    snapshot = commands.add_parser("enqueue")
    snapshot.add_argument("--record", required=True)
    snapshot.add_argument("--event", required=True)
    snapshot.add_argument("--approval")
    lookup = commands.add_parser("status")
    lookup.add_argument("--record", required=True)
    lookup.add_argument("--event", required=True)
    commands.add_parser("drain")
    args = parser.parse_args()
    root = args.repo_root.resolve()
    state = root / ".local/nas-sync"
    try:
        config = configuration(root)
        if config is None:
            result = {"status": "disabled"}
        elif args.command == "enqueue":
            result = enqueue(root, state, args.record, args.event, config[1], config[0]["base_commit"], args.approval)
        elif args.command == "status":
            result = status(state, args.record, args.event)
        else:
            result = drain(state)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({"status": "error", "reason": str(error) if isinstance(error, ValueError)
                          else "无法准备本机 NAS 同步任务"}, ensure_ascii=False))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
