// Synthetic session. Only the Pi session identity and clock are fresh per run.
import { closeSync, openSync, statSync, writeFileSync } from 'node:fs';
import { fauxAssistantMessage as reply, fauxToolCall } from '@earendil-works/pi-ai';
import { SessionManager } from '@earendil-works/pi-coding-agent';

const [file, ...args] = process.argv.slice(2);
const [cuts, retained] = args.map(Number);
if (!file || args.length !== 2 || !Number.isSafeInteger(cuts) || cuts < 0 || !Number.isSafeInteger(retained) || retained < 0)
  throw Error('Usage: node fixture.mjs FILE CUTS RETAINED');

const header = SessionManager.inMemory(process.cwd()).getHeader();
const fd = openSync(file, 'wx');
let chunk = JSON.stringify(header) + '\n';
let entries = 0, parentId = null, clock = Date.parse(header.timestamp);
function add(entry, label) {
  const id = label ?? (entries + 1).toString(36);
  chunk += JSON.stringify({ id, parentId, timestamp: new Date(clock++).toISOString(), ...entry }) + '\n';
  if (chunk.length >= 512 * 1024) {
    writeFileSync(fd, chunk);
    chunk = '';
  }
  entries++;
  parentId = id;
  return id;
}
const message = (m, label) => add({ type: 'message', message: { ...m, timestamp: clock } }, label);
const custom = (customType, data) => add({ type: 'custom', customType, data });
const text = text => ({ type: 'text', text });
const { provider, model, usage: empty } = reply('');
const usage = { ...empty, input: 820, cacheRead: 8192, output: 216, totalTokens: 9228 };

// Independent size ladders: opaque provider state costs space on disk but only
// arguments and result text contribute to the exported call/result pair.
const signatures = [0, 980, 2400, 3200, 4100, 5000, 5800, 6600, 7200, 7900,
  8700, 9300, 10200, 11100, 12000, 13200, 15000, 18000, 23000, 35000];
const outputs = [20, 180, 360, 540, 720, 900, 1200, 1550, 1980, 2430,
  3000, 3500, 4400, 5600, 6600, 7900, 10300, 14000, 20200, 48900];
const opaque = Buffer.from('synthetic snapshot: sample index and revision').toString('base64').repeat(6000);
function report(i, size) {
  const line = `sample ${i}: checked offsets, labels and revision; ${i % 7 ? 'consistent' : 'résumé vérifié'}${i % 3 ? ' | ' : '\n'}`;
  return line.repeat(Math.ceil(size / line.length)).slice(0, size);
}
function call(i) {
  const id = { id: `call-${i}` }, path = `samples/${i}.txt`;
  const slot = i % 23;
  if (slot < 9) return fauxToolCall('bash', { command: `wc -l ${path}` }, id);
  if (slot < 16) return fauxToolCall('codemode', { code: `return await tools.read({path: '${path}'})` }, id);
  if (slot < 19) return fauxToolCall('read', { path, offset: 1, limit: 80 }, id);
  if (slot < 21) return fauxToolCall('edit', { path, edits: [{ oldText: 'draft', newText: 'reviewed' }] }, id);
  if (slot === 21) return fauxToolCall('write', { path, content: report(i, 640) }, id);
  return fauxToolCall('job_run', { command: `sort ${path}`, label: `Sort sample ${i}` }, id);
}
let pair = 0;
function exchange(tail) {
  const i = pair++, tool = call(i);
  const size = tail ? 0 : signatures[i % signatures.length];
  const content = [];
  if (size) content.push({ type: 'thinking', thinking: '', redacted: true, thinkingSignature: opaque.slice(0, size) });
  if (i % 9 === 4) content.push(text(`Checking sample ${i} against the previous revision.`));
  content.push(tool);
  message({ ...reply(content, { stopReason: 'toolUse', responseId: `response-${i}` }), usage });
  const error = i % 47 === 13;
  const output = i === 0 ? 'MATCH-HISTORY-PROBE' : report(i, tail ? 90 : outputs[(i * 7) % outputs.length]);
  message({ role: 'toolResult', toolCallId: tool.id, toolName: tool.name, isError: error,
    content: [text(error ? `Missing revision: ${output}` : output)] });
}

