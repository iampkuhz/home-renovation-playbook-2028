import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdtemp, mkdir, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { promisify } from 'node:util';
import { createHousingInbox } from '../scripts/openclaw-plugin/index.mjs';

const execute = promisify(execFile);
const ctx = { channelId: 'telegram', senderId: '123', conversationId: 'telegram:123', messageId: '20' };
const note = 'https://www.xiaohongshu.com/explore/0123456789abcdef01234567';
const video = 'https://www.bilibili.com/video/BV1fixture';

test('writes the raw input before acknowledging, and only then starts the model work', { timeout: 10000 }, async () => {
  const home = await mkdtemp(path.join(tmpdir(), 'housing-telegram-test-'));
  const libraryRoot = path.join(home, 'library');
  await mkdir(libraryRoot);
  const sent = [];
  const media = [];
  const commands = [];
  let notify;
  const bothSettled = new Promise(resolve => { notify = resolve; });
  const run = async (file, args, options) => {
    if (args.includes('extract')) {
      assert.match(sent[0].text, /已保存原话/);
      commands.push('extract');
      return { stdout: JSON.stringify({ next_action: 'capture_browser_page', status: 'blocked', reasons: ['login_required'],
        user_summary_request: '请保留这句原话' }) };
    }
    if (args.includes('agent')) {
      assert.match(sent[0].text, /稍后提取/);
      assert.ok(!args.includes('--deliver'));
      assert.match(args[args.indexOf('--session-key') + 1], /^agent:main:housing-/);
      assert.match(args[args.indexOf('--message') + 1], /整理要求.*请保留这句原话/);
      commands.push('agent');
      if (commands.length === 2) {
        const prompt = args[args.indexOf('--message') + 1];
        const directory = /^任务目录：(.+)$/m.exec(prompt)[1];
        await writeFile(path.join(directory, 'result.json'),
          JSON.stringify({ ok: true, summary_available: true, processing_status: '部分提取' }));
      }
      return { stdout: '{}' };
    }
    if (args.includes('delivery')) {
      const directory = args[args.indexOf('--output-dir') + 1];
      await mkdir(directory, { recursive: true });
      const file = path.join(directory, '摘要.md');
      await writeFile(file, '验收摘要\n');
      return { stdout: JSON.stringify({ messages: [
        { kind: 'text', text: '验收摘要' }, { kind: 'document', path: file },
      ] }) };
    }
    return execute(file, args, options);
  };
  const api = {
    pluginConfig: { libraryRoot, skillRoot: fileURLToPath(new URL('../', import.meta.url)), allowedSenderIds: ['123'] },
    logger: { info() {}, warn(message) { assert.fail(message); } },
    runtime: {
      config: { current: () => ({}) },
      channel: { outbound: { loadAdapter: async () => ({
        sendText: async options => {
          const month = path.join(libraryRoot, '00-Inbox', '2026-12');
          const names = await readdir(month);
          assert.equal(names.length, 2);
          for (const name of names) {
            const contents = await readFile(path.join(month, name), 'utf8');
            assert.ok(contents.includes('请保留这句原话'));
            assert.ok(contents.includes(note) && contents.includes(video));
          }
          assert.equal(options.to, '123');
          assert.equal(options.replyToId, '20');
          sent.push(options);
          if (sent.length === 3) notify();
          return { messageId: String(sent.length) };
        },
        sendMedia: async options => {
          assert.equal(options.to, '123');
          assert.equal(options.replyToId, '20');
          assert.equal(options.forceDocument, true);
          assert.equal(await readFile(options.mediaUrl, 'utf8'), '验收摘要\n');
          media.push(options);
          return { messageId: '101' };
        },
      }) } },
    },
  };
  const inbox = createHousingInbox(api, { run, home, gatewayEntry: 'fixture-openclaw' });
  try {
    inbox.start();
    assert.equal(await inbox.intake({ content: '/housing 装修 不收', isGroup: true }, ctx), undefined);
    assert.equal(await inbox.intake({ content: '/housing 装修 不收' }, { ...ctx, senderId: '456' }), undefined);
    const event = { content: '/housing@FixtureBot 装修 请保留这句原话 ' + note + ' ' + video,
      timestamp: Date.parse('2026-12-05T19:02:00+08:00') };
    assert.deepEqual(await inbox.intake(event, ctx), { handled: true });
    assert.equal(sent.length, 1);
    assert.deepEqual(await inbox.intake(event, ctx), { handled: true });
    await bothSettled;
    assert.deepEqual(commands, ['extract', 'agent', 'extract', 'agent']);
    assert.match(sent[1].text, /来源只提取到部分内容/);
    assert.equal(media.length, 1);
    const lookup = await inbox.intake({ content: '/housing 查找 请保留这句原话' }, { ...ctx, messageId: '21' });
    assert.equal(lookup.handled, true);
    assert.match(lookup.text, /找到 2 条/);
    assert.equal(sent.length, 3);
  } finally {
    await inbox.stop();
    await rm(home, { recursive: true, force: true });
  }
});

