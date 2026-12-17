/* 仅用于前端本地预览 / 自测的 Mock 后端（不参与正式运行）。
   用法：node scripts/mock_server.mjs [port]   默认 http://127.0.0.1:8899
   环境变量：MOCK_SKY=0 初始未检测到光遇；MOCK_SHORT=1 演奏时长压缩到 2 秒便于测试结束态。 */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT = path.resolve(__dirname, '..');
const WEB = path.join(ROOT, 'web');
const LIB = path.join(ROOT, 'assets', 'library');
const NL = String.fromCharCode(10);
const PORT = Number(process.env.PORT || process.argv[2] || 8899);
const SHORT = process.env.MOCK_SHORT === '1';
let skyDetected = process.env.MOCK_SKY !== '0';
const UPLOAD_DIR = path.join(os.tmpdir(), 'sky-mock-uploads');

const MIME = { '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.svg': 'image/svg+xml; charset=utf-8', '.json': 'application/json; charset=utf-8', '.png': 'image/png', '.ico': 'image/x-icon' };

function readLibText(file) {
  const b = fs.readFileSync(file);
  if (b[0] === 0xFF && b[1] === 0xFE) return b.slice(2).toString('utf16le');
  if (b[0] === 0xFE && b[1] === 0xFF) return '';
  let s = b.toString('utf8');
  if (s.charCodeAt(0) === 0xFEFF) s = s.slice(1);
  return s;
}
function safeName(title) {
  let s = String(title || '');
  const forbidden = '<>:"/|?*' + String.fromCharCode(92);
  let out = '';
  for (const ch of s) {
    const code = ch.charCodeAt(0);
    if (code < 32 || forbidden.includes(ch)) out += ' ';
    else out += ch;
  }
  out = out.replace(/[ ]+/g, ' ').trim().replace(/^[. ]+|[. ]+$/g, '');
  if (!out) out = '未命名曲谱';
  return out.slice(0, 80);
}

/* ---------- 内置曲库（读取真实 assets/library，供 1500+ 项性能与搜索验证） ---------- */
const builtin = [];
let skipped = 0;
if (process.env.MOCK_EMPTY !== '1' && fs.existsSync(LIB)) {
  for (const f of fs.readdirSync(LIB)) {
    if (!f.toLowerCase().endsWith('.json')) continue;
    try {
      const txt = readLibText(path.join(LIB, f));
      if (!txt) { skipped++; continue; }
      const arr = JSON.parse(txt);
      const sh = Array.isArray(arr) ? arr[0] : arr;
      if (!sh || typeof sh !== 'object' || !Array.isArray(sh.songNotes) || !sh.songNotes.length) { skipped++; continue; }
      let minT = Infinity, maxT = -Infinity, valid = 0;
      for (const n of sh.songNotes) {
        if (n && typeof n === 'object' && typeof n.time === 'number' && isFinite(n.time) && typeof n.key === 'string') { valid++; if (n.time < minT) minT = n.time; if (n.time > maxT) maxT = n.time; }
      }
      if (!valid) { skipped++; continue; }
      const stem = f.replace(/\.json$/i, '');
      builtin.push({
        id: 'b:' + f,
        title: (sh.name && String(sh.name).trim()) || stem,
        author: sh.author != null ? String(sh.author) : '',
        transcribedBy: sh.transcribedBy != null ? String(sh.transcribedBy) : '',
        bpm: typeof sh.bpm === 'number' && isFinite(sh.bpm) ? sh.bpm : 120,
        pitchLevel: typeof sh.pitchLevel === 'number' && isFinite(sh.pitchLevel) ? sh.pitchLevel : 0,
        noteCount: valid,
        durationMs: Math.max(0, Math.round(maxT - minT)),
        source: 'builtin',
        favorite: false,
        addedAt: null,
        _file: f
      });
    } catch (e) { skipped++; }
  }
}
const mine = [];
const favoriteIds = new Set(new Set());

