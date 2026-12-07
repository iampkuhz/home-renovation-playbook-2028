#!/usr/bin/env python3
"""Copy declared media to or from the mounted NAS, preserving project-relative paths."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

SCHEMA = 'housing-nas-media-v1'
VIDEO = {'.mp4', '.m4v', '.mov', '.mkv', '.webm', '.avi', '.mts', '.m2ts', '.wmv', '.mpeg', '.mpg', '.ts', '.3gp', '.flv', '.ogv'}


def digest(file):
    result = hashlib.sha256()
    with file.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def checked_path(root, relative):
    path = Path(relative)
    if path.is_absolute() or '..' in path.parts or len(path.parts) < 3 or path.parts[0] != '40-Assets':
        raise ValueError('媒体路径必须位于本项目的 40-Assets 下')
    if (any(part.startswith('.') or part in {'node_modules', '__pycache__'} for part in path.parts)
            or path.suffix.lower() in {'.part', '.pem', '.key'} or '.partial.' in path.name
            or re.fullmatch(r'(?:cookies.*|.*storage_state.*)\.json', path.name, re.I)):
        raise ValueError('媒体路径包含临时文件、凭据或运行目录')
    result = root / path
    if result.resolve() != result:
        raise ValueError('媒体路径不能经过符号链接')
    return result


def entry(root, relative):
    file = checked_path(root, relative)
    if not file.is_file():
        raise ValueError('找不到媒体文件：' + str(relative))
    size = file.stat().st_size
    return {'path': Path(relative).as_posix(), 'bytes': size, 'sha256': digest(file)}


def git_limit(root):
    config = root / 'storage.json'
    return json.loads(config.read_text())['git_policy']['max_new_blob_bytes'] if config.is_file() else 10 * 1024 * 1024


def nas_only(path, size, limit):
    return Path(path).suffix.lower() in VIDEO or size > limit


def project_share(root):
    binding = json.loads((root / 'storage.json').read_text())['storage_binding']
    mount = binding.get('nas_root')
    if not mount or not Path(mount).is_absolute() or not os.path.ismount(mount):
        raise ValueError('NAS 大文件共享尚未挂载，请核对 storage.json 的 nas_root')
    mount = Path(mount).resolve()
    project = mount / binding['nas_project_relative_root']
    if not project.is_relative_to(mount) or project.resolve() != project:
        raise ValueError('NAS 项目路径越界或经过符号链接')
    return project


def transfer(root, payload, direction, *, share=None):
    if payload.get('schema') != SCHEMA or not isinstance(payload.get('files'), list) or not payload['files']:
        raise ValueError('NAS 媒体清单无效')
    share = project_share(root) if share is None else share
    source_root, target_root = (root, share) if direction == 'push' else (share, root)
    for row in payload['files']:
        relative, size, sha = row['path'], row['bytes'], row['sha256']
        if type(size) is not int or size < 0 or not re.fullmatch(r'[a-f0-9]{64}', sha):
            raise ValueError('NAS 媒体清单缺少有效大小或 SHA-256')
        source = checked_path(source_root, relative)
        target = checked_path(target_root, relative)
        if not source.is_file() or source.stat().st_size != size or digest(source) != sha:
            raise ValueError('源媒体已变化或缺失：' + relative)
        if target.exists():
            if target.is_file() and target.stat().st_size == size and digest(target) == sha:
                continue
            raise ValueError('目标已存在且内容不同：' + relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Exclusively create the destination, including on SMB mounts without hard links.
        created = False
        try:
            with source.open('rb') as source_handle, target.open('xb') as target_handle:
                created = True
                shutil.copyfileobj(source_handle, target_handle, length=1024 * 1024)
                target_handle.flush()
                os.fsync(target_handle.fileno())
            if target.stat().st_size != size or digest(target) != sha or digest(source) != sha:
                raise ValueError('媒体复制后校验失败：' + relative)
        except BaseException:
            if created:
                target.unlink(missing_ok=True)
            raise
    return {'status': 'verified', 'files': len(payload['files'])}


def encode(rows):
    return (json.dumps({'schema': SCHEMA, 'files': rows}, ensure_ascii=False, indent=2) + '\n').encode()


def check_untracked(root, rows):
    paths = [checked_path(root, row['path']).relative_to(root).as_posix() for row in rows]
    if paths:
        tracked = subprocess.run(['git', '-C', str(root), '--literal-pathspecs', 'ls-files', '-z', '--', *paths],
                                 check=True, capture_output=True)
        if tracked.stdout:
            raise ValueError('大附件清单包含 Git 已跟踪的媒体路径')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo-root', required=True, type=Path)
    sub = parser.add_subparsers(dest='command', required=True)
    prepare = sub.add_parser('manifest', help='为明确选定的本地视频或大文件生成 Git 可跟踪清单')
    prepare.add_argument('--file', action='append', required=True)
    for name in ('push', 'pull'):
        sub.add_parser(name)
    for command in sub.choices.values():
        command.add_argument('--manifest', required=True, type=Path)
    args = parser.parse_args()
    root = args.repo_root.resolve()
    try:
        manifest = args.manifest if args.manifest.is_absolute() else root / args.manifest
        if not manifest.resolve().is_relative_to(root) or manifest.suffix != '.json':
            raise ValueError('清单必须是仓库内 JSON 文件')
        if args.command == 'manifest':
            rows = [entry(root, path) for path in dict.fromkeys(args.file)]
            if not all(nas_only(row['path'], row['bytes'], git_limit(root)) for row in rows):
                raise ValueError('这份清单只接收视频或超出 Git 单文件上限的附件')
            check_untracked(root, rows)
            with manifest.open('xb') as handle:
                handle.write(encode(rows))
            print(manifest.relative_to(root))
        else:
            payload = json.loads(manifest.read_text())
            check_untracked(root, payload['files'])
            print(json.dumps(transfer(root, payload, args.command), ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
