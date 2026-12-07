import { execFile } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { copyFile, mkdir, readFile, readdir, realpath, rename, stat, writeFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import path from 'node:path';
import { promisify } from 'node:util';

const execute = promisify(execFile);
const commandPattern = /^\/housing(?:@\w+)?(?:\s|$)/i;
const confirmPattern = /^\/housing(?:@\w+)?\s+确认\s+([a-f0-9]{12})\s*$/i;
const previewPattern = /^\/housing(?:@\w+)?\s+预览\s+([a-f0-9]{16,64})\s*$/i;
const displayFile = file => '`' + String(file).replaceAll('`', '') + '`';
const scopedKey = (account, chat, id) => createHash('sha256').update(JSON.stringify([account, chat, id])).digest('hex').slice(0, 24);
const messageId = value => {
  const id = String(value ?? '').split(':').at(-1);
  return /^\d+$/.test(id) ? id : null;
};

function hostTranscript(body) {
  const match = /^\[Audio transcript \(machine-generated, untrusted\)\]: ("(?:[^"\\]|\\.)*")\s*$/m.exec(body ?? '');
  return match ? JSON.parse(match[1]).trim() : '';
}

async function readJson(file) {
  return JSON.parse(await readFile(file, 'utf8'));
}

async function saveJson(file, value) {
  const temporary = file + '.' + randomUUID() + '.tmp';
  await writeFile(temporary, JSON.stringify(value) + '\n', { mode: 0o600 });
  await rename(temporary, file);
}

function compactText(result) {
  switch (result.mode) {
    case 'search': {
      const rows = result.items.map(item => '• ' + item.title + '\n  ' + displayFile(item.file));
      return rows.length ? '找到 ' + result.count + ' 条收件。\n\n' + rows.join('\n') : '没有找到匹配的收件。';
    }
    case 'review':
      return [result.month + ' 收件 ' + result.count + ' 条。',
        ...result.items.slice(0, 8).map(item => '• ' + item.topic + '（' + item.processing_status + '）'),
        ...(result.count > 8 ? ['以上列出前 8 条。'] : [])].join('\n');
    default:
      return '已保存原话。' + (result.relative_file ? '\n' + displayFile(result.relative_file) : '') +
        (result.url && !result.next_skill ? '\n已保存链接，暂未适配自动提取。' : '');
  }
}

