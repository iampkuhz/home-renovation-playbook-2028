import json
from pathlib import Path
import sys
import unittest

from test_nas_publish import NasPublishTests
from test_housing import TOOL

sys.path.insert(0, str(TOOL.parent))
import delivery_bundle
import mobile_review as review
import nas_publish as publisher


class MobileReviewTests(NasPublishTests):
    def set_up_review(self, images=True):
        note, picture = self.snapshot('1' * 24, approve=False)
        content = note.read_text().replace('起始摘要', '## 内容摘要\n\n### 布局\n\n柜体凹位适合放杯具。')
        if not images:
            content = content.replace('附件目录: "40-Assets/装修素材"\n', '')
            content = content.replace('![配图](<../../40-Assets/装修素材/图片-01.png>)\n', '')
        note.write_text(content)
        registry = self.root / '.local/housing/published' / (self.record + '.json')
        payload = json.loads(registry.read_text())
        payload['images'] = ([{**payload['images'][0], 'kind': 'image', 'artifact_id': 'img-1', 'anchor': {'index': 1}}] if images else [])
        publisher.write_json(registry, payload)
        return note, picture, review.current(self.root, note, content, self.record, 1000000)['revision']

    def test_intent_is_from_original_feedback_not_the_model(self):
        self.assertEqual(review.feedback_intent('把这张删掉，改完直接提交。'), ('把这张删掉', True))
        self.assertEqual(review.feedback_intent('可以提交'), ('', True))
        self.assertEqual(review.feedback_intent('这张删掉改完直接提交'), ('这张删掉', True))
        self.assertEqual(review.feedback_intent('删掉「封面」，改完直接提交'), ('删掉「封面」', True))
        for text in ['不要改完直接提交', '如果尺寸确认了，改完直接提交', '我没说「改完直接提交」',
                     '我没说改完直接提交', '这不代表改完直接提交', '你刚才说改完直接提交', '改完直接提交？', '这张还行']:
            self.assertEqual(review.feedback_intent(text), (text, False), text)

    def test_photo_reply_revises_only_current_draft_and_holds_until_approval(self):
        note, picture, original = self.set_up_review()
        request = {'revision': original, 'artifact_id': 'img-1', 'feedback': '这张去掉，改成凹位可放小电器'}
        plan = {'edits': [{'from':'柜体凹位适合放杯具。', 'to':'柜体凹位可放小电器。'}], 'drop':['img-1'], 'captions':[], 'unresolved':[]}
        proposed = review.handle(self.root, self.record, request)
        self.assertIn('"target_artifact": "img-1"', proposed['prompt'])
        changed = review.handle(self.root, self.record, request, plan, event='2' * 24)
        self.assertFalse(changed['approve'])
        self.assertIn('放杯具', note.read_text())
        self.assertTrue((self.root / picture).is_file())
        self.assertEqual(review.handle(self.root, self.record, request, plan, event='2' * 24)['revision'], changed['revision'])
        output = self.root.parent / 'review-preview'
        bundle = delivery_bundle.bundle(publisher.housing, self.root, self.record, output)
        self.assertEqual(bundle['attachment_review']['revision'], changed['revision'])
        self.assertEqual([item['kind'] for item in bundle['messages']], ['text', 'document', 'text'])
        self.assertIn('放小电器', Path(bundle['summary_attachment_path']).read_text())
        self.assertEqual(publisher.enqueue(self.root, self.state, self.record, '3'*24, 1000000, self.base)['status'], 'awaiting_approval')
        self.assertEqual(review.handle(self.root, self.record, {'revision': original, 'feedback': '可以提交'})['status'], 'stale')
        approved = review.handle(self.root, self.record, {'revision': changed['revision'], 'feedback': '可以提交'})
        self.assertEqual(approved['status'], 'approved')
        self.assertEqual(publisher.enqueue(self.root, self.state, self.record, '4'*24, 1000000, self.base, approved['revision'])['status'], 'queued')
        self.assertEqual(publisher.status(self.state, self.record, '4'*24)['status'], 'queued')
        commit = self.drain()
        self.assertEqual(commit['status'], 'pushed')
        self.assertEqual(publisher.status(self.state, self.record, '4'*24)['commit'], commit['commit'])
        paths = publisher.git(self.remote, 'diff', '--name-only', '-z', self.base, commit['commit']).rstrip('\0').split('\0')
        self.assertEqual(paths, [note.relative_to(self.root).as_posix()])
        self.assertIn('放小电器', note.read_text())
        current = review.current(self.root, note, note.read_text(), self.record, 1000000)
        self.assertEqual(current['revision'], changed['revision'])
        self.assertEqual(current['rows'], [])

    def test_text_summary_and_unresolved_edit_still_require_explicit_approval(self):
        note, _, revision = self.set_up_review(images=False)
        request = {'revision': revision, 'feedback': '改掉那一段，改完直接提交'}
        plan = {'edits':[], 'drop':[], 'captions':[], 'unresolved':['要改布局还是尺寸说明？']}
        result = review.handle(self.root, self.record, request, plan, event='8'*24)
        self.assertEqual(result['status'], 'clarify')
        self.assertIn('放杯具', note.read_text())
        self.assertEqual(publisher.enqueue(self.root, self.state, self.record, '9'*24, 1000000, self.base)['status'], 'awaiting_approval')
        self.assertEqual(self.drain()['status'], 'idle')


if __name__ == '__main__':
    suite = unittest.TestSuite(MobileReviewTests(name) for name in MobileReviewTests.__dict__ if name.startswith('test_'))
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