test('confirmation is scoped to the fully delivered preview and carries its revision', { timeout: 15000 }, async () => {
  const home = await mkdtemp(path.join(tmpdir(), 'housing-approval-test-'));
  const record = '0123456789abcdef';
  const revision = 'a'.repeat(64);
  const code = revision.slice(0, 12);
  const libraryRoot = path.join(home, 'library');
  const published = [];
  const sent = [];
  let notifyPhoto, releasePhoto, notifyLast;
  const photoStarted = new Promise(resolve => { notifyPhoto = resolve; });
  const holdPhoto = new Promise(resolve => { releasePhoto = resolve; });
  const previewSent = new Promise(resolve => { notifyLast = resolve; });
  const run = async (_file, args) => {
    if (args.includes('delivery')) {
      const directory = args[args.indexOf('--output-dir') + 1];
      await mkdir(directory, { recursive: true });
      const file = path.join(directory, 'picture.jpg');
      await writeFile(file, 'preview');
      return { stdout: JSON.stringify({ attachment_review: { record, revision, code }, messages: [
        { kind: 'text', text: '预览' }, { kind: 'photo', path: file, caption: '对应要点' },
        { kind: 'text', text: '确认 ' + code },
      ] }) };
    }
    if (args.includes('enqueue')) {
      published.push(args);
      return { stdout: '{"status":"queued"}' };
    }
    return { stdout: '{"status":"idle"}' };
  };
  const inbox = createHousingInbox({
    pluginConfig: { libraryRoot, allowedSenderIds: ['123', '456'] },
    logger: { info() {}, warn() {} },
    runtime: { config: { current: () => ({}) }, channel: { outbound: { loadAdapter: async () => ({
      sendText: async ({ text }) => {
        sent.push(text);
        if (text === '确认 ' + code) notifyLast();
      },
      sendMedia: async ({ text }) => {
        assert.equal(text, '对应要点');
        notifyPhoto();
        await holdPhoto;
      },
    }) } } },
  }, { run, home });
  try {
    inbox.start();
    const request = { content: '/housing 确认 ' + code };
    await inbox.intake({ content: '/housing 预览 ' + record }, ctx);
    await photoStarted;
    assert.match((await inbox.intake(request, { ...ctx, messageId: '21' })).text, /没有找到已完整送达/);
    assert.equal(published.length, 0);
    releasePhoto();
    await previewSent;
    const queue = path.join(libraryRoot, '.local', 'housing', 'telegram-queue');
    const [name] = await readdir(queue);
    for (let i = 0; i < 100; i++) {
      if (JSON.parse(await readFile(path.join(queue, name), 'utf8')).phase === 'done') break;
      await new Promise(resolve => setTimeout(resolve, 20));
    }
    assert.equal(published.length, 0);
    const otherChat = { ...ctx, senderId: '456', conversationId: 'telegram:456', messageId: '22' };
    assert.match((await inbox.intake(request, otherChat)).text, /没有找到已完整送达/);
    assert.equal(published.length, 0);
    assert.match((await inbox.intake(request, { ...ctx, messageId: '23' })).text, /已加入私有 NAS/);
    assert.equal(published.length, 1);
    assert.equal(published[0][published[0].indexOf('--approval') + 1], revision);
    assert.deepEqual(sent, ['预览', '确认 ' + code]);
  } finally {
    releasePhoto();
    await inbox.stop();
    await rm(home, { recursive: true, force: true });
  }
});