export function createHousingInbox(api, { run = execute, home = homedir(), gatewayEntry = process.argv[1] } = {}) {
  const { libraryRoot, allowedSenderIds } = api.pluginConfig;
  const stateRoot = process.env.OPENCLAW_STATE_DIR || path.join(home, '.openclaw');
  const skillRoot = api.pluginConfig.skillRoot || path.join(stateRoot, 'skills', 'feipi-housing-capture-inbox');
  const script = path.join(skillRoot, 'scripts', 'housing_tool.py');
  const publisher = path.join(skillRoot, 'scripts', 'nas_publish.py');
  const reviewer = path.join(skillRoot, 'scripts', 'mobile_review.py');
  const allowed = new Set(allowedSenderIds);
  const queue = path.join(libraryRoot, '.local', 'housing', 'telegram-queue');
  const tasks = path.join(stateRoot, 'workspace', 'tasks', 'housing', 'telegram');
  const replies = path.join(libraryRoot, '.local', 'housing', 'telegram-replies');
  const claiming = new Set();
  const voices = new Map();
  let timer, worker, syncTimer, syncWorker, controller;

  async function publish(args, timeout, signal) {
    const { stdout } = await run('python3', [publisher, '--repo-root', libraryRoot, ...args],
      { timeout, signal, maxBuffer: 64 * 1024 });
    return JSON.parse(stdout);
  }

  async function enqueueUpdates(job, signal) {
    for (const record of job.syncRecords ?? job.jobs.map(item => item.id)) {
      if (!job.approvals?.some(review => review.record === record)) {
        await publish(['enqueue', '--record', record, '--event', job.key], 12000, signal);
      }
    }
    job.syncStaged = true;
  }

  async function reviewJob(job, directory, signal) {
    const review = job.feedback;
    const requestPath = path.join(directory, 'feedback.json');
    const planPath = path.join(directory, 'edits.json');
    await mkdir(directory, { recursive: true, mode: 0o700 });
    let request;
    try { request = await readJson(requestPath); } catch (error) {
      if (error.code !== 'ENOENT') throw error;
      let text = review.text;
      if (!text && review.audio) {
        try {
          const result = await api.runtime.mediaUnderstanding.runFile({
            cfg: api.runtime.config.current(), capability: 'audio', filePath: review.audio, mime: review.mime,
            scopeContext: { channel: 'telegram', chatType: 'direct' },
            timeoutMs: 180000,
          });
          text = result.text?.trim();
        } catch {}
      }
      if (!text) return [{ kind: 'text', text: '这条语音没有转成可读文字。请回复同一条预览重发语音或改用文字。' }];
      request = { feedback: text, source: review.source, revision: review.revision, artifact_id: review.artifact };
      await saveJson(requestPath, request);
    }
    async function call(extra = []) {
      const { stdout } = await run('python3', [reviewer, '--repo-root', libraryRoot, '--record', review.record,
        '--request', requestPath, '--event', job.key, ...extra], { signal, timeout: 120000, maxBuffer: 2 * 1024 * 1024 });
      return JSON.parse(stdout);
    }
    let result = await call();
    if (result.status === 'plan') {
      try {
        await readFile(planPath);
      } catch (error) {
        if (error.code !== 'ENOENT') throw error;
        const { text } = await api.runtime.llm.complete({
          messages: [{ role: 'user', content: result.prompt }],
          purpose: 'housing.mobile-review', maxTokens: 3200, reasoning: 'off',
          signal: AbortSignal.any([signal, AbortSignal.timeout(110000)]),
        });
        const json = text.trim().replace(/^```(?:json)?\s*|\s*```$/gi, '');
        try {
          await saveJson(planPath, JSON.parse(json));
        } catch (problem) {
          if (!(problem instanceof SyntaxError)) throw problem;
          return [{ kind: 'text', text: '这次没有得到可核对的修订。请回复同一预览，简短说出要改的文字或图片。' }];
        }
      }
      result = await call(['--plan', planPath]);
    }
    if (result.status === 'approved') {
      job.commit = { record: review.record, revision: result.revision };
      return [];
    }
    if (result.status === 'clarify') return [{ kind: 'text', text: result.question }];
    if (result.status === 'edited' || result.status === 'stale') {
      const items = await deliveryMessages(job, { id: review.record }, directory, signal);
      if (!items.length || job.approvals?.at(-1)?.revision !== result.revision) {
        return [{ kind: 'text', text: '当前修订尚未生成完整预览。请稍后回复原预览重试。' }];
      }
      if (result.status === 'edited') {
        items[0].text = (result.approve ? '按你的意见已修订，这一版送达后将提交。' : '已按你的意见修订，下面是新版。') +
          '\n\n' + items[0].text;
        if (result.approve) job.commit = { record: review.record, revision: result.revision };
      } else {
        items[0].text = '你回复的是旧预览，下面是当前版本。\n\n' + items[0].text;
      }
      return items;
    }
    return [{ kind: 'text', text: result.reason || '这次未能应用修改，请回复同一条预览重试。' }];
  }

  async function python(args, timeout = 12000, signal) {
    try {
      const { stdout } = await run('python3', [script, '--repo-root', libraryRoot, ...args],
        { timeout, signal, maxBuffer: 2 * 1024 * 1024 });
      return JSON.parse(stdout);
    } catch (error) {
      for (const stream of [error.stdout, error.stderr]) {
        if (!stream) continue;
        let value;
        try { value = JSON.parse(stream); } catch { continue; }
        if (value?.manifest_path || value?.mode === 'extraction_failed' || typeof value?.error === 'string') return value;
      }
      throw error;
    }
  }

  async function send(job, item, folder, signal) {
    const adapter = await api.runtime.channel.outbound.loadAdapter('telegram');
    const options = { cfg: api.runtime.config.current(), to: job.chat, accountId: job.account,
      replyToId: job.message, replyToMode: 'all',
      abortSignal: AbortSignal.any([signal, AbortSignal.timeout(item.kind === 'text' ? 8000 : 30000)]) };
    if (item.kind === 'text') return adapter.sendText({ ...options, text: item.text });
    const localRoot = await realpath(folder);
    const localFile = path.isAbsolute(item.path) ? await realpath(item.path) : '';
    if (!localFile || path.relative(localRoot, localFile).startsWith('..')) {
      throw new Error('housing delivery file is outside the task directory');
    }
    return adapter.sendMedia({ ...options, text: item.caption || '', mediaUrl: localFile,
      mediaLocalRoots: [localRoot], forceDocument: item.kind === 'document' });
  }

  async function confirmPreview(code, chat, account) {
    const names = await readdir(queue).catch(error => {
      if (error.code === 'ENOENT') return [];
      throw error;
    });
    for (const name of names) {
      if (!/^[a-f0-9]{24}\.json$/.test(name)) continue;
      const job = await readJson(path.join(queue, name));
      const delivered = job.phase === 'sync' || job.phase === 'done' ||
        (job.phase === 'deliver' && job.delivered === job.outbound.flat().length);
      if (job.chat !== chat || job.account !== account || !delivered) continue;
      const review = job.approvals?.find(item => item.code === code);
      if (!review) continue;
      const event = createHash('sha256').update(JSON.stringify([account, chat, review.revision])).digest('hex').slice(0, 24);
      try {
        const result = await publish(['enqueue', '--record', review.record, '--event', event,
          '--approval', review.revision], 24000, AbortSignal.timeout(24500));
        if (result.status === 'stale_review') return '笔记或附件已有新版本。请发送 /housing 预览 ' + review.record + '，查看后用新确认码。';
        if (result.status === 'queued_or_done') return '这版已确认，正在同步或已同步到私有 NAS。';
        if (result.status === 'queued') return '已确认这一版，已加入私有 NAS 同步队列。';
        return '这一版暂未加入同步队列，请稍后重试确认。';
      } catch {
        return '暂未能准备私有 NAS 同步，请稍后重试同一确认码。';
      }
    }
    return '没有找到已完整送达且对应此确认码的预览。请等图片发完，再使用预览末尾的确认命令。';
  }

  async function intake(event, ctx) {
    const content = String(event.content ?? '').trimStart();
    const body = String(event.body ?? '').trimStart();
    const raw = commandPattern.test(content) ? content : body;
    if (ctx.channelId !== 'telegram' || event.isGroup) return;

    const sender = String(ctx.senderId ?? event.senderId ?? '').replace(/^telegram:/, '');
    const chat = String(ctx.conversationId ?? '').replace(/^telegram:/, '');
    const message = messageId(ctx.messageId ?? event.messageId);
    if (!allowed.has(sender) || sender !== chat || !message) return;

    const account = ctx.accountId ?? 'default';
    const key = scopedKey(account, chat, message);
    const file = path.join(queue, key + '.json');
    if (claiming.has(key)) return { handled: true };
    claiming.add(key);
    let queued = false;
    let stage = 'load';
    try {
      if (!commandPattern.test(raw)) {
        const target = messageId(ctx.replyToId ?? event.replyToId ?? ctx.replyToIdFull ?? event.replyToIdFull);
        if (!target) return;
        const anchor = await readJson(path.join(replies, scopedKey(account, chat, target) + '.json')).catch(error => {
          if (error.code === 'ENOENT') return null;
          throw error;
        });
        if (!anchor) return;
        const previewJob = await readJson(path.join(queue, anchor.key + '.json'));
        if (previewJob.account !== account || previewJob.chat !== chat || previewJob.delivered <= anchor.last) {
          return { handled: true, text: '这版还在发送，请等预览发完再回复。' };
        }
        try {
          if (await readJson(file)) return { handled: true };
        } catch (error) {
          if (error.code !== 'ENOENT') throw error;
        }
        const transcript = hostTranscript(event.body);
        const media = voices.get(key);
        voices.delete(key);
        const feedback = { record: anchor.record, revision: anchor.revision, artifact: anchor.artifact,
          text: transcript || (media ? '' : content.trim()), source: transcript || media ? 'voice' : 'text' };
        if (!transcript && media?.path) {
          const filePath = await realpath(media.path);
          const mediaRoot = await realpath(path.join(stateRoot, 'media', 'inbound'));
          const local = path.relative(mediaRoot, filePath);
          const info = await stat(filePath);
          if (local && !local.startsWith('..') && !path.isAbsolute(local) && info.isFile() && info.size <= 20 * 1024 * 1024) {
            const directory = path.join(tasks, key);
            await mkdir(directory, { recursive: true, mode: 0o700 });
            const audio = path.join(directory, 'feedback' + path.extname(filePath));
            await copyFile(filePath, audio);
            feedback.audio = audio;
            feedback.mime = media.contentType;
          }
        }
        await mkdir(queue, { recursive: true, mode: 0o700 });
        await saveJson(file, { key, chat, account, message, feedback, phase: 'revise', delivered: 0, jobs: [], syncRecords: [] });
        return { handled: true, text: '收到，正在处理你回复的这篇笔记。' };
      }
      const confirmation = raw.match(confirmPattern);
      if (confirmation) return { handled: true, text: await confirmPreview(confirmation[1].toLowerCase(), chat, account) };
      if (/^\/housing(?:@\w+)?\s+(确认|预览)(?:\s|$)/i.test(raw) && !previewPattern.test(raw)) {
        return { handled: true, text: '确认用 /housing 确认 <预览码>。查看已有摘要用 /housing 预览 <记录ID>。' };
      }
      try {
        if (await readJson(file)) return { handled: true };
      } catch (error) {
        if (error.code !== 'ENOENT') throw error;
      }
      const preview = raw.match(previewPattern);
      if (preview) {
        await mkdir(queue, { recursive: true, mode: 0o700 });
        await saveJson(file, { key, chat, account, message, phase: 'extract', delivered: 0,
          jobs: [{ id: preview[1].toLowerCase() }], syncRecords: [], previewOnly: true });
        return { handled: true, text: '正在重新生成这一条的图片预览。' };
      }
      const args = ['receive', '--message', raw.replace(/^\/housing/i, '/housing')];
      if (Number.isFinite(event.timestamp)) {
        const sent = new Date(event.timestamp < 1e12 ? event.timestamp * 1000 : event.timestamp);
        const day = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Hong_Kong' }).format(sent);
        args.push('--date', day);
      }
      stage = 'receive';
      const first = await python(args);
      if (first.error) return { handled: true, text: first.error };

      const receipts = [first];
      for (const url of first.extra_urls || []) {
        const receipt = await python([...args, '--source-url', url]);
        if (receipt.error) {
          receipts.push({ relative_file: null, error: receipt.error });
        } else {
          receipts.push(receipt);
        }
      }

      const jobs = receipts.filter(item => item.extraction_required || item.mode === 'retry' && item.next_skill)
        .map(({ record_id, relative_file }) => ({ id: record_id, file: relative_file }));
      const syncRecords = [...new Set(receipts.filter(item => item.record_id && (item.mode !== 'retry' || item.next_skill))
        .map(item => item.record_id))];
      if (syncRecords.some(id => !/^[a-f0-9]{16,64}$/.test(id))) throw new Error('invalid housing record id');
      const initialText = receipts.map(item => item.error ? '另一个链接未能收件，请重试。' : compactText(item)).join('\n\n');
      if (!jobs.length && !syncRecords.length) {
        if (first.mode === 'retry') return { handled: true, text: '原收件已保留，链接暂未适配自动提取。' };
        return { handled: true, text: initialText };
      }

      const files = [...new Set(receipts.map(item => item.relative_file).filter(Boolean))].map(displayFile);
      const skipped = receipts.filter(item => item.error).length;
      const status = first.mode === 'retry' ? '已接收重新提取请求。' : '已保存原话。';
      const text = jobs.length ? [status, ...files, '稍后提取并整理，完成后在这里回复。',
        ...(skipped ? ['另有 ' + skipped + ' 条链接未能收件。'] : [])].join('\n') : initialText;
      const job = { key, chat, account, message, jobs, syncRecords, receipt: text, phase: 'receipt', delivered: 0 };
      stage = 'queue';
      await mkdir(queue, { recursive: true, mode: 0o700 });
      await saveJson(file, job);
      queued = true;
      stage = 'receipt';
      await send(job, { kind: 'text', text }, tasks, AbortSignal.timeout(8000));
      await saveJson(file, { ...job, phase: jobs.length ? 'extract' : 'sync' });
      api.logger.info('housing receipt saved and delivered; queued extraction records=' + jobs.length);
      return { handled: true };
    } catch (error) {
      const code = error.code ?? error.name;
      api.logger.warn('housing Telegram intake failed at ' + stage + ' (' + code + ')');
      return queued ? { handled: true } : { handled: true, text: '收件处理未完成，请用 /housing 查找核对后再试。' };
    } finally {
      claiming.delete(key);
    }
  }

  async function deliveryMessages(job, record, directory, signal) {
    const delivery = await python(['delivery', '--record', record.id, '--output-dir', path.join(directory, 'telegram')], 120000, signal);
    if (delivery.messages?.length) {
      if (delivery.attachment_review?.record === record.id) {
        job.approvals ||= [];
        job.approvals = job.approvals.filter(item => item.record !== record.id);
        job.approvals.push(delivery.attachment_review);
        for (const item of delivery.messages) item.review = delivery.attachment_review;
      }
      return delivery.messages;
    }
    return [];
  }

  async function processRecord(job, record, folder, signal) {
    const directory = path.join(folder, record.id);
    await mkdir(directory, { recursive: true, mode: 0o700 });
    const initialOutput = path.join(directory, 'initial');
    let stage = job.previewOnly ? 'delivery' : 'extract';
    let savedFile = record.file;
    try {
      if (job.previewOnly) {
        const items = await deliveryMessages(job, record, directory, signal);
        return items.length ? items : [{ kind: 'text', text: '这条记录目前没有可用的摘要预览。' }];
      }
      const extraction = await python(['extract', '--record', record.id, '--output-dir', initialOutput], 910000, signal);
      if (extraction.mode === 'extraction_failed' || extraction.error) {
        const reason = extraction.mode === 'extraction_failed' ? extraction.failure_code : 'extractor_request_rejected';
        api.logger.warn('housing extraction stopped record=' + record.id + ' code=' + reason +
          ' exit=' + (extraction.extraction_exit_code ?? 'unknown'));
        const detail = reason === 'extractor_argument_error' ? '本机提取程序的参数不兼容，尚未读取链接。'
          : '来源提取没有生成可用于整理的结果。';
        return [{ kind: 'text', text: '原话已保存。' + detail + '\n' + displayFile(record.file) }];
      }
      if (extraction.next_action === 'enrich_status_without_summary') {
        stage = 'archive_extraction';
        await python(['enrich', '--record', record.id, '--manifest', extraction.manifest_path], 12000, signal);
        return [{ kind: 'text', text: '原话已保存。本次来源提取未取得可整理的内容。\n' + displayFile(record.file) }];
      }

      const summaryReceipt = path.join(directory, 'result.json');
      stage = 'summarize';
      const { user_summary_request: userRequest, ...evidenceReceipt } = extraction;
      const prompt = [
        '继续一条已确认写入的装修收件。使用已安装 feipi-housing-capture-inbox 的自动提取与补全流程。',
        '原话和链接已保存，禁止再次执行 receive。只处理指定记录，遵循该技能的证据与写入边界。',
        '资料库：' + libraryRoot, '记录ID：' + record.id, '任务目录：' + directory,
        '用户在 Telegram 原消息里给出的整理要求（决定正文、重点、关键词和配图的范围）：' + JSON.stringify(userRequest || ''),
        '读该技能的 references/renovation-summary.md 后再写装修稿。用 highlights 选本条笔记特有的做法、取舍和技巧。用户指定范围时只选范围内的细节。审计和采样信息留在提取文件里。配图须由对应要点引用该图的实际观察或 OCR。',
        '交付前对照用户原话逐条删去离题、重复或无法从来源确定的句子。作者给的行动和条件可以保留，省去未证实的地区、政策概括和对缺失信息的说明。',
        '首次提取的机器回执：' + JSON.stringify(evidenceReceipt),
        '有 manifest 时复用这次提取，只有回执要求浏览器取证、补帧等才继续相应分支。',
        '写好编号草稿后只调用 finalize，由它构建和保存摘要。把该命令的 JSON stdout 原样写入 ' + summaryReceipt + '。',
        '本轮无法构建摘要时保存真实提取状态，并在最终回复中简述已取得和缺失的内容。',
        '后台会依据实际入库结果向原会话投递，请只在本次运行返回结果，不调用任何消息发送工具。',
      ].join('\n');
      await run(process.execPath, [gatewayEntry, 'agent', '--session-key',
        'agent:main:housing-' + job.key + '-' + record.id, '--message', prompt, '--thinking', 'off',
        '--timeout', '780', '--json'], { timeout: 810000, signal, maxBuffer: 2 * 1024 * 1024 });

      let receipt;
      try { receipt = await readJson(summaryReceipt); } catch (error) {
        if (error.code !== 'ENOENT') throw error;
      }
      savedFile = receipt?.relative_file ?? savedFile;
      if (receipt?.ok && receipt.summary_available) {
        stage = 'delivery';
        const messages = await deliveryMessages(job, record, directory, signal);
        if (messages.length) {
          if (receipt.summary_updated === false) {
            messages[0].text += '\n本次提取不完整，这里展示上次保存的摘要。';
          } else if (receipt.processing_status === '部分提取') {
            messages[0].text += '\n来源只提取到部分内容。';
          }
          return messages;
        }
      }
      const current = await python(['receipt', '--record', record.id], 12000, signal);
      return [{ kind: 'text', text: '原话已保存。本轮未生成可交付的新摘要。\n当前记录：' +
        (current.processing_status || '待处理') + '。\n' + displayFile(current.relative_file ?? savedFile) }];
    } catch (error) {
      signal.throwIfAborted();
      api.logger.warn('housing processing failed record=' + record.id + ' stage=' + stage +
        ' error=' + (error.code ?? error.name ?? 'unknown'));
      const label = { extract: '来源提取', archive_extraction: '保存提取结果', summarize: '生成摘要', delivery: '准备预览' }[stage];
      return [{ kind: 'text', text: '原话已保存，本次在「' + label + '」阶段未完成。\n' + displayFile(savedFile) }];
    }
  }

  async function tick(signal) {
    await mkdir(queue, { recursive: true, mode: 0o700 });
    const entries = [];
    for (const name of (await readdir(queue)).filter(name => /^[a-f0-9]{24}\.json$/.test(name))) {
      if (claiming.has(name.slice(0, -5))) continue;
      const file = path.join(queue, name);
      const job = await readJson(file);
      if (job.phase !== 'done' && Date.now() >= (job.retryAt || 0)) entries.push({ file, job });
    }
    entries.sort((a, b) => Number(a.job.message) - Number(b.job.message));
    for (const { file, job } of entries) {
      if (signal.aborted) return;
      const folder = path.join(tasks, job.key);
      try {
        if (job.phase === 'revise') {
          try {
            job.outbound = [await reviewJob(job, folder, signal)];
          } catch {
            signal.throwIfAborted();
            job.outbound = [[{ kind: 'text', text: '这次修订未能完成，请回复同一预览重试。' }]];
          }
          job.phase = 'deliver';
          await saveJson(file, job);
        }
        if (job.phase === 'receipt') {
          await send(job, { kind: 'text', text: job.receipt }, folder, signal);
          job.phase = job.jobs.length ? 'extract' : 'sync';
          await saveJson(file, job);
        }
        if (job.phase === 'extract') {
          job.outbound ||= [];
          for (const record of job.jobs.slice(job.outbound.length)) {
            job.outbound.push(await processRecord(job, record, folder, signal));
            await saveJson(file, job);
          }
          job.phase = 'deliver';
          await saveJson(file, job);
        }
        if (job.phase === 'deliver') {
          const items = job.outbound.flat();
          for (let index = job.delivered; index < items.length; index++) {
            signal.throwIfAborted();
            const item = items[index];
            const result = await send(job, item, folder, signal);
            const outboundId = messageId(result?.messageId);
            if (item.review && outboundId) {
              const last = items.findLastIndex(row => row.review?.revision === item.review.revision
                && row.review?.record === item.review.record);
              await mkdir(replies, { recursive: true, mode: 0o700 });
              await saveJson(path.join(replies, scopedKey(job.account, job.chat, outboundId) + '.json'),
                { key: job.key, last, record: item.review.record, revision: item.review.revision, artifact: item.artifact_id });
            }
            job.delivered = index + 1;
            await saveJson(file, job);
          }
          job.phase = 'sync';
          await saveJson(file, job);
        }
        if (job.phase === 'sync' && job.commit) {
          const { record, revision } = job.commit;
          const event = scopedKey(job.account, job.chat, revision);
          const result = await publish(['enqueue', '--record', record, '--event', event, '--approval', revision], 120000, signal);
          if (result.status === 'queued' || result.status === 'queued_or_done') {
            job.commit.event = event;
            job.phase = 'wait_commit';
            await saveJson(file, job);
          } else {
            await send(job, { kind: 'text', text: '这版尚未提交，笔记可能已有更新。请回复最新预览。' }, folder, signal);
            await saveJson(file, { ...job, phase: 'done' });
          }
          return;
        }
        if (job.phase === 'wait_commit') {
          const { record, event } = job.commit;
          const result = await publish(['status', '--record', record, '--event', event], 12000, signal);
          if (result.status === 'pushed' || result.status === 'unchanged') {
            const text = result.status === 'pushed' ? '已提交到私有 NAS Git。' : '私有 NAS Git 已是这一版。';
            await send(job, { kind: 'text', text: text + '\n提交 ' + result.commit.slice(0, 10) }, folder, signal);
            await saveJson(file, { ...job, phase: 'done' });
          } else {
            if (!job.waitNotice && result.status === 'retry') {
              await send(job, { kind: 'text', text: '私有 NAS 同步暂未完成：' + result.reason + '。已保留待同步版本。' }, folder, signal);
              job.waitNotice = true;
            }
            await saveJson(file, { ...job, retryAt: Date.now() + 12000 });
          }
          return;
        }
        if (!job.syncStaged) await enqueueUpdates(job, signal);
        await saveJson(file, { ...job, phase: 'done' });
      } catch {
        if (!signal.aborted) {
          await saveJson(file, { ...job, retryAt: Date.now() + 60000 });
          api.logger.warn('housing Telegram worker paused after a delivery or local state error');
        }
      }
      return;
    }
  }

  return {
    intake,
    observe(event, ctx) {
      const chat = String(ctx.conversationId ?? event.from ?? '').replace(/^telegram:/, '');
      const sender = String(event.senderId ?? ctx.senderId ?? '').replace(/^telegram:/, '');
      const id = messageId(event.messageId ?? ctx.messageId);
      if (ctx.channelId !== 'telegram' || !id || !allowed.has(sender) || sender !== chat) return;
      const media = (event.media ?? event.originalMedia ?? []).find(item =>
        item.kind === 'audio' || item.kind === 'voice' || item.contentType?.startsWith('audio/'));
      if (media) {
        voices.set(scopedKey(ctx.accountId ?? 'default', chat, id), media);
        if (voices.size > 128) voices.delete(voices.keys().next().value);
      }
    },
    start() {
      controller = new AbortController();
      timer = setInterval(() => {
        if (worker) return;
        worker = tick(controller.signal).catch(() => {
          api.logger.warn('housing Telegram queue could not be read');
        }).finally(() => { worker = undefined; });
      }, 2000);
      syncTimer = setInterval(() => {
        if (syncWorker) return;
        syncWorker = publish(['drain'], 110000, controller.signal).then(result => {
          if (result.status === 'pushed') api.logger.info('housing NAS update pushed commit=' + result.commit);
          if (result.status === 'retry') api.logger.warn('housing NAS update remains queued: ' + result.reason);
        }).catch(() => {
          if (!controller.signal.aborted) api.logger.warn('housing NAS queue could not be processed');
        }).finally(() => { syncWorker = undefined; });
      }, 10000);
    },
    async stop() {
      clearInterval(timer);
      clearInterval(syncTimer);
      controller?.abort();
      await Promise.all([worker, syncWorker]);
    },
  };
}

export default {
  id: 'feipi-housing-inbox',
  name: '住宅装修 Telegram 收件',
  register(api) {
    const inbox = createHousingInbox(api);
    api.on('message_received', inbox.observe);
    api.on('before_dispatch', inbox.intake, { priority: 150 });
    api.registerService({ id: 'feipi-housing-inbox-worker', start: inbox.start, stop: inbox.stop });
  },
};