function counts() {
  let fav = 0;
  for (const s of builtin) if (favoriteIds.has(s.id)) fav++;
  for (const s of mine) if (favoriteIds.has(s.id)) fav++;
  return { all: builtin.length + mine.length, mine: mine.length, favorites: fav, skipped };
}
function publicItem(s) {
  return { id: s.id, title: s.title, author: s.author, transcribedBy: s.transcribedBy, bpm: s.bpm, pitchLevel: s.pitchLevel, noteCount: s.noteCount, durationMs: s.durationMs, source: s.source, favorite: favoriteIds.has(s.id), addedAt: s.addedAt };
}
function findSong(id) {
  if (!id) return null;
  for (const s of mine) if (s.id === id) return s;
  for (const s of builtin) if (s.id === id) return s;
  return null;
}
function listLibrary(scope, q) {
  const query = String(q || '').trim().toLowerCase();
  const match = (s) => {
    if (scope === 'mine' && s.source !== 'mine') return false;
    if (scope === 'favorites' && !favoriteIds.has(s.id)) return false;
    if (!query) return true;
    return [s.title, s.author, s.transcribedBy, s._file || ''].some((x) => String(x || '').toLowerCase().includes(query));
  };
  const mineList = mine.filter(match).slice().sort((a, b) => (b.addedAt || 0) - (a.addedAt || 0));
  const builtinList = builtin.filter(match).slice().sort((a, b) => a.title.toLowerCase() < b.title.toLowerCase() ? -1 : a.title.toLowerCase() > b.title.toLowerCase() ? 1 : 0);
  return mineList.concat(builtinList).map(publicItem);
}

/* ---------- HTTP body helpers ---------- */
function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on('data', (c) => { size += c.length; if (size > 200 * 1024 * 1024) { reject(new Error('PAYLOAD_TOO_LARGE')); req.destroy(); return; } chunks.push(c); });
    req.on('end', () => resolve(Buffer.concat(chunks)));
    req.on('error', reject);
  });
}
async function readJson(req) {
  const buf = await readBody(req);
  if (!buf.length) return {};
  try { return JSON.parse(buf.toString('utf8')); } catch (e) { return {}; }
}
function sendJson(res, status, data) {
  const body = JSON.stringify(data);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(body);
}
function err(code, message, hints, detail) {
  const e = { code, message };
  return e;
}