let saved = 0;
function cut(c) {
  // Seven variable turns average 96 pairs. Keep one complete 20-pair turn;
  // only the very last one needs small payloads for interactive use.
  const count = 24 + 18 * ((c * 5 + 4) % 9);
  for (let t = 0; t < 7; t++) {
    message({ role: 'user', content: `Review batch ${c}.${t}. ${report(pair, 90 + pair % 280)}` });
    for (let j = t; j < count; j += 7) exchange(false);
    message(reply(`Reviewed batch ${c}.${t}.`));
    if (t % 2 === 0) {
      custom('fixture:observation', { batch: c, turn: t, notes: report(pair, 1600) });
      add({ type: 'custom_message', customType: 'fixture:progress', display: true, content: report(pair, 1280) });
    }
  }
  add({ type: 'usage', kind: 'cache_warm', provider, model, usage });
  if (c % 2 === 0) message({ role: 'system', content: `Continue the sample review. ${report(c, 3600)}`,
    toolsAdded: c ? undefined : ['read', 'bash', 'edit', 'write', 'codemode'].map(name =>
      ({ name, description: name, parameters: { type: 'object', properties: {} } })) });
  if (c % 5 === 0) message({ role: 'bashExecution', command: 'ls samples', output: report(c, 700),
    exitCode: 0, cancelled: false, truncated: false });
  custom('codemode-store', { set: { batch: c, notes: report(c, 180 + (c % 8) ** 4 * 13),
    ...(c === 0 && { proof: 'saved' }) }, delete: [] });
  while (saved < Math.floor((c + 1) * retained / cuts)) {
    const i = saved++;
    custom('subagents:record', { id: `saved-${i}`, type: 'reader', status: 'completed',
      description: `Prior review ${i}`, startedAt: clock - 10, completedAt: clock, usage,
      toolUses: 1 + i % 12, result: `result-${i}: ${report(i, 120 + (i % 10) ** 3 * 6)}` });
  }
  const firstKeptEntryId = message({ role: 'user', content: `Verify batch ${c}.` });
  for (let j = 0; j < 20; j++) exchange(c === cuts - 1);
  message(reply(`Verified batch ${c}.`));
  // Extension details, not a native provider checkpoint.
  const bytes = [6400, 145000, 225000, 275000, 304000, 319000, 161000, 203000][c % 8];
  add({ type: 'compaction', firstKeptEntryId, tokensBefore: 90000 + count * 500,
    summary: `Review complete through batch ${c}.`, details: { revision: c, artifactIndex: opaque.slice(0, bytes) } });
}

try {
  if (!cuts) {
    for (let t = 0; t < 4; t++) {
      message({ role: 'user', content: `Review sample group ${t}.` });
      for (let i = 0; i < 5; i++) exchange(false);
      message(reply(`Reviewed group ${t}.`));
    }
  }
  for (let c = 0; c < cuts; c++) cut(c);
  const fork = parentId;
  message(reply('discarded-branch-marker'), 'discarded-branch');
  parentId = fork;
  if (cuts) add({ type: 'context_edit', targetId: '1', replacement: null }, 'context-edit');
  add({ type: 'session_info', name: 'Sample review' });
  message({ role: 'user', content: 'Inspect the report' }, 'scroll-user');
  message(reply(Array.from({ length: 105 }, (_, i) => `- REPORT-LINE-${String(i).padStart(3, '0')}`).join('\n')), 'scroll-rows');
  writeFileSync(fd, chunk);
} finally { closeSync(fd); }
console.log(JSON.stringify({ entries, bytes: statSync(file).size, cuts, retained: saved, id: header.id }));
