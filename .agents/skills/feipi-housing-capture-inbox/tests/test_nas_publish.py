"""Exercise the NAS publisher with a local fixture remote and real Git objects."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_housing import TOOL

sys.path.insert(0, str(TOOL.parent))
import nas_publish as publisher


class NasPublishTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        top = Path(temp.name).resolve()
        self.root = top / "library"
        self.root.mkdir()
        self.remote = top / "nas.git"
        self.remote.mkdir()
        publisher.git(self.root, "init", "-q", "-b", "main")
        publisher.git(self.remote, "init", "--bare", "-q", "-b", "main")
        self.state = self.root / ".local/nas-sync"
        (self.root / "README.md").write_text("base\n")
        publisher.git(self.root, "add", "README.md")
        publisher.git(self.root, "commit", "-qm", "base")
        self.base = publisher.git(self.root, "rev-parse", "HEAD").strip()
        publisher.git(self.root, "push", str(self.remote), "HEAD:refs/heads/main")
        self.record = "d0d0c0c0b0b0a0a0"

    def snapshot(self, event, *, name="收件.md", suffix="起始摘要", approve=True, data=b"picture", limit=1000000):
        folder = self.root / "40-Assets/装修素材"
        folder.mkdir(parents=True, exist_ok=True)
        image = folder / "图片-01.png"
        image.write_bytes(data)
        (folder / "笔记正文.txt").write_text("本机正文")
        relative = image.relative_to(self.root).as_posix()
        registry = self.root / ".local/housing/published" / (self.record + ".json")
        publisher.write_json(registry, {
            "folder": "40-Assets/装修素材",
            "images": [{"name": image.name}],
            "files": {image.name: hashlib.sha256(data).hexdigest()},
        })
        note = self.root / "00-Inbox/2026-12" / name
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(
            '---\n记录ID: "' + self.record + '"\n附件目录: "40-Assets/装修素材"\n---\n'
            '# 样例\n\n' + suffix + '\n\n'
            '![配图](<../../40-Assets/装修素材/图片-01.png>)\n'
            '[笔记正文](<../../40-Assets/装修素材/笔记正文.txt>)\n'
            '[审计](../../.local/housing/chunk/manifest.json)\n'
        )
        _, revision = publisher.attachment_plan(self.root, note.read_text(), self.record, limit)
        result = publisher.enqueue(self.root, self.state, self.record, event, limit, self.base, revision if approve else None)
        self.assertEqual(result["status"], "queued" if approve else "awaiting_approval")
        return note, relative

    def drain(self):
        return publisher.drain(self.state, url=str(self.remote))

    def test_pushes_exact_note_and_pictures_and_skips_identical_snapshot(self):
        (self.root / "README.md").write_text("unrelated staging\n")
        publisher.git(self.root, "add", "README.md")
        note, picture = self.snapshot("a" * 24)
        result = self.drain()
        self.assertEqual(result["status"], "pushed")
        changed = publisher.git(self.remote, "diff", "--name-only", "-z", self.base, result["commit"])
        self.assertEqual(set(changed.rstrip("\0").split("\0")), {note.relative_to(self.root).as_posix(), picture})
        text = publisher.git(self.remote, "show", "main:" + note.relative_to(self.root).as_posix())
        self.assertIn("![配图]", text)
        self.assertIn("本机附件", text)
        self.assertNotIn("manifest.json", text)
        self.assertEqual(publisher.git(self.root, "diff", "--cached", "--name-only").strip(), "README.md")
        self.assertEqual(publisher.git(self.root, "rev-parse", "HEAD").strip(), self.base)
        self.snapshot("b" * 24)
        self.assertEqual(self.drain(), {**result, "status": "unchanged"})

    def test_removes_only_previously_synced_record_path_on_rename(self):
        note, _ = self.snapshot("a" * 24)
        self.assertEqual(self.drain()["status"], "pushed")
        note.unlink()
        renamed, _ = self.snapshot("b" * 24, name="改名.md", suffix="补充")
        self.assertEqual(self.drain()["status"], "pushed")
        paths = publisher.git(self.remote, "ls-tree", "-rz", "--name-only", "main").split("\0")
        self.assertNotIn(note.relative_to(self.root).as_posix(), paths)
        self.assertIn(renamed.relative_to(self.root).as_posix(), paths)

    def test_unavailable_nas_preserves_snapshot_for_retry(self):
        self.snapshot("a" * 24)
        result = publisher.drain(self.state, url=str(self.remote / "missing"))
        self.assertEqual(result["status"], "retry")
        pending, = tuple((self.state / "pending").iterdir())
        self.assertTrue((pending / "job.json").is_file())
        publisher.write_json(pending / "retry.json", {"after": 0})
        self.assertEqual(self.drain()["status"], "pushed")

    def test_external_edit_on_nas_is_not_overwritten(self):
        note, _ = self.snapshot("a" * 24)
        self.assertEqual(self.drain()["status"], "pushed")
        other = self.root.parent / "other"
        other.mkdir()
        publisher.git(other, "clone", "-q", str(self.remote), ".")
        changed = other / note.relative_to(self.root)
        changed.write_text("远端独立修改\n")
        publisher.git(other, "add", str(changed))
        publisher.git(other, "commit", "-qm", "manual change")
        publisher.git(other, "push", "origin", "main")
        self.snapshot("b" * 24, suffix="本机另改")
        result = self.drain()
        self.assertEqual(result["status"], "retry")
        self.assertIn("独立修改", result["reason"])
        self.assertIn("远端独立修改", publisher.git(self.remote, "show", "main:" + note.relative_to(self.root).as_posix()))

    def test_missing_or_stale_approval_cannot_publish(self):
        note, _ = self.snapshot("a" * 24, approve=False)
        self.assertEqual(self.drain()["status"], "idle")
        _, revision = publisher.attachment_plan(self.root, note.read_text(), self.record, 1000000)
        note.write_text(note.read_text() + "\n新内容\n")
        stale = publisher.enqueue(self.root, self.state, self.record, "b" * 24, 1000000, self.base, revision)
        self.assertEqual(stale["status"], "stale_review")
        self.assertEqual(publisher.git(self.remote, "rev-parse", "main").strip(), self.base)

    def test_legacy_pending_picture_job_cannot_bypass_approval(self):
        self.snapshot("a" * 24)
        directory, = tuple((self.state / "pending").iterdir())
        job = json.loads((directory / "job.json").read_text())
        job.pop("approval")
        publisher.write_json(directory / "job.json", job)
        self.assertEqual(self.drain()["status"], "idle")
        self.assertTrue(directory.is_dir())

    def test_large_file_is_verified_on_share_and_only_pointer_enters_git(self):
        data = b"large-picture" * 600
        note, picture = self.snapshot("a" * 24, data=data, limit=4096)
        share = self.root.parent / "projects/home-renovation"
        with patch.object(publisher.nas_media, "project_share", return_value=share):
            self.assertEqual(self.drain()["status"], "pushed")
        self.assertEqual((share / picture).read_bytes(), data)
        paths = publisher.git(self.remote, "ls-tree", "-rz", "--name-only", "main").split("\0")
        self.assertNotIn(picture, paths)
        pointer = str(Path(picture).with_name("nas-media.json"))
        self.assertIn(pointer, paths)
        payload = json.loads(publisher.git(self.remote, "show", "main:" + pointer))
        self.assertEqual(payload["files"][0]["sha256"], hashlib.sha256(data).hexdigest())
        text = publisher.git(self.remote, "show", "main:" + note.relative_to(self.root).as_posix())
        self.assertIn("媒体清单", text)

    def test_small_video_always_uses_nas_and_can_be_restored(self):
        relative = "40-Assets/样例/视频.MP4"
        video = self.root / relative
        video.parent.mkdir(parents=True)
        video.write_bytes(b"video")
        media = publisher.nas_media
        row = media.entry(self.root, relative)
        self.assertTrue(media.nas_only(relative, row["bytes"], 10 * 1024 * 1024))
        payload = json.loads(media.encode([row]))
        share = self.root.parent / "projects/home-renovation"
        media.transfer(self.root, payload, "push", share=share)
        video.unlink()
        media.transfer(self.root, payload, "pull", share=share)
        self.assertEqual(video.read_bytes(), b"video")
        video.write_bytes(b"do not overwrite")
        with self.assertRaisesRegex(ValueError, "目标已存在"):
            media.transfer(self.root, payload, "pull", share=share)
        self.assertEqual(video.read_bytes(), b"do not overwrite")


if __name__ == "__main__":
    unittest.main()