/* ---------- 转谱任务模拟 ---------- */
let job = null;
let jobTimers = [];
let jobInterval = null;
function jobAlive(id) { return !!(job && job.id === id && job.state === 'running'); }
function clearJobTimers() { for (const t of jobTimers) clearTimeout(t); jobTimers = []; if (jobInterval) { clearInterval(jobInterval); jobInterval = null; } }
function snapJob() {
  if (!job) return null;
  const copy = { ...job, logs: job.logs.slice(), progress: job.progress ? { ...job.progress } : null, result: job.result ? JSON.parse(JSON.stringify(job.result)) : null, error: job.error ? JSON.parse(JSON.stringify(job.error)) : null };
  if (job.state === 'running') copy.elapsedS = Math.max(0, (Date.now() - job.startedAt) / 1000);
  return copy;
}
const NOTE_NAMES = ['C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B'];
function guessTitle(source) {
  let s = String(source || '').trim();
  if (!s) return '';
  if (s.includes('://')) {
    try {
      const u = new URL(s);
      const seg = u.pathname.split('/').filter(Boolean).pop() || u.hostname;
      s = decodeURIComponent(seg);
    } catch (e) { /* keep */ }
  } else {
    const parts = s.split(/[\/\\]/);
    s = parts[parts.length - 1] || s;
  }
  s = s.replace(/[.][A-Za-z0-9]{1,5}$/, '').replace(/[_]+/g, ' ').trim();
  return s;
}
function makePreview(title, transpose) {
  const rows = [
    '1 2 3 5 6 5 3 2 | 1 2 3 5 6 i 6 5 |',
    '3 5 6 i 6 5 3 2 | 1 2 3 2 1 - - - |',
    '5 6 i 2 i 6 5 3 | 2 3 5 3 2 1 2 - |',
    '6 i 6 5 3 5 6 i | 5 3 2 3 5 6 5 - |',
    '1 1 5 5 6 6 5 - | 4 4 3 3 2 2 1 - |',
    '5 6 i 6 5 3 2 3 | 5 3 2 1 2 3 1 - |'
  ];
  const out = ['《' + title + '》  简谱预览  1 = ' + NOTE_NAMES[Math.max(0, Math.min(11, Number(transpose) || 0))], '4/4 拍  ·  数字 1-7 对应 do-si，i 为高音 do，- 为延长，| 为小节线', ''];
  for (const r of rows) out.push(r);
  out.push('');
  out.push('提示：简谱仅用于快速核对旋律，实际弹奏请以生成的琴谱文件为准。');
  return out.join(NL);
}
function finishJob(jid, req, startedAt) {
  if (!jobAlive(jid)) return;
  const title = String(req.name || '').trim() || guessTitle(req.source) || '未命名曲目';
  const safe = safeName(title);
  const outDir = String(req.outDir || '').trim() || path.join('C:/Users/example/Music', 'Sky弹琴助手');
  const outName = safe + '.txt';
  const outPath = path.join(outDir, outName);
  const transpose = Number(req.pitchLevel) || 0;
  const srcNotes = 320 + Math.floor(Math.random() * 240);
  const outNotes = Math.max(80, Math.round(srcNotes * (req.pianoOnly ? 0.78 : 0.9)));
  const bpm = 92 + Math.floor(Math.random() * 46);
  const kept = Math.round(srcNotes * (0.86 + Math.random() * 0.1));
  const melodyRate = kept / srcNotes;
  const pngPaths = [];
  if (req.exportPng) {
    const n = Math.max(1, Math.min(8, Math.ceil(outNotes / 220)));
    const light = req.pngLight ? '白底_' : '';
    const label = req.pngMode === 'numbers' ? '数字谱' : '键位谱';
    for (let i = 1; i <= n; i++) pngPaths.push(path.join(outDir, label + '_' + light + safe + '_' + String(i).padStart(2, '0') + '.png'));
  }
  const durMs = SHORT ? 1800 : 95000 + Math.floor(Math.random() * 110000);
  const fileName = safe + '.txt';
  const songId = 'm:' + fileName;
  for (let i = mine.length - 1; i >= 0; i--) if (mine[i].id === songId) mine.splice(i, 1);
  const item = { id: songId, title, author: String(req.author || '').trim() || '佚名', transcribedBy: 'Sky弹琴助手', bpm, pitchLevel: transpose, noteCount: outNotes, durationMs: durMs, source: 'mine', favorite: false, addedAt: Date.now(), _file: fileName };
  mine.unshift(item);
  const elapsedS = Math.max(0.1, (Date.now() - startedAt) / 1000);
  const report = ['Sky弹琴助手 · 转换报告（Mock）', '曲名：' + title, '作者：' + item.author, '源音符：' + srcNotes + ' → 输出音符：' + outNotes, '移调：' + transpose + ' 半音  BPM：' + bpm, '主旋律保留：' + kept + ' / ' + srcNotes + '（' + Math.round(melodyRate * 100) + '%）', '输出：' + outPath].join(NL);
  job.result = {
    outPath, outName, outDir, title,
    pngPaths, pngSkipped: false,
    preview: req.preview ? makePreview(title, transpose) : '',
    report: req.report === false ? '' : report,
    songId, elapsedS,
    metrics: { srcNotes, outNotes, transpose, bpm, pitchLevel: transpose, melodyKept: kept, melodyTotal: srcNotes, melodyRate, verify: { ok: true, checked: outNotes, errors: [] }, stat: { events: Math.round(outNotes * 0.82) } }
  };
  job.stage = 'done';
  job.stageMessage = '扒谱完成，琴谱已生成';
  job.progress = null;
  job.elapsedS = elapsedS;
  job.logs.push('[' + elapsedS.toFixed(1) + 's] 全部完成，琴谱已收入「我的曲谱」');
  job.state = 'done';
}
function startJob(req) {
  clearJobTimers();
  const now = Date.now();
  const jid = 'mock-' + now + '-' + Math.floor(Math.random() * 1000);
  const startedAt = now;
  job = { id: jid, state: 'running', stage: 'prepare', stageMessage: '正在准备任务，请稍候…', progress: null, logs: ['[' + '0.0s] 收到转谱任务，正在初始化…'], startedAt, elapsedS: 0, result: null, error: null };
  const log = (msg) => { if (jobAlive(jid)) job.logs.push('[' + ((Date.now() - startedAt) / 1000).toFixed(1) + 's] ' + msg); };
  const desc = req.source && typeof req.source === 'string' ? req.source : '';
  const wantFail = desc.toLowerCase().includes('fail');
  const at = (ms, fn) => { jobTimers.push(setTimeout(() => { if (jobAlive(jid)) fn(); }, ms)); };
  at(280, () => { job.stage = 'audio'; job.stageMessage = '正在获取音频，解析视频或本地文件…'; log('开始获取音频源'); });
  at(820, () => {
    job.stage = 'transcribe'; job.stageMessage = '正在云端转谱，识别旋律与节拍…'; job.progress = { done: 0, total: 40 }; log('音频已就绪，提交云端转谱');
    if (wantFail) {
      jobInterval = setInterval(() => {
        if (!jobAlive(jid)) { clearInterval(jobInterval); jobInterval = null; return; }
        job.progress.done = Math.min(16, job.progress.done + 4);
      }, 130);
      at(1500, () => {
        job.state = 'error'; job.stage = 'transcribe'; job.progress = null; job.stageMessage = '云端转谱失败';
        job.error = { message: '云端转谱服务暂时不可用，请稍后再试。', hints: ['检查网络连接是否正常，稍等几秒后重试。', '如果持续失败，可以换一个音源链接或本地文件试试。'], detail: 'MockError: upstream transcribe service returned HTTP 503' + NL + 'stage=transcribe attempt=1 elapsed=1.5s' };
        job.elapsedS = (Date.now() - startedAt) / 1000; job.logs.push('[' + job.elapsedS.toFixed(1) + 's] 云端转谱失败：HTTP 503'); clearJobTimers();
      });
      return;
    }
    jobInterval = setInterval(() => {
      if (!jobAlive(jid) || job.stage !== 'transcribe' || !job.progress) { clearInterval(jobInterval); jobInterval = null; return; }
      job.progress.done = Math.min(job.progress.total, job.progress.done + 4);
      if (job.progress.done >= job.progress.total) { clearInterval(jobInterval); jobInterval = null; goSheet(); }
    }, 120);
  });
  function goSheet() {
    if (!jobAlive(jid)) return;
    job.stage = 'sheet'; job.progress = null; job.stageMessage = '正在整理音符，生成光遇 15 键琴谱…'; log('转谱完成，开始生成 SkyStudio 琴谱');
    at(620, () => {
      if (req.exportPng) {
        job.stage = 'png'; job.stageMessage = '正在导出键位谱图片…'; log('开始渲染 ' + (req.pngMode === 'numbers' ? '数字谱' : '键位谱') + ' PNG 图片');
        at(700, () => finishJob(jid, req, startedAt));
      } else {
        finishJob(jid, req, startedAt);
      }
    });
  }
}

