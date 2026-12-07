#!/usr/bin/env python3
"""使用临时资料库验证真实 CLI 行为，不调用平台或模型。"""
import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "scripts/housing_tool.py"
VIDEO = "https://www.bilibili.com/video/BV1AUDIT"
NOTE = "https://www.xiaohongshu.com/explore/6adc39ca000000002a0381a5"
SHORT = "https://xhslink.cn/o/audit"
TEST_SKILLS_ROOT = os.environ.get("FEIPI_TEST_SKILLS_ROOT", str(Path.home() / ".openclaw/skills"))


class HousingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.runs = 0
        self.env = dict(os.environ)

    def call(self, *args, ok=True):
        result = subprocess.run([sys.executable, str(TOOL), "--repo-root", str(self.root), *args],
                                text=True, capture_output=True, env=self.env)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        return json.loads(result.stderr)

    def capture(self, url=VIDEO, text="装修 记录这个案例", day="2026-10-24"):
        return self.call("receive", "--message", f"/housing {text} {url}", "--date", day)

    def fixture(self, *, url=VIDEO, canonical=None, status="complete", text="检修口采用石膏板，灯带需要散热。", kind="video"):
        self.runs += 1
        folder = Path(self.temp.name) / f"extract-{self.runs}"
        folder.mkdir()
        artifacts = []
        if text is not None:
            (folder / "text.txt").write_text(text)
            artifacts.append({"id": "transcript", "kind": "body" if kind == "image_note" else "subtitles",
                              "path": "text.txt", "anchor": {"type": "time", "seconds": 12}, "read_status": "extracted"})
        manifest = {"schema": "feipi-content-extraction-v1", "version": 1,
                    "platform": "xiaohongshu" if "xhs" in url or "xiaohongshu" in url else "bilibili",
                    "content_id": "audit", "original_url": url, "canonical_url": canonical or url,
                    "content_type": kind, "status": status, "reasons": [] if status == "complete" else ["test_limit"],
                    "metadata": {"title": "厨房照明案例"},
                    "channels": {k: {"status": "not_applicable", "reasons": []} for k in
                                 ("source", "body", "subtitles", "asr", "images", "frames", "ocr", "visual_observation")},
                    "artifacts": artifacts}
        path = folder / "extraction_manifest.json"
        path.write_text(json.dumps(manifest))
        return path

    def enrich(self, record, manifest, summary="仅保留装修重点。", keywords="灯带,散热", ok=True):
        args = ["enrich", "--record", record["relative_file"], "--manifest", str(manifest), "--date", "2026-10-24"]
        if summary is not None:
            path = manifest.parent / "summary.md"
            path.write_text(summary)
            items = json.loads(manifest.read_text())["artifacts"]
            texts = {a["id"]: (manifest.parent / a["path"]).read_text() for a in items
                     if a["kind"] in {"body", "subtitles", "asr"} and (manifest.parent / a["path"]).is_file()}
            coverage = manifest.parent / "summary_coverage.json"
            coverage.write_text(json.dumps({"schema": "feipi-summary-coverage-v1", "reviewed_artifact_ids": list(texts),
                "source_review": "full_available_text_and_images", "summary_review": "all_units_checked",
                "units": [{"id": "fixture", "topic": "测试引用追溯", "category": "detail",
                           "evidence": [{"artifact_id": key, "quote": value} for key, value in texts.items()],
                           "summary_quote": summary}]}))
            args += ["--summary-file", str(path), "--coverage-file", str(coverage), "--skills-root", TEST_SKILLS_ROOT]
        if keywords:
            args += ["--keywords", keywords]
        return self.call(*args, ok=ok)

    def frame_review(self, path, keep=True):
        sys.path.insert(0, str(TOOL.parent))
        import housing_tool as h
        import frame_review as review
        manifest = json.loads(path.read_text())
        choices = []
        for frame in list(manifest["artifacts"]):
            if frame["kind"] != "frame" or frame["anchor"]["seconds"] == 0:
                continue
            key = frame["id"] + "-observation"
            name = key + ".json"
            (path.parent/name).write_text(json.dumps({"text":"图示标注了柜门浅与开放格深。"}))
            manifest["artifacts"].append({"id":key,"kind":"visual_observation","path":name,
                "source_artifact_id":frame["id"],"anchor":frame["anchor"],"read_status":"read"})
            choices.append({"artifact_id":frame["id"],"retain":keep,"title":"柜门深浅配色对比",
                "purpose":"comparison","reason":"图示明确标出柜门与开放格的深浅关系，补足文字描述。",
                "evidence":{"artifact_id":key,"quote":"柜门浅与开放格深"}})
        path.write_text(json.dumps(manifest))
        manifest, entries = h.validate_manifest(path)
        result = {"schema":review.SCHEMA,"source_digest":review.fingerprint(manifest,entries),"decisions":choices}
        (path.parent/"frame_review.json").write_text(json.dumps(result))
        return result

    def snapshot(self):
        return {str(p.relative_to(self.root)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.root.rglob("*") if p.is_file()}

    def test_many_observation_files_import_but_attachment_limit_remains_bounded(self):
        record = self.capture()
        path = self.fixture()
        manifest = json.loads(path.read_text())
        for index in range(130):
            name = f"observation-{index}.txt"
            (path.parent / name).write_text("来源观察文字。")
            manifest["artifacts"].append({"id": str(index), "kind": "body", "path": name})
        path.write_text(json.dumps(manifest))
        self.enrich(record, path, summary=None, keywords="")
        before = self.snapshot()
        manifest["artifacts"] += [{}] * (257 - len(manifest["artifacts"]))
        path.write_text(json.dumps(manifest))
        error = self.enrich(record, path, summary=None, keywords="", ok=False)
        self.assertIn("256", error["error"])
        self.assertEqual(self.snapshot(), before)

    def test_human_names_collision_and_link_rewrite(self):
        a = self.capture(text="【内行人如何设计房子-哔哩哔哩】", day="2026-09-30")
        self.assertEqual(Path(a["file"]).name, "2026-09-30 - 内行人如何设计房子 - Bilibili.md")
        b = self.capture(url=VIDEO + "2", text="【内行人如何设计房子-哔哩哔哩】", day="2026-09-30")
        self.assertIn("（2）", b["relative_file"])
        index = self.root / "索引.md"
        index.write_text(f"[原记录](<{a['relative_file']}>)")
        result = self.enrich(a, self.fixture())
        self.assertIn(result["relative_file"], index.read_text())
        self.assertEqual(self.call("receipt", "--record", a["relative_file"])["record_id"], a["record_id"])
        self.assertFalse(Path(a["file"]).exists())
        self.assertTrue(Path(result["file"]).name.startswith("2026-09-30 - 厨房照明案例"))

    def test_old_path_alias_cannot_be_reassigned_to_different_record(self):
        first = self.capture(text="装修 相同的原话")
        updated = self.enrich(first, self.fixture())
        second = self.capture(url=VIDEO + "other", text="装修 相同的原话")
        self.assertNotEqual(second["relative_file"], first["relative_file"])
        self.assertEqual(self.call("receipt", "--record", first["relative_file"])["record_id"], first["record_id"])

    def test_process_files_ignored_and_final_text_searchable(self):
        record = self.capture()
        result = self.enrich(record, self.fixture())
        self.assertTrue(result["asset_dir"].startswith(".local/housing/"))
        self.assertIn("/.local/", (self.root / ".gitignore").read_text())
        public = self.root / "40-Assets/2026-10-24-厨房照明案例"
        self.assertTrue((public / "字幕原文.txt").is_file())
        self.assertTrue((public / "来源与画面.md").is_file())
        self.assertFalse(list(public.rglob("*.json")))
        self.assertEqual(self.call("search", "--query", "石膏板")["count"], 1)

    def test_over_budget_frames_rejected_before_import(self):
        record = self.capture()
        path = self.fixture()
        m = json.loads(path.read_text())
        for index in range(7):
            name = f"frame{index}.jpg"
            (path.parent / name).write_bytes(b"frame")
            m["artifacts"].append({"id": f"frame-{index+1:03d}", "kind": "frame", "path": name,
                "anchor": {"type": "time", "seconds": index}, "read_status": "read"})
        path.write_text(json.dumps(m))
        before = self.snapshot()
        error = self.enrich(record, path, summary=None, ok=False)
        self.assertIn("至多5", error["error"])
        self.assertEqual(self.snapshot(), before)

    def test_republishing_replaces_old_managed_frames_without_leaking_candidates(self):
        record = self.capture()
        manifest = self.fixture()
        value = json.loads(manifest.read_text())
        for index, second in enumerate([0, 12], 1):
            filename = f"frame{index}.jpg"
            (manifest.parent / filename).write_bytes(f"frame {index}".encode())
            value["artifacts"].append({"id": f"frame-{index:03d}", "kind": "frame", "path": filename,
                "anchor": {"type": "time", "seconds": second}, "read_status": "read"})
        manifest.write_text(json.dumps(value))
        self.frame_review(manifest)
        self.enrich(record, manifest, summary=None)
        folder = self.root / "40-Assets/2026-10-24-厨房照明案例"
        (folder / "用户附件.txt").write_text("不可覆盖")
        value["artifacts"] = [a for a in value["artifacts"] if a["id"] != "frame-002"]
        manifest.write_text(json.dumps(value))
        (manifest.parent / "frame_review.json").unlink()
        self.enrich(record, manifest, summary=None)
        self.assertEqual(len(list(folder.glob("*.jpg"))), 1)
        self.assertEqual((folder / "用户附件.txt").read_text(), "不可覆盖")

    def test_history_migration_preserves_snapshot_bytes_and_original_note(self):
        record = self.capture()
        result = self.enrich(record, self.fixture())
        identity = record["record_id"]
        archive = self.root / ".local/housing" / identity
        legacy = self.root / "40-Assets" / ("housing-" + identity)
        shutil.move(archive, legacy)
        path = Path(result["file"])
        old = path.with_name("收件 - 旧名字 - abcdefgh.md")
        text = path.read_text().replace(".local/housing/" + identity, "40-Assets/housing-" + identity)
        path.unlink();old.write_text(text)
        before = {str(p.relative_to(legacy)): p.read_bytes() for p in legacy.rglob("*") if p.is_file()}
        sys.path.insert(0, str(TOOL.parent))
        import migrate_layout
        migrated = migrate_layout.migrate(self.root, {}, apply=True)
        self.assertEqual(len(migrated["renames"]), 1)
        self.assertFalse(old.exists())
        self.assertFalse(legacy.exists())
        for name, data in before.items():
            self.assertEqual((archive / name).read_bytes(), data)
        final = self.call("receipt", "--record", identity)
        self.assertEqual(final["record_id"], identity)
        self.assertIn("2026-10-24 - 厨房照明案例 - Bilibili.md", final["relative_file"])
        self.assertIn("仅保留装修重点。", Path(final["file"]).read_text())

    def test_receive_saves_before_extraction_and_repeat_is_stable(self):
        first = self.capture()
        second = self.capture()
        self.assertEqual(first["relative_file"], second["relative_file"])
        self.assertEqual(second["mode"], "unchanged")
        self.assertTrue(first["extraction_required"])
        self.assertEqual(first["next_skill"], "feipi-video-read-url")
        self.assertEqual(first["processing_status"], "待提取")

    def test_design_video_routes_to_renovation_but_explicit_housing_is_kept(self):
        record = self.capture(text="【内行人如何设计房子】")
        self.assertEqual(record["domain"], "装修")
        other = self.capture(url=VIDEO + "2", text="住宅 室内设计与购房取舍")
        self.assertEqual(other["domain"], "住宅选择")

    def summary_draft(self, manifest):
        script = Path(TEST_SKILLS_ROOT) / "feipi-video-read-url/scripts/summary_packet.py"
        result = subprocess.run([sys.executable, str(script), "prepare", str(manifest.parent)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        draft = {"schema": "feipi-summary-draft-v2", "source_digest": json.loads(result.stdout)["source_digest"],
                 "reviewed_artifact_ids": ["transcript"], "semantic_review": "all_units_checked",
                 "risk_checks": ["numbers_and_units","scope","causality","conditions","asr_terms","visual_limits"], "highlights": ["heat"], "sections": [{"title": "灯带", "items": [
                     {"id": "heat", "label": "灯带散热", "category": "condition", "text": "作者提醒灯带需要散热，并说明检修口材料。", "evidence": ["transcript:0001"]}]}]}
        path = manifest.parent / "draft.json"
        path.write_text(json.dumps(draft, ensure_ascii=False))
        return path, draft

    def finish(self, record, manifest, draft, ok=True):
        result = subprocess.run([sys.executable, str(TOOL), "--repo-root", str(self.root), "finalize", "--record", record["record_id"],
            "--output-dir", str(manifest.parent), "--draft-file", str(draft), "--skills-root", TEST_SKILLS_ROOT,
            "--keywords", "灯带,散热", "--date", "2026-10-28"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0 if ok else 2, result.stderr)
        return json.loads(result.stdout)

    def test_finalize_imports_and_receipt_uses_actual_note(self):
        record = self.capture()
        manifest = self.fixture()
        path, _ = self.summary_draft(manifest)
        result = self.finish(record, manifest, path)
        self.assertTrue(result["ok"])
        self.assertEqual(result["processing_status"], "已摘要")
        self.assertIn("灯带需要散热", result["reply_text"])
        self.assertFalse(result["background_scheduled"])
        self.assertEqual(result["delivery_status"], "not_attempted_by_this_command")
        self.assertEqual(Path(result["summary_attachment_path"]).read_text(), (manifest.parent / "summary.md").read_text())
        before = self.snapshot()
        self.finish(record, manifest, path)
        self.assertEqual(before, self.snapshot())
        readback = self.call("receipt", "--record", record["record_id"])
        self.assertEqual(readback["reply_text"], result["reply_text"])

    def test_finalize_collects_failure_preserves_evidence_and_caps_repairs(self):
        record = self.capture()
        manifest = self.fixture()
        path, draft = self.summary_draft(manifest)
        draft["sections"][0]["items"][0]["evidence"] = ["fake:9999"]
        path.write_text(json.dumps(draft))
        first = self.finish(record, manifest, path, ok=False)
        self.assertEqual(first["next_action"], "repair_draft_once")
        self.assertEqual(first["processing_status"], "已提取")
        self.assertFalse(first["summary_available"])
        assets = list((self.root / ".local/housing").rglob("text.txt"))
        self.assertEqual(len(assets), 1)
        second = self.finish(record, manifest, path, ok=False)
        self.assertEqual(second["next_action"], "stop_and_reply")
        self.assertIn("没有后台任务", second["reply_text"])
        before = self.snapshot()
        third = self.finish(record, manifest, path, ok=False)
        self.assertEqual(third["attempts"], 2)
        self.assertEqual(before, self.snapshot())

    def test_manifest_failure_also_returns_bounded_truthful_receipt(self):
        record = self.capture()
        manifest = self.fixture()
        path, _ = self.summary_draft(manifest)
        (manifest.parent / "text.txt").unlink()
        before = self.snapshot()
        first = self.finish(record, manifest, path, ok=False)
        self.assertFalse(first["summary_available"])
        self.assertEqual(first["processing_status"], "待提取")
        second = self.finish(record, manifest, path, ok=False)
        self.assertEqual(second["next_action"], "stop_and_reply")
        self.assertIn("没有后台任务", second["reply_text"])
        self.assertEqual(self.snapshot(), before)

    def test_bad_retry_keeps_previous_successful_summary(self):
        record = self.capture()
        manifest = self.fixture()
        path, _ = self.summary_draft(manifest)
        self.finish(record, manifest, path)
        retry_manifest = self.fixture(text="本次来源证据不完整但仍保留真实内容。")
        path, draft = self.summary_draft(retry_manifest)
        draft["semantic_review"] = "pending"
        path.write_text(json.dumps(draft))
        failed = self.finish(record, retry_manifest, path, ok=False)
        self.assertEqual(failed["processing_status"], "已摘要")
        self.assertTrue(failed["summary_available"])
        self.assertIn("灯带需要散热", failed["reply_text"])

    def test_extract_passes_saved_url_as_one_literal_argument(self):
        url = NOTE + "?xsec_token=public-signature&marker=$(touch%20never)&end=1"
        record = self.capture(url=url)
        before = self.snapshot()
        skills = (Path(self.temp.name) / "skills").resolve()
        script = skills / "feipi-xiaohongshu-read-note/scripts/extract_note.py"
        script.parent.mkdir(parents=True)
        script.write_text("import sys,json; print(json.dumps({'argv':sys.argv[1:]}))")
        result = self.call("extract", "--record", record["record_id"], "--output-dir", str(skills / "out"),
                           "--skills-root", str(skills), "--rendered-note", str(skills / "evidence.json"))
        self.assertEqual(result["argv"], [url, str(skills / "out"), "--rendered-note", str(skills / "evidence.json")])
        self.assertEqual(before, self.snapshot())

        output = skills / "used-task"
        output.mkdir()
        evidence = output / "rendered-note.json"
        evidence.write_text('{"preserve":"actual page evidence"}')
        result = self.call("extract", "--record", record["record_id"], "--output-dir", str(output),
                           "--skills-root", str(skills), "--rendered-note", str(evidence))
        self.assertEqual(Path(result["argv"][1]).parent, output)
        self.assertTrue(Path(result["argv"][1]).name.startswith("extract-"))
        self.assertEqual(evidence.read_text(), '{"preserve":"actual page evidence"}')
        self.assertEqual(before, self.snapshot())

    def test_navigate_uses_saved_url_and_existing_target_without_changing_record(self):
        url = NOTE + "?xsec_token=actual-public-signature&xsec_source=pc_feed"
        record = self.capture(url=url)
        before = self.snapshot()
        folder = Path(self.temp.name) / "bin"
        folder.mkdir()
        script = folder / "openclaw"
        script.write_text(f"#!{sys.executable}\nimport sys,json; print(json.dumps({{'argv':sys.argv[1:]}}))")
        script.chmod(0o755)
        self.env["PATH"] = str(folder) + os.pathsep + self.env["PATH"]
        result = self.call("navigate", "--record", record["record_id"], "--target-id", "existing-page")
        self.assertEqual(result["argv"], ["browser", "navigate", url, "--target-id", "existing-page"])
        self.assertEqual(before, self.snapshot())
        redacted = self.capture(url=NOTE.replace("6adc39ca", "6adc39cb") + "?xsec_token=***")
        self.assertIn("脱敏", self.call("navigate", "--record", redacted["record_id"],
                                    "--target-id", "existing-page", ok=False)["error"])

    def test_extract_uses_video_cli_contract_and_preserves_partial_exit(self):
        record = self.capture(text="只整理如何申请开放式厨房，其他不用整理。")
        skills = (Path(self.temp.name) / "skills").resolve()
        script = skills / "feipi-video-read-url/scripts/extract_content.py"
        script.parent.mkdir(parents=True)
        script.write_text(
            "import argparse,json,sys\nfrom pathlib import Path\n"
            "p=argparse.ArgumentParser(); p.add_argument('url'); p.add_argument('output_dir'); a=p.parse_args()\n"
            "out=Path(a.output_dir); out.mkdir(); (out/'argv.json').write_text(json.dumps(sys.argv[1:]))\n"
            "(out/'extraction_manifest.json').write_text(json.dumps("
            "{'status':'partial','reasons':['frame_missing'],'artifacts':[{'kind':'subtitles'}]}))\n"
            "sys.exit(2)\n"
        )
        result = subprocess.run([sys.executable, str(TOOL), "--repo-root", str(self.root), "extract",
            "--record", record["record_id"], "--skills-root", str(skills), "--output-dir", str(skills / "out")],
            text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["status"], "partial")
        self.assertEqual(receipt["next_action"], "summarize_and_enrich")
        self.assertIn("只整理如何申请开放式厨房，其他不用整理。", receipt["user_summary_request"])
        self.assertNotIn(VIDEO, receipt["user_summary_request"])
        self.assertEqual(json.loads((skills / "out/argv.json").read_text()), [VIDEO, str(skills / "out")])

    def test_extract_reports_usage_failure_without_manifest(self):
        record = self.capture()
        skills = (Path(self.temp.name) / "failed-skills").resolve()
        script = skills / "feipi-video-read-url/scripts/extract_content.py"
        script.parent.mkdir(parents=True)
        script.write_text("import sys; print('unrecognized arguments: --fixture-only', file=sys.stderr); sys.exit(2)")
        result = subprocess.run([sys.executable, str(TOOL), "--repo-root", str(self.root), "extract",
            "--record", record["record_id"], "--skills-root", str(skills), "--output-dir", str(skills / "out")],
            text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {"mode": "extraction_failed", "failure_code": "extractor_argument_error",
                                                   "extraction_exit_code": 2, "next_action": "stop_and_reply"})

    def test_reextract_replaces_generated_keywords_without_dropping_original_labels(self):
        sys.path.insert(0, str(TOOL.parent))
        import housing_tool
        original = '---\n关键词:\n  - "装修"\n  - "开放式厨房"\n---\n\n# 摘要\n'
        first = housing_tool.merge_keywords(original, ["开放式厨房", "油烟"], replace_generated=True)
        second = housing_tool.merge_keywords(first, ["燃气开通"], replace_generated=True)
        self.assertIn('  - "装修"\n  - "开放式厨房"\n  - "燃气开通"', second)
        self.assertNotIn("油烟", second)
        self.assertEqual(housing_tool.merge_keywords(second, ["燃气开通"], replace_generated=True), second)

    def test_capture_page_preserves_long_image_address_and_checks_identity(self):
        record = self.capture(url=NOTE + "?xsec_token=public-signature")
        before = self.snapshot()
        folder = Path(self.temp.name) / "bin"
        folder.mkdir()
        script = folder / "openclaw"
        skills_root = Path(self.temp.name) / "skills"
        probe = skills_root / "feipi-xiaohongshu-read-note/scripts/xiaohongshu_visible_note.js"
        probe.parent.mkdir(parents=True)
        fixture_source = "() => ({ shared_skill_fixture: true })\n"
        probe.write_text(fixture_source)
        image = "https://sns-webpic-qc.xhscdn.com/202610250009/" + "6e05a7b0" * 4 + "/notes_pre_post/1040g3k0326i5qhb9kq004a0i3ffu2v1t9aclpoo!nd_dft_wlteh_webp_3"
        evidence = {"schema": "feipi-xiaohongshu-rendered-note-v1", "source_url": NOTE,
                    "note": {"noteId": NOTE.rsplit("/", 1)[1], "type": "normal", "desc": "原文，不经模型转抄", "imageList": [{"url": image}]}}
        def install(value):
            script.write_text(
                f"#!{sys.executable}\nimport sys\n"
                f"assert sys.argv[sys.argv.index('--fn') + 1] == {fixture_source!r}\n"
                f"print({json.dumps(json.dumps({'result': value}, ensure_ascii=False))})\n"
            )
            script.chmod(0o755)
        install(evidence)
        self.env["PATH"] = str(folder) + os.pathsep + self.env["PATH"]
        destination = (Path(self.temp.name) / "evidence.json").resolve()
        result = self.call("capture-page", "--record", record["record_id"], "--target-id", "existing-page",
                           "--output-file", str(destination), "--skills-root", str(skills_root))
        self.assertEqual(result["image_count"], 1)
        self.assertEqual(json.loads(destination.read_text()), evidence)
        self.assertEqual(before, self.snapshot())
        evidence["note"]["noteId"] = "0" * 24
        install(evidence)
        rejected = destination.with_name("mismatch.json")
        self.assertIn("身份", self.call("capture-page", "--record", record["record_id"], "--target-id", "existing-page",
                                     "--output-file", str(rejected), "--skills-root", str(skills_root),
                                     ok=False)["error"])
        self.assertFalse(rejected.exists())

    def test_partial_download_tells_agent_to_continue_reading_local_image(self):
        record = self.capture(url=NOTE)
        skills = (Path(self.temp.name) / "skills").resolve()
        script = skills / "feipi-xiaohongshu-read-note/scripts/extract_note.py"
        script.parent.mkdir(parents=True)
        script.write_text("import sys,json,pathlib\np=pathlib.Path(sys.argv[2]);p.mkdir()\n"
                          "(p/'extraction_manifest.json').write_text(json.dumps({'status':'partial','reasons':['image_observations_pending'],"
                          "'artifacts':[{'id':'image-001','kind':'image','path':'image.webp','read_status':'pending'}]}))\nsys.exit(2)")
        output = skills / "out"
        result = subprocess.run([sys.executable, str(TOOL), "--repo-root", str(self.root), "extract", "--record",
            record["record_id"], "--skills-root", str(skills), "--output-dir", str(output)], text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["next_action"], "read_images_then_record_observations")
        self.assertEqual(receipt["images_to_read"][0]["path"], str(output / "image.webp"))
        self.assertEqual(receipt["manifest_path"], str(output / "extraction_manifest.json"))

    def test_note_redirect_requests_browser_capture_only_before_rendered_retry(self):
        record = self.capture(url=NOTE)
        skills = Path(self.temp.name) / "skills"
        script = skills / "feipi-xiaohongshu-read-note/scripts/extract_note.py"
        script.parent.mkdir(parents=True)
        script.write_text(
            "import json, pathlib, sys\n"
            "output = pathlib.Path(sys.argv[2])\n"
            "output.mkdir()\n"
            "(output / 'extraction_manifest.json').write_text(json.dumps({"
            "'status': 'failed', 'reasons': ['note_redirect_not_allowed'], 'artifacts': []}))\n"
            "sys.exit(1)\n"
        )
        rendered_note = skills / "rendered.json"
        rendered_note.write_text("{}")
        before = self.snapshot()

        for label, extra_args, expected in (
            ("anonymous", [], "capture_browser_page"),
            ("rendered", ["--rendered-note", str(rendered_note)], "enrich_status_without_summary"),
        ):
            with self.subTest(label=label):
                result = subprocess.run(
                    [sys.executable, str(TOOL), "--repo-root", str(self.root), "extract",
                     "--record", record["record_id"], "--skills-root", str(skills),
                     "--output-dir", str(skills / label), *extra_args],
                    text=True, capture_output=True,
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(json.loads(result.stdout)["next_action"], expected)
        self.assertEqual(before, self.snapshot())

    def test_search_intent_never_creates_a_record(self):
        before = self.snapshot()
        result = self.call("receive", "--message", "/housing 查找\t灯带 散热")
        self.assertEqual(result["mode"], "search")
        self.assertEqual(result["count"], 0)
        self.assertEqual(before, self.snapshot())

    def test_openclaw_command_body_without_prefix(self):
        record = self.call("receive", "--message", "装修 " + VIDEO)
        self.assertTrue(record["extraction_required"])
        before = self.snapshot()
        result = self.call("receive", "--message", "查找 不存在的关键词")
        self.assertEqual(result["mode"], "search")
        self.assertEqual(before, self.snapshot())
        self.call("receive", "--message", "/growth 别的命令", ok=False)
        self.assertEqual(before, self.snapshot())

    def test_enrich_updates_keywords_and_preserves_multiline_summary(self):
        record = self.capture()
        result = self.enrich(record, self.fixture(), summary="第一点\n\n第二点")
        text = (self.root / result["relative_file"]).read_text()
        self.assertIn('  - "灯带"', text)
        self.assertIn("第一点\n\n第二点", text)
        self.assertEqual(result["processing_status"], "已摘要")
        self.assertTrue((self.root / result["asset_dir"] / "text.txt").is_file())
        self.assertEqual(result["summary_review"], "host_reviewed_traceability_checked")
        assets = self.root / result["asset_dir"]
        report = json.loads((assets / "summary_review.json").read_text())
        self.assertEqual(report["summary_sha256"], hashlib.sha256((assets / "summary.md").read_bytes()).hexdigest())
        self.assertEqual(report["manifest_sha256"], hashlib.sha256((assets / "extraction_manifest.json").read_bytes()).hexdigest())
        self.assertTrue((assets / "summary_coverage.json").is_file())

    def test_missing_or_stale_summary_coverage_refuses_update_without_writes(self):
        record = self.capture()
        manifest = self.fixture(text="推荐PUR封边，因为胶线细；价格比EVA略高，需要专业设备。")
        self.enrich(record, manifest, summary="推荐PUR封边，因为胶线细；价格比EVA略高，需要专业设备。")
        before = self.snapshot()
        summary = manifest.parent / "summary.md"
        summary.write_text("推荐PUR封边。")
        common = ["enrich", "--record", record["relative_file"], "--manifest", str(manifest),
                  "--summary-file", str(summary), "--skills-root", TEST_SKILLS_ROOT]
        missing = self.call(*common, ok=False)
        self.assertIn("coverage-file", str(missing))
        failed = self.call(*common, "--coverage-file", str(manifest.parent / "summary_coverage.json"), ok=False)
        self.assertIn("summary_unit_missing", str(failed))
        self.assertEqual(before, self.snapshot())

    def test_summary_cannot_replace_script_owned_record_sections(self):
        record = self.capture()
        before = self.snapshot()
        failed = self.enrich(record, self.fixture(), summary="# 整条收件\n## 用户原话\n复制原话\n## 提取尝试\n伪造路径", ok=False)
        self.assertIn("不能生成整条收件模板", str(failed))
        self.assertEqual(before, self.snapshot())

    def test_summary_revision_preserves_refined_record_title(self):
        record = self.capture()
        manifest = self.fixture()
        result = self.enrich(record, manifest)
        note = self.root / result["relative_file"]
        note.write_text(note.read_text().replace('主题: "厨房照明案例"', '主题: "已按画面复核的标题"'))
        result = self.enrich(record, manifest, summary="复核后的完整摘要")
        self.assertIn('主题: "已按画面复核的标题"', Path(result["file"]).read_text())
        self.assertTrue((self.root / "40-Assets/2026-10-24-已按画面复核的标题/字幕原文.txt").exists())
        self.assertFalse((self.root / "40-Assets/2026-10-24-厨房照明案例").exists())

    def test_search_uses_extracted_text_omitted_from_summary(self):
        result = self.enrich(self.capture(), self.fixture())
        before = self.snapshot()
        found = self.call("search", "--query", "石膏板 检修口")
        self.assertEqual(found["count"], 1)
        self.assertTrue(any(x["file"].endswith("字幕原文.txt") for x in found["items"][0]["hits"]))
        self.assertEqual(before, self.snapshot())
        self.assertEqual(found["items"][0]["file"], result["relative_file"])

    def test_video_coverage_and_asr_limits_are_saved_from_manifest(self):
        manifest = self.fixture()
        value = json.loads(manifest.read_text())
        value["artifacts"][0]["kind"] = "asr"
        (manifest.parent / "frame.jpg").write_bytes(b"frame fixture")
        value["artifacts"].append({"id":"frame-001", "kind":"frame", "path":"frame.jpg",
                                   "anchor":{"type":"time", "seconds":0}, "read_status":"read"})
        manifest.write_text(json.dumps(value))
        result = self.enrich(self.capture(), manifest)
        text = (self.root / result["relative_file"]).read_text()
        self.assertIn("画面采样 1 帧，实际读取 1 帧，不代表逐帧覆盖", text)
        self.assertIn("专名、数字和尺寸需复核", text)

    def test_cross_month_repeat_keeps_original_record_and_status(self):
        first = self.capture(day="2026-09-30")
        updated = self.enrich(first, self.fixture())
        second = self.capture(day="2026-10-24", text="装修 补充新的点评")
        self.assertEqual(updated["relative_file"], second["relative_file"])
        self.assertTrue(second["relative_file"].startswith("00-Inbox/2026-09/2026-09-30 - "))
        self.assertEqual(first["record_id"], second["record_id"])
        self.assertEqual(second["processing_status"], "已摘要")
        self.assertIn("补充新的点评", (self.root / second["relative_file"]).read_text())

    def test_note_access_parameters_do_not_create_duplicates(self):
        a = self.capture(NOTE + "?xsec_token=aaa&xsec_source=share")
        b = self.capture(NOTE + "?xsec_token=bbb")
        self.assertEqual(a["relative_file"], b["relative_file"])
        self.assertEqual(a["next_skill"], "feipi-xiaohongshu-read-note")

    def test_short_and_long_links_merge_without_losing_original_text(self):
        first = self.capture(NOTE, text="装修 第一条点评")
        second = self.capture(SHORT, text="装修 第二条点评")
        result = self.enrich(second, self.fixture(url=SHORT, canonical=NOTE, kind="image_note"))
        self.assertEqual(result["record_id"], first["record_id"])
        self.assertIn("厨房照明案例", result["relative_file"])
        text = (self.root / result["relative_file"]).read_text()
        self.assertIn("第一条点评", text)
        self.assertIn("第二条点评", text)
        self.assertIn("housing-redirect:", (self.root / second["relative_file"]).read_text())
        self.assertEqual(self.call("search", "--query", "厨房照明")["count"], 1)
        repeated = self.capture(SHORT)
        self.assertEqual(repeated["relative_file"], result["relative_file"])

    def test_failed_retry_does_not_downgrade_or_delete_success(self):
        record = self.capture()
        self.enrich(record, self.fixture(), summary="已有可靠摘要")
        result = self.enrich(record, self.fixture(status="failed", text=None), summary=None, keywords="")
        text = (self.root / result["relative_file"]).read_text()
        self.assertEqual(result["processing_status"], "已摘要")
        self.assertEqual(result["extraction_status"], "failed")
        self.assertIn("已有可靠摘要", text)
        self.assertIn("test_limit", text)
        self.assertIn("字幕原文.txt", text)

    def test_partial_result_is_not_reported_as_complete(self):
        result = self.enrich(self.capture(), self.fixture(status="partial"))
        self.assertEqual(result["processing_status"], "部分提取")

    def test_metadata_without_content_cannot_support_a_summary(self):
        record = self.capture()
        before = self.snapshot()
        self.enrich(record, self.fixture(text=None), ok=False)
        self.assertEqual(before, self.snapshot())

    def test_manifest_path_traversal_is_rejected_without_writes(self):
        record = self.capture()
        manifest = self.fixture()
        data = json.loads(manifest.read_text())
        data["artifacts"][0]["path"] = "../outside.txt"
        manifest.write_text(json.dumps(data))
        before = self.snapshot()
        self.enrich(record, manifest, ok=False)
        self.assertEqual(before, self.snapshot())

    def test_manifest_source_mismatch_is_rejected(self):
        record = self.capture()
        before = self.snapshot()
        self.enrich(record, self.fixture(url=NOTE), ok=False)
        self.assertEqual(before, self.snapshot())

    def test_original_video_cannot_be_imported(self):
        record = self.capture()
        manifest = self.fixture()
        data = json.loads(manifest.read_text())
        (manifest.parent / "original.mp4").write_bytes(b"video")
        data["artifacts"].append({"kind": "source", "path": "original.mp4"})
        manifest.write_text(json.dumps(data))
        self.enrich(record, manifest, ok=False)
        self.assertFalse((self.root / "40-Assets").exists())

    def test_symlink_artifact_is_rejected(self):
        record = self.capture()
        manifest = self.fixture()
        source = manifest.parent / "text.txt"
        source.unlink()
        outside = Path(self.temp.name) / "outside.txt"
        outside.write_text("不应读取")
        source.symlink_to(outside)
        self.enrich(record, manifest, ok=False)

    def test_reimport_is_idempotent_and_detects_damaged_assets(self):
        record = self.capture()
        manifest = self.fixture()
        result = self.enrich(record, manifest)
        before = self.snapshot()
        self.enrich(record, manifest)
        self.assertEqual(before, self.snapshot())
        (self.root / result["asset_dir"] / "text.txt").write_text("本地附件损坏")
        self.enrich(record, manifest, ok=False)

    def test_retry_returns_original_url_without_writes(self):
        record = self.capture(SHORT)
        self.enrich(record, self.fixture(url=SHORT, canonical=NOTE, kind="image_note"))
        before = self.snapshot()
        result = self.call("receive", "--message", f"/housing 重新提取 {record['record_id']}")
        self.assertEqual(result["url"], SHORT)
        self.assertEqual(before, self.snapshot())

    def test_legacy_notes_and_linked_subtitles_are_searchable(self):
        folder = self.root / "00-Inbox/2026-08"
        folder.mkdir(parents=True)
        assets = self.root / "40-Assets/legacy"
        assets.mkdir(parents=True)
        (assets / "old.srt").write_text("00:01:00 --> 00:01:10\n旧字幕中的踢脚线")
        (folder / "旧记录.md").write_text("# 原来的笔记\n\n[旧字幕](../../40-Assets/legacy/old.srt)")
        result = self.call("search", "--query", "踢脚线", "--month", "2026-08")
        self.assertEqual(result["count"], 1)
        self.assertTrue(any(x["file"].endswith("old.srt") for x in result["items"][0]["hits"]))

    def test_recapture_primary_link_adopts_legacy_in_place(self):
        folder = self.root / "00-Inbox/2026-08"
        folder.mkdir(parents=True)
        original = folder / "旧装修笔记.md"
        original.write_text(f"# 原来的日记\n\n来源：{VIDEO}\n\n## 视频摘要\n旧的可靠摘要")
        result = self.capture()
        self.assertTrue(result["legacy_preserved"])
        self.assertEqual(result["relative_file"], str(original.relative_to(self.root)))
        self.assertIn("旧的可靠摘要", original.read_text())
        self.assertIn('月份: 2026-08', original.read_text())
        self.assertEqual(len(list(self.root.glob("00-Inbox/*/*.md"))), 1)

    def test_search_ignores_source_html_as_content_evidence(self):
        record = self.capture()
        manifest = self.fixture()
        data = json.loads(manifest.read_text())
        (manifest.parent / "page.html").write_text("页面导航广告没有读过的案例")
        data["artifacts"].append({"id": "page", "kind": "source", "path": "page.html", "anchor": {}, "read_status": "extracted"})
        manifest.write_text(json.dumps(data))
        self.enrich(record, manifest)
        self.assertEqual(self.call("search", "--query", "页面导航广告")["count"], 0)

    def test_empty_search_and_invalid_date_fail_without_writes(self):
        self.call("receive", "--message", "/housing 查找", ok=False)
        self.call("receive", "--message", "/housing 装修 测试", "--date", "2026-99-99", ok=False)
        self.assertEqual(self.snapshot(), {})

    def test_nested_summary_and_user_headings_do_not_break_record_sections(self):
        record = self.capture(text="装修 原始说明\n## 用户写的标题")
        manifest = self.fixture()
        result = self.enrich(record, manifest, summary="## 摘要概述\n第一版\n\n## 来源状态\n字幕")
        result = self.enrich(record, manifest, summary="替换后的摘要")
        text = (self.root / result["relative_file"]).read_text()
        self.assertIn("用户写的标题", text)
        self.assertNotIn("第一版", text)
        self.assertIn("替换后的摘要", text)
        self.assertEqual(text.count("\n## 待核验\n"), 1)

    def test_telegram_bot_suffix_and_multiline_message_file(self):
        message = Path(self.temp.name) / "message.txt"
        message.write_text("/housing@feipi_bot 装修\n原始说明第二行 https://b23.tv/Audit")
        record = self.call("receive", "--message-file", str(message))
        self.assertEqual(record["next_skill"], "feipi-video-read-url")
        self.assertIn("原始说明第二行", (self.root / record["relative_file"]).read_text())


if __name__ == "__main__":
    unittest.main()