test('mobile replies apply text and voice to the intended preview, and only explicit approval publishes', { timeout: 28000 }, async () => {
  const home = await mkdtemp(path.join(tmpdir(), 'housing-mobile-test-'));
  const libraryRoot = path.join(home, 'library');
  const record = '0123456789abcdef';
  const month = path.join(libraryRoot, '00-Inbox', '2026-12');
  const registry = path.join(libraryRoot, '.local', 'housing', 'published');
  const photos = path.join(libraryRoot, '40-Assets', 'fixture');
  const media = path.join(home, '.openclaw', 'media', 'inbound');
  await Promise.all([month, registry, photos, media].map(dir => mkdir(dir, { recursive: true })));
  const file = path.join(month, '样例.md');
  const audio = path.join(media, 'reply.ogg');
  const image = '图片-01.png';
  const bytes = 'fixture-picture';
  const { createHash } = await import('node:crypto');
  await writeFile(path.join(photos, image), bytes);
  await writeFile(audio, 'fixture-voice');
  await writeFile(path.join(registry, record + '.json'), JSON.stringify({
    folder: '40-Assets/fixture', images: [{ artifact_id: 'img-1', name: image, kind: 'image', anchor: { index: 1 } }],
    files: { [image]: createHash('sha256').update(bytes).digest('hex') },
  }));
  await writeFile(file, '---\n记录ID: "' + record + '"\n附件目录: "40-Assets/fixture"\n采集日期: "2026-12-06"\n主题: "样例"\n---\n# 样例\n\n## 内容摘要\n\n### 柜体\n\n凹位适合放杯具。\n');
  const deliveries = [];
  const approvals = [];
  const prompts = [];
  let transcriptions = 0;
  async function waitFor(check) {
    for (let i = 0; i < 200; i++) {
      const found = check();
      if (found) { await new Promise(resolve => setTimeout(resolve, 80)); return found; }
      await new Promise(resolve => setTimeout(resolve, 90));
    }
    throw new Error('did not receive the expected message: ' + JSON.stringify(deliveries));
  }
  function sent(options, kind) {
    const id = String(deliveries.length + 1001);
    deliveries.push({ id, kind, text: options.text, replyToId: options.replyToId });
    return { messageId: id };
  }
  const inbox = createHousingInbox({
    pluginConfig: { libraryRoot, skillRoot: fileURLToPath(new URL('../', import.meta.url)), allowedSenderIds: ['123','456'] },
    logger: { info() {}, warn() {} },
    runtime: {
      config: { current: () => ({}) },
      channel: { outbound: { loadAdapter: async () => ({ sendText: async o => sent(o, 'text'), sendMedia: async o => sent(o, 'photo') }) } },
      mediaUnderstanding: { runFile: async ({ filePath, capability, scopeContext }) => {
        assert.equal(await readFile(filePath, 'utf8'), 'fixture-voice');
        assert.equal(capability, 'audio');
        assert.equal(scopeContext.chatType, 'direct');
        transcriptions++;
        return { text: '正文改成凹位可放小电器，改完直接提交。' };
      } },
      llm: { complete: async ({ messages }) => {
        prompts.push(messages[0].content);
        const plan = prompts.length === 1 ?
          { edits: [], drop: [], captions: [{ id:'img-1', text:'柜体凹位和台面的位置' }], unresolved: [] } :
          { edits: [{ from:'凹位适合放杯具。', to:'凹位可放小电器。' }], drop: [], captions: [], unresolved: [] };
        return { text: JSON.stringify(plan) };
      } },
    },
  }, { home, run: async (command, args, options) => {
    if (args.includes('enqueue')) {
      approvals.push(args);
      return { stdout: '{"status":"queued"}' };
    }
    if (args.includes('status')) return { stdout: '{"status":"pushed","commit":"1234567890abcdef1234567890abcdef12345678"}' };
    if (args.includes('drain')) return { stdout: '{"status":"idle"}' };
    return execute(command, args, options);
  } });
  try {
    inbox.start();
    const create = { ...ctx, messageId: '301' };
    await inbox.intake({ content: '/housing 预览 ' + record }, create);
    await waitFor(() => deliveries.find(item => item.text?.includes('桌面端')));
    const photo = deliveries.find(item => item.text?.includes('图 1'));
    assert.ok(photo);
    const wrong = { ...ctx, senderId: '456', conversationId: 'telegram:456', messageId: '302', replyToId: photo.id };
    assert.equal(await inbox.intake({ content: '可以提交' }, wrong), undefined);
    const textReply = { ...ctx, messageId: '303', replyToId: photo.id };
    assert.equal((await inbox.intake({ content: '把这张的说明改成柜体凹位和台面的位置' }, textReply)).handled, true);
    const revised = await waitFor(() => deliveries.find(item => item.replyToId === '303' && item.text?.includes('下面是新版')));
    await waitFor(() => deliveries.find(item => item.replyToId === '303' && item.text?.includes('桌面端')));
    assert.match(prompts[0], /"target_artifact": "img-1"/);
    assert.ok(deliveries.some(item => item.replyToId === '303' && item.text?.includes('说明：柜体凹位和台面的位置')));
    assert.equal(approvals.length, 0);
    assert.equal(transcriptions, 0);
    const voice = { ...ctx, messageId: '304', replyToId: revised.id };
    inbox.observe({ senderId: '123', messageId: '304', media: [{ kind: 'audio', path: audio, contentType: 'audio/ogg' }] }, voice);
    assert.equal((await inbox.intake({ content: '<media:audio>' }, voice)).handled, true);
    const done = await waitFor(() => deliveries.find(item => item.text?.includes('已提交到私有 NAS Git')));
    assert.equal(done.replyToId, '304');
    assert.ok(done.text.includes('1234567890'));
    assert.equal(transcriptions, 1);
    assert.equal(approvals.length, 1);
    assert.match(prompts[1], /凹位可放小电器/);
    assert.ok(!prompts[1].includes('直接提交。'));
    assert.match(approvals[0][approvals[0].indexOf('--approval') + 1], /^[a-f0-9]{64}$/);
  } finally {
    await inbox.stop();
    await rm(home, { recursive: true, force: true });
  }
});