/* ---------- 模拟演奏器 ---------- */
let player = { state: 'idle', songId: null, title: '', positionMs: 0, durationMs: 0, eventIndex: 0, eventCount: 0, countdownMs: 0, message: '', error: null };
let notice = null;
let selectedId = null;
let ctx = null;
let playTimer = null;
function snapPlayer() { return { ...player, positionMs: Math.round(player.positionMs), countdownMs: Math.max(0, Math.round(player.countdownMs)), durationMs: Math.round(player.durationMs) }; }
function stopPlayTimer() { if (playTimer) { clearInterval(playTimer); playTimer = null; } }
function playerTick() {
  if (!ctx) return;
  const now = Date.now();
  if (player.state === 'counting') {
    const remain = ctx.countdownEnd - now;
    if (remain <= 0) {
      player.state = 'playing'; player.countdownMs = 0; ctx.startAt = now; ctx.accumulate = 0; player.positionMs = 0;
    } else { player.countdownMs = remain; }
  } else if (player.state === 'playing') {
    const pos = ctx.accumulate + (now - ctx.startAt);
    if (pos >= ctx.duration) {
      player.positionMs = ctx.duration; player.state = 'finished'; player.message = '演奏结束！'; player.eventIndex = player.eventCount;
      stopPlayTimer();
    } else {
      player.positionMs = pos;
      player.eventIndex = Math.min(player.eventCount, Math.floor(pos / Math.max(1, ctx.duration) * player.eventCount));
    }
  }
}
function skyInfo() { return { detected: skyDetected, title: skyDetected ? 'Sky: Children of the Light' : '' }; }
function playerPayload() { return { ok: true, player: snapPlayer(), sky: skyInfo(), notice: notice ? { ...notice } : null, selectedId }; }
function isActive(st) { return st === 'counting' || st === 'playing' || st === 'paused'; }
function startPlay(id) {
  if (isActive(player.state)) return { ok: false, error: err('ALREADY_PLAYING', '正在演奏中') };
  let sid = id || selectedId;
  if (!sid) { notice = { text: '还没有选择曲目，请先在曲库中选择一首。', level: 'warn', at: Date.now() }; return { ok: false, error: err('NO_SELECTION', '还没有选择曲目') }; }
  const song = findSong(String(sid));
  if (!song) { notice = { text: '找不到这首曲目，可能已从曲库移除。', level: 'error', at: Date.now() }; return { ok: false, error: err('NOT_FOUND', '找不到这首曲目') }; }
  if (!skyDetected) {
    const msg = '未检测到光遇游戏窗口，请先打开电脑端《光·遇》并进入游戏';
    notice = { text: msg, level: 'error', at: Date.now() };
    return { ok: false, error: err('SKY_NOT_FOUND', msg) };
  }
  selectedId = song.id;
  const dur = SHORT ? Math.min(song.durationMs || 2000, 1800) : Math.max(1000, song.durationMs || 60000);
  ctx = { songId: song.id, title: song.title, duration: dur, countdownEnd: Date.now() + 3000, startAt: 0, accumulate: 0 };
  player = { state: 'counting', songId: song.id, title: song.title, positionMs: 0, durationMs: dur, eventIndex: 0, eventCount: Math.max(1, Math.round(song.noteCount || 100)), countdownMs: 3000, message: '', error: null };
  notice = null;
  stopPlayTimer();
  playTimer = setInterval(playerTick, 50);
  return { ok: true };
}

