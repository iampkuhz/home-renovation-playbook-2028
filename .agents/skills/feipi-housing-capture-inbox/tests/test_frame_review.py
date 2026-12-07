#!/usr/bin/env python3
"""复核门槛验证真实导入、迁移预检与当前证据检索。"""
import copy
import json
from pathlib import Path
import shutil
import sys
import unittest
from test_housing import HousingTests, TOOL

sys.path.insert(0, str(TOOL.parent))
import housing_tool as h
import frame_review as review
import migrate_layout

class RetentionTests(HousingTests):
    # 复用测试夹具，不重复执行父类用例。
    def fixture_frames(self):
        path = self.fixture()
        value = json.loads(path.read_text())
        for i, second in enumerate([0,12,24],1):
            name=f'frame{i}.jpg';(path.parent/name).write_bytes(f'frame{i}'.encode())
            value['artifacts'].append({'id':f'frame-{i:03d}','kind':'frame','path':name,
                'anchor':{'type':'time','seconds':second},'read_status':'read'})
        path.write_text(json.dumps(value)); return path

    def test_small_batch_requires_review_before_writes(self):
        record=self.capture();path=self.fixture_frames();before=self.snapshot()
        self.assertIn('逐张',self.enrich(record,path,summary=None,ok=False)['error'])
        self.assertEqual(before,self.snapshot())

    def test_invalid_reviews_rejected(self):
        record=self.capture();path=self.fixture_frames();good=self.frame_review(path)
        mutations=[
            ('缺一帧',lambda x:x['decisions'].pop()),
            ('过期',lambda x:x.update(source_digest='old')),
            ('泛化',lambda x:x['decisions'][0].update(reason='内容核验')),
            ('跨帧',lambda x:x['decisions'][0]['evidence'].update(artifact_id='frame-003-observation')),
            ('虚构引用',lambda x:x['decisions'][0]['evidence'].update(quote='没有读到的尺寸')),
            ('口播无疑点',lambda x:x['decisions'][0].update(purpose='subtitle_verification')),
        ]
        for label, mutate in mutations:
            with self.subTest(label=label):
                bad=copy.deepcopy(good);mutate(bad)
                (path.parent/'frame_review.json').write_text(json.dumps(bad));before=self.snapshot()
                self.enrich(record,path,summary=None,ok=False);self.assertEqual(before,self.snapshot())

    def test_unread_and_changed_evidence_rejected(self):
        path=self.fixture_frames();good=self.frame_review(path);m,entries=h.validate_manifest(path)
        changed=copy.deepcopy(entries);changed[2][0]['read_status']='pending'
        good['source_digest']=review.fingerprint(m,changed)
        with self.assertRaisesRegex(ValueError,'未实际读取'):review.validate(m,changed,good)
        good['source_digest']=review.fingerprint(m,entries)
        changed[-1]=(changed[-1][0],b'{"text":"changed"}')
        with self.assertRaisesRegex(ValueError,'来源已改变'):review.validate(m,changed,good)

    def test_explicit_drop_leaves_only_opening(self):
        record=self.capture();path=self.fixture_frames();self.frame_review(path,keep=False)
        result=self.enrich(record,path,summary=None)
        self.assertEqual(len(list((self.root/'40-Assets').rglob('*.jpg'))),1)
        self.assertTrue((self.root/result['asset_dir']/'frame_review.json').exists())
        self.assertEqual(result['summary_review'],'not_requested')

    def test_current_search_does_not_resurface_old_observation(self):
        record=self.capture();path=self.fixture_frames();self.frame_review(path,keep=False)
        result=self.enrich(record,path,summary=None)
        self.assertEqual(self.call('search','--query','开放格深')['count'],0)
        self.assertEqual(self.call('search','--query','检修口')['count'],1)

    def test_history_missing_review_has_zero_writes(self):
        record=self.capture();path=self.fixture_frames();self.frame_review(path)
        result=self.enrich(record,path,summary=None);identity=record['record_id']
        source=self.root/'.local/housing'/identity;target=self.root/'40-Assets'/('housing-'+identity)
        shutil.move(source,target)
        note=Path(result['file']);note.write_text(note.read_text().replace('.local/housing/'+identity,'40-Assets/housing-'+identity))
        before=self.snapshot()
        with self.assertRaisesRegex(ValueError,'逐张'):migrate_layout.migrate(self.root,{},apply=True)
        self.assertEqual(before,self.snapshot())

if __name__=='__main__':
    suite=unittest.TestSuite(RetentionTests(name) for name in RetentionTests.__dict__ if name.startswith('test_'))
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(not result.wasSuccessful())