test('reports an extractor usage error before invoking the summarizer', { timeout: 10000 }, async () => {
  const home = await mkdtemp(path.join(tmpdir(), 'housing-extraction-error-'));
  const libraryRoot = path.join(home, 'library');
  const record = '0123456789abcdef';
  let resolveFailure;
  const failed = new Promise(resolve => { resolveFailure = resolve; });
  const warnings = [];
  let summaryCalls = 0;
  const inbox = createHousingInbox({
    pluginConfig: { libraryRoot, allowedSenderIds: ['123'] },
    logger: { info() {}, warn(message) { warnings.push(message); } },
    runtime: { config: { current: () => ({}) }, channel: { outbound: { loadAdapter: async () => ({
      sendText: async ({ text }) => {
        if (text.includes('参数不兼容')) resolveFailure(text);
        return { messageId: '200' };
      },
    }) } } },
  }, { home, run: async (_file, args) => {
    if (args.includes('receive')) return { stdout: JSON.stringify({ record_id: record,
      relative_file: '00-Inbox/2026-12/样例.md', extraction_required: true }) };
    if (args.includes('extract')) throw Object.assign(new Error('child exited'), { code: 2,
      stdout: '{"mode":"extraction_failed","failure_code":"extractor_argument_error","extraction_exit_code":2}',
      stderr: 'unrecognized arguments: --example; do not send raw command' });
    if (args.includes('agent')) summaryCalls++;
    return { stdout: '{"status":"idle"}' };
  } });
  try {
    inbox.start();
    assert.equal((await inbox.intake({ content: '/housing ' + video }, { ...ctx, messageId: '501' })).handled, true);
    const text = await failed;
    assert.match(text, /尚未读取链接/);
    assert.doesNotMatch(text, /raw command|--example/);
    assert.equal(summaryCalls, 0);
    assert.ok(warnings.some(message => message.includes('code=extractor_argument_error exit=2')));
  } finally {
    await inbox.stop();
    await rm(home, { recursive: true, force: true });
  }
});