/* ---------- 静态文件 ---------- */
function serveStatic(req, res, pathname) {
  let rel = pathname === '/' ? '/index.html' : pathname;
  try { rel = decodeURIComponent(rel); } catch (e) { /* keep */ }
  let target = path.normalize(path.join(WEB, rel));
  if (!target.startsWith(WEB)) { res.writeHead(403); res.end('Forbidden'); return; }
  if (!fs.existsSync(target) || !fs.statSync(target).isFile()) {
    if (path.extname(rel) && path.extname(rel) !== '.html') { res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' }); res.end('Not Found'); return; }
    target = path.join(WEB, 'index.html');
  }
  const ext = path.extname(target).toLowerCase();
  res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream', 'Cache-Control': 'no-store' });
  fs.createReadStream(target).pipe(res);
}

/* ---------- 路由 ---------- */
const server = http.createServer(async (req, res) => {
  try {
    const u = new URL(req.url, 'http://127.0.0.1');
    const p = u.pathname;
    const method = req.method || 'GET';
    if (!p.startsWith('/api/')) { serveStatic(req, res, p); return; }

    if (p === '/api/bootstrap' && method === 'GET') {
      sendJson(res, 200, { ok: true, app: { name: 'Sky弹琴助手', version: '1.0.0' }, hotkeys: { start: 'F5', stop: 'F7' }, library: counts(), limits: {} });
      return;
    }
    if (p === '/api/transcribe' && method === 'POST') {
      const body = await readJson(req);
      if (!body.source || typeof body.source !== 'string' || !body.source.trim()) { sendJson(res, 400, { ok: false, error: err('BAD_SOURCE', '请先填写视频链接或本地文件路径') }); return; }
      if (job && job.state === 'running') { sendJson(res, 409, { ok: false, error: err('BUSY', '当前已有转谱任务在进行中') }); return; }
      startJob(body);
      sendJson(res, 200, { ok: true, job: snapJob() });
      return;
    }
    if (p === '/api/job' && method === 'GET') { sendJson(res, 200, { ok: true, job: snapJob() }); return; }
    if (p === '/api/job/cancel' && method === 'POST') {
      if (job && job.state === 'running') {
        clearJobTimers();
        job.state = 'cancelled'; job.progress = null; job.stageMessage = '已取消本次任务'; job.elapsedS = (Date.now() - job.startedAt) / 1000;
        job.logs.push('[' + job.elapsedS.toFixed(1) + 's] 用户取消了任务');
      }
      sendJson(res, 200, { ok: true, job: snapJob() });
      return;
    }
    if (p === '/api/library' && method === 'GET') {
      const scope = u.searchParams.get('scope') || 'all';
      const q = u.searchParams.get('q') || '';
      const items = listLibrary(['all', 'mine', 'favorites'].includes(scope) ? scope : 'all', q);
      sendJson(res, 200, { ok: true, total: items.length, counts: counts(), items });
      return;
    }
    if (p === '/api/favorite' && method === 'POST') {
      const body = await readJson(req);
      const song = findSong(String(body.id || ''));
      if (!song) { sendJson(res, 404, { ok: false, error: err('NOT_FOUND', '曲目不存在') }); return; }
      if (body.favorite) favoriteIds.add(song.id); else favoriteIds.delete(song.id);
      sendJson(res, 200, { ok: true, favorite: favoriteIds.has(song.id), counts: counts() });
      return;
    }
    if (p === '/api/selection' && method === 'POST') {
      const body = await readJson(req);
      const song = findSong(String(body.id || ''));
      if (!song) { sendJson(res, 404, { ok: false, error: err('NOT_FOUND', '曲目不存在') }); return; }
      selectedId = song.id;
      sendJson(res, 200, { ok: true, selectedId });
      return;
    }
    if (p === '/api/player' && method === 'GET') { sendJson(res, 200, playerPayload()); return; }
    if (p === '/api/play' && method === 'POST') {
      const body = await readJson(req);
      const r = startPlay(body.id ? String(body.id) : null);
      if (!r.ok) { sendJson(res, 200, { ok: false, error: r.error, player: snapPlayer(), sky: skyInfo(), notice: notice ? { ...notice } : null, selectedId }); return; }
      sendJson(res, 200, playerPayload());
      return;
    }
    if (p === '/api/player/pause' && method === 'POST') {
      if (player.state === 'playing' && ctx) {
        ctx.accumulate += Date.now() - ctx.startAt; player.positionMs = ctx.accumulate; player.state = 'paused'; player.message = '已暂停';
      }
      sendJson(res, 200, { ok: true, player: snapPlayer() });
      return;
    }
    if (p === '/api/player/resume' && method === 'POST') {
      if (player.state === 'paused' && ctx) { player.state = 'playing'; ctx.startAt = Date.now(); player.message = ''; }
      sendJson(res, 200, { ok: true, player: snapPlayer() });
      return;
    }
    if (p === '/api/player/stop' && method === 'POST') {
      if (isActive(player.state)) {
        if (player.state === 'playing' && ctx) player.positionMs = ctx.accumulate + (Date.now() - ctx.startAt);
        if (player.state === 'counting') player.positionMs = 0;
        player.state = 'stopped'; player.message = '已停止'; player.countdownMs = 0; stopPlayTimer();
      }
      sendJson(res, 200, { ok: true, player: snapPlayer() });
      return;
    }
    if (p === '/api/open' && method === 'POST') {
      const body = await readJson(req);
      if (!body.path) { sendJson(res, 200, { ok: false, error: err('BAD_PATH', '文件路径为空') }); return; }
      sendJson(res, 200, { ok: true });
      return;
    }
    if (p === '/api/pick-file' && method === 'GET') {
      const kind = u.searchParams.get('kind') || 'any';
      const example = kind === 'sheet' ? 'demo-sheet.txt' : kind === 'midi' ? 'demo-melody.mid' : 'demo-song.mp3';
      sendJson(res, 200, { ok: true, path: path.join('C:/Users/example/Music', example) });
      return;
    }
    if (p === '/api/pick-folder' && method === 'GET') { sendJson(res, 200, { ok: true, path: path.join('C:/Users/example/Music', 'Sky弹琴助手') }); return; }
    if (p === '/api/upload' && method === 'POST') {
      try {
        const rawName = u.searchParams.get('name') || 'upload.bin';
        const base = safeName(rawName).replace(/[ ]+/g, '_') || 'upload.bin';
        const buf = await readBody(req);
        fs.mkdirSync(UPLOAD_DIR, { recursive: true });
        const target = path.join(UPLOAD_DIR, Date.now() + '_' + base);
        fs.writeFileSync(target, buf);
        sendJson(res, 200, { ok: true, path: target, name: rawName, size: buf.length });
      } catch (e) { sendJson(res, 200, { ok: false, error: err('UPLOAD_FAILED', '文件上传失败：' + String(e.message || e)) }); }
      return;
    }
    if (p === '/api/_mock/sky' && method === 'POST') {
      const body = await readJson(req);
      if (typeof body.detected === 'boolean') skyDetected = body.detected;
      sendJson(res, 200, { ok: true, sky: skyInfo() });
      return;
    }
    if (p === '/api/_mock/state' && method === 'GET') {
      sendJson(res, 200, { ok: true, skyDetected, player: snapPlayer(), notice, selectedId, job: snapJob(), counts: counts(), short: SHORT });
      return;
    }
    sendJson(res, 404, { ok: false, error: err('NOT_FOUND', '接口不存在') });
  } catch (e) {
    try { sendJson(res, 500, { ok: false, error: err('MOCK_ERROR', String((e && e.message) || e)) }); } catch (e2) { /* ignore */ }
  }
});
server.listen(PORT, '127.0.0.1', () => {
  console.log('[mock] Sky弹琴助手 preview server: http://127.0.0.1:' + PORT + ' (builtin=' + builtin.length + ', skipped=' + skipped + ')');
});
