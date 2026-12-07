#!/usr/bin/env python3
"""交付清单必须包含审核保留图片、图注与当前摘要，不能用文字成功代替整包。"""
import json,re,subprocess,sys,unittest
from pathlib import Path
from urllib.parse import unquote
from zipfile import ZipFile
from test_frame_review import RetentionTests
from test_housing import TEST_SKILLS_ROOT, TOOL
sys.path.insert(0,str(TOOL.parent))
import delivery_bundle

class DeliveryTests(RetentionTests):
 def test_inline_figure_preserves_summary_source_and_keeps_table_intact(self):
  summary="## 对比\n\n| 方案 | 说明 |\n| --- | --- |\n| A | 开放层架 |\n| B | 吊柜 |\n\n## 来源状态\n"
  rendered=delivery_bundle.illustrate(summary,[{"name":"配图.jpg","topic":"对比","evidence_quote":"开放层架"}],
                                      lambda row:row["name"])
  self.assertLess(rendered.index("| B |"),rendered.index("!["))
  self.assertLess(rendered.index("!["),rendered.index("## 来源状态"))
  self.assertEqual(delivery_bundle.FIGURES.sub("",rendered),summary)

 def test_bundle_only_delivers_images_bound_to_selected_points(self):
  record=self.capture();path=self.fixture_frames();review=self.frame_review(path);review['decisions'][1]['retain']=False
  (path.parent/'frame_review.json').write_text(json.dumps(review))
  draft,value=self.summary_draft(path)
  value['reviewed_artifact_ids']=['transcript','frame-002-observation','frame-003-observation']
  value['sections'][0]['items'] += [
   {'id':'palette','label':'柜体配色','category':'comparison','text':'画面标出了柜门浅、开放格深的对比。','detail':None,'evidence':['frame-002-observation:0001']},
   {'id':'aside','label':'做法不清','category':'uncertainty','text':'画面未说明柜门做法。','evidence':['frame-003-observation:0001']},
  ]
  value['highlights'].insert(0,'palette')
  draft.write_text(json.dumps(value))
  result=self.finish(record,path,draft)
  self.assertTrue(result['ok']);self.assertEqual(result['image_confirmation'],'pending_user')
  bundle=json.loads(Path(result['delivery_manifest_path']).read_text())
  self.assertEqual([m['kind'] for m in bundle['messages']],['text','photo','document','text'])
  self.assertIn('待确认 1 张图', bundle['reply_text'])
  self.assertIn('待确认 1 张图', self.call('receipt','--record',record['record_id'])['reply_text'])
  photo=bundle['messages'][1];self.assertEqual(photo['artifact_id'],'frame-002');self.assertIn('00:12',photo['caption']);self.assertIn('保留理由',photo['caption']);self.assertIn('柜门浅、开放格深',photo['caption'])
  self.assertIn('对应要点：画面标出',photo['caption'])
  doc=Path(bundle['messages'][2]['path']);self.assertTrue(doc.name.startswith('2026-10-24-'));self.assertEqual(doc.suffix,'.zip')
  self.assertIn('/housing 确认 '+bundle['attachment_review']['code'],bundle['messages'][3]['text'])
  self.assertNotIn(str(self.root),result['reply_text']);self.assertNotIn('记录ID',result['reply_text'])
  summary=Path(bundle['summary_attachment_path'])
  text=summary.read_text()
  self.assertLess(text.index('柜体配色'),text.index('!['))
  self.assertLess(text.index('!['),text.index('灯带散热'))
  for omitted in ('做法不清','采样','待核验','来源状态','先看重点'):
   self.assertNotIn(omitted,text)
  saved=self.root / '.local/housing' / record['record_id']
  self.assertEqual(len(list(saved.rglob('*.jpg'))),3)
  self.assertEqual(len(list((self.root/'40-Assets').rglob('*.jpg'))),1)
  with ZipFile(doc) as archive:
   self.assertEqual(archive.testzip(),None);self.assertEqual(archive.read(summary.name),summary.read_bytes())
   self.assertIn('![图 1',summary.read_text())
   embedded=re.findall(r'!\[[^\n]+?\]\(<([^>]+)>\)',summary.read_text())
   self.assertEqual([unquote(link) for link in embedded],['配图/'+Path(photo['path']).name])
   self.assertEqual(archive.read('配图/'+Path(photo['path']).name),(path.parent/'frame2.jpg').read_bytes())
   self.assertEqual(len(archive.namelist()),2)
  self.assertIn('![图 1',Path(result['file']).read_text())
  self.assertEqual(Path(photo['path']).read_bytes(),(path.parent/'frame2.jpg').read_bytes())
  refresh=self.call('illustrate','--record',record['record_id'])
  self.assertFalse(refresh['record_changed']);self.assertEqual(refresh['illustration_count'],1)
 def test_delivery_failure_does_not_reclassify_or_rebuild_saved_summary(self):
  record=self.capture();manifest=self.fixture();draft,_=self.summary_draft(manifest)
  blocker=manifest.parent/'delivery';blocker.write_text('blocked output directory')
  result=self.finish(record,manifest,draft,ok=False)
  self.assertFalse(result['ok']);self.assertTrue(result['summary_available']);self.assertEqual(result['next_action'],'repair_delivery')
  note=Path(result['file']).read_text();self.assertIn('灯带需要散热',note);self.assertNotIn('未导入本次草稿',note)
  self.assertEqual(json.loads((manifest.parent/'.housing-summary-state.json').read_text())['status'],'imported')
  blocker.unlink();result=self.finish(record,manifest,draft)
  self.assertTrue(result['ok']);self.assertEqual(result['attempts'],1)
 def test_delivery_rebuild_uses_current_note_not_failed_draft(self):
  record=self.capture();manifest=self.fixture();draft,_=self.summary_draft(manifest);self.finish(record,manifest,draft)
  (manifest.parent/'summary.md').write_text('后来失败的草稿，不能发送')
  out=Path(self.temp.name)/'redelivery';result=self.call('delivery','--record',record['record_id'],'--output-dir',str(out))
  text=Path(result['summary_attachment_path']).read_text();self.assertIn('灯带需要散热',text);self.assertNotIn('失败的草稿',text)

 def test_partial_retry_redisplays_saved_summary(self):
  record=self.capture();complete=self.fixture();first,_=self.summary_draft(complete)
  self.finish(record,complete,first)
  partial=self.fixture(status='partial');draft,value=self.summary_draft(partial)
  value['sections'][0]['items'][0]['text']='来源提到了检修口材料。'
  draft.write_text(json.dumps(value))
  result=self.finish(record,partial,draft)
  self.assertFalse(result['summary_updated'])
  shown=Path(result['summary_attachment_path']).read_text()
  self.assertIn('灯带需要散热',shown)
  self.assertNotIn('来源提到了检修口材料',shown)

 def test_generic_build_attempts_do_not_block_renovation_excerpt(self):
  record=self.capture();manifest=self.fixture()
  data=json.loads(manifest.read_text());data['metadata']['title']='厨房3个设计'
  manifest.write_text(json.dumps(data))
  draft,_=self.summary_draft(manifest)
  builder=Path(TEST_SKILLS_ROOT)/'feipi-video-read-url/scripts/summary_packet.py'
  for _ in range(2):
   trial=subprocess.run([sys.executable,str(builder),'build',str(manifest.parent),str(draft)],capture_output=True,text=True)
   self.assertIn('source_numbering_must_be_preserved',trial.stderr)
  result=self.finish(record,manifest,draft)
  self.assertEqual(result['attempts'],1)
  self.assertIn('灯带需要散热',result['reply_text'])

 def test_delivery_detects_modified_published_image(self):
  record=self.capture();path=self.fixture_frames();self.frame_review(path);self.enrich(record,path,summary=None)
  # 先添加有效摘要以便请求交付，修改图片后必须拒绝。
  note=self.call('receipt','--record',record['record_id']);file=Path(note['file']);file.write_text(file.read_text().replace('## 内容摘要\n\n待整理','## 内容摘要\n\n已保存的来源摘要'))
  image=next((self.root/'40-Assets').rglob('*配色对比.jpg'));image.write_bytes(b'tampered')
  result=self.call('delivery','--record',record['record_id'],'--output-dir',str(Path(self.temp.name)/'out'),ok=False)
  self.assertIn('配图已变化',result['error'])

if __name__=='__main__':
 suite=unittest.TestSuite(DeliveryTests(name) for name in DeliveryTests.__dict__ if name.startswith('test_'))
 result=unittest.TextTestRunner(verbosity=2).run(suite);sys.exit(not result.wasSuccessful())
