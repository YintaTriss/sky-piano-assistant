/* ==========================================================================
   Sky弹琴助手 · 前端交互逻辑（原生 ES2020，无构建步骤、无外部依赖）
   ========================================================================== */
(function () {
  'use strict';

  var NL = String.fromCharCode(10);
  var BACKSLASH = String.fromCharCode(92);
  var NOTE_SHORT = ['C', 'C♯', 'D', 'E♭', 'E', 'F', 'F♯', 'G', 'A♭', 'A', 'B♭', 'B'];
  var STAGES = ['audio', 'transcribe', 'sheet', 'png'];
  var STAGE_LABELS = { prepare: '准备中', audio: '获取音频', transcribe: '转谱', sheet: '生成琴谱', png: '导出图片', done: '完成' };
  var KEYBOARD_PATTERN = [0, 2, 4, 7, 9, 12, 14, 11, 8, 5, 3, 1, 6, 8, 10, 13, 11, 9, 7, 4, 2, 5, 8, 10, 12, 14, 9, 6, 3, 1];
  var RING_CIRCUMFERENCE = 2 * Math.PI * 52;
  var TOAST_ICONS = { success: 'check-circle', error: 'x-circle', info: 'info', warn: 'alert-triangle' };
  var STORE_LAST_REQUEST = 'sky.lastTranscribeRequest';
  var REDUCED_MOTION = false;
  try { REDUCED_MOTION = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); } catch (e) { REDUCED_MOTION = false; }

  function $(id) { return document.getElementById(id); }
  function qs(sel, root) { return (root || document).querySelector(sel); }
  function qsa(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function icon(name, cls) { return '<svg class="icon' + (cls ? ' ' + cls : '') + '" aria-hidden="true"><use href="#i-' + name + '"></use></svg>'; }

  /* ---------- 全局状态 ---------- */
  function defaultPlayer() {
    return { state: 'idle', songId: null, title: '', positionMs: 0, durationMs: 0, eventIndex: 0, eventCount: 0, countdownMs: 0, message: '', error: null };
  }
  function defaultCounts() { return { all: 0, mine: 0, favorites: 0, skipped: 0 }; }
  function loadRequestPrefs() {
    try {
      var raw = window.localStorage.getItem(STORE_LAST_REQUEST);
      if (!raw) return null;
      var data = JSON.parse(raw);
      if (data && typeof data === 'object') return data;
    } catch (e) { /* 忽略本地存储不可用 */ }
    return null;
  }
  function saveRequestPrefs(req) {
    try { window.localStorage.setItem(STORE_LAST_REQUEST, JSON.stringify({ exportPng: !!req.exportPng, pianoOnly: !!req.pianoOnly, preview: !!req.preview, alwaysLocal: !!req.alwaysLocal, arrangement: req.arrangement || 'auto_chord', arrangementDensity: req.arrangementDensity || 'balanced', vocalClean: req.vocalClean === true, vocalStyle: normalizeArrStyle(($('opt-vocal-style') || {}).value), instrumentStyle: normalizeArrStyle(($('opt-instrument-style') || {}).value) })); } catch (e) { /* ignore */ }
  }
  function arrangementParts(mode) {
    var m = String(mode || '');
    if (m === 'continuous_high') return { vocal: true, inst: false, style: 'continuous_high' };
    if (m === 'auto_chord') return { vocal: true, inst: false, style: 'auto_chord' };
    if (m === 'hybrid_high') return { vocal: true, inst: false, style: 'hybrid_high' };
    if (m === 'instrumental_hybrid_high') return { vocal: false, inst: true, style: 'hybrid_high' };
    if (m === 'instrumental_continuous_high') return { vocal: false, inst: true, style: 'continuous_high' };
    if (m === 'instrumental_auto_chord') return { vocal: false, inst: true, style: 'auto_chord' };
    return { vocal: false, inst: false, style: 'auto_chord' };
  }
  function normalizeArrStyle(v) { return v === 'continuous_high' ? 'continuous_high' : (v === 'hybrid_high' ? 'hybrid_high' : 'auto_chord'); }
  function normalizeArrDensity(v) { return (v === 'minimal' || v === 'rich') ? v : 'balanced'; }
  function syncArrangementUI() {
    var v = $('opt-vocal-arrangement'), i = $('opt-instrument-arrangement');
    var vg = $('group-vocal-arrangement'), ig = $('group-instrument-arrangement');
    var vs = $('opt-vocal-style'), is = $('opt-instrument-style'), dens = $('opt-arrangement-density');
    if (v && i && v.checked && i.checked) i.checked = false;
    var vocalOn = !!(v && v.checked), instOn = !!(i && i.checked && !vocalOn);
    if (vg) { vg.classList.toggle('is-on', vocalOn); vg.classList.toggle('is-off', !vocalOn); }
    if (ig) { ig.classList.toggle('is-on', instOn); ig.classList.toggle('is-off', !instOn); }
    if (vs) vs.disabled = !vocalOn; if (is) is.disabled = !instOn; if (dens) dens.disabled = !instOn;
    if (v) v.setAttribute('aria-checked', vocalOn ? 'true' : 'false');
    if (i) i.setAttribute('aria-checked', instOn ? 'true' : 'false');
  }
  function setArrangementMode(mode) {
    var p = arrangementParts(mode);
    var v = $('opt-vocal-arrangement'), i = $('opt-instrument-arrangement');
    if (v) v.checked = !!p.vocal; if (i) i.checked = !!p.inst;
    var target = p.vocal ? $('opt-vocal-style') : (p.inst ? $('opt-instrument-style') : null);
    if (target) target.value = normalizeArrStyle(p.style);
    syncArrangementUI();
  }
  function applyRequestPrefs() {
    var p = S.jobReqPrefs;
    if (!p || typeof p !== 'object') return;
    var pairs = [['opt-piano-only', 'pianoOnly'], ['opt-preview', 'preview'], ['opt-export-png', 'exportPng'], ['opt-always-local', 'alwaysLocal']];
    pairs.forEach(function (pair) {
      var el = $(pair[0]);
      if (el && !el.disabled && typeof p[pair[1]] === 'boolean') el.checked = p[pair[1]];
    });
    var vs = $('opt-vocal-style'), is = $('opt-instrument-style');
    if (typeof p.arrangement === 'string') {
      var pp = arrangementParts(p.arrangement);
      if (vs) vs.value = normalizeArrStyle(p.vocalStyle || (pp.vocal ? pp.style : 'auto_chord'));
      if (is) is.value = normalizeArrStyle(p.instrumentStyle || (pp.inst ? pp.style : 'auto_chord'));
      setArrangementMode(p.arrangement);
    } else { if (vs) vs.value = normalizeArrStyle(p.vocalStyle); if (is) is.value = normalizeArrStyle(p.instrumentStyle); syncArrangementUI(); }
    var dens = $('opt-arrangement-density'); if (dens) dens.value = normalizeArrDensity(p.arrangementDensity);
    var vc = $('opt-vocal-clean'); if (vc) vc.value = p.vocalClean === true ? 'clean' : 'full';
  }

  var S = {
    view: 'transcribe',
    bootLoaded: false,
    bootAttempts: 0,
    bootTimer: null,
    version: '1.0.0',
    library: {
      scope: 'all', q: '', items: [], counts: defaultCounts(), loaded: false, loading: false,
      error: false, reqSeq: 0, retryTimer: null, retryAttempts: 0, visibleCount: 0
    },
    songCache: new Map(),
    selectedId: null,
    lastJobReq: null,
    gpuPackUrl: 'https://github.com/YintaTriss/sky-piano-assistant/releases/tag/v1.0.0',
    selectionPending: null,
    selectionChangedAt: 0,
    lastResult: null,
    player: defaultPlayer(),
    playerStamp: 0,
    sky: { detected: false, title: '' },
    skyKnown: false,
    noticeAt: undefined,
    job: null,
    queue: null,
    jobKnown: false,
    jobReqPrefs: loadRequestPrefs(),
    engineLocal: null,
    backgroundPlay: true,
    sameKeyGuard: 'off',
    playMode: 'once',
    libDragId: null,
    libDragMoved: false,
    longHold: false,
    preciseTiming: false,
    focusLossPause: false,
    playbackSpeed: 1.0,
    overlayEnabled: false,
    autoNextTimer: null,
    autoNextHandled: false,
    autoAdvancing: false,
    audition: null,
    auditionLoop: false,
    auditionLoading: false,
    auditionStartMs: 0,
    auditionDragging: false,
    auditionDragMs: 0,
    playStartMs: 0,
    playDragging: false,
    playDragMs: 0,
    playingAfterScrub: false,
    playSeeking: false,
    lastJobId: null,
    jobPhase: 'idle',
    logsOpen: false,
    cancelling: false,
    lastLogsText: '',
    submitting: false,
    uploading: false,
    attachment: null,
    countdownMax: 0,
    lastCountdownNum: null,
    controlBusy: false,
    favoriting: false,
    aboutOpen: false,
    aboutReturnFocus: null,
    lastPlayingKey: '',
    lastToastText: '',
    lastToastAt: 0,
    libSearchTimer: null,
    playerTimer: null,
    playerInFlight: false,
    playerFailures: 0,
    playerQueued: false,
    jobTimer: null,
    jobInFlight: false,
    jobFailures: 0,
    dropDepth: 0,
    hotkeys: { start: 'F5', pause: 'F6', stop: 'F7' },
    elapsedTimer: null,
    kbTimer: null,
    keyEls: []
  };

  /* ---------- 通用小工具 ---------- */
  function pad2(n) { return n < 10 ? '0' + n : String(n); }
  function clampNum(v, min, max) { v = Number(v); if (!isFinite(v)) return min; return Math.min(max, Math.max(min, v)); }
  function isFiniteNum(v) { return v !== null && v !== '' && v !== undefined && isFinite(Number(v)); }

  function esc(value) {
    return String(value === null || value === undefined ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatPlayTime(ms) {
    var total = Math.max(0, Math.floor((isFiniteNum(ms) ? Number(ms) : 0) / 1000));
    var h = Math.floor(total / 3600);
    var m = Math.floor((total % 3600) / 60);
    var s = total % 60;
    if (h > 0) return h + ':' + pad2(m) + ':' + pad2(s);
    return m + ':' + pad2(s);
  }

  function formatElapsed(sec) {
    var v = isFiniteNum(sec) ? Math.max(0, Number(sec)) : 0;
    if (v < 60) return v.toFixed(1) + ' 秒';
    var m = Math.floor(v / 60);
    var s = Math.floor(v % 60);
    if (m >= 60) { var h = Math.floor(m / 60); m = m % 60; return h + ' 小时 ' + m + ' 分'; }
    return m + ' 分 ' + pad2(s) + ' 秒';
  }

  function formatNumber(n) {
    if (!isFiniteNum(n)) return '—';
    return Math.round(Number(n)).toLocaleString('en-US');
  }

  function formatBpm(n) {
    if (!isFiniteNum(n) || Number(n) <= 0) return '—';
    var v = Number(n);
    if (Math.abs(v - Math.round(v)) < 0.05) return String(Math.round(v));
    return v.toFixed(1);
  }

  function formatSize(bytes) {
    if (!isFiniteNum(bytes) || Number(bytes) < 0) return '';
    var b = Number(bytes);
    if (b < 1024) return Math.round(b) + ' B';
    if (b < 1024 * 1024) return (b / 1024).toFixed(1) + ' KB';
    return (b / 1048576).toFixed(1) + ' MB';
  }

  function baseName(p) {
    var s = String(p === null || p === undefined ? '' : p).trim();
    while (s.length > 1 && (s.charAt(s.length - 1) === '/' || s.charAt(s.length - 1) === BACKSLASH)) s = s.slice(0, -1);
    var a = s.lastIndexOf('/');
    var b = s.lastIndexOf(BACKSLASH);
    var idx = Math.max(a, b);
    return idx >= 0 ? s.slice(idx + 1) : s;
  }

  function pitchLabel(level) {
    var n = Number(level);
    if (!isFinite(n) || n < 0 || n > 11) return '—';
    return NOTE_SHORT[Math.round(n)] + ' 调';
  }

  function songTone(song) {
    var key = String((song && (song.id || song.title)) || 'sky');
    var h = 0;
    for (var i = 0; i < key.length; i++) { h = (h * 31 + key.charCodeAt(i)) % 1000003; }
    return h % 6;
  }

  /* ---------- 网络请求与连接状态 ---------- */
  function setConn(state) {
    var pill = $('conn-pill');
    if (!pill) return;
    if (pill.dataset.state === state) return;
    pill.dataset.state = state;
    var text = state === 'online' ? '服务已连接' : (state === 'offline' ? '连接中断 · 正在重试…' : '正在连接服务…');
    var t = $('conn-text');
    if (t) t.textContent = text;
  }
  function netUp() { S.playerFailures = 0; setConn('online'); }
  function netDown() { setConn('offline'); }

  function apiError(data, fallback) {
    var info = (data && data.error && typeof data.error === 'object') ? data.error : {};
    var err = new Error(info.message || fallback || '操作失败，请稍后重试');
    err.code = info.code || 'UNKNOWN';
    err.data = data || null;
    return err;
  }

  async function request(path, opts) {
    opts = opts || {};
    var init = { method: opts.method || 'GET', cache: 'no-store', headers: {} };
    if (typeof Blob !== 'undefined' && opts.body instanceof Blob) {
      init.body = opts.body;
    } else if (opts.json !== undefined) {
      // 兼容调用方传 { json: {...} } 的写法（selection / favorite / player 控制 / open 等）
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.json);
    } else if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    var timer = null;
    var ctrl = null;
    try { ctrl = new AbortController(); } catch (e) { ctrl = null; }
    if (ctrl) {
      init.signal = ctrl.signal;
      timer = setTimeout(function () { try { ctrl.abort(); } catch (e) { /* ignore */ } }, opts.timeout || 15000);
    }
    var res;
    try {
      res = await fetch(path, init);
    } catch (err) {
      if (timer) clearTimeout(timer);
      netDown();
      var e1 = new Error('无法连接到本地服务，请确认 Sky弹琴助手 正在运行');
      e1.network = true;
      throw e1;
    }
    if (timer) clearTimeout(timer);
    var data;
    try {
      data = await res.json();
    } catch (e2) {
      netDown();
      var e3 = new Error('本地服务返回了无法识别的内容，请稍后重试');
      e3.network = true;
      throw e3;
    }
    netUp();
    if (!data || typeof data !== 'object') {
      var e4 = new Error('本地服务返回了无法识别的内容，请稍后重试');
      e4.network = true;
      throw e4;
    }
    return data;
  }

  /* ---------- Toast 通知（全部使用 textContent 写入文本） ---------- */
  function toast(message, type, opts) {
    type = (type === 'success' || type === 'error' || type === 'warn' || type === 'info') ? type : 'info';
    var container = $('toast-container');
    if (!container) return;
    var text = String(message === null || message === undefined ? '' : message).trim();
    if (!text) return;
    for (var ti = 0; ti < container.children.length; ti++) {
      var oldEl = container.children[ti];
      if (oldEl.classList.contains('is-leaving')) continue;
      var oldTxt = qs('.toast-text', oldEl);
      if (oldTxt && oldTxt.textContent === text) return;
    }
    var now = Date.now();
    if (S.lastToastText === text && now - S.lastToastAt < 900) return;
    S.lastToastText = text;
    S.lastToastAt = now;
    var ttl = (opts && opts.ttl) || (type === 'error' ? 6200 : type === 'warn' ? 5200 : type === 'success' ? 4200 : 3800);
    var el = document.createElement('div');
    el.className = 'toast toast-' + type;
    el.setAttribute('role', type === 'error' ? 'alert' : 'status');
    var ico = document.createElement('span');
    ico.className = 'toast-ico';
    ico.setAttribute('aria-hidden', 'true');
    ico.innerHTML = '<svg class="icon"><use href="#i-' + (TOAST_ICONS[type] || 'info') + '"></use></svg>';
    var txt = document.createElement('div');
    txt.className = 'toast-text';
    txt.textContent = text;
    var close = document.createElement('button');
    close.type = 'button';
    close.className = 'toast-close';
    close.setAttribute('aria-label', '关闭通知');
    close.title = '关闭';
    close.innerHTML = '<svg class="icon"><use href="#i-x"></use></svg>';
    var bar = document.createElement('span');
    bar.className = 'toast-bar';
    bar.setAttribute('aria-hidden', 'true');
    el.style.setProperty('--toast-ttl', ttl + 'ms');
    el.appendChild(ico);
    el.appendChild(txt);
    el.appendChild(close);
    el.appendChild(bar);
    while (container.children.length >= 4) container.removeChild(container.firstElementChild);
    container.appendChild(el);
    var dismissed = false;
    var timer = null;
    function dismiss() {
      if (dismissed) return;
      dismissed = true;
      clearTimeout(timer);
      el.classList.add('is-leaving');
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 260);
    }
    timer = setTimeout(dismiss, ttl);
    close.addEventListener('click', dismiss);
  }

  /* ---------- 复制到剪贴板（带降级方案） ---------- */
  async function copyToClipboard(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (e) { /* 降级到 execCommand */ }
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      ta.style.top = '0';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      try { ta.setSelectionRange(0, text.length); } catch (e) { /* ignore */ }
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      document.body.removeChild(ta);
      return ok;
    } catch (e) {
      return false;
    }
  }

  /* ---------- 初始化：bootstrap / 快捷键 / 数量显示 ---------- */
  function clampInt(value, min, max, fallback) {
    var n = parseInt(value, 10);
    if (!isFinite(n)) return fallback;
    return Math.min(max, Math.max(min, n));
  }
  function normalizeNumberInput(input, min, max, fallback, decimals) {
    if (!input) return fallback;
    var raw = String(input.value).trim();
    var n = Number(raw);
    if (raw === '' || !isFinite(n)) n = fallback;
    n = Math.min(max, Math.max(min, n));
    if (decimals !== undefined) { var p = Math.pow(10, decimals); n = Math.round(n * p) / p; }
    input.value = String(n);
    return n;
  }
  function trimNum(v) { return String(Math.round(Number(v) * 10000) / 10000); }

  function applyHotkeys() {
    qsa('[data-hotkey="start"]').forEach(function (el) { el.textContent = S.hotkeys.start; });
    qsa('[data-hotkey="pause"]').forEach(function (el) { el.textContent = S.hotkeys.pause || 'F6'; });
    qsa('[data-hotkey="stop"]').forEach(function (el) { el.textContent = S.hotkeys.stop; });
    var kp = $('kbd-play'); if (kp) kp.textContent = S.hotkeys.start;
    var kpa = $('kbd-pause'); if (kpa) kpa.textContent = S.hotkeys.pause || 'F6';
    var ks = $('kbd-stop'); if (ks) ks.textContent = S.hotkeys.stop;
  }

  function applyBootstrap(data) {
    var app = (data && data.app && typeof data.app === 'object') ? data.app : {};
    var ver = app.version ? String(app.version).replace(/^v/i, '') : '1.0.0';
    S.version = ver || '1.0.0';
    var av = $('app-version'); if (av) av.textContent = 'v' + S.version;
    var abv = $('about-version'); if (abv) abv.textContent = 'v' + S.version;
    var hk = (data && data.hotkeys && typeof data.hotkeys === 'object') ? data.hotkeys : {};
    if (hk.start) S.hotkeys.start = String(hk.start);
    if (hk.pause) S.hotkeys.pause = String(hk.pause);
    if (hk.stop) S.hotkeys.stop = String(hk.stop);
    if (Object.prototype.hasOwnProperty.call(data || {}, 'backgroundPlay')) S.backgroundPlay = !!(data && data.backgroundPlay);
    if (Object.prototype.hasOwnProperty.call(data || {}, 'sameKeyGuard')) S.sameKeyGuard = normalizeGuardMode(data && data.sameKeyGuard);
    if (Object.prototype.hasOwnProperty.call(data || {}, 'playMode')) S.playMode = normalizePlayMode(data && data.playMode);
    readPlaybackSettings(data || {});
    applyHotkeys();
    syncPlayModeUI();
    syncBackgroundUI();
    if (data && data.library && typeof data.library === 'object') updateCounts(data.library);
    var eng = (data && data.engine && typeof data.engine === 'object') ? data.engine : null;
    if (eng && eng.local && typeof eng.local === 'object') {
      S.engineLocal = eng.local;
      var avail = !!eng.local.available;
      var cb = $('opt-always-local'), card = $('card-always-local'), desc = $('opt-always-local-desc');
      if (cb) { cb.disabled = !avail; if (!avail) cb.checked = false; }
      if (card) { card.classList.toggle('is-disabled', !avail); card.setAttribute('aria-disabled', avail ? 'false' : 'true'); }
      if (desc) {
        if (avail) desc.textContent = '默认自动：≤15 分钟走云端，超过 15 分钟自动改用本地转谱；开启后所有音频都在本机转谱、不上传云端';
        else desc.textContent = '本机转谱组件不可用' + (eng.local.reason ? '（' + eng.local.reason + '）' : '') + '，暂时只能使用云端转谱（≤15 分钟）';
      }
    }
  }

  async function loadBootstrap() {
    if (S.bootLoaded) return;
    S.bootAttempts++;
    try {
      var data = await request('/api/bootstrap', { timeout: 8000 });
      if (!data.ok) throw apiError(data, '初始化失败');
      S.bootLoaded = true;
      applyBootstrap(data);
    } catch (err) {
      var delay = Math.min(5000, 800 + S.bootAttempts * 650);
      if (S.bootTimer) clearTimeout(S.bootTimer);
      S.bootTimer = setTimeout(loadBootstrap, delay);
    }
  }

  function updateCounts(counts) {
    if (!counts || typeof counts !== 'object') return;
    var c = S.library.counts;
    ['all', 'mine', 'favorites', 'skipped'].forEach(function (k) {
      if (isFiniteNum(counts[k])) c[k] = Math.max(0, Math.round(Number(counts[k])));
    });
    renderCounts();
  }

  function renderCounts() {
    var c = S.library.counts;
    var ca = $('count-all'); if (ca) ca.textContent = formatNumber(c.all);
    var cm = $('count-mine'); if (cm) cm.textContent = formatNumber(c.mine);
    var cf = $('count-favorites'); if (cf) cf.textContent = formatNumber(c.favorites);
    var badge = $('nav-lib-count');
    if (badge) {
      if (c.all > 0) { badge.hidden = false; badge.textContent = c.all > 9999 ? '9999+' : formatNumber(c.all); }
      else { badge.hidden = true; badge.textContent = '0'; }
    }
    var sk = $('library-skipped');
    if (sk) {
      if (c.skipped > 0) {
        sk.hidden = false;
        sk.textContent = '已忽略 ' + c.skipped + ' 个无法解析的文件';
        sk.title = '曲库扫描时有 ' + c.skipped + ' 个文件无法解析，已自动跳过。';
      } else { sk.hidden = true; sk.textContent = ''; }
    }
  }

  /* ---------- 视图切换 ---------- */
  function setView(view, opts) {
    opts = opts || {};
    if (view !== 'transcribe' && view !== 'player') return;
    var changed = S.view !== view;
    S.view = view;
    qsa('.view').forEach(function (el) { el.classList.toggle('active', el.id === 'view-' + view); });
    qsa('.nav-item').forEach(function (btn) {
      var on = btn.dataset.view === view;
      btn.classList.toggle('active', on);
      if (on) btn.setAttribute('aria-current', 'page'); else btn.removeAttribute('aria-current');
    });
    if (view === 'player') {
      queuePlayerRefresh(0);
      if (changed && S.library.loaded && !S.library.loading) refreshLibrary({ silent: true });
      var v = $('view-player'); if (v && opts.scrollTop) v.scrollTop = 0;
    }
    if (view === 'player') tickKeyboard(); else clearLitKeys();
  }

  /* ---------- 关于与致谢 ---------- */
  function openAbout() {
    if (S.aboutOpen) return;
    S.aboutOpen = true;
    S.aboutReturnFocus = document.activeElement;
    var modal = $('about-modal');
    if (modal) modal.hidden = false;
    document.body.classList.add('modal-open');
    setTimeout(function () { var d = $('about-dialog'); if (d) { try { d.focus(); } catch (e) { /* ignore */ } } }, 40);
  }
  function closeAbout() {
    if (!S.aboutOpen) return;
    S.aboutOpen = false;
    var modal = $('about-modal');
    if (modal) modal.hidden = true;
    document.body.classList.remove('modal-open');
    var el = S.aboutReturnFocus;
    S.aboutReturnFocus = null;
    if (el && typeof el.focus === 'function') { try { el.focus(); } catch (e) { /* ignore */ } }
  }
  function trapAboutFocus(e) {
    var dialog = $('about-dialog');
    if (!dialog) return;
    var items = qsa('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])', dialog).filter(function (el) {
      return !el.disabled && el.offsetParent !== null;
    });
    if (!items.length) { e.preventDefault(); return; }
    var first = items[0];
    var last = items[items.length - 1];
    var active = document.activeElement;
    if (e.shiftKey) {
      if (active === first || active === dialog || !dialog.contains(active)) { e.preventDefault(); last.focus(); }
    } else if (active === last || !dialog.contains(active)) {
      e.preventDefault(); first.focus();
    }
  }

  /* ---------- 拖拽本地文件到页面 → 上传 → 作为音源 ---------- */
  function dragHasFiles(e) {
    var dt = e.dataTransfer;
    if (!dt) return false;
    var types = dt.types;
    if (!types) return false;
    for (var i = 0; i < types.length; i++) { if (types[i] === 'Files') return true; }
    return false;
  }
  function showDropOverlay() {
    var o = $('drop-overlay');
    if (!o) return;
    o.hidden = false;
    o.setAttribute('aria-hidden', 'false');
  }
  function hideDropOverlay() {
    S.dropDepth = 0;
    var o = $('drop-overlay');
    if (!o) return;
    o.hidden = true;
    o.setAttribute('aria-hidden', 'true');
  }
  function initDropzone() {
    window.addEventListener('dragenter', function (e) {
      if (!dragHasFiles(e)) return;
      e.preventDefault();
      if (S.aboutOpen) return;
      S.dropDepth++;
      showDropOverlay();
    });
    window.addEventListener('dragover', function (e) {
      if (!dragHasFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) { try { e.dataTransfer.dropEffect = 'copy'; } catch (err) { /* ignore */ } }
    });
    window.addEventListener('dragleave', function (e) {
      if (S.dropDepth <= 0) return;
      S.dropDepth--;
      if (S.dropDepth <= 0) hideDropOverlay();
    });
    window.addEventListener('drop', function (e) {
      var hadFiles = dragHasFiles(e) || (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0);
      if (!hadFiles) return;
      e.preventDefault();
      hideDropOverlay();
      if (S.aboutOpen) return;
      var files = e.dataTransfer ? e.dataTransfer.files : null;
      if (files && files.length > 0) handleDroppedFile(files[0], files.length);
    });
    window.addEventListener('dragend', function () { hideDropOverlay(); });
    window.addEventListener('blur', function () { if (S.dropDepth > 0) hideDropOverlay(); });
  }

  async function handleDroppedFile(file, count) {
    if (!file) return;
    if (S.uploading) { toast('已有文件正在导入，请稍候片刻再试。', 'info'); return; }
    setView('transcribe');
    if (count > 1) toast('一次只能处理一个文件，已为你选择第一个：' + file.name, 'info');
    var displayName = file.name || '未命名文件';
    S.uploading = true;
    S.attachment = { name: displayName, size: file.size, path: null, status: 'uploading', via: 'drop' };
    updateFileChip();
    syncTranscribeButtons();
    try {
      var data = await request('/api/upload?name=' + encodeURIComponent(displayName), { method: 'POST', body: file, timeout: 240000 });
      if (!data.ok) throw apiError(data, '文件导入失败');
      if (!data.path) throw apiError({ error: { message: '本地服务没有返回文件路径' } }, '文件导入失败');
      S.uploading = false;
      S.attachment = { name: data.name || displayName, size: isFiniteNum(data.size) ? Number(data.size) : file.size, path: String(data.path), status: 'ready', via: 'drop' };
      var ta = $('source-input');
      if (ta) ta.value = String(data.path);
      clearSourceError();
      updateFileChip();
      syncTranscribeButtons();
      toast('已导入本地文件：' + (data.name || displayName), 'success');
    } catch (err) {
      S.uploading = false;
      S.attachment = null;
      updateFileChip();
      syncTranscribeButtons();
      toast('文件导入失败：' + err.message, 'error');
    }
  }

  function updateFileChip() {
    var chip = $('file-chip');
    if (!chip) return;
    var a = S.attachment;
    if (!a) { chip.hidden = true; return; }
    chip.hidden = false;
    var uploading = a.status === 'uploading';
    chip.classList.toggle('is-uploading', uploading);
    var ico = $('file-chip-ico');
    if (ico) ico.innerHTML = uploading ? '<span class="chip-spinner"></span>' : icon('file-music');
    var nameEl = $('file-chip-name'); if (nameEl) nameEl.textContent = a.name || '未命名文件';
    var metaEl = $('file-chip-meta');
    if (metaEl) {
      var sizeText = formatSize(a.size);
      if (uploading) metaEl.textContent = '正在导入本地文件…';
      else if (a.via === 'pick') metaEl.textContent = '已选择本地文件' + (sizeText ? ' · ' + sizeText : '') + ' · 将直接读取该路径';
      else metaEl.textContent = '已导入本地文件' + (sizeText ? ' · ' + sizeText : '') + ' · 已自动填入音源';
    }
    var clearBtn = $('file-chip-clear');
    if (clearBtn) { clearBtn.hidden = uploading; clearBtn.disabled = uploading; }
  }

  function syncTranscribeButtons() {
    var btn = $('btn-transcribe');
    if (!btn) return;
    var running = !!(S.job && S.job.state === 'running');
    var queued = !!(S.queue && Number(S.queue.pendingCount) > 0);
    var busy = !!S.submitting;
    btn.disabled = busy;
    btn.classList.toggle('is-busy', busy);
    btn.title = (running || queued) ? '当前任务不会中断；提交后会进入 FIFO 队列，前一个结束后自动开始' : '开始扒谱（可连续提交多个任务排队）';
    var label = $('btn-transcribe-text');
    if (label) label.textContent = busy ? '正在提交…' : ((running || queued) ? '加入扒谱队列' : '开始扒谱');
    var pick = $('btn-pick-file');
    if (pick) pick.disabled = S.uploading || S.submitting || !!S.pickBusy;
    var outBtn = $('btn-pick-outdir');
    if (outBtn) outBtn.disabled = !!S.pickBusy;
  }

  function clearSourceError() {
    var err = $('source-error'); if (err) err.hidden = true;
    var box = $('source-box'); if (box) box.classList.remove('is-error');
    var ta = $('source-input'); if (ta) ta.removeAttribute('aria-invalid');
  }
  function showSourceError(msg) {
    var err = $('source-error');
    var txt = $('source-error-text');
    if (txt) txt.textContent = msg || '请先粘贴视频链接，或选择一个本地文件。';
    if (err) err.hidden = false;
    var ta = $('source-input'); if (ta) ta.setAttribute('aria-invalid', 'true');
    var box = $('source-box');
    if (box) { box.classList.remove('is-error'); void box.offsetWidth; box.classList.add('is-error'); }
  }

  async function pickLocalFile() {
    if (S.uploading || S.submitting || S.pickBusy) return;
    S.pickBusy = true;
    syncTranscribeButtons();
    try {
      var data = await request('/api/pick-file?kind=media', { timeout: 300000 });
      if (!data.ok) throw apiError(data, '无法打开文件选择窗口');
      if (data.path) {
        var ta = $('source-input');
        if (ta) { ta.value = String(data.path); try { ta.focus(); } catch (e) { /* ignore */ } }
        clearSourceError();
        S.attachment = { name: baseName(data.path) || String(data.path), size: null, path: String(data.path), status: 'ready', via: 'pick' };
        updateFileChip();
      }
    } catch (err) {
      toast('选择文件失败：' + err.message, 'error');
    } finally {
      S.pickBusy = false;
      syncTranscribeButtons();
    }
  }

  async function pickOutDir() {
    if (S.pickBusy) return;
    S.pickBusy = true;
    syncTranscribeButtons();
    try {
      var data = await request('/api/pick-folder', { timeout: 300000 });
      if (!data.ok) throw apiError(data, '无法打开文件夹选择窗口');
      if (data.path) {
        var input = $('opt-out-dir');
        if (input) input.value = String(data.path);
        updateAdvancedSummary();
      }
    } catch (err) {
      toast('选择文件夹失败：' + err.message, 'error');
    } finally {
      S.pickBusy = false;
      syncTranscribeButtons();
    }
  }

  /* ---------- 选项卡片 / PNG 子面板 / 高级折叠 / 步进器 ---------- */
  function syncOptionCards() {
    var pairs = [['opt-piano-only', 'card-piano-only'], ['opt-preview', 'card-preview'], ['opt-export-png', 'card-export-png'], ['opt-always-local', 'card-always-local']];
    pairs.forEach(function (p) {
      var input = $(p[0]), card = $(p[1]);
      if (input && card) card.classList.toggle('is-checked', !!input.checked);
    });
    var exp = $('opt-export-png');
    var open = !!(exp && exp.checked);
    var panel = $('png-panel');
    if (panel) {
      panel.dataset.open = open ? 'true' : 'false';
      panel.setAttribute('aria-hidden', open ? 'false' : 'true');
      try { panel.inert = !open; } catch (e) { /* ignore */ }
    }
  }

  function toggleAdvanced(force) {
    var btn = $('btn-advanced'), panel = $('advanced-panel');
    if (!btn || !panel) return;
    var open = typeof force === 'boolean' ? force : btn.getAttribute('aria-expanded') !== 'true';
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    panel.dataset.open = open ? 'true' : 'false';
    panel.setAttribute('aria-hidden', open ? 'false' : 'true');
    try { panel.inert = !open; } catch (e) { /* ignore */ }
  }

  function updateAdvancedSummary() {
    var el = $('advanced-summary');
    if (!el) return;
    var pitch = clampInt($('opt-pitch-level') ? $('opt-pitch-level').value : 0, 0, 11, 0);
    var maxPolyRaw = $('opt-max-poly') ? Number($('opt-max-poly').value) : 0;
    var maxPoly = (String($('opt-max-poly') ? $('opt-max-poly').value : '').trim() === '' || !isFinite(maxPolyRaw)) ? 0 : Math.min(15, Math.max(0, Math.round(maxPolyRaw)));
    var gridRaw = $('opt-grid') ? Number($('opt-grid').value) : 0.25;
    var grid = (String($('opt-grid') ? $('opt-grid').value : '').trim() === '' || !isFinite(gridRaw)) ? 0.25 : Math.min(2, Math.max(0, Math.round(gridRaw * 10000) / 10000));
    var outDir = $('opt-out-dir') ? $('opt-out-dir').value.trim() : '';
    var parts = [];
    parts.push(NOTE_SHORT[pitch] + ' 调');
    parts.push(maxPoly === 0 ? '不限制同时发音' : '同时最多 ' + maxPoly + ' 音');
    parts.push(grid === 0 ? '不量化' : '网格 ' + trimNum(grid) + ' 拍');
    parts.push(outDir ? '输出到 ' + (baseName(outDir) || outDir) : '默认输出目录');
    el.textContent = parts.join(' · ');
    el.title = el.textContent;
  }

  var STEPPER_CFG = {
    'png-max-rows': { min: 1, max: 30, fallback: 8, decimals: 0 },
    'opt-max-poly': { min: 0, max: 15, fallback: 0, decimals: 0 }
  };
  function syncStepperStates() {
    qsa('.stepper').forEach(function (st) {
      var input = qs('input', st);
      if (!input) return;
      var min = Number(input.min), max = Number(input.max);
      var empty = String(input.value).trim() === '';
      var v = Number(input.value);
      qsa('.step-btn', st).forEach(function (b) {
        var dir = Number(b.dataset.step);
        b.disabled = !empty && isFinite(v) && (dir < 0 ? v <= min : v >= max);
      });
    });
  }
  function initSteppers() {
    qsa('.stepper').forEach(function (st) {
      var input = qs('input', st);
      if (!input || !STEPPER_CFG[input.id]) return;
      qsa('.step-btn', st).forEach(function (b) {
        b.addEventListener('click', function () {
          var cfg = STEPPER_CFG[input.id];
          var cur = normalizeNumberInput(input, cfg.min, cfg.max, cfg.fallback, cfg.decimals);
          var step = Number(input.step) || 1;
          var next = cur + Number(b.dataset.step) * step;
          next = Math.min(cfg.max, Math.max(cfg.min, next));
          if (cfg.decimals !== undefined) { var p = Math.pow(10, cfg.decimals); next = Math.round(next * p) / p; }
          input.value = String(next);
          input.dispatchEvent(new Event('change', { bubbles: true }));
        });
      });
    });
    syncStepperStates();
  }

  function onFormChanged(e) {
    var t = e.target;
    if (t && t.id === 'png-max-rows') normalizeNumberInput(t, 1, 30, 8, 0);
    else if (t && t.id === 'opt-max-poly') normalizeNumberInput(t, 0, 15, 0, 0);
    else if (t && t.id === 'opt-grid') normalizeNumberInput(t, 0, 2, 0.25, 4);
    syncOptionCards();
    updateAdvancedSummary();
    syncStepperStates();
  }
  function onFormInput(e) {
    var t = e.target;
    if (t && t.id === 'opt-out-dir') updateAdvancedSummary();
  }

  /* ---------- 扒谱：收集参数、提交、取消、轮询 ---------- */
  function collectRequest() {
    var src = $('source-input').value.trim();
    var name = $('song-name').value.trim();
    var author = $('song-author').value.trim();
    var pianoOnly = $('opt-piano-only').checked;
    var exportPng = $('opt-export-png').checked;
    var preview = $('opt-preview').checked;
    var alwaysLocal = !!($('opt-always-local') && $('opt-always-local').checked);
    var vocalArr = !!($('opt-vocal-arrangement') && $('opt-vocal-arrangement').checked);
    var instArr = !!($('opt-instrument-arrangement') && $('opt-instrument-arrangement').checked);
    var vocalStyle = normalizeArrStyle($('opt-vocal-style') && $('opt-vocal-style').value);
    var instStyle = normalizeArrStyle($('opt-instrument-style') && $('opt-instrument-style').value);
    var arrangement = vocalArr ? vocalStyle : (instArr ? ('instrumental_' + instStyle) : 'off');
    var arrangementDensity = normalizeArrDensity($('opt-arrangement-density') && $('opt-arrangement-density').value);
    var pngMode = ($('png-mode-numbers') && $('png-mode-numbers').checked) ? 'numbers' : 'keys';
    var pngLight = $('opt-png-light').checked;
    var pngMaxRows = normalizeNumberInput($('png-max-rows'), 1, 30, 8, 0);
    var pitchLevel = clampInt($('opt-pitch-level').value, 0, 11, 0);
    var maxPoly = normalizeNumberInput($('opt-max-poly'), 0, 15, 0, 0);
    var grid = normalizeNumberInput($('opt-grid'), 0, 2, 0.25, 4);
    var outDir = $('opt-out-dir').value.trim();
    var body = {
      source: src,
      pianoOnly: !!pianoOnly,
      exportPng: !!exportPng,
      pngMode: pngMode,
      pngLight: !!pngLight,
      pngMaxRows: pngMaxRows,
      preview: !!preview,
      alwaysLocal: !!alwaysLocal,
      arrangement: arrangement,
      arrangementDensity: arrangementDensity,
      vocalClean: !!($('opt-vocal-clean') && $('opt-vocal-clean').value === 'clean'),
      pitchLevel: pitchLevel,
      maxPoly: maxPoly,
      grid: grid,
      outDir: outDir
    };
    if (name) body.name = name;
    if (author) body.author = author;
    return body;
  }

  function scrollRailIntoView() {
    if (window.innerWidth > 1149) return;
    setTimeout(function () {
      var rail = qs('.rail');
      if (rail && typeof rail.scrollIntoView === 'function') {
        try { rail.scrollIntoView({ behavior: REDUCED_MOTION ? 'auto' : 'smooth', block: 'start' }); } catch (e) { /* ignore */ }
      }
    }, 90);
  }

  async function handleSubmit(e) {
    if (e) e.preventDefault();
    if (S.submitting) return;
    if (S.uploading) { toast('文件正在导入中，请稍候片刻再开始扒谱。', 'info'); return; }
    var req = collectRequest();
    if (!req.source) {
      showSourceError('请先粘贴视频链接，或选择一个本地文件。');
      var ta = $('source-input');
      if (ta) { try { ta.focus(); } catch (err) { /* ignore */ } }
      return;
    }
    clearSourceError();
    S.lastJobReq = Object.assign({}, req);
    S.submitting = true;
    syncTranscribeButtons();
    try {
      var data = await request('/api/transcribe', { method: 'POST', body: req, timeout: 20000 });
      if (!data.ok) throw apiError(data, '提交扒谱任务失败');
      S.submitting = false;
      if (data.job && data.job.state === 'queued') {
        S.jobReqPrefs = { exportPng: req.exportPng, pianoOnly: req.pianoOnly, preview: req.preview, alwaysLocal: req.alwaysLocal, arrangement: req.arrangement || 'auto_chord', arrangementDensity: req.arrangementDensity || 'balanced', vocalClean: req.vocalClean === true, vocalStyle: (($('opt-vocal-style') || {}).value) || 'auto_chord', instrumentStyle: (($('opt-instrument-style') || {}).value) || 'auto_chord' };
        saveRequestPrefs(req); syncTranscribeButtons(); pollJobNow();
        var pendingNow = (S.queue && S.queue.pendingCount) ? (Number(S.queue.pendingCount) + 1) : null;
        toast('已加入扒谱队列：' + (data.job.name || '未命名曲谱') + '。当前任务完成后会自动开始下一首，无需等待。', 'success', { ttl: 4200 });
        try { var ta = $('source-input'); if (ta) ta.value = ''; } catch (e) {}
        return;
      }
      S.cancelling = false;
      S.logsOpen = false;
      S.lastLogsText = '';
      S.lastJobId = null;
      S.jobPhase = 'idle';
      S.jobReqPrefs = { exportPng: req.exportPng, pianoOnly: req.pianoOnly, preview: req.preview, alwaysLocal: req.alwaysLocal, arrangement: req.arrangement || 'auto_chord', arrangementDensity: req.arrangementDensity || 'balanced', vocalStyle: (($('opt-vocal-style') || {}).value) || 'auto_chord', instrumentStyle: (($('opt-instrument-style') || {}).value) || 'auto_chord' };
      saveRequestPrefs(req);
      applyJob(data.job || null, { freshlySubmitted: true });
      scheduleJobPoll(document.hidden ? 900 : 330);
      scrollRailIntoView();
      toast('任务已提交，开始扒谱啦！', 'info', { ttl: 2600 });
    } catch (err) {
      S.submitting = false;
      if (err.code === 'BUSY') {
        toast(err.message || '当前已有转谱任务在进行中', 'warn');
        syncTranscribeButtons();
        pollJobNow();
        return;
      }
      toast('提交失败：' + err.message, 'error');
    } finally {
      S.submitting = false;
      syncTranscribeButtons();
    }
  }

  function updateCancelButton() {
    var btn = $('btn-cancel');
    if (!btn) return;
    btn.disabled = !!S.cancelling;
    var label = $('btn-cancel-text');
    if (label) label.textContent = S.cancelling ? '正在取消…' : '取消任务';
  }

  async function cancelJob() {
    if (S.cancelling) return;
    if (!(S.job && S.job.state === 'running')) return;
    S.cancelling = true;
    updateCancelButton();
    try {
      var data = await request('/api/job/cancel', { method: 'POST', json: {}, timeout: 15000 });
      if (!data.ok) throw apiError(data, '取消任务失败');
      S.cancelling = false;
      if (data.job) applyJob(data.job, { fromCancel: true });
      else updateCancelButton();
      pollJobNow();
    } catch (err) {
      S.cancelling = false;
      updateCancelButton();
      toast('取消任务失败：' + err.message, 'error');
    }
  }

  function renderQueuePanel(queue) {
    var panel = $('job-queue-panel'); if (!panel) return;
    var pending = (queue && Array.isArray(queue.pending)) ? queue.pending : [];
    if (!pending.length) { panel.hidden = true; panel.innerHTML = ''; return; }
    var running = !!(queue && queue.running);
    var html = '<div class="job-queue-head"><span>扒谱队列</span><span class="job-queue-count">' + (running ? '进行中 1 个 · ' : '') + '等待 ' + pending.length + ' 个</span></div>';
    for (var i = 0; i < pending.length; i++) {
      var it = pending[i] || {};
      html += '<div class="job-queue-item"><span class="job-queue-num">' + (i + 1) + '</span><span class="job-queue-name">' + esc(it.title || it.name || '未命名曲谱') + '</span><span class="job-queue-state">等待中</span></div>';
    }
    panel.hidden = false; panel.innerHTML = html;
  }
  function normalizeJob(j) {
    var raw = j && typeof j === 'object' ? j : {};
    var state = ['running', 'done', 'error', 'cancelled'].indexOf(raw.state) >= 0 ? raw.state : 'running';
    var progress = null;
    if (raw.progress && typeof raw.progress === 'object') {
      var d = Number(raw.progress.done), t = Number(raw.progress.total);
      progress = { done: isFinite(d) ? Math.max(0, d) : 0, total: isFinite(t) ? Math.max(0, t) : 0 };
    }
    var logs = Array.isArray(raw.logs) ? raw.logs.map(function (x) { return String(x); }) : [];
    var error = null;
    if (typeof raw.error === 'string' && raw.error) {
      error = { message: raw.error, hints: [], detail: '' };
    } else if (raw.error && typeof raw.error === 'object') {
      error = {
        message: String(raw.error.message || '扒谱失败'),
        hints: Array.isArray(raw.error.hints) ? raw.error.hints.map(function (x) { return String(x); }) : [],
        detail: raw.error.detail !== null && raw.error.detail !== undefined ? String(raw.error.detail) : '',
        code: raw.error.code ? String(raw.error.code) : '',
        durationMs: raw.error.durationMs !== undefined && raw.error.durationMs !== null ? Number(raw.error.durationMs) : null
      };
    }
    return {
      id: raw.id !== null && raw.id !== undefined ? String(raw.id) : '',
      state: state,
      stage: typeof raw.stage === 'string' ? raw.stage : 'prepare',
      stageMessage: typeof raw.stageMessage === 'string' ? raw.stageMessage : '',
      progress: progress,
      logs: logs,
      startedAt: isFiniteNum(raw.startedAt) ? Number(raw.startedAt) : Date.now(),
      elapsedS: isFiniteNum(raw.elapsedS) ? Math.max(0, Number(raw.elapsedS)) : 0,
      result: (raw.result && typeof raw.result === 'object') ? raw.result : null,
      error: error
    };
  }

  function jobPhase(job) {
    if (!job) return 'idle';
    if (job.state === 'running') return 'running';
    if (job.state === 'done') return job.result ? 'done' : 'error';
    if (job.state === 'cancelled') return 'cancelled';
    return 'error';
  }

  function setJobStale(stale) {
    var card = qs('.running-card');
    if (card) card.classList.toggle('is-stale', !!stale);
    var note = $('job-retry-note');
    if (note) note.hidden = !stale;
  }

  function scheduleJobPoll(delay) {
    if (S.jobTimer) clearTimeout(S.jobTimer);
    S.jobTimer = setTimeout(function () { S.jobTimer = null; pollJob(); }, Math.max(0, delay));
  }
  function pollJobNow() {
    if (S.jobInFlight) { scheduleJobPoll(140); return; }
    if (S.jobTimer) { clearTimeout(S.jobTimer); S.jobTimer = null; }
    pollJob();
  }
  async function pollJob() {
    if (S.jobInFlight) { scheduleJobPoll(240); return; }
    S.jobInFlight = true;
    try {
      var data = await request('/api/job', { timeout: 9000 });
      S.jobInFlight = false;
      if (!data.ok) throw apiError(data, '获取任务状态失败');
      S.jobKnown = true;
      S.jobFailures = 0;
      S.queue = data.queue || null; renderQueuePanel(S.queue);
      applyJob(data.job || null, { fromPoll: true });
      syncTranscribeButtons();
      if ((S.job && S.job.state === 'running') || (S.queue && Number(S.queue.pendingCount) > 0)) scheduleJobPoll(document.hidden ? 1100 : 350);
    } catch (err) {
      S.jobInFlight = false;
      S.jobFailures++;
      if (S.job && S.job.state === 'running') {
        setJobStale(true);
        scheduleJobPoll(Math.min(3200, 650 + S.jobFailures * 450));
      } else if (!S.jobKnown) {
        scheduleJobPoll(Math.min(5000, 900 + S.jobFailures * 600));
      }
    }
  }

  function applyJob(job, meta) {
    meta = meta || {};
    var prev = S.job;
    var prevState = prev ? prev.state : null;
    var prevId = prev ? prev.id : null;
    S.job = job ? normalizeJob(job) : null;
    var phase = jobPhase(S.job);
    var newId = S.job ? S.job.id : null;
    var structureChanged = (newId !== S.lastJobId) || (phase !== S.jobPhase);
    S.lastJobId = newId;
    S.jobPhase = phase;

    if (phase === 'running') {
      setJobStale(false);
      if (structureChanged) {
        S.cancelling = false;
        renderRunningCard(S.job);
      }
      updateRunningJob(S.job);
      syncTranscribeButtons();
      startElapsedTicker();
      return;
    }
    if (phase === 'done') {
      var justFinished = structureChanged && (prevState === 'running' || meta.freshlySubmitted || meta.fromCancel);
      if (structureChanged) {
        renderResultCard(S.job);
        if (justFinished) onJobFinished(S.job);
      }
      syncTranscribeButtons();
      return;
    }
    if (phase === 'error') {
      var justFailed = structureChanged && (prevState === 'running' || meta.freshlySubmitted);
      if (structureChanged) renderErrorCard(S.job);
      if (justFailed) {
        var jerr = S.job.error || {};
        if (jerr.code === 'LONG_AUDIO') { openLongAudioDialog(jerr); }
        else { toast('扒谱没有成功：' + (jerr.message || '未知错误'), 'error', { ttl: 5200 }); }
      }
      syncTranscribeButtons();
      return;
    }
    if (phase === 'cancelled') {
      if (structureChanged) renderCancelCard(S.job);
      syncTranscribeButtons();
      return;
    }
    /* idle */
    renderIdleRail();
    syncTranscribeButtons();
  }

  function onJobFinished(job) {
    var res = job && job.result ? job.result : null;
    var title = (res && res.title) ? String(res.title) : '未命名曲谱';
    var added = !!(res && res.songId);
    toast('《' + title + '》扒谱完成！' + (added ? ' 已收入「我的曲谱」' : ''), 'success', { ttl: 5000 });
    refreshLibrary({ silent: true });
  }

  function startElapsedTicker() {
    if (S.elapsedTimer) return;
    S.elapsedTimer = setInterval(function () {
      if (!S.job || S.job.state !== 'running') return;
      var el = $('job-elapsed');
      if (!el) return;
      var sec = Math.max(0, (Date.now() - S.job.startedAt) / 1000);
      el.textContent = formatElapsed(sec);
    }, 100);
  }

  /* ---------- 扒谱状态卡片渲染 ---------- */
  function renderIdleRail() {
    var dyn = $('job-dynamic');
    if (dyn) dyn.innerHTML = '';
    var guide = $('guide-card');
    if (guide) guide.hidden = false;
    S.lastJobId = null;
    S.jobPhase = 'idle';
    S.logsOpen = false;
    S.lastLogsText = '';
    S.cancelling = false;
    S.lastResult = null;
  }

  function stageIndex(stage) { return STAGES.indexOf(stage); }

  function computeStepStates(job) {
    var states = ['pending', 'pending', 'pending', 'pending'];
    var stage = job.stage;
    var prefs = S.jobReqPrefs || {};
    var wantPng = prefs.exportPng === true ? true : (prefs.exportPng === false ? false : null);
    var result = job.result;
    var i;
    if (job.state === 'done') {
      for (i = 0; i < 4; i++) states[i] = 'done';
      var pngCount = result && Array.isArray(result.pngPaths) ? result.pngPaths.length : 0;
      var pngSkipped = !!(result && result.pngSkipped);
      if (pngCount > 0) states[3] = 'done';
      else if (wantPng === false || pngSkipped || wantPng === null) states[3] = 'skipped';
    } else if (job.state === 'cancelled') {
      var ci = stageIndex(stage);
      for (i = 0; i < 4; i++) states[i] = i < ci ? 'done' : 'pending';
    } else if (job.state === 'error') {
      var ei = stageIndex(stage);
      for (i = 0; i < 4; i++) states[i] = i < ei ? 'done' : (i === ei ? 'failed' : 'pending');
    } else {
      var ai = stage === 'done' ? 4 : stageIndex(stage);
      for (i = 0; i < 4; i++) {
        if (i < ai) states[i] = 'done';
        else if (i === ai) states[i] = 'active';
        else states[i] = 'pending';
      }
      if (stage === 'done') states[3] = (wantPng === false ? 'skipped' : 'active');
      if (wantPng === false && ai > 3) states[3] = 'skipped';
    }
    return states;
  }

  function jobArrangement(job) {
    var a = (job && job.arrangement) || (S.jobReqPrefs && S.jobReqPrefs.arrangement) || 'off';
    a = String(a || 'off'); return (a === 'auto_chord' || a === 'continuous_high' || a === 'hybrid_high' || a === 'instrumental_auto_chord' || a === 'instrumental_continuous_high' || a === 'instrumental_hybrid_high') ? a : 'off';
  }
  function jobIsLocalOnly(job) { return !!(job && job.alwaysLocal) || !!jobArrangement(job); }
  function jobStageLabels(job) {
    var labels = {}; for (var k in STAGE_LABELS) labels[k] = STAGE_LABELS[k];
    var arr = jobArrangement(job);
    if (arr !== 'off') { labels.transcribe = '本机分离与编曲'; labels.audio = '获取音频'; }
    else if (job && job.alwaysLocal) { labels.transcribe = '本地转谱'; }
    else { labels.transcribe = '转谱（自动选引擎）'; }
    return labels;
  }
  function stageDefaultMessage(job) {
    var arr = jobArrangement(job);
    if (job.stageMessage) {
      var m0 = String(job.stageMessage);
      if (arr !== 'off' && job.stage === 'transcribe' && /^正在转谱（音频 → MIDI）/.test(m0)) return '正在本机分离人声、低音与伴奏并编排（不会上传云端）…';
      return job.stageMessage;
    }
    switch (job.stage) {
      case 'prepare': return '正在准备任务…';
      case 'audio': return '正在获取音频…';
      case 'transcribe': return arr !== 'off' ? '正在本机分离人声、低音与伴奏并编排（不会上传云端）…' : ((job && job.alwaysLocal) ? '正在本机转谱，请稍候…' : '正在转谱，请稍候…');
      case 'sheet': return '正在生成琴谱…';
      case 'png': return '正在导出图片…';
      case 'done': return '即将完成…';
      default: return '正在处理，请稍候…';
    }
  }

  function renderRunningCard(job) {
    var dyn = $('job-dynamic');
    if (!dyn) return;
    var guide = $('guide-card');
    if (guide) guide.hidden = true;
    S.logsOpen = false;
    S.lastLogsText = '';
    var labels = jobStageLabels(job); var arrMode = jobArrangement(job); var localOnly = jobIsLocalOnly(job);
    var runIcon = arrMode !== 'off' ? 'sliders' : (job && job.alwaysLocal ? 'keyboard' : 'cloud-upload');
    var stepsHtml = STAGES.map(function (st, i) {
      return '<li class="step" data-stage="' + st + '" data-testid="step-' + st + '">' +
        '<span class="step-dot" aria-hidden="true"><span class="step-num">' + (i + 1) + '</span>' +
        '<svg class="icon step-check"><use href="#i-check"></use></svg>' +
        '<svg class="icon step-cross"><use href="#i-x"></use></svg>' +
        '<svg class="icon step-dash"><use href="#i-minus"></use></svg>' +
        '<span class="step-spin"></span></span>' +
        '<span class="step-label">' + labels[st] + '</span></li>';
    }).join('');
    var html = [
      '<section class="card status-card running-card" id="running-card" data-testid="job-running" aria-label="正在扒谱">',
      '  <div class="status-head">',
      '    <div class="status-ico is-running" aria-hidden="true">' + icon(runIcon) + '</div>',
      '    <div class="status-head-copy"><div class="status-kicker">' + (arrMode !== 'off' ? 'LOCAL ARRANGEMENT' : (localOnly ? 'LOCAL TRANSCRIBING' : 'TRANSCRIBING')) + '</div><h2 class="status-title">' + (arrMode !== 'off' ? '正在本机分离与编曲' : '正在扒谱') + '<span class="dots" aria-hidden="true"><i>.</i><i>.</i><i>.</i></span></h2></div>',
      '    <div class="elapsed-chip" title="本任务已耗时"><svg class="icon" aria-hidden="true"><use href="#i-clock"></use></svg><span>已耗时</span><strong id="job-elapsed">0.0 秒</strong></div>',
      '  </div>',
      '  <ol class="steps" id="job-steps" aria-label="扒谱步骤">' + stepsHtml + '</ol>',
      '  <div class="stage-now"><span class="stage-pulse" aria-hidden="true"></span><span id="job-stage-msg" role="status"></span></div>',
      '  <div class="progress-row">',
      '    <div class="progress-track" id="job-progress" role="progressbar" aria-label="转谱进度" aria-valuemin="0" aria-valuemax="100"><div class="progress-fill" id="job-progress-fill"></div></div>',
      '    <span class="progress-pct" id="job-percent" hidden>0%</span>',
      '  </div>',
      '  <div class="running-foot">',
      '    <button type="button" class="btn btn-soft btn-cancel" id="btn-cancel"><svg class="icon" aria-hidden="true"><use href="#i-x-circle"></use></svg><span id="btn-cancel-text">取消任务</span></button>',
      '    <span class="running-note">可以切换到「曲库 · 演奏」逛逛，任务会在后台继续。</span>',
      '    <span class="job-retry" id="job-retry-note" hidden><svg class="icon" aria-hidden="true"><use href="#i-refresh"></use></svg>连接波动，正在重试…</span>',
      '  </div>',
      '  <div class="logs-block">',
      '    <button type="button" class="logs-toggle" id="btn-logs" aria-expanded="false" aria-controls="job-logs-panel"><span class="logs-toggle-label"><svg class="icon" aria-hidden="true"><use href="#i-terminal"></use></svg>运行日志<span class="logs-count" id="job-logs-count">0</span></span><svg class="icon logs-chev" aria-hidden="true"><use href="#i-chevron-down"></use></svg></button>',
      '    <div class="logs-panel" id="job-logs-panel" data-open="false" aria-hidden="true"><div class="logs-inner"><pre class="job-logs" id="job-logs" tabindex="0" aria-label="运行日志"></pre></div></div>',
      '  </div>',
      '</section>'
    ].join(NL);
    dyn.innerHTML = html;
    var btnLogs = $('btn-logs');
    if (btnLogs) btnLogs.addEventListener('click', toggleLogs);
    var btnCancel = $('btn-cancel');
    if (btnCancel) btnCancel.addEventListener('click', cancelJob);
  }

  function setLogsOpen(open) {
    S.logsOpen = !!open;
    var btn = $('btn-logs'), panel = $('job-logs-panel'), pre = $('job-logs');
    if (btn) btn.setAttribute('aria-expanded', S.logsOpen ? 'true' : 'false');
    if (panel) {
      panel.dataset.open = S.logsOpen ? 'true' : 'false';
      panel.setAttribute('aria-hidden', S.logsOpen ? 'false' : 'true');
    }
    if (S.logsOpen && pre) {
      setTimeout(function () { try { pre.scrollTop = pre.scrollHeight; } catch (e) { /* ignore */ } }, 40);
    }
  }
  function toggleLogs() { setLogsOpen(!S.logsOpen); }

  function updateRunningJob(job) {
    var card = qs('.running-card');
    if (!card) return;
    var i;
    var states = computeStepStates(job);
    var steps = qsa('.step', card);
    var labelsNow = jobStageLabels(job);
    for (i = 0; i < steps.length; i++) {
      var li = steps[i];
      var lbl = qs('.step-label', li); if (lbl && STAGES[i] && labelsNow[STAGES[i]]) lbl.textContent = labelsNow[STAGES[i]];
      var st = states[i];
      li.classList.toggle('is-done', st === 'done');
      li.classList.toggle('is-active', st === 'active');
      li.classList.toggle('is-skipped', st === 'skipped');
      li.classList.toggle('is-failed', st === 'failed');
      if (st === 'active') li.setAttribute('aria-current', 'step'); else li.removeAttribute('aria-current');
    }
    var msg = stageDefaultMessage(job);
    var msgEl = $('job-stage-msg');
    if (msgEl && msgEl.textContent !== msg) msgEl.textContent = msg;
    var track = $('job-progress'), fill = $('job-progress-fill'), pct = $('job-percent');
    if (track && fill) {
      var p = job.progress;
      var det = !!(p && isFinite(p.total) && p.total > 0);
      var mWork = String(job.stageMessage || msg || '');
      // 转谱/分离阶段进度仍为 0 时统一显示不定量跑马灯（不在 0% 停住）；有可量化进度后再显示百分比
      var separationPending = det && job.stage === 'transcribe' && Number(p.done) === 0;
      if (det && !separationPending) {
        var ratio = Math.max(0, Math.min(1, p.done / p.total));
        var widthTxt = (ratio * 100).toFixed(1) + '%';
        if (fill.style.width !== widthTxt) fill.style.width = widthTxt;
        track.classList.add('is-determinate');
        track.classList.remove('is-indeterminate');
        var pctNum = Math.round(ratio * 100);
        track.setAttribute('aria-valuenow', String(pctNum));
        track.setAttribute('aria-valuetext', pctNum + '%（已处理 ' + formatNumber(p.done) + ' / ' + formatNumber(p.total) + '）');
        if (pct) {
          pct.hidden = false;
          var pctTxt = pctNum + '%';
          if (pct.textContent !== pctTxt) pct.textContent = pctTxt;
        }
      } else {
        // 必须清掉内联 width，CSS 的 .is-indeterminate .progress-fill { width:42%; animation... } 才能生效
        if (fill.style.width) fill.style.removeProperty('width');
        track.classList.remove('is-determinate');
        track.classList.add('is-indeterminate');
        track.removeAttribute('aria-valuenow');
        track.removeAttribute('aria-valuetext');
        if (pct) pct.hidden = true;
      }
    }
    var el = $('job-elapsed');
    if (el) {
      var sec = Math.max(0, (Date.now() - job.startedAt) / 1000);
      el.textContent = formatElapsed(sec);
    }
    var logs = job.logs || [];
    var logsText = logs.length ? logs.join(NL) : '等待日志输出…';
    if (logsText !== S.lastLogsText) {
      S.lastLogsText = logsText;
      var pre = $('job-logs');
      if (pre) {
        pre.textContent = logsText;
        if (S.logsOpen) { try { pre.scrollTop = pre.scrollHeight; } catch (e) { /* ignore */ } }
      }
      var cnt = $('job-logs-count');
      if (cnt) cnt.textContent = String(logs.length);
    }
    updateCancelButton();
  }

  function verifyInfo(v) {
    if (v === null || v === undefined) return null;
    if (typeof v === 'boolean') return { text: v ? '通过' : '未通过', tone: v ? 'ok' : 'warn' };
    if (typeof v !== 'object') return { text: '已校验', tone: 'neutral' };
    var failed = false, passed = false;
    ['ok', 'valid', 'passed', 'pass', 'success'].forEach(function (k) {
      if (v[k] === true) passed = true;
      if (v[k] === false) failed = true;
    });
    var errs = v.errors || v.issues || v.problems;
    if (Array.isArray(errs)) {
      if (errs.length > 0) failed = true;
      else if (!failed) passed = true;
    }
    if (Array.isArray(v.warnings) && v.warnings.length > 0 && !failed) return { text: '有提醒', tone: 'warn' };
    if (v.error) failed = true;
    if (failed) return { text: '需留意', tone: 'warn' };
    if (passed) return { text: '通过', tone: 'ok' };
    return { text: '已校验', tone: 'neutral' };
  }

  function statTile(label, value, opts) {
    opts = opts || {};
    var cls = 'stat-value' + (opts.tone && opts.tone !== 'neutral' ? ' ' + opts.tone : '');
    var html = '<div class="stat-tile"><span class="stat-label">' + esc(label) + '</span>' +
      '<span class="' + cls + '" title="' + esc(value) + '">' + esc(value) + '</span>';
    if (opts.sub) html += '<span class="stat-sub" title="' + esc(opts.sub) + '">' + esc(opts.sub) + '</span>';
    html += '</div>';
    return html;
  }

  function renderResultCard(job) {
    var res = job.result || {};
    var m = (res.metrics && typeof res.metrics === 'object') ? res.metrics : {};
    var dyn = $('job-dynamic');
    if (!dyn) return;
    var guide = $('guide-card');
    if (guide) guide.hidden = true;
    S.lastResult = res;
    S.cancelling = false;

    var title = (res.title !== undefined && res.title !== null && String(res.title).trim()) ? String(res.title) : ((res.outName ? String(res.outName) : '未命名曲谱'));
    var outPath = res.outPath ? String(res.outPath) : '';
    var outName = res.outName ? String(res.outName) : baseName(outPath);
    var pngPaths = Array.isArray(res.pngPaths) ? res.pngPaths.filter(function (x) { return typeof x === 'string' && x.length > 0; }) : [];
    var pngSkipped = !!res.pngSkipped;
    var songId = res.songId ? String(res.songId) : null;
    var preview = typeof res.preview === 'string' ? res.preview : '';
    var report = typeof res.report === 'string' ? res.report : '';

    var srcNotes = isFiniteNum(m.srcNotes) ? Number(m.srcNotes) : null;
    var outNotes = isFiniteNum(m.outNotes) ? Number(m.outNotes) : null;
    var notesValue = (srcNotes !== null || outNotes !== null) ? ((srcNotes !== null ? formatNumber(srcNotes) : '—') + ' → ' + (outNotes !== null ? formatNumber(outNotes) : '—')) : '—';
    var transposeText = '—', transposeSub = '';
    if (isFiniteNum(m.transpose)) {
      var tr = Math.round(Number(m.transpose) * 100) / 100;
      transposeText = (tr > 0 ? '+' : '') + trimNum(tr);
      transposeSub = '半音';
    }
    var melodyText = '—', melodySub = '';
    var kept = isFiniteNum(m.melodyKept) ? Number(m.melodyKept) : null;
    var total = isFiniteNum(m.melodyTotal) ? Number(m.melodyTotal) : null;
    var rate = isFiniteNum(m.melodyRate) ? Number(m.melodyRate) : null;
    if (rate === null && kept !== null && total !== null && total > 0) rate = kept / total;
    if (rate !== null) {
      var pctVal = rate <= 1.0001 ? Math.round(rate * 100) : Math.round(rate);
      pctVal = Math.max(0, Math.min(100, pctVal));
      melodyText = pctVal + '%';
      if (kept !== null && total !== null) melodySub = '保留 ' + formatNumber(kept) + ' / ' + formatNumber(total);
    }
    var pitchVal = m.pitchLevel !== undefined && m.pitchLevel !== null ? m.pitchLevel : res.pitchLevel;
    var pitchText = pitchLabel(pitchVal);
    var verify = verifyInfo(m.verify);
    var verifyText = verify ? verify.text : '—';
    var verifyTone = verify ? verify.tone : 'neutral';
    var pngValue = pngPaths.length > 0 ? (pngPaths.length + ' 张') : (pngSkipped ? '已跳过' : '未导出');
    var pngTone = pngPaths.length > 0 ? 'neutral' : 'neutral';
    var elapsedVal = isFiniteNum(res.elapsedS) ? Number(res.elapsedS) : job.elapsedS;
    var elapsedText = formatElapsed(elapsedVal);

    var tiles = [
      statTile('音符（源 → 输出）', notesValue, { tone: 'neutral' }),
      statTile('移调', transposeText, { sub: transposeSub, tone: 'neutral' }),
      statTile('BPM · 速度', formatBpm(m.bpm), { tone: 'neutral' }),
      statTile('主旋律保留', melodyText, { sub: melodySub, tone: 'neutral' }),
      statTile('定调', pitchText, { tone: 'neutral' }),
      statTile('格式自检', verifyText, { tone: verifyTone }),
      statTile('导出图片', pngValue, { tone: 'neutral' }),
      statTile('总耗时', elapsedText, { tone: 'neutral' })
    ].join('');

    var html = '';
    html += '<section class="card status-card result-card" id="result-card" data-testid="result-card" aria-label="扒谱结果">';
    html += '<div class="result-top"><span class="done-badge">' + icon('check') + '扒谱完成</span></div>';
    html += '<h2 class="result-title" id="result-title">' + esc(title) + '</h2>';
    html += '<div class="result-sub"><span>已生成光遇 15 键琴谱</span>' + (songId ? '<span class="dot">·</span><span class="sub-ok">已收入「我的曲谱」</span>' : '') + '</div>';
    html += '<div class="result-path" title="' + esc(outPath) + '">' + icon('folder') + '<span class="path-text" id="result-path">' + esc(outPath || outName || '—') + '</span></div>';
    html += '<div class="result-stats" id="result-stats">' + tiles + '</div>';
    if (preview) {
      html += '<div class="result-preview"><div class="preview-head"><span class="ph-left">' + icon('file-text') + '简谱预览</span><span class="ph-right">等宽显示 · 可滚动</span></div><pre id="result-preview" tabindex="0" aria-label="简谱预览"></pre></div>';
    }
    if (report) {
      html += '<details class="result-report"><summary>查看转换报告</summary><pre id="result-report-text"></pre></details>';
    }
    html += '<div class="result-actions">';
    html += '<button type="button" class="btn btn-go-play" id="btn-go-play"' + (songId ? '' : ' disabled title="这首琴谱未加入曲库，无法直接演奏"') + '>' + icon('play') + '<span id="btn-go-play-text">立即去演奏</span></button>';
    html += '<button type="button" class="btn btn-action" id="btn-open-sheet">' + icon('file-music') + '打开琴谱</button>';
    html += '<button type="button" class="btn btn-action" id="btn-open-folder">' + icon('folder-open') + '打开所在文件夹</button>';
    html += '<button type="button" class="btn btn-action' + (pngPaths.length > 0 ? '' : ' is-wide') + '" id="btn-copy-path">' + icon('copy') + '<span id="btn-copy-path-text">复制路径</span></button>';
    if (pngPaths.length > 0) html += '<button type="button" class="btn btn-action" id="btn-open-png">' + icon('image') + '查看键位谱图</button>';
    html += '</div>';
    html += '</section>';
    dyn.innerHTML = html;

    var pre = $('result-preview');
    if (pre) pre.textContent = preview;
    var rep = $('result-report-text');
    if (rep) rep.textContent = report;

    var goBtn = $('btn-go-play');
    if (goBtn) goBtn.addEventListener('click', function () { handleGoPlay(goBtn); });
    var openBtn = $('btn-open-sheet');
    if (openBtn) openBtn.addEventListener('click', function () { openPathAction(outPath, false, openBtn); });
    var folderBtn = $('btn-open-folder');
    if (folderBtn) folderBtn.addEventListener('click', function () { openPathAction(outPath, true, folderBtn); });
    var copyBtn = $('btn-copy-path');
    if (copyBtn) copyBtn.addEventListener('click', function () { handleCopyPath(copyBtn, outPath); });
    var pngBtn = $('btn-open-png');
    if (pngBtn) pngBtn.addEventListener('click', function () { openPathAction(pngPaths[0], false, pngBtn); });
  }

  function renderErrorCard(job) {
    var dyn = $('job-dynamic');
    if (!dyn) return;
    var guide = $('guide-card');
    if (guide) guide.hidden = true;
    S.lastResult = null;
    S.cancelling = false;
    var err = job.error || { message: '扒谱过程中出现了意外，请稍后重试。', hints: [], detail: '' };
    if (job.state === 'done' && !job.result) {
      err = { message: '任务已结束，但没有返回琴谱结果。请重新尝试一次。', hints: ['如果多次出现，请确认本地服务和云端转谱服务是否正常。'], detail: '' };
    }
    var stageLabel = STAGE_LABELS[job.stage] || '';
    var kicker = 'TRANSCRIBE FAILED' + (stageLabel && job.stage !== 'prepare' ? ' · 在「' + stageLabel + '」环节中断' : '');
    var hintsHtml = '';
    if (err.hints && err.hints.length) {
      hintsHtml = '<ul class="error-hints" id="job-error-hints">' + err.hints.map(function (h) {
        return '<li>' + icon('lightbulb') + '<span>' + esc(h) + '</span></li>';
      }).join('') + '</ul>';
    }
    var html = '';
    html += '<section class="card status-card error-card" id="job-error" data-testid="job-error" role="alert" aria-label="扒谱失败">';
    html += '<div class="status-head"><div class="status-ico is-error" aria-hidden="true">' + icon('alert-triangle') + '</div>';
    html += '<div class="status-head-copy"><div class="status-kicker">' + esc(kicker) + '</div><h2 class="status-title">这次没有成功扒出琴谱</h2></div></div>';
    html += '<div class="error-box"><p class="error-message" id="job-error-message">' + esc(err.message) + '</p>' + hintsHtml + '</div>';
    if (err.detail) {
      html += '<details class="error-detail"><summary>查看技术详情</summary><pre id="job-error-detail"></pre></details>';
    }
    html += '<div class="card-actions"><button type="button" class="btn btn-retry" id="btn-retry">' + icon('refresh') + '<span>重新试试</span></button>';
    html += '<span class="retry-note">已填写的链接、曲名和选项都还在，修改后可以直接重试。</span></div>';
    html += '</section>';
    dyn.innerHTML = html;
    var detailEl = $('job-error-detail');
    if (detailEl) detailEl.textContent = err.detail || '';
    var retry = $('btn-retry');
    if (retry) retry.addEventListener('click', retryJob);
  }

  function renderCancelCard(job) {
    var dyn = $('job-dynamic');
    if (!dyn) return;
    var guide = $('guide-card');
    if (guide) guide.hidden = true;
    S.lastResult = null;
    S.cancelling = false;
    var stageLabel = STAGE_LABELS[job.stage] || '';
    var kicker = 'CANCELLED' + (stageLabel && job.stage !== 'prepare' && job.stage !== 'done' ? ' · 在「' + stageLabel + '」环节取消' : '');
    var html = '';
    html += '<section class="card status-card cancel-card" id="job-cancelled" data-testid="job-cancelled" aria-label="扒谱已取消">';
    html += '<div class="status-head"><div class="status-ico is-cancelled" aria-hidden="true">' + icon('x-circle') + '</div>';
    html += '<div class="status-head-copy"><div class="status-kicker">' + esc(kicker) + '</div><h2 class="status-title">已取消本次扒谱</h2></div></div>';
    html += '<div class="cancel-box">任务已按你的要求停止，已填写的输入和选项都保留着。想继续的话，直接重新开始就好。</div>';
    html += '<div class="card-actions"><button type="button" class="btn btn-retry" id="btn-restart">' + icon('refresh') + '<span>重新开始扒谱</span></button></div>';
    html += '</section>';
    dyn.innerHTML = html;
    var restart = $('btn-restart');
    if (restart) restart.addEventListener('click', retryJob);
  }

  function retryJob() {
    if (S.uploading) { toast('文件正在导入中，请稍候片刻再试。', 'info'); return; }
    handleSubmit();
  }

  /* ---------- 曲库：加载、筛选、搜索、收藏、选中 ---------- */
  function normalizeSong(s) {
    return {
      id: String(s.id),
      title: s.title !== null && s.title !== undefined && String(s.title).length ? String(s.title) : '未命名曲谱',
      author: s.author !== null && s.author !== undefined ? String(s.author) : '',
      transcribedBy: s.transcribedBy !== null && s.transcribedBy !== undefined ? String(s.transcribedBy) : '',
      bpm: isFiniteNum(s.bpm) ? Number(s.bpm) : 0,
      pitchLevel: isFiniteNum(s.pitchLevel) ? Number(s.pitchLevel) : 0,
      noteCount: isFiniteNum(s.noteCount) ? Number(s.noteCount) : 0,
      durationMs: isFiniteNum(s.durationMs) ? Math.max(0, Number(s.durationMs)) : 0,
      source: s.source === 'mine' ? 'mine' : 'builtin',
      favorite: !!s.favorite,
      addedAt: isFiniteNum(s.addedAt) ? Number(s.addedAt) : null
    };
  }
  function cacheSong(song) {
    if (!song || song.id === undefined || song.id === null || song.id === '') return;
    S.songCache.set(String(song.id), song);
  }
  function getSelectedSong() {
    if (S.selectedId === null || S.selectedId === undefined) return null;
    return S.songCache.get(String(S.selectedId)) || null;
  }

  function setScope(scope) {
    if (['all', 'mine', 'favorites'].indexOf(scope) < 0) return;
    if (S.library.scope === scope) return;
    S.library.scope = scope;
    qsa('.tab').forEach(function (t) {
      var on = t.dataset.scope === scope;
      t.classList.toggle('active', on);
      t.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    refreshLibrary({});
  }

  function setSearchValue(v) {
    var input = $('library-search');
    var raw = String(v === null || v === undefined ? '' : v);
    if (input) input.value = raw;
    S.library.q = raw.trim();
    var clear = $('library-search-clear');
    if (clear) clear.hidden = raw.length === 0;
  }

  async function refreshLibrary(opts) {
    opts = opts || {};
    var lib = S.library;
    if (lib.retryTimer) { clearTimeout(lib.retryTimer); lib.retryTimer = null; }
    var seq = ++lib.reqSeq;
    lib.loading = true;
    if (!lib.loaded) renderLibrarySkeleton();
    var lb = $('library-body');
    if (lb) lb.classList.add('is-refreshing');
    try {
      var data = await request('/api/library?scope=' + encodeURIComponent(lib.scope) + '&q=' + encodeURIComponent(lib.q), { timeout: 15000 });
      if (seq !== lib.reqSeq) return;
      if (!data.ok) throw apiError(data, '加载曲库失败');
      lib.loading = false;
      lib.error = false;
      lib.loaded = true;
      lib.retryAttempts = 0;
      var rawItems = Array.isArray(data.items) ? data.items : [];
      var items = [];
      for (var i = 0; i < rawItems.length; i++) {
        var it = rawItems[i];
        if (it && typeof it === 'object' && it.id !== undefined && it.id !== null) items.push(normalizeSong(it));
      }
      lib.items = items;
      lib.visibleCount = items.length;
      for (var j = 0; j < items.length; j++) cacheSong(items[j]);
      if (data.counts && typeof data.counts === 'object') updateCounts(data.counts);
      if (lb) lb.classList.remove('is-refreshing');
      renderLibraryList({ preserveScroll: !!opts.preserveScroll });
      syncPlayerCard();
    } catch (err) {
      if (seq !== lib.reqSeq) return;
      lib.loading = false;
      if (lb) lb.classList.remove('is-refreshing');
      lib.retryAttempts++;
      if (!lib.loaded) {
        lib.error = true;
        renderLibraryList({});
        var d1 = Math.min(5000, 1200 + lib.retryAttempts * 700);
        lib.retryTimer = setTimeout(function () { lib.retryTimer = null; refreshLibrary({}); }, d1);
      } else {
        var sum = $('library-summary');
        if (sum) sum.textContent = '刷新失败，正在重试…';
        var d2 = Math.min(5000, 1500 + lib.retryAttempts * 700);
        lib.retryTimer = setTimeout(function () { lib.retryTimer = null; refreshLibrary({ silent: true, preserveScroll: true }); }, d2);
      }
    }
  }

  function renderLibrarySkeleton() {
    var list = $('library-list');
    if (!list) return;
    var rows = [];
    for (var i = 0; i < 8; i++) {
      rows.push('<div class="song-skeleton" aria-hidden="true"><span class="sk-cover"></span><span class="sk-lines"><span class="sk-line l1"></span><span class="sk-line l2"></span></span></div>');
    }
    list.innerHTML = rows.join('');
    var sum = $('library-summary');
    if (sum) sum.textContent = '正在载入曲库…';
  }

  function listEmptyHtml(variant, ico, title, desc, btnText, action) {
    var btn = (btnText && action) ? '<button type="button" class="empty-btn" data-list-action="' + esc(action) + '">' + esc(btnText) + icon('arrow-right') + '</button>' : '';
    return '<div class="list-empty ' + esc(variant || '') + '"><div class="empty-art" aria-hidden="true">' + icon(ico) + '</div>' +
      '<p class="empty-title">' + esc(title) + '</p><p class="empty-desc">' + esc(desc) + '</p>' + btn + '</div>';
  }

  function emptyListHtml() {
    var lib = S.library;
    if (lib.error && !lib.loaded) {
      return listEmptyHtml('is-error', 'alert-triangle', '曲库加载失败', '暂时无法读取曲库数据，请确认本地服务正在运行。', '重新加载', 'retry-library');
    }
    if (lib.q) {
      return listEmptyHtml('', 'search', '没有找到相关曲谱', '没有与「' + lib.q + '」匹配的曲目，换个关键词，或者切换到「全部」再找找看。', '清空搜索', 'clear-search');
    }
    if (lib.scope === 'mine') {
      return listEmptyHtml('', 'file-music', '还没有自己的曲谱', '去「扒谱转谱」生成第一首吧，完成的琴谱会自动加入「我的曲谱」。', '去扒谱', 'go-transcribe');
    }
    if (lib.scope === 'favorites') {
      return listEmptyHtml('', 'star', '还没有收藏的曲谱', '在右侧曲目详情里点击「收藏」，把喜欢的歌收进来，以后练琴更方便。', '', '');
    }
    return listEmptyHtml('', 'music', '曲库还是空的', '去「扒谱转谱」生成第一首光遇琴谱吧，完成后会自动收入「我的曲谱」。', '去扒谱', 'go-transcribe');
  }

  function songRowHtml(song) {
    var selected = S.selectedId !== null && String(song.id) === String(S.selectedId);
    var tone = songTone(song);
    var author = song.author || song.transcribedBy || '未知作者';
    var subDur = formatPlayTime(song.durationMs);
    var favHtml = song.favorite
      ? '<span class="song-star is-fav" title="已收藏" aria-label="已收藏">' + icon('star') + '</span>'
      : '<span class="song-star" title="未收藏" aria-hidden="true">' + icon('star') + '</span>';
    return '<button type="button" draggable="true" class="song-item' + (selected ? ' is-selected' : '') + '" role="option" aria-selected="' + (selected ? 'true' : 'false') + '" data-song-id="' + esc(song.id) + '" title="' + esc((song.title || '未命名曲谱') + ' · ' + author) + '">' +
      '<span class="song-cover tone-' + tone + '" aria-hidden="true">' + icon('music') + '<span class="eq"><i></i><i></i><i></i></span></span>' +
      '<span class="song-main"><span class="song-title">' + esc(song.title || '未命名曲谱') + '</span>' +
      '<span class="song-sub"><span class="sub-author">' + esc(author) + '</span><span class="dot">·</span><span class="sub-dur">' + esc(subDur) + '</span></span></span>' +
      '<span class="song-side">' + favHtml + '<span class="source-tag ' + (song.source === 'mine' ? 'is-mine' : 'is-builtin') + '">' + (song.source === 'mine' ? '我的' : '内置') + '</span></span>' +
      '</button>';
  }

  function updateLibrarySummary() {
    var sum = $('library-summary');
    if (!sum) return;
    var lib = S.library;
    if (!lib.loaded) { sum.textContent = lib.error ? '曲库载入失败' : '正在载入曲库…'; return; }
    var total = lib.items.length;
    if (lib.q) sum.textContent = '搜索「' + lib.q + '」· ' + formatNumber(total) + ' 个结果';
    else if (lib.scope === 'mine') sum.textContent = '我的曲谱 · ' + formatNumber(total) + ' 首';
    else if (lib.scope === 'favorites') sum.textContent = '已收藏 · ' + formatNumber(total) + ' 首';
    else sum.textContent = '共 ' + formatNumber(total) + ' 首曲谱';
  }

  function renderLibraryList(opts) {
    opts = opts || {};
    var list = $('library-list');
    if (!list) return;
    var body = $('library-body');
    var prevScroll = body ? body.scrollTop : 0;
    var lib = S.library;
    updateLibrarySummary();
    if (!lib.items.length) {
      list.innerHTML = emptyListHtml();
      if (body) body.scrollTop = 0;
      S.lastPlayingKey = null;
      return;
    }
    var rows = [];
    for (var i = 0; i < lib.items.length; i++) rows.push(songRowHtml(lib.items[i]));
    list.innerHTML = rows.join('');
    if (body) body.scrollTop = opts.preserveScroll ? prevScroll : 0;
    S.lastPlayingKey = null;
    updatePlayingHighlight();
  }

  function highlightSelectedSong() {
    var list = $('library-list');
    if (!list) return;
    var sel = S.selectedId === null || S.selectedId === undefined ? '' : String(S.selectedId);
    var rows = qsa('.song-item', list);
    for (var i = 0; i < rows.length; i++) {
      var on = rows[i].dataset.songId === sel;
      rows[i].classList.toggle('is-selected', on);
      rows[i].setAttribute('aria-selected', on ? 'true' : 'false');
    }
  }

  function updatePlayingHighlight() {
    var list = $('library-list');
    if (!list) return;
    var p = S.player;
    var active = (p.state === 'counting' || p.state === 'playing' || p.state === 'paused');
    var key = (active && p.songId) ? String(p.songId) : '';
    if (key === S.lastPlayingKey) return;
    S.lastPlayingKey = key;
    var rows = qsa('.song-item', list);
    for (var i = 0; i < rows.length; i++) {
      rows[i].classList.toggle('is-playing', key !== '' && rows[i].dataset.songId === key);
    }
  }

  function updateRowFavorite(id, fav) {
    var list = $('library-list');
    if (!list) return;
    var rows = qsa('.song-item', list);
    var sid = String(id);
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].dataset.songId !== sid) continue;
      var star = qs('.song-star', rows[i]);
      if (!star) continue;
      star.classList.toggle('is-fav', fav);
      if (fav) { star.setAttribute('title', '已收藏'); star.setAttribute('aria-label', '已收藏'); star.removeAttribute('aria-hidden'); }
      else { star.setAttribute('title', '未收藏'); star.removeAttribute('aria-label'); star.setAttribute('aria-hidden', 'true'); }
    }
  }

  async function persistLibraryOrder(ids) {
    var scope = S.library.scope;
    try {
      var data = await request('/api/library/order', { method: 'POST', json: { scope: scope, ids: ids }, timeout: 12000 });
      if (!data.ok) throw apiError(data, '保存曲目顺序失败');
      if (data.counts) updateCounts(data.counts);
    } catch (err) {
      toast('保存曲目顺序失败：' + (err && err.message ? err.message : err), 'error');
      refreshLibrary({ preserveScroll: true });
    }
  }
  async function refreshGpuBridgeStatus(showToast, silentRetry) {
    var el = $('gpu-bridge-desc'); if (!el) return;
    try {
      var b = await request('/api/bootstrap', { timeout: 20000 });
      var g = (b && b.engine && b.engine.gpu) || {}; var ext = g.external || {};
      if (g.checking || ext.checking) {
        el.textContent = '正在后台检测显卡/CUDA 环境…（不阻塞界面使用）';
        if (!silentRetry) S.gpuProbeTries = 0;
        S.gpuProbeTries = (S.gpuProbeTries || 0) + 1;
        if (S.gpuProbeTries <= 12) { clearTimeout(S.gpuProbeTimer); S.gpuProbeTimer = setTimeout(function () { refreshGpuBridgeStatus(showToast, true); }, 800); }
        return;
      }
      S.gpuProbeTries = 0;
      if (ext.available) {
        el.textContent = '已检测到外部官方 CUDA 环境：' + (ext.name || ext.python || 'NVIDIA GPU') + '。下次分离自动优先使用 GPU，失败仍会自动回退 CPU。';
      } else if (ext.python || ext.candidates && ext.candidates.length) {
        el.textContent = '当前为 CPU 16 线程模式；未检测到可用的外部 CUDA 环境。可选：点“安装 GPU 环境”，脚本会在本机独立位置创建环境并从 PyTorch 官方源下载（数 GB，不影响本体）；不安装继续用 CPU。';
      } else {
        el.textContent = '当前为 CPU 16 线程模式；外部 CUDA 环境未安装。可选点“安装 GPU 环境”使用官方源配置，不安装继续用 CPU。';
      }
      if (showToast) toast(ext.available ? '已检测到可用的外部 GPU 环境' : '未检测到可用的外部 CUDA 环境，继续使用 CPU', ext.available ? 'success' : 'info', { ttl: 3000 });
    } catch (err) { el.textContent = 'GPU 状态检测失败（不影响 CPU 扒谱）：' + (err && err.message ? err.message : err); }
  }
  async function launchGpuBridgeSetup() {
    var btn = $('btn-gpu-setup'); if (btn) btn.disabled = true;
    try {
      var r = await request('/api/gpu/setup', { method: 'POST', json: {}, timeout: 15000 });
      if (!r.ok) throw apiError(r, '启动安装脚本失败');
      toast(r.message || '已打开 GPU 环境安装窗口', 'info', { ttl: 5200 });
    } catch (err) { toast('启动 GPU 环境安装失败：' + (err && err.message ? err.message : err), 'error'); }
    finally { if (btn) btn.disabled = false; }
  }
  function parseTimeToMs(text) {
    var s = String(text || '').trim(); if (!s) return null;
    var parts = s.split(':').map(function (x) { return Number(x); });
    if (parts.some(function (x) { return !isFinite(x) || x < 0; })) return NaN;
    var sec = 0; if (parts.length === 1) sec = parts[0]; else if (parts.length === 2) sec = parts[0] * 60 + parts[1]; else if (parts.length === 3) sec = parts[0] * 3600 + parts[1] * 60 + parts[2]; else return NaN;
    return Math.round(sec * 1000);
  }
  function readLongAudioRange() {
    var rawS = ($('long-audio-start') || {}).value || '', rawE = ($('long-audio-end') || {}).value || '';
    if (!rawS.trim() && !rawE.trim()) return {};
    var s = parseTimeToMs(rawS), e = parseTimeToMs(rawE);
    if (s === null || e === null) throw new Error('请同时填写开始时间和结束时间（格式如 12:30）；不裁剪则两项都留空');
    if (isNaN(s) || isNaN(e)) throw new Error('时间格式不正确，请用 分:秒，例如 12:30');
    if (e - s < 10000) throw new Error('结束时间必须比开始时间至少晚 10 秒');
    return { clipStartMs: s, clipEndMs: e };
  }
  function formatLongDuration(ms) {
    var s = Math.max(0, Math.round((Number(ms) || 0) / 1000)); var m = Math.floor(s / 60); var r = s % 60;
    return m + ' 分 ' + (r < 10 ? '0' : '') + r + ' 秒';
  }
  function openLongAudioDialog(err) {
    var m = $('long-audio-modal'), d = $('long-audio-duration'); if (!m) return;
    if (d) d.textContent = formatLongDuration(err && err.durationMs);
    var st = $('long-audio-start'), en = $('long-audio-end'); if (st) st.value = ''; if (en) en.value = '';
    var ln = $('long-audio-name'), la = $('long-audio-author'); if (ln) ln.value = ($('song-name') ? $('song-name').value : '') || ''; if (la) la.value = ($('song-author') ? $('song-author').value : '') || '';
    m.hidden = false; S.longAudioOpen = true;
  }
  function closeLongAudioDialog() { var m = $('long-audio-modal'); if (m) m.hidden = true; S.longAudioOpen = false; }
  async function resubmitLongAudio(flags) {
    var base = S.lastJobReq; if (!base || S.submitting) return;
    var range = {};
    if (flags.autoClipLong) { try { range = readLongAudioRange(); } catch (rerr) { toast(rerr.message || String(rerr), 'warn', { ttl: 4200 }); return; } }
    var req = Object.assign({}, base, flags, range);
    var curName = $('long-audio-name') ? $('long-audio-name').value.trim() : (($('song-name') && $('song-name').value.trim()) || '');
    if (curName) { req.name = curName; if ($('song-name')) $('song-name').value = curName; }
    var curAuthor = $('long-audio-author') ? $('long-audio-author').value.trim() : (($('song-author') && $('song-author').value.trim()) || '');
    if (curAuthor) { req.author = curAuthor; if ($('song-author')) $('song-author').value = curAuthor; }
    closeLongAudioDialog(); S.submitting = true; syncTranscribeButtons();
    try {
      var data = await request('/api/transcribe', { method: 'POST', body: req, timeout: 20000 });
      if (!data.ok) throw apiError(data, '提交扒谱任务失败');
      S.submitting = false; S.cancelling = false;
      if (data.job && data.job.state === 'queued') { syncTranscribeButtons(); pollJobNow(); toast('已加入扒谱队列：' + (data.job.name || '未命名曲谱'), 'success', { ttl: 3200 }); return; }
      S.logsOpen = false; S.lastLogsText = ''; S.lastJobId = null; S.jobPhase = 'idle';
      applyJob(data.job || null, { freshlySubmitted: true }); scheduleJobPoll(330); scrollRailIntoView();
      toast(flags.autoClipLong ? '已选择自动剪成单曲并重新开始扒谱' : '已选择仍然整段继续，超长视频/串烧效果无法保证', 'info', { ttl: 3600 });
    } catch (err) { S.submitting = false; toast('重新提交失败：' + (err && err.message ? err.message : err), 'error'); syncTranscribeButtons(); pollJobNow(); }
  }
  function openEditMeta() {
    var song = getSelectedSong(); if (!song) { toast('请先选择一首曲谱', 'warn'); return; }
    var m = $('meta-modal'), ti = $('meta-edit-title'), au = $('meta-edit-author'); if (!m || !ti || !au) return;
    ti.value = song.title || ''; au.value = song.author || ''; m.hidden = false; S.editMetaOpen = true;
    setTimeout(function () { try { ti.focus(); ti.select(); } catch (e) {} }, 30);
  }
  function closeEditMeta() { var m = $('meta-modal'); if (m) m.hidden = true; S.editMetaOpen = false; }
  async function saveEditMeta() {
    var id = S.selectedId; if (id === null || id === undefined) return;
    var ti = $('meta-edit-title'), au = $('meta-edit-author'); if (!ti || !au) return;
    var title = ti.value.trim(), author = au.value.trim(); if (!title) { toast('曲名不能为空', 'warn'); ti.focus(); return; }
    var btn = $('meta-edit-save'); if (btn) btn.disabled = true;
    try {
      var data = await request('/api/library/meta', { method: 'POST', json: { id: String(id), title: title, author: author }, timeout: 15000 });
      if (!data.ok) throw apiError(data, '保存曲目信息失败');
      var item = data.item || { title: title, author: author };
      var song = S.songCache.get(String(id)); if (song) { song.title = item.title || title; song.author = item.author || ''; }
      for (var i = 0; i < S.library.items.length; i++) { if (String(S.library.items[i].id) === String(id)) { S.library.items[i].title = item.title || title; S.library.items[i].author = item.author || ''; } }
      closeEditMeta(); S.lastDetailId = null; syncPlayerCard(); renderLibraryList({ preserveScroll: true }); highlightSelectedSong(); updatePlayingHighlight(); queuePlayerRefresh(0);
      toast('已保存曲名与作者备注', 'success', { ttl: 2400 });
    } catch (err) { toast('保存失败：' + (err && err.message ? err.message : err), 'error'); }
    finally { if (btn) btn.disabled = false; }
  }
  async function selectSong(id, opts) {
    opts = opts || {};
    id = String(id);
    if (S.selectedId !== null && String(S.selectedId) === id && S.selectionPending === null) {
      syncPlayerCard();
      return true;
    }
    // 试听不因在左侧切换/浏览其他曲目而中断：当前试听音频继续播放；只有明确点“停止试听”或对另一首点“试听”才切换。
    if (!S.audition) { S.auditionStartMs = 0; S.auditionDragging = false; }
    S.playStartMs = 0; S.playDragging = false; S.playSeeking = false; S.playingAfterScrub = false;
    var prev = S.selectedId;
    S.selectedId = id;
    S.selectionPending = id;
    S.selectionChangedAt = Date.now();
    highlightSelectedSong();
    syncPlayerCard();
    updateAuditionUI();
    updatePlayingHighlight();
    try {
      var data = await request('/api/selection', { method: 'POST', json: { id: id }, timeout: 10000 });
      if (!data.ok) throw apiError(data, '切换曲目失败');
      if (data.selectedId !== undefined && data.selectedId !== null && S.selectionPending === id) S.selectedId = String(data.selectedId);
      if (S.selectionPending === id) S.selectionPending = null;
      S.selectionChangedAt = Date.now();
      highlightSelectedSong();
      queuePlayerRefresh(0);
      return true;
    } catch (err) {
      if (S.selectionPending === id) {
        S.selectionPending = null;
        S.selectedId = prev;
        S.selectionChangedAt = Date.now();
        highlightSelectedSong();
        syncPlayerCard();
        updateAuditionUI();
        updatePlayingHighlight();
      }
      if (!opts.quiet) toast('切换曲目失败：' + err.message, 'error');
      return false;
    }
  }

  async function toggleFavorite() {
    if (S.favoriting) return;
    var id = S.selectedId !== null && S.selectedId !== undefined ? String(S.selectedId) : '';
    if (!id) return;
    var song = S.songCache.get(id);
    if (!song) return;
    var next = !song.favorite;
    S.favoriting = true;
    var btn = $('btn-favorite');
    if (btn) btn.disabled = true;
    try {
      var data = await request('/api/favorite', { method: 'POST', json: { id: id, favorite: next }, timeout: 10000 });
      if (!data.ok) throw apiError(data, '收藏操作失败');
      var fav = data.favorite !== undefined ? !!data.favorite : next;
      song.favorite = fav;
      for (var i = 0; i < S.library.items.length; i++) {
        if (String(S.library.items[i].id) === id) S.library.items[i].favorite = fav;
      }
      if (data.counts && typeof data.counts === 'object') updateCounts(data.counts);
      else {
        S.library.counts.favorites = Math.max(0, S.library.counts.favorites + (fav ? 1 : -1));
        renderCounts();
      }
      if (S.library.scope === 'favorites' || S.library.q) refreshLibrary({ silent: true, preserveScroll: true });
      else updateRowFavorite(id, fav);
      syncPlayerCard();
      toast(fav ? '已收藏《' + (song.title || '未命名曲谱') + '》' : '已取消收藏', fav ? 'success' : 'info', { ttl: 2200 });
    } catch (err) {
      toast((next ? '收藏失败：' : '取消收藏失败：') + err.message, 'error');
    } finally {
      S.favoriting = false;
      var b = $('btn-favorite');
      if (b) b.disabled = false;
    }
  }

  function handleListAction(action) {
    if (action === 'retry-library') { refreshLibrary({}); return; }
    if (action === 'clear-search') {
      setSearchValue('');
      var inp = $('library-search'); if (inp) { try { inp.focus(); } catch (e) { /* ignore */ } }
      refreshLibrary({});
      return;
    }
    if (action === 'go-transcribe') {
      setView('transcribe');
      var v = $('view-transcribe'); if (v) v.scrollTop = 0;
      setTimeout(function () { var ta = $('source-input'); if (ta) { try { ta.focus(); } catch (e) { /* ignore */ } } }, 80);
    }
  }

  function onLibraryListClick(e) {
    if (S.libDragMoved) { S.libDragMoved = false; return; }
    var target = e.target;
    if (!target || !target.closest) return;
    var actionEl = target.closest('[data-list-action]');
    if (actionEl) { handleListAction(actionEl.dataset.listAction); return; }
    var row = target.closest('.song-item');
    if (row && row.dataset.songId) selectSong(row.dataset.songId);
  }

  function onSearchInput() {
    var input = $('library-search');
    if (!input) return;
    var raw = input.value;
    var q = raw.trim();
    var clear = $('library-search-clear');
    if (clear) clear.hidden = raw.length === 0;
    if (q === S.library.q) return;
    S.library.q = q;
    if (S.libSearchTimer) clearTimeout(S.libSearchTimer);
    S.libSearchTimer = setTimeout(function () { S.libSearchTimer = null; refreshLibrary({}); }, 170);
  }

  function onSearchClear() {
    if (S.libSearchTimer) { clearTimeout(S.libSearchTimer); S.libSearchTimer = null; }
    setSearchValue('');
    refreshLibrary({});
    var input = $('library-search');
    if (input) { try { input.focus(); } catch (e) { /* ignore */ } }
  }

  /* ---------- 演奏台：状态同步与渲染 ---------- */
  function setText(id, text) {
    var el = $(id);
    if (el && el.textContent !== String(text)) el.textContent = String(text);
  }
  function isEngineActive(state) { return state === 'counting' || state === 'playing' || state === 'paused'; }

  var GUARD_MODES = { drop: '漏音严重时推荐：去掉 300ms 内重复的同一个键，其他音照常弹', octave: '八度补节奏：把 300ms 内重复的同键换到相邻八度，保留击键节奏', off: '关闭（默认）：原谱全部音符照原样发送，不合并、不替换' };
  function normalizeGuardMode(mode) { mode = String(mode || '').toLowerCase(); return (mode === 'drop' || mode === 'octave') ? mode : 'off'; }
  function syncGuardUI() {
    var mode = normalizeGuardMode(S.sameKeyGuard); S.sameKeyGuard = mode;
    var sel = $('opt-same-key-guard'); if (sel && sel.value !== mode) sel.value = mode;
    var desc = $('play-guard-desc'); if (desc) desc.textContent = GUARD_MODES[mode];
    var row = $('play-guard-row'); if (row) row.classList.toggle('is-on', mode !== 'off');
    var sel2 = $('opt-same-key-guard'); var pState = S.player && S.player.state; if (sel2) { sel2.disabled = !!S.controlBusy || pState === 'counting' || pState === 'playing' || pState === 'paused'; }
  }
  function syncBackgroundUI() {

    var on = !!S.backgroundPlay;
    var cb = $('opt-background-play'); if (cb) cb.checked = on;
    var row = $('play-mode-row'); if (row) { row.classList.toggle('is-on', on); row.setAttribute('aria-checked', on ? 'true' : 'false'); }
    var badge = $('play-mode-badge'); if (badge) badge.hidden = !on;
    var desc = $('play-mode-desc');
    if (desc) desc.textContent = on ? '已开启：不置顶、不切换窗口，直接向光遇窗口发送按键（可把助手最小化/切到别的窗口）' : '开启后不置顶、不切换窗口，直接向光遇窗口发送按键';
    var hint = $('play-hint-text');
    if (hint) hint.innerHTML = on ? '后台演奏已开启：不会置顶或切换窗口，按键直接发送到光遇窗口；按 <b data-hotkey="pause">F6</b> 暂停/继续，按 <b data-hotkey="stop">F7</b> 可随时停止。' : '开始后会置顶光遇窗口并模拟按键；按 <b data-hotkey="pause">F6</b> 暂停/继续，按 <b data-hotkey="stop">F7</b> 可随时停止。';
    try { syncAdvancedUI(); } catch (e) {}
    var cd = $('countdown-label-text');
    if (cd) cd.textContent = on ? '即将开始演奏 · 后台模式，无需切换窗口' : '即将开始演奏 · 请保持光遇窗口在前台';
    applyHotkeys();
    syncGuardUI();
  }

  function normalizePlayer(p) {
    var states = ['idle', 'counting', 'playing', 'paused', 'finished', 'stopped', 'error'];
    var raw = p && typeof p === 'object' ? p : {};
    return {
      state: states.indexOf(raw.state) >= 0 ? raw.state : 'idle',
      songId: raw.songId !== null && raw.songId !== undefined && raw.songId !== '' ? String(raw.songId) : null,
      title: raw.title ? String(raw.title) : '',
      positionMs: isFiniteNum(raw.positionMs) ? Math.max(0, Number(raw.positionMs)) : 0,
      durationMs: isFiniteNum(raw.durationMs) ? Math.max(0, Number(raw.durationMs)) : 0,
      eventIndex: isFiniteNum(raw.eventIndex) ? Number(raw.eventIndex) : 0,
      eventCount: isFiniteNum(raw.eventCount) ? Number(raw.eventCount) : 0,
      countdownMs: isFiniteNum(raw.countdownMs) ? Math.max(0, Number(raw.countdownMs)) : 0,
      message: raw.message ? String(raw.message) : '',
      error: raw.error ? String(raw.error) : null,
      diagnostics: (raw.diagnostics && typeof raw.diagnostics === 'object') ? raw.diagnostics : null
    };
  }
  function normalizeSky(sky) {
    if (!sky || typeof sky !== 'object') return { detected: false, title: '' };
    return { detected: !!sky.detected, title: sky.title ? String(sky.title) : '' };
  }

  function handleNotice(notice) {
    if (!notice || typeof notice !== 'object') { S.noticeAt = null; return; }
    var at = notice.at !== undefined && notice.at !== null ? notice.at : null;
    if (S.noticeAt === undefined) { S.noticeAt = at; return; }
    if (at === null) { S.noticeAt = null; return; }
    if (at === S.noticeAt) return;
    S.noticeAt = at;
    var text = notice.text ? String(notice.text) : '';
    if (!text) return;
    var level = notice.level === 'error' ? 'error' : (notice.level === 'warn' ? 'warn' : 'info');
    toast(text, level);
  }

  var PLAYBACK_SPEEDS = [0.5, 0.75, 1.0, 1.25, 1.5];
  function normalizePlaybackSpeed(v) {
    var n = Number(v); if (!isFinite(n)) return 1.0; var best = 1.0, diff = 1e9;
    for (var i = 0; i < PLAYBACK_SPEEDS.length; i++) { var d = Math.abs(PLAYBACK_SPEEDS[i] - n); if (d < diff) { diff = d; best = PLAYBACK_SPEEDS[i]; } }
    return best;
  }
  function readPlaybackSettings(data) {
    if (!data || typeof data !== 'object') return;
    if (Object.prototype.hasOwnProperty.call(data, 'longHold')) S.longHold = !!data.longHold;
    if (Object.prototype.hasOwnProperty.call(data, 'preciseTiming')) S.preciseTiming = !!data.preciseTiming;
    if (Object.prototype.hasOwnProperty.call(data, 'focusLossPause')) S.focusLossPause = !!data.focusLossPause;
    if (Object.prototype.hasOwnProperty.call(data, 'playbackSpeed')) S.playbackSpeed = normalizePlaybackSpeed(data.playbackSpeed);
    if (Object.prototype.hasOwnProperty.call(data, 'overlayEnabled')) S.overlayEnabled = !!data.overlayEnabled;
    syncAdvancedUI();
  }
  function syncAdvancedUI() {
    var lh = $('opt-long-hold'), pt = $('opt-precise-timing'), fl = $('opt-focus-loss'), ov = $('opt-overlay'), sp = $('opt-play-speed');
    if (lh) lh.checked = !!S.longHold; if (pt) pt.checked = !!S.preciseTiming; if (fl) fl.checked = !!S.focusLossPause; if (ov) ov.checked = !!S.overlayEnabled;
    if (sp) sp.value = String(normalizePlaybackSpeed(S.playbackSpeed));
    var locked = isEngineActive((S.player && S.player.state) || 'idle') || !!S.controlBusy;
    if (lh) lh.disabled = locked; if (pt) pt.disabled = locked; if (fl) fl.disabled = locked; if (sp) sp.disabled = !!S.controlBusy; if (ov) ov.disabled = !!S.controlBusy;
    var sm = $('play-advanced-summary');
    if (sm) sm.textContent = '长按' + (S.longHold ? '开' : '关') + ' · ' + (S.preciseTiming ? '高精度' : '标准计时') + ' · 失焦保护' + (S.focusLossPause ? '开' : '关') + ' · 悬浮条' + (S.overlayEnabled ? '开' : '关');
    var sd = $('play-speed-desc'); if (sd) sd.textContent = '当前 ' + normalizePlaybackSpeed(S.playbackSpeed) + '×。演奏或暂停中均可即时调整并生效，歌曲位置保持连续；只影响游戏演奏节奏，不改谱面，也不影响“试听原谱”';
    var fd = $('focus-loss-desc'); if (fd) fd.textContent = S.backgroundPlay ? '当前后台演奏已开启，此项不会生效；想用失焦自动暂停，请先关闭“后台演奏”。开启后切走光遇会自动暂停并松键，不自动抢焦点，切回后按 F5/F6 继续。' : '默认关闭（保持原有前台焦点守护）。开启后若在演奏中切走光遇，会自动暂停并松开所有按住的键，不自动切回前台；切回游戏后按 F5 或 F6 手动继续';
  }
  async function setPlaybackSetting(patch, okMsg) {
    if (S.controlBusy) return;
    S.controlBusy = true; updatePlayerDisplay();
    try {
      var data = await request('/api/player/mode', { method: 'POST', json: patch, timeout: 12000 });
      if (!data.ok) throw apiError(data, '保存演奏设置失败');
      readPlaybackSettings(data);
      applyPlayerPayload({ player: data.player, sky: data.sky, notice: data.notice, selectedId: data.selectedId, backgroundPlay: data.backgroundPlay, sameKeyGuard: data.sameKeyGuard, playMode: data.playMode, longHold: data.longHold, preciseTiming: data.preciseTiming, focusLossPause: data.focusLossPause, playbackSpeed: data.playbackSpeed, overlayEnabled: data.overlayEnabled });
      updatePlayerDisplay(); if (okMsg) toast(okMsg, 'info', { ttl: 2600 });
    } catch (err) { toast((err && err.message ? err.message : String(err)), 'error'); updatePlayerDisplay(); }
    finally { S.controlBusy = false; updatePlayerDisplay(); queuePlayerRefresh(100); }
  }
  function normalizePlayMode(mode) {
    var m = String(mode || 'once'); return (m === 'once' || m === 'sequence' || m === 'shuffle' || m === 'repeat_one') ? m : 'once';
  }
  function playModeText(mode) {
    mode = normalizePlayMode(mode);
    return mode === 'sequence' ? '顺序播放' : (mode === 'shuffle' ? '随机播放' : (mode === 'repeat_one' ? '单曲循环' : '播放完停止（默认）'));
  }
  function playModeDesc(mode) {
    mode = normalizePlayMode(mode);
    if (mode === 'sequence') return '按当前曲库列表顺序自动演奏下一首；到最后一首后停止';
    if (mode === 'shuffle') return '每首播完后从当前列表随机抽取下一首（尽量不立刻重复当前曲）';
    if (mode === 'repeat_one') return '当前曲目演奏完后自动从头再弹一遍，直到按停止或切换模式';
    return '播放完当前曲目后停止（默认）；顺序/随机按当前曲库列表';
  }
  function syncPlayModeUI() {
    var m = normalizePlayMode(S.playMode);
    var sel = $('opt-play-mode'); if (sel && sel.value !== m) sel.value = m;
    var d = $('play-mode-desc2'); if (d) d.textContent = playModeDesc(m);
  }
  async function setPlayMode(mode) {
    var next = normalizePlayMode(mode); var prev = normalizePlayMode(S.playMode);
    S.playMode = next; syncPlayModeUI();
    try {
      var data = await request('/api/player/mode', { method: 'POST', json: { playMode: next }, timeout: 10000 });
      if (!data.ok) throw apiError(data, '切换播放模式失败');
      S.playMode = normalizePlayMode(data.playMode); syncPlayModeUI();
      applyPlayerPayload({ player: data.player, sky: data.sky, notice: data.notice, selectedId: data.selectedId, backgroundPlay: data.backgroundPlay, sameKeyGuard: data.sameKeyGuard, playMode: data.playMode });
      updatePlayerDisplay();
      toast('播放模式：' + playModeText(S.playMode), 'info', { ttl: 2400 });
    } catch (err) { S.playMode = prev; syncPlayModeUI(); toast('切换播放模式失败：' + (err && err.message ? err.message : err), 'error'); }
  }
  function songTitleById(id) {
    var sid = String(id); var song = S.songCache.get(sid); if (song && song.title) return song.title;
    var items = (S.library && S.library.items) || []; for (var i = 0; i < items.length; i++) { if (String(items[i].id) === sid) return items[i].title || '未命名曲谱'; }
    return '未命名曲谱';
  }
  function maybeAutoAdvanceAfterFinish(p) {
    var mode = normalizePlayMode(S.playMode);
    if (mode === 'once') return;
    var currentId = (p && p.songId) ? String(p.songId) : ((S.selectedId !== null && S.selectedId !== undefined) ? String(S.selectedId) : '');
    var items = (S.library && S.library.items) || [];
    var ids = items.map(function (x) { return String(x.id); });
    var nextId = null;
    if (mode === 'repeat_one') { nextId = currentId || ids[0] || null; if (!nextId) return; }
    else if (mode === 'sequence') {
      if (!ids.length) { toast('顺序播放：当前曲库列表为空，已停止', 'info', { ttl: 3000 }); return; }
      var idx = ids.indexOf(currentId); nextId = idx >= 0 ? (ids[idx + 1] || null) : ids[0];
      if (!nextId) { toast('顺序播放：已经是当前列表的最后一首，演奏结束', 'info', { ttl: 3600 }); return; }
    } else if (mode === 'shuffle') {
      if (!ids.length) { toast('随机播放：当前曲库列表为空，已停止', 'info', { ttl: 3000 }); return; }
      if (ids.length === 1) nextId = ids[0];
      else { var pool = ids.filter(function (id) { return id !== currentId; }); nextId = pool[Math.floor(Math.random() * pool.length)] || ids[0]; }
    }
    if (!nextId) return;
    var nextTitle = songTitleById(nextId);
    var note = mode === 'repeat_one' ? ('单曲循环：重新演奏《' + nextTitle + '》') : ((mode === 'shuffle' ? '随机播放：下一首《' : '顺序播放：下一首《') + nextTitle + '》');
    toast(note, 'info', { ttl: 2400 });
    if (S.autoNextTimer) clearTimeout(S.autoNextTimer);
    S.autoNextTimer = setTimeout(async function () {
      S.autoNextTimer = null;
      if (S.autoAdvancing) return;
      if (!S.player || S.player.state !== 'finished') return;
      if (normalizePlayMode(S.playMode) === 'once') return;
      S.autoAdvancing = true;
      try {
        S.playStartMs = 0; S.playingAfterScrub = false;
        if (S.selectedId === null || String(S.selectedId) !== String(nextId)) await selectSong(nextId);
        await startPlaying(nextId, 0);
      } catch (err) {
        toast('自动播放下一首失败：' + (err && err.message ? err.message : err), 'error');
      } finally { S.autoAdvancing = false; }
    }, 180);
  }
  function applyPlayerPayload(data, opts) {
    opts = opts || {};
    if (!data || typeof data !== 'object') return;
    var prevState = S.player ? S.player.state : 'idle';
    if (data.player && typeof data.player === 'object') {
      S.player = normalizePlayer(data.player);
      S.playerStamp = performance.now();
    }
    if (data.sky && typeof data.sky === 'object') {
      S.sky = normalizeSky(data.sky);
      S.skyKnown = true;
    }
    if (Object.prototype.hasOwnProperty.call(data, 'notice')) handleNotice(data.notice);
    if (Object.prototype.hasOwnProperty.call(data, 'backgroundPlay')) {
      S.backgroundPlay = !!data.backgroundPlay;
      syncBackgroundUI();
    }
    if (Object.prototype.hasOwnProperty.call(data, 'sameKeyGuard')) {
      S.sameKeyGuard = normalizeGuardMode(data.sameKeyGuard);
      syncGuardUI();
    }
    if (Object.prototype.hasOwnProperty.call(data, 'playMode')) {
      S.playMode = normalizePlayMode(data.playMode);
      syncPlayModeUI();
    }
    readPlaybackSettings(data);
    if (opts.allowSelection !== false && S.selectionPending === null && data.selectedId !== undefined) {
      var startedAt = opts.requestStartedAt || 0;
      var serverSel = (data.selectedId === null || data.selectedId === undefined || data.selectedId === '') ? null : String(data.selectedId);
      var localSel = (S.selectedId === null || S.selectedId === undefined || S.selectedId === '') ? null : String(S.selectedId);
      if (startedAt > S.selectionChangedAt && serverSel !== localSel) {
        S.selectedId = serverSel;
        S.selectionChangedAt = Date.now();
        highlightSelectedSong();
      }
    }
    syncPlayerCard();
    if (S.player.state !== 'finished') S.autoNextHandled = false;
    else if (prevState !== 'finished' && !S.autoNextHandled) { S.autoNextHandled = true; maybeAutoAdvanceAfterFinish(S.player); }
  }

  function updateSkyUI() {
    var pill = $('sky-pill'), label = $('sky-pill-text'), sub = $('sky-pill-sub');
    if (pill && label) {
      if (!S.skyKnown) {
        pill.dataset.state = 'unknown';
        label.textContent = '正在检测光遇窗口…';
        if (sub) sub.textContent = '电脑端《光·遇》';
        pill.title = '正在检测光遇窗口状态';
      } else if (S.sky.detected) {
        pill.dataset.state = 'online';
        label.textContent = '已检测到光遇窗口';
        if (sub) sub.textContent = S.sky.title ? ('《' + S.sky.title + '》') : '电脑端《光·遇》';
        pill.title = '已检测到光遇游戏窗口' + (S.sky.title ? '：' + S.sky.title : '');
      } else {
        pill.dataset.state = 'offline';
        label.textContent = '未检测到光遇窗口';
        if (sub) sub.textContent = '请先打开电脑端《光·遇》';
        pill.title = '未检测到光遇游戏窗口，请先打开电脑端《光·遇》并进入游戏';
      }
    }
    var warn = $('sky-warning');
    if (warn) warn.hidden = !(S.skyKnown && !S.sky.detected);
  }

  function fillDetail(song) {
    setText('detail-title', song.title || '未命名曲谱');
    var titleEl = $('detail-title'); if (titleEl) titleEl.title = song.title || '未命名曲谱';
    var author = song.author || '未知';
    var transcriber = song.transcribedBy || '未知';
    setText('detail-author', author);
    setText('detail-transcriber', transcriber);
    var aEl = $('detail-author'); if (aEl) aEl.title = author;
    var tEl = $('detail-transcriber'); if (tEl) tEl.title = transcriber;
    setText('detail-bpm', formatBpm(song.bpm));
    setText('detail-pitch', pitchLabel(song.pitchLevel));
    setText('detail-notes', formatNumber(song.noteCount));
    setText('detail-duration', formatPlayTime(song.durationMs));
    var srcBadge = $('detail-source');
    if (srcBadge) {
      var isMine = song.source === 'mine';
      srcBadge.dataset.source = isMine ? 'mine' : 'builtin';
      if (srcBadge.textContent !== (isMine ? '我的曲谱' : '内置曲库')) srcBadge.textContent = isMine ? '我的曲谱' : '内置曲库';
    }
    var flag = $('detail-mine-flag'); if (flag) flag.hidden = true;
    var cover = $('detail-cover');
    if (cover) { var cls = 'pd-cover tone-' + songTone(song); if (cover.className !== cls) cover.className = cls; }
    var favBtn = $('btn-favorite');
    if (favBtn) {
      favBtn.classList.toggle('is-active', !!song.favorite);
      favBtn.setAttribute('aria-pressed', song.favorite ? 'true' : 'false');
      favBtn.disabled = !!S.favoriting;
      favBtn.setAttribute('aria-label', song.favorite ? '取消收藏' : '收藏曲目');
    }
    setText('btn-favorite-text', song.favorite ? '已收藏' : '收藏');
    var delBtn = $('btn-delete-song'); if (delBtn) delBtn.hidden = song.source !== 'mine';
    if (S.lastDetailId !== song.id) {
      S.lastDetailId = song.id;
      var ps = $('pd-scroll'); if (ps) ps.scrollTop = 0;
    }
  }

  function renderPlayerEmpty() {
    var titleEl = $('pe-title'), descEl = $('pe-desc'), btn = $('btn-empty-action'), btnText = $('btn-empty-action-text');
    if (!titleEl || !descEl || !btn) return;
    var lib = S.library;
    var mode = '', text = '';
    var hasSel = S.selectedId !== null && S.selectedId !== undefined && S.selectedId !== '';
    var song = getSelectedSong();
    if (hasSel && !song && (lib.loading || !lib.loaded)) {
      titleEl.textContent = '正在载入曲目…';
      descEl.textContent = '正在从曲库读取这首曲目的信息，稍等一下下。';
    } else if (!lib.loaded) {
      if (lib.error) {
        titleEl.textContent = '曲库暂时不可用';
        descEl.textContent = '暂时读不到曲库数据，请确认 Sky弹琴助手 正在运行；恢复后会自动重新载入。';
      } else {
        titleEl.textContent = '正在准备演奏台…';
        descEl.textContent = '正在载入曲库，请稍候。';
      }
    } else if (hasSel && !song) {
      titleEl.textContent = '这首曲目似乎已不在曲库';
      descEl.textContent = '它可能已被移动或删除，请从左侧曲库重新选择一首。';
    } else if (lib.counts.all === 0) {
      titleEl.textContent = '曲库里还没有曲谱';
      descEl.textContent = '去「扒谱转谱」生成第一首属于你的光遇琴谱吧，完成后会自动收入「我的曲谱」。';
      mode = 'go-transcribe'; text = '去扒谱';
    } else if (!lib.items.length) {
      titleEl.textContent = '当前筛选下没有可选曲目';
      descEl.textContent = '试试清空搜索关键词，或者切换到「全部」标签，再挑一首喜欢的歌吧。';
    } else {
      titleEl.textContent = '还没有选中曲目';
      descEl.textContent = '从左侧曲库点选一首喜欢的歌，演奏台就会为你亮起。';
      mode = 'pick-first'; text = '就从第一首开始';
    }
    btn.dataset.action = mode;
    btn.hidden = !mode;
    if (btnText) btnText.textContent = text || '去扒谱';
  }

  function clearDetailRuntime() {
    S.countdownMax = 0;
    var overlay = $('countdown-overlay'); if (overlay) overlay.hidden = true;
    var kbPanel = $('keyboard-panel'); if (kbPanel) kbPanel.classList.remove('is-playing');
    clearLitKeys();
  }

  function syncPlayerCard() {
    var song = getSelectedSong();
    var emptyEl = $('player-empty'), detailEl = $('player-detail');
    var pc = $('player-card'); if (pc) pc.classList.toggle('has-detail', !!song);
    if (song) {
      if (emptyEl) emptyEl.hidden = true;
      if (detailEl) detailEl.hidden = false;
      fillDetail(song);
    } else {
      S.lastDetailId = null;
      if (detailEl) detailEl.hidden = true;
      if (emptyEl) emptyEl.hidden = false;
      renderPlayerEmpty();
      clearDetailRuntime();
    }
    updatePlayerDisplay();
  }

  function updatePlayerDisplay() {
    updateSkyUI();
    updatePlayingHighlight();
    var p = S.player;
    var song = getSelectedSong();
    var pState = p.state || 'idle';
    var engineActive = isEngineActive(pState);
    if (S.audition && engineActive) stopAudition(true);
    var sameSong = !!(song && p.songId && String(p.songId) === String(song.id));
    var displayState = 'ready';
    var pos = 0, dur = song ? song.durationMs : 0;
    if (sameSong) {
      displayState = pState;
      pos = p.positionMs;
      dur = p.durationMs > 0 ? p.durationMs : dur;
    } else if (engineActive) {
      displayState = pState;
      pos = p.positionMs;
      dur = p.durationMs || 0;
    } else {
      displayState = 'ready';
      pos = 0;
      dur = song ? song.durationMs : 0;
    }
    if (S.playDragging) {
      pos = Math.min(dur, Math.max(0, Number(S.playDragMs) || 0));
    } else if (!engineActive) {
      if (sameSong && pState === 'finished' && !S.playingAfterScrub) { S.playStartMs = 0; pos = dur; }
      else { pos = dur > 0 ? clampMs(S.playStartMs, dur) : 0; }
    }
    var other = !sameSong && engineActive;
    var titleText = p.title || (sameSong && song ? song.title : '') || '未命名曲谱';
    var statusText = '', extra = '', tone = 'idle';
    if (displayState === 'counting') { statusText = (other ? '即将演奏其他曲目《' : '即将开始《') + titleText + '》…'; tone = 'counting'; }
    else if (displayState === 'playing') { statusText = (other ? '正在演奏其他曲目《' : '正在演奏《') + titleText + '》'; tone = 'playing'; }
    else if (displayState === 'paused') { statusText = '已暂停《' + titleText + '》'; extra = '按 ' + S.hotkeys.start + ' 继续'; tone = 'paused'; }
    else if (displayState === 'finished') { statusText = '演奏结束！'; var _pm = normalizePlayMode(S.playMode); extra = _pm === 'repeat_one' ? '单曲循环 · 即将重新演奏…' : (_pm === 'shuffle' ? '随机播放 · 准备下一首…' : (_pm === 'sequence' ? '顺序播放 · 准备下一首…' : '播放完停止（默认）· 按 ' + S.hotkeys.start + ' 可再弹一遍')); tone = 'finished'; }
    else if (displayState === 'stopped') { statusText = '已停止演奏'; tone = 'stopped'; }
    else if (displayState === 'error') { statusText = p.error || p.message || '演奏出现异常，请稍后重试'; tone = 'error'; }
    else if (displayState === 'idle') { statusText = '准备就绪'; extra = '按 ' + S.hotkeys.start + ' 开始演奏'; tone = 'idle'; }
    else { statusText = '准备就绪'; extra = '按 ' + S.hotkeys.start + ' 或点击开始演奏'; tone = 'idle'; }
    if (S.audition && !engineActive) { statusText = '正在试听原谱《' + (S.audition.title || titleText) + '》'; extra = '仅本机合成 · 不弹游戏'; tone = 'playing'; }
    setText('player-status', statusText);
    setText('player-status-sub', extra);
    var row = $('play-status-row'); if (row) row.dataset.state = tone;

    if (dur > 0) pos = Math.min(dur, Math.max(0, pos)); else pos = 0;
    var pct = dur > 0 ? Math.min(100, Math.max(0, (pos / dur) * 100)) : 0;
    if (displayState === 'finished' && sameSong && dur > 0 && !S.playingAfterScrub && !S.playDragging) { pos = dur; pct = 100; }
    var fillEl = $('play-progress-fill'); if (fillEl) fillEl.style.width = pct.toFixed(2) + '%';
    var prog = $('play-progress');
    if (prog) {
      prog.setAttribute('aria-valuenow', String(Math.round(pct)));
      prog.setAttribute('aria-valuetext', formatPlayTime(pos) + ' / ' + formatPlayTime(dur) + '，' + Math.round(pct) + '%');
    }
    setText('play-current', formatPlayTime(pos));
    setText('play-total', formatPlayTime(dur));
    setText('play-percent', Math.round(pct) + '%');
    var wrap = $('progress-wrap'); if (wrap) wrap.dataset.state = tone;
    var seekEl = $('play-seek');
    if (seekEl) {
      var maxSeek = Math.max(0, Math.round(dur));
      if (seekEl.max !== String(maxSeek)) seekEl.max = String(maxSeek);
      if (!S.playDragging) { var seekVal = String(Math.round(Math.min(maxSeek, Math.max(0, pos)))); if (seekEl.value !== seekVal) seekEl.value = seekVal; }
      seekEl.disabled = !(dur > 0) || (!!S.playSeeking) || (!!S.controlBusy && !engineActive);
    }

    var counting = pState === 'counting';
    var overlay = $('countdown-overlay');
    if (overlay) overlay.hidden = !counting;
    var kbPanel = $('keyboard-panel'); if (kbPanel) kbPanel.classList.toggle('is-playing', pState === 'playing' || !!S.audition);
    var tip = $('kb-tip');
    if (tip) tip.textContent = S.audition ? '试听原谱中 · 琴键随音符亮起' : (pState === 'playing' ? '随演奏律动中' : (pState === 'counting' ? '准备开始…' : (pState === 'paused' ? '已暂停' : '键位示意')));
    if (counting) {
      var cd = Math.max(0, Number(p.countdownMs) || 0);
      S.countdownMax = Math.max(S.countdownMax || 0, cd, 3000);
      var frac = Math.max(0, Math.min(1, cd / S.countdownMax));
      var ring = $('countdown-ring-fg');
      if (ring) ring.style.strokeDashoffset = String(RING_CIRCUMFERENCE * (1 - frac));
      var num = Math.max(1, Math.ceil(cd / 1000));
      var numEl = $('countdown-num');
      if (numEl && numEl.textContent !== String(num)) {
        numEl.textContent = String(num);
        numEl.classList.remove('pop');
        void numEl.offsetWidth;
        numEl.classList.add('pop');
      }
    } else {
      S.countdownMax = 0;
      var ring2 = $('countdown-ring-fg');
      if (ring2) ring2.style.strokeDashoffset = '0';
    }

    var btnPlay = $('btn-play'), btnPause = $('btn-pause'), btnStop = $('btn-stop');
    var mode = 'play', label = '开始演奏', playDisabled = false;
    var hasSong = !!(S.selectedId || (p && p.songId));
    if (pState === 'paused') { mode = 'restart'; label = '重新演奏'; playDisabled = !hasSong; }
    else if (pState === 'counting' || pState === 'playing') { mode = 'restart'; label = '重新演奏'; playDisabled = false; }
    else if (pState === 'finished') { mode = 'restart'; label = '重新演奏'; playDisabled = !hasSong; }
    else { playDisabled = !S.selectedId; }
    if (btnPlay) {
      btnPlay.dataset.mode = mode;
      btnPlay.disabled = playDisabled || !!S.controlBusy;
      btnPlay.classList.remove('is-continue');
      btnPlay.title = playDisabled ? '请先在曲库中选择一首曲谱' : (mode === 'restart' ? '从头重新演奏（' + S.hotkeys.start + '）；暂停中按 ' + S.hotkeys.pause + ' 可恢复' : '开始演奏（' + S.hotkeys.start + '）');
    }
    setText('btn-play-text', label);
    if (btnPause) {
      var canPause = (pState === 'playing' || pState === 'paused');
      btnPause.disabled = !canPause || !!S.controlBusy;
      setText('btn-pause-text', pState === 'paused' ? '恢复' : '暂停');
      btnPause.title = pState === 'paused' ? '恢复演奏（' + S.hotkeys.pause + '）' : '暂停演奏（' + S.hotkeys.pause + '）';
      var pauseUse = qs('use', btnPause); if (pauseUse) { var wantP = pState === 'paused' ? '#i-play' : '#i-pause'; if (pauseUse.getAttribute('href') !== wantP) pauseUse.setAttribute('href', wantP); }
    }
    if (btnStop) btnStop.disabled = !engineActive || !!S.controlBusy;
    var bgInput = $('opt-background-play');
    var bgRow = $('play-mode-row');
    var locked = isEngineActive(pState);
    var guardLocked = (pState === 'counting' || pState === 'playing');
    var guardRow = $('play-guard-row'); if (guardRow) guardRow.classList.toggle('is-locked', guardLocked || !!S.controlBusy);
    var orderRow = $('play-order-row'); if (orderRow) orderRow.classList.toggle('is-locked', !!S.controlBusy);
    var speedRow = $('play-speed-row'); if (speedRow) speedRow.classList.toggle('is-locked', !!S.controlBusy);
    ['play-long-hold-row','play-precise-row','play-focus-loss-row'].forEach(function (rid) { var r = $(rid); if (r) r.classList.toggle('is-locked', locked || !!S.controlBusy); });
    var overlayRow = $('play-overlay-row'); if (overlayRow) overlayRow.classList.toggle('is-locked', !!S.controlBusy);
    if (bgInput) bgInput.disabled = locked || !!S.controlBusy;
    if (bgRow) bgRow.classList.toggle('is-locked', locked);
    var guardInput = $('opt-same-key-guard');
    if (guardInput) guardInput.disabled = pState === 'counting' || pState === 'playing' || !!S.controlBusy;
    var delBtnState = $('btn-delete-song'); if (delBtnState) delBtnState.disabled = !!S.controlBusy || (sameSong && engineActive);
    syncAdvancedUI();
    var diagEl = $('play-diagnostics');
    if (diagEl) {
      var dg = p.diagnostics;
      if (dg && Number(dg.sentGroups) > 0) {
        var spdTxt = Number(dg.activeSpeed || 1).toFixed(2).replace(/\.?0+$/, '') + '×';
        diagEl.textContent = '时序诊断：已发 ' + dg.sentGroups + ' 组 · 平均延迟 ' + Number(dg.avgLateMs || 0).toFixed(1) + ' ms · P95 ' + Number(dg.p95LateMs || 0).toFixed(1) + ' ms · 最大 ' + Number(dg.maxLateMs || 0).toFixed(1) + ' ms · >10ms ' + Number(dg.lateOver10ms || 0) + ' 次 · ' + (dg.preciseTiming ? '高精度' : '标准计时') + ' / ' + spdTxt + (dg.longHold ? ' / 长按' : '') + ' · 仅发送端统计';
      } else {
        diagEl.textContent = '时序诊断：开始演奏后显示发送端延迟统计（只统计本软件发出按键的定时信息，不代表游戏内发声延迟）';
      }
    }
    updateAuditionUI();
  }

  /* ---------- 演奏控制 ---------- */
  async function setBackgroundMode(enabled) {
    var prev = !!S.backgroundPlay;
    S.backgroundPlay = !!enabled; syncBackgroundUI();
    try {
      var data = await request('/api/player/mode', { method: 'POST', json: { background: !!enabled }, timeout: 10000 });
      if (!data.ok) throw apiError(data, '切换演奏方式失败');
      S.backgroundPlay = !!data.backgroundPlay; syncBackgroundUI();
      applyPlayerPayload({ player: data.player, sky: data.sky, notice: data.notice, selectedId: data.selectedId, backgroundPlay: data.backgroundPlay });
      updatePlayerDisplay();
      toast(enabled ? '已开启后台演奏：不会置顶或切换窗口，可切到别的窗口听琴声' : '已恢复前台演奏：开始时会置顶并切到光遇窗口', 'info', { ttl: 2600 });
      queuePlayerRefresh(0);
    } catch (err) {
      S.backgroundPlay = prev; syncBackgroundUI();
      toast('切换演奏方式失败：' + err.message, 'error');
    }
  }

  async function pausePlayback() {
    if (S.controlBusy) return;
    S.controlBusy = true;
    updatePlayerDisplay();
    try {
      var data = await request('/api/player/pause', { method: 'POST', json: {}, timeout: 10000 });
      if (!data.ok) throw apiError(data, '暂停失败');
      if (data.player) applyPlayerPayload({ player: data.player });
      queuePlayerRefresh(120);
    } catch (err) {
      toast('暂停失败：' + err.message, 'error');
    } finally {
      S.controlBusy = false;
      updatePlayerDisplay();
    }
  }

  async function resumePlayback() {
    if (S.controlBusy) return;
    S.controlBusy = true;
    updatePlayerDisplay();
    try {
      var data = await request('/api/player/resume', { method: 'POST', json: {}, timeout: 10000 });
      if (!data.ok) throw apiError(data, '继续演奏失败');
      if (data.player) applyPlayerPayload({ player: data.player });
      queuePlayerRefresh(120);
    } catch (err) {
      toast('继续演奏失败：' + err.message, 'error');
    } finally {
      S.controlBusy = false;
      updatePlayerDisplay();
    }
  }

  async function stopPlayback() {
    if (S.controlBusy) return;
    var wasActive = isEngineActive(S.player.state);
    S.controlBusy = true;
    updatePlayerDisplay();
    try {
      var data = await request('/api/player/stop', { method: 'POST', json: {}, timeout: 10000 });
      if (!data.ok) throw apiError(data, '停止失败');
      if (data.player) applyPlayerPayload({ player: data.player });
      queuePlayerRefresh(120);
      if (wasActive) toast('已停止演奏', 'info', { ttl: 2000 });
    } catch (err) {
      toast('停止失败：' + err.message, 'error');
    } finally {
      S.controlBusy = false;
      updatePlayerDisplay();
    }
  }

  /* ---------- 原谱试听：只用 Web Audio 在本机合成钢琴声；绝不向光遇发送按键；支持拖动进度/从进度开始 ---------- */
  var AUDITION_FREQ = { 'Y': 261.63, 'U': 293.66, 'I': 329.63, 'O': 349.23, 'P': 392.0, 'H': 440.0, 'J': 493.88, 'K': 523.25, 'L': 587.33, ';': 659.25, 'N': 698.46, 'M': 783.99, ',': 880.0, '.': 987.77, '/': 1046.5 };
  function selectedSongDurationMs() { var song = getSelectedSong(); return (song && Number(song.durationMs) > 0) ? Number(song.durationMs) : 0; }
  function clampMs(v, dur) { v = Number(v) || 0; dur = Number(dur) || 0; if (!(dur > 0)) return 0; return Math.max(0, Math.min(dur, v)); }
  function updateAuditionUI() {
    var btn = $('btn-audition'), txt = $('btn-audition-text'); var st = S.audition; var active = !!st; var pState = S.player && S.player.state; var engineActive = isEngineActive(pState);
    var selectedIdNow = (S.selectedId !== null && S.selectedId !== undefined) ? String(S.selectedId) : '';
    var sameAudition = active && String(st.songId || '') === selectedIdNow;
    var dur = active ? st.durationMs : selectedSongDurationMs();
    var shownMs = active ? (S.auditionDragging ? S.auditionDragMs : (st.elapsedMs || 0)) : (S.auditionDragging ? S.auditionDragMs : (S.auditionStartMs || 0));
    shownMs = clampMs(shownMs, dur);
    if (btn) { btn.disabled = !active && (!!S.auditionLoading || engineActive || !!S.controlBusy); btn.classList.toggle('is-playing', sameAudition); btn.setAttribute('aria-pressed', sameAudition ? 'true' : 'false'); }
    var audIcon = $('audition-icon'); if (audIcon) { var wantIcon = sameAudition ? '#i-stop' : '#i-play'; if (audIcon.getAttribute('href') !== wantIcon) audIcon.setAttribute('href', wantIcon); }
    var loopBtn = $('btn-audition-loop');
    if (loopBtn) { loopBtn.classList.toggle('is-on', !!S.auditionLoop); loopBtn.setAttribute('aria-pressed', S.auditionLoop ? 'true' : 'false'); loopBtn.title = S.auditionLoop ? '循环播放：已开启，试听会一直循环当前曲目；再次点击关闭' : '循环播放：点击后试听会一直循环当前曲目，直到停止或切换'; }
    var kbP = $('keyboard-panel'), kbT = $('kb-tip');
    if (kbP) kbP.classList.toggle('is-playing', active || (isEngineActive(S.player && S.player.state)));
    if (kbT) { if (active) kbT.textContent = '试听原谱中 · 琴键随音符亮起'; else if (!isEngineActive(S.player && S.player.state)) kbT.textContent = '键位示意'; }
    if (txt) {
      if (sameAudition) { txt.textContent = '停止试听 · ' + formatPlayTime(shownMs) + ' / ' + formatPlayTime(dur); }
      else if (active) { txt.textContent = '试听这首（当前正在试听另一首）'; }
      else if (S.auditionLoading) txt.textContent = '正在读取原谱…';
      else if (S.auditionStartMs > 0) txt.textContent = '▶ 从 ' + formatPlayTime(S.auditionStartMs) + ' 试听原谱（不弹游戏）';
      else txt.textContent = '试听原谱（只听，不弹游戏）';
    }
    var sel = $('audition-seek');
    if (sel) { sel.disabled = !(dur > 0) || !!S.auditionLoading; var mx = String(Math.max(0, Math.round(dur))); if (sel.max !== mx) sel.max = mx; if (!S.auditionDragging) { var vv = String(Math.round(shownMs)); if (sel.value !== vv) sel.value = vv; } }
    setText('audition-current', formatPlayTime(shownMs)); setText('audition-total', formatPlayTime(dur));
  }
  function stopAudition(silent, finished) {
    var st = S.audition; if (!st) { updateAuditionUI(); return; }
    var pos = finished ? 0 : clampMs(st.elapsedMs || st.startOffsetMs || 0, st.durationMs);
    S.audition = null; S.auditionDragging = false; S.auditionStartMs = pos;
    try { if (st.timer) clearInterval(st.timer); } catch (e) {}
    try { if (st.progressTimer) clearInterval(st.progressTimer); } catch (e) {}
    for (var i = 0; i < st.nodes.length; i++) { try { st.nodes[i].stop(0); } catch (e) {} try { st.nodes[i].disconnect(); } catch (e2) {} }
    try { if (st.master) st.master.disconnect(); } catch (e3) {}
    try { var pr = st.ctx.close(); if (pr && pr.catch) pr.catch(function () {}); } catch (e4) {}
    updateAuditionUI();
    setTimeout(function () { try { if (!S.audition) updatePlayerDisplay(); } catch (e) {} }, 0);
    if (!silent) toast(pos > 0 ? ('已停止试听原谱；进度保留在 ' + formatPlayTime(pos) + '，再点试听可从那里继续') : '已停止试听原谱（没有向游戏发送任何按键）', 'info', { ttl: 2800 });
  }
  function scheduleAuditionPlayback(data, offsetMs, ctx) {
    var notes = (data.notes || []).slice().sort(function (x, y) { return x[0] - y[0]; });
    var master = ctx.createGain(); master.gain.value = 0.92;
    var comp = ctx.createDynamicsCompressor(); comp.threshold.value = -14; comp.knee.value = 18; comp.ratio.value = 5; comp.attack.value = 0.004; comp.release.value = 0.22;
    master.connect(comp); comp.connect(ctx.destination);
    var lastOffset = notes.length ? Number(notes[notes.length - 1][0]) || 0 : 0;
    var scoreDuration = Math.max(Number(data.durationMs) || 0, lastOffset, 1);
    var offset = clampMs(offsetMs, scoreDuration); if (offset >= scoreDuration - 40) offset = 0;
    var startAt = ctx.currentTime + 0.10;
    var firstIdx = 0; while (firstIdx < notes.length && Number(notes[firstIdx][0]) < offset - 2) firstIdx++;
    var st = { ctx: ctx, master: master, notes: notes, idx: firstIdx, startAt: startAt, startOffsetMs: offset, durationMs: scoreDuration, endAt: startAt + Math.max(0, lastOffset - offset) / 1000 + 2.1, songId: String(data.id || S.selectedId || ''), title: data.title || '', nodes: [], timer: null, progressTimer: null, elapsedMs: offset, _offset: offset, passes: 0 };
    function schedulePianoNote(freq, when, peak) {
      var ring = 1.65; var env = ctx.createGain(); env.connect(master);
      env.gain.setValueAtTime(0.0001, when); env.gain.exponentialRampToValueAtTime(peak, when + 0.012); env.gain.exponentialRampToValueAtTime(peak * 0.42, when + 0.16); env.gain.exponentialRampToValueAtTime(0.0001, when + ring);
      var partials = [[1, 0.64, 'triangle'], [2, 0.2, 'sine'], [3, 0.085, 'sine'], [4, 0.032, 'sine']];
      for (var h = 0; h < partials.length; h++) { var osc = ctx.createOscillator(); osc.type = partials[h][2]; osc.frequency.setValueAtTime(freq * partials[h][0], when); var hg = ctx.createGain(); hg.gain.value = partials[h][1]; osc.connect(hg); hg.connect(env); osc.start(when); osc.stop(when + ring + 0.05); st.nodes.push(osc); }
    }
    function pumpAudition() {
      if (S.audition !== st) return; var now = ctx.currentTime; var off0 = Number(st._offset) || 0;
      while (st.idx < notes.length && st.startAt + (Number(notes[st.idx][0]) - off0) / 1000 <= now + 0.38) {
        var item = notes[st.idx++]; var freq = AUDITION_FREQ[item[1]]; if (freq) { var rel = Math.max(0, Number(item[0]) - off0) / 1000; var when = Math.max(st.startAt + rel, now + 0.008); schedulePianoNote(freq, when, 0.12); }
      }
      st.elapsedMs = Math.max(off0, Math.min(scoreDuration, off0 + Math.max(0, (now - st.startAt) * 1000)));
      if (st.idx >= notes.length) {
        if (S.auditionLoop) {
          var restartAt = st.startAt + Math.max(0, lastOffset - off0) / 1000 + 0.35;
          if (now >= restartAt) {
            st.passes = (st.passes || 0) + 1; st._offset = 0; st.idx = 0; st.startOffsetMs = 0; st.nodes = []; st.startAt = ctx.currentTime + 0.02; st.elapsedMs = 0;
            st.endAt = st.startAt + Math.max(0, lastOffset) / 1000 + 2.1;
            if (S.audition === st) S.auditionStartMs = 0;
            return;
          }
        } else if (now >= st.endAt) {
          stopAudition(true, true); toast('原谱试听结束（共 ' + formatPlayTime(scoreDuration) + '，未向游戏发送按键）', 'info', { ttl: 2400 });
        }
      }
    }
    S.audition = st; S.auditionStartMs = offset; S.auditionDragging = false;
    st.timer = setInterval(pumpAudition, 40); st.progressTimer = setInterval(function () { if (S.audition === st && !S.auditionDragging) updateAuditionUI(); }, 180);
    pumpAudition(); updateAuditionUI();
    try { updatePlayerDisplay(); } catch (e) {}
  }
  function toggleAuditionLoop() {
    S.auditionLoop = !S.auditionLoop;
    try { localStorage.setItem('sky.auditionLoop', S.auditionLoop ? '1' : '0'); } catch (e) {}
    updateAuditionUI();
    toast(S.auditionLoop ? '试听循环播放：已开启，会一直循环当前曲目，直到停止或切换' : '试听循环播放：已关闭，试听完自动停止', 'info', { ttl: 2600 });
  }
  async function toggleAudition() {
    if (S.audition) {
      var playingId = String(S.audition.songId || '');
      var wantedId = (S.selectedId !== null && S.selectedId !== undefined) ? String(S.selectedId) : '';
      if (playingId === wantedId) { stopAudition(false, false); return; }
      // 正在试听 A 时在左侧选中 B 并点“试听这首”：从 B 开头切换试听（不是无声打断）
      stopAudition(true, false); S.auditionStartMs = 0;
    }
    if (S.auditionLoading) return;
    var pState = S.player && S.player.state; if (isEngineActive(pState)) { toast('正在游戏里演奏，请先停止游戏演奏再试听原谱', 'warn', { ttl: 2800 }); return; }
    var id = (S.selectedId !== null && S.selectedId !== undefined && S.selectedId !== '') ? String(S.selectedId) : ''; if (!id) { toast('请先在曲库中点选一首曲谱，再试听原谱', 'warn'); return; }
    var Ctor = window.AudioContext || window.webkitAudioContext; if (!Ctor) { toast('当前音频环境不支持原谱试听（缺少 Web Audio）', 'error'); return; }
    var ctx = null; try { ctx = new Ctor(); } catch (e0) { toast('无法创建本地音频试听环境：' + (e0 && e0.message ? e0.message : e0), 'error'); return; }
    S.auditionLoading = true; updateAuditionUI();
    try {
      var data = await request('/api/preview', { method: 'POST', json: { id: id }, timeout: 25000 });
      if (!data || !data.ok) throw apiError(data || {}, '读取原谱失败');
      if (String(S.selectedId) !== String(id)) { try { ctx.close(); } catch (e1) {} S.auditionLoading = false; updateAuditionUI(); toast('曲目已切换，已取消试听', 'info'); return; }
      if (!(data.notes || []).length) throw new Error('这首曲谱没有可试听的音符');
      try { if (ctx.state === 'suspended') { var rp = ctx.resume(); if (rp && rp.catch) rp.catch(function () {}); } } catch (e2) {}
      var offset = clampMs(S.auditionStartMs || 0, Math.max(Number(data.durationMs) || 0, data.notes[data.notes.length - 1][0] || 0, 1));
      S.auditionLoading = false; scheduleAuditionPlayback(data, offset, ctx);
      toast((offset > 0 ? ('从 ' + formatPlayTime(offset) + ' 开始') : '开始') + '试听原谱《' + (data.title || '') + '》：只在本机合成钢琴声，不碰游戏也不应用同键保护', 'info', { ttl: 3200 });
    } catch (err) { S.auditionLoading = false; if (S.audition) stopAudition(true, false); try { if (ctx && ctx.state !== 'closed') ctx.close(); } catch (e3) {} updateAuditionUI(); toast('试听原谱失败：' + (err && err.message ? err.message : err), 'error', { ttl: 3600 }); }
  }
  function seekAuditionTo(ms) {
    var st = S.audition; var target = Math.max(0, Number(ms) || 0); S.auditionDragging = false;
    if (!st) { S.auditionStartMs = clampMs(target, selectedSongDurationMs()); updateAuditionUI(); return; }
    var data = { notes: st.notes, durationMs: st.durationMs, title: st.title, id: st.songId }; var newPos = clampMs(target, st.durationMs);
    try { stopAudition(true, false); } catch (e) {}
    var Ctor = window.AudioContext || window.webkitAudioContext; if (!Ctor) { updateAuditionUI(); return; }
    try { var ctx = new Ctor(); S.auditionLoading = false; S.auditionStartMs = newPos; scheduleAuditionPlayback(data, newPos, ctx); try { if (ctx.state === 'suspended') { var rp = ctx.resume(); if (rp && rp.catch) rp.catch(function () {}); } } catch (e2) {} toast('已跳转到 ' + formatPlayTime(S.auditionStartMs) + ' 继续试听原谱', 'info', { ttl: 1600 }); } catch (err) { updateAuditionUI(); toast('试听跳转失败：' + (err && err.message ? err.message : err), 'error'); }
  }

  async function startPlaying(id, startMs) {
    var reqId = id ? String(id) : null;
    var body = reqId ? { id: reqId } : {};
    var startOffset = Math.max(0, Number(startMs) || 0);
    if (startOffset > 0) body.startMs = Math.round(startOffset);
    var data;
    try {
      data = await request('/api/play', { method: 'POST', body: body, timeout: 15000 });
    } catch (err) {
      toast('开始演奏失败：' + err.message, 'error');
      return false;
    }
    if (data.ok) {
      applyPlayerPayload(data, { requestStartedAt: Date.now() });
      if (data.sky) { S.sky = normalizeSky(data.sky); S.skyKnown = true; }
      queuePlayerRefresh(100);
      return true;
    }
    if (data.sky && typeof data.sky === 'object') { S.sky = normalizeSky(data.sky); S.skyKnown = true; }
    if (data.notice) handleNotice(data.notice);
    queuePlayerRefresh(80);
    updateSkyUI();
    var info = (data.error && typeof data.error === 'object') ? data.error : {};
    var code = info.code || 'PLAYER_ERROR';
    var msg = info.message || '开始演奏失败，请稍后重试';
    if (code === 'ALREADY_PLAYING') return false;
    if (code === 'SKY_NOT_FOUND') { toast(msg, 'error', { ttl: 5600 }); return false; }
    if (code === 'NO_SELECTION') { toast(msg || '还没有选择曲目，请先在曲库中点选一首。', 'warn'); return false; }
    toast(msg, 'error');
    return false;
  }

  async function restartPlayback(id) {
    S.controlBusy = true; updatePlayerDisplay();
    try {
      try { await request('/api/player/stop', { method: 'POST', json: {}, timeout: 10000 }); } catch (e0) {}
      S.playStartMs = 0; S.playingAfterScrub = false; S.playDragging = false;
      await startPlaying(id, 0);
    } catch (err) { toast('重新演奏失败：' + (err && err.message ? err.message : err), 'error'); }
    finally { S.controlBusy = false; updatePlayerDisplay(); }
  }
  async function triggerPlay() {
    if (S.controlBusy) return;
    if (S.audition) stopAudition(true, false);
    var p = S.player;
    var id = (S.selectedId !== null && S.selectedId !== undefined && S.selectedId !== '') ? String(S.selectedId) : (p.songId || null);
    if (p.state === 'paused' || p.state === 'counting' || p.state === 'playing') {
      if (!id) { toast('还没有选择曲目，请先在曲库中点选一首。', 'warn'); return; }
      await restartPlayback(id); return;
    }
    if (!id) {
      if (S.view === 'transcribe') toast('还没有选择曲目：先到「曲库 · 演奏」里挑一首，再按 ' + S.hotkeys.start + ' 开始吧。', 'warn');
      else toast('还没有选择曲目，请先在曲库中点选一首。', 'warn');
      return;
    }
    var startMs = 0;
    if (!isEngineActive(p.state)) {
      var sd = selectedSongDurationMs();
      startMs = clampMs(S.playStartMs || 0, sd);
      if (sd > 0 && startMs >= sd - 120) startMs = 0;
      S.playingAfterScrub = false;
    }
    S.controlBusy = true;
    updatePlayerDisplay();
    try { await startPlaying(id, startMs); } finally { S.controlBusy = false; updatePlayerDisplay(); }
  }
  function triggerStop() { stopPlayback(); }
  function togglePauseHotkey() {
    var st = (S.player && S.player.state) || '';
    if (st === 'playing') pausePlayback();
    else if (st === 'paused') resumePlayback();
  }

  /* ---------- 15 键键盘的纯前端律动（装饰性质，按本地时间轴推算） ---------- */
  function clearLitKeys() {
    if (!S.keyEls.length) S.keyEls = qsa('#sky-keyboard .key');
    for (var i = 0; i < S.keyEls.length; i++) {
      if (S.keyEls[i].classList.contains('is-lit')) S.keyEls[i].classList.remove('is-lit');
    }
  }
  var AUDITION_KEY_ORDER = 'YUIOPHJKL;NM,./';
  var AUDITION_KEY_INDEX = {}; for (var _aki = 0; _aki < AUDITION_KEY_ORDER.length; _aki++) AUDITION_KEY_INDEX[AUDITION_KEY_ORDER.charAt(_aki)] = _aki;
  function auditionLitKeys(notes, nowMs) {
    // 试听态：按谱面真实音符亮起对应琴键（保持约 230ms，连续和弦/快音会自然叠亮）
    var lit = {}; if (!notes || !notes.length) return lit; var hold = 230; var t = Number(nowMs) || 0;
    for (var i = 0; i < notes.length; i++) {
      var nt = Number(notes[i][0]); if (nt > t + 2) break; if (t - nt <= hold) { var ki = AUDITION_KEY_INDEX[notes[i][1]]; if (ki !== undefined) lit[ki] = true; }
    }
    return lit;
  }
  function tickKeyboard() {
    if (!S.keyEls.length) S.keyEls = qsa('#sky-keyboard .key');
    var els = S.keyEls;
    if (!els.length) return;
    if (S.view !== 'player' || REDUCED_MOTION) { clearLitKeys(); return; }
    var st = S.audition;
    if (st) {
      var shownMs = S.auditionDragging ? (Number(S.auditionDragMs) || 0) : (Number(st.elapsedMs) || 0);
      var lit = auditionLitKeys(st.notes, shownMs);
      for (var ki = 0; ki < els.length; ki++) {
        var onA = !!lit[ki];
        if (els[ki].classList.contains('is-lit') !== onA) els[ki].classList.toggle('is-lit', onA);
      }
      return;
    }
    var p = S.player;
    if (p.state !== 'playing') { clearLitKeys(); return; }
    var elapsed = p.positionMs + Math.max(0, Math.min(420, performance.now() - S.playerStamp));
    if (p.durationMs > 0) elapsed = Math.min(elapsed, p.durationMs);
    var step = Math.max(0, Math.floor(elapsed / 150));
    var len = KEYBOARD_PATTERN.length;
    var idxA = KEYBOARD_PATTERN[step % len];
    var idxB = -1;
    if (step % 5 === 2) idxB = (idxA + 7) % 15;
    for (var i = 0; i < els.length; i++) {
      var on = (i === idxA || i === idxB);
      if (els[i].classList.contains('is-lit') !== on) els[i].classList.toggle('is-lit', on);
    }
  }

  /* ---------- /api/player 轮询：自适应间隔、失败静默重试、不重叠请求 ---------- */
  function computePlayerDelay() {
    if (document.hidden) return (S.playMode !== 'once' && isEngineActive(S.player.state)) ? 700 : 2200;
    var active = isEngineActive(S.player.state);
    if (S.view === 'player') return active ? 280 : 950;
    return active ? 750 : 1700;
  }
  function schedulePlayerPoll(delay) {
    if (S.playerTimer) clearTimeout(S.playerTimer);
    S.playerTimer = setTimeout(function () { S.playerTimer = null; pollPlayer(); }, Math.max(0, delay));
  }
  function queuePlayerRefresh(delay) {
    if (S.playerInFlight) { S.playerQueued = true; return; }
    schedulePlayerPoll(delay === undefined ? 0 : delay);
  }
  async function pollPlayer() {
    if (S.playerInFlight) { S.playerQueued = true; return; }
    S.playerInFlight = true;
    var wallStart = Date.now();
    try {
      var data = await request('/api/player', { timeout: 8000 });
      S.playerInFlight = false;
      S.playerFailures = 0;
      if (data.ok) applyPlayerPayload(data, { requestStartedAt: wallStart });
      if (S.playerQueued) { S.playerQueued = false; schedulePlayerPoll(0); }
      else schedulePlayerPoll(data.ok ? computePlayerDelay() : 1200);
    } catch (err) {
      S.playerInFlight = false;
      S.playerFailures++;
      var backoff = Math.min(4000, 700 + S.playerFailures * 500);
      if (S.playerQueued) { S.playerQueued = false; schedulePlayerPoll(backoff); }
      else schedulePlayerPoll(backoff);
    }
  }

  /* ---------- 结果卡片操作：打开 / 定位 / 复制 / 立即去演奏 ---------- */
  async function openPathAction(path, reveal, btn) {
    if (!path) { toast('没有可打开的文件路径。', 'warn'); return; }
    if (btn) {
      if (btn.dataset.busy === '1') return;
      btn.dataset.busy = '1';
      btn.disabled = true;
    }
    try {
      var data = await request('/api/open', { method: 'POST', json: { path: path, reveal: !!reveal }, timeout: 20000 });
      if (!data.ok) throw apiError(data, reveal ? '打开所在文件夹失败' : '打开文件失败');
    } catch (err) {
      toast((reveal ? '打开所在文件夹失败：' : '打开失败：') + err.message, 'error');
    } finally {
      if (btn) { btn.dataset.busy = ''; btn.disabled = false; }
    }
  }

  async function handleCopyPath(btn, path) {
    if (!path) { toast('没有可复制的路径。', 'warn'); return; }
    var ok = await copyToClipboard(String(path));
    if (!ok) { toast('复制失败，请手动选中路径后复制。', 'error'); return; }
    toast('琴谱路径已复制到剪贴板', 'success', { ttl: 2400 });
    if (btn) {
      btn.classList.add('is-copied');
      var lbl = $('btn-copy-path-text');
      if (lbl) lbl.textContent = '已复制 ✓';
      setTimeout(function () {
        var b = $('btn-copy-path');
        if (b) b.classList.remove('is-copied');
        var l = $('btn-copy-path-text');
        if (l) l.textContent = '复制路径';
      }, 1800);
    }
  }

  async function handleGoPlay(btn) {
    var res = S.lastResult;
    if (!res) return;
    var songId = res.songId ? String(res.songId) : null;
    setView('player', { scrollTop: true });
    if (!songId) {
      toast('这首琴谱还没有加入曲库，暂时无法直接演奏。', 'info');
      return;
    }
    if (btn && btn.dataset.busy === '1') return;
    if (btn) { btn.dataset.busy = '1'; btn.disabled = true; btn.classList.add('is-busy'); }
    var lbl = $('btn-go-play-text');
    if (lbl) lbl.textContent = '正在前往演奏…';
    try {
      /* 回到「全部」并清空搜索，让刚生成的曲目出现在列表最上方 */
      if (S.library.scope !== 'all' || S.library.q || ($('library-search') && $('library-search').value)) {
        S.library.scope = 'all';
        qsa('.tab').forEach(function (t) {
          var on = t.dataset.scope === 'all';
          t.classList.toggle('active', on);
          t.setAttribute('aria-selected', on ? 'true' : 'false');
        });
        setSearchValue('');
      }
      refreshLibrary({ silent: true });
      await selectSong(songId, { quiet: true });
      var ok = await startPlaying(songId);
      if (ok) { /* 已切换到演奏页并开始倒计时；若未检测到窗口，startPlaying 已 toast 并停留在此页 */ }
    } finally {
      if (btn) { btn.dataset.busy = ''; btn.classList.remove('is-busy'); btn.disabled = false; }
      if (lbl) lbl.textContent = '立即去演奏';
    }
  }

  /* ---------- 弹窗 / 拖拽 / 表单的小回调 ---------- */
  function onSourceInputChanged() {
    clearSourceError();
    var a = S.attachment;
    var ta = $('source-input');
    if (a && a.path && ta && ta.value.trim() !== a.path) {
      S.attachment = null;
      updateFileChip();
    }
  }

  function clearAttachment() {
    var a = S.attachment;
    if (!a || a.status === 'uploading') return;
    var ta = $('source-input');
    if (a.path && ta && ta.value.trim() === a.path) ta.value = '';
    S.attachment = null;
    updateFileChip();
    clearSourceError();
    if (ta) { try { ta.focus(); } catch (e) { /* ignore */ } }
  }

  function onEmptyActionClick() {
    var btn = $('btn-empty-action');
    if (!btn) return;
    var action = btn.dataset.action;
    if (action === 'go-transcribe') handleListAction('go-transcribe');
    else if (action === 'pick-first' && S.library.items.length) selectSong(S.library.items[0].id);
  }

  /* ---------- 全局键盘：F5 开始/继续、F7 停止（后端热键的兜底） ---------- */
  function onGlobalKeyDown(e) {
    var key = e.key;
    if (S.aboutOpen) {
      if (key === 'Escape') { e.preventDefault(); closeAbout(); return; }
      if (key === 'Tab') { trapAboutFocus(e); return; }
      if (key !== 'F7') return;
    }
    if (key === 'F5' || key === 'F6' || key === 'F7') {
      if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
      e.preventDefault();
      if (e.repeat) return;
      if (key === 'F5') triggerPlay();
      else if (key === 'F6') togglePauseHotkey();
      else triggerStop();
      return;
    }
    if (key === 'Escape') {
      var active = document.activeElement;
      var inp = $('library-search');
      if (active === inp && inp && inp.value) onSearchClear();
    }
  }

  function onVisibilityChange() {
    if (document.hidden) return;
    queuePlayerRefresh(0);
    if ((S.job && S.job.state === 'running') || !S.jobKnown) pollJobNow();
    if (!S.bootLoaded) loadBootstrap();
  }

  async function setSameKeyGuard(mode) {
    var next = normalizeGuardMode(mode); var prev = normalizeGuardMode(S.sameKeyGuard);
    S.sameKeyGuard = next; syncGuardUI();
    try {
      var data = await request('/api/player/mode', { method: 'POST', json: { sameKeyGuard: next }, timeout: 10000 });
      if (!data.ok) throw apiError(data, '切换同键快连保护失败');
      S.sameKeyGuard = normalizeGuardMode(data.sameKeyGuard); syncGuardUI();
      applyPlayerPayload({ player: data.player, sky: data.sky, notice: data.notice, selectedId: data.selectedId, backgroundPlay: data.backgroundPlay, sameKeyGuard: data.sameKeyGuard });
      updatePlayerDisplay();
      var label = next === 'drop' ? '已启用智能合并：300ms 内重复的同键只保留一次，其他音照常弹' : (next === 'octave' ? '已启用八度补节奏：300ms 内重复的同键会换到相邻八度' : '已关闭同键快连保护：按原谱发送全部音符');
      toast(label, 'info', { ttl: 3200 });
      queuePlayerRefresh(0);
    } catch (err) {
      S.sameKeyGuard = prev; syncGuardUI();
      toast('切换同键快连保护失败：' + (err && err.message ? err.message : err), 'error');
    }
  }

  async function commitPlaySeek(positionMs) {
    var ms = Math.max(0, Math.round(Number(positionMs) || 0));
    var p = S.player || {}; var active = isEngineActive(p.state);
    if (!active) { S.playStartMs = ms; S.playingAfterScrub = true; S.playDragging = false; updatePlayerDisplay(); return; }
    S.playStartMs = ms; S.playDragMs = ms; S.playDragMs = ms; S.playDragging = true; updatePlayerDisplay();
    try {
      S.playSeeking = true; updatePlayerDisplay();
      var data = await request('/api/player/seek', { method: 'POST', json: { positionMs: ms }, timeout: 10000 });
      if (!data || !data.ok) throw apiError(data || {}, '跳转演奏位置失败');
      S.playStartMs = ms; S.playingAfterScrub = true;
      applyPlayerPayload(data, { requestStartedAt: Date.now() });
      queuePlayerRefresh(180);
      toast('已跳到 ' + formatPlayTime(ms) + ' 继续演奏', 'info', { ttl: 1800 });
    } catch (err) { toast('跳转演奏位置失败：' + (err && err.message ? err.message : err), 'error'); queuePlayerRefresh(0); }
    finally { S.playSeeking = false; S.playDragging = false; updatePlayerDisplay(); }
  }

  async function deleteSelectedSong() {
    var id = (S.selectedId !== null && S.selectedId !== undefined && S.selectedId !== '') ? String(S.selectedId) : ''; var song = getSelectedSong();
    if (!id || !song) return;
    if (song.source !== 'mine') { toast('内置曲库中的曲谱不可删除', 'warn'); return; }
    var p = S.player || {}; if (isEngineActive(p.state) && p.songId && String(p.songId) === id) { toast('正在演奏这首曲谱，请先停止演奏再删除', 'warn'); return; }
    if (!window.confirm('确定从“我的曲谱”里删除《' + (song.title || '未命名曲谱') + '》吗？\n\n只移除曲库里这份谱；已生成的曲谱文件、内置曲库和其他曲谱不受影响。')) return;
    try {
      if (S.audition) stopAudition(true, true);
      var data = await request('/api/library/delete', { method: 'POST', json: { id: id }, timeout: 12000 });
      if (!data || !data.ok) throw apiError(data || {}, '删除曲谱失败');
      if (S.selectedId !== null && String(S.selectedId) === id) S.selectedId = null;
      S.songCache.delete(id); S.playStartMs = 0; S.playingAfterScrub = false; S.auditionStartMs = 0;
      applyPlayerPayload({ selectedId: data.selectedId, counts: data.counts });
      if (data.counts) updateCounts(data.counts);
      highlightSelectedSong(); syncPlayerCard(); updateAuditionUI();
      await refreshLibrary({});
      toast('已从“我的曲谱”删除《' + (song.title || '未命名曲谱') + '》', 'info', { ttl: 2600 });
    } catch (err) { toast('删除曲谱失败：' + (err && err.message ? err.message : err), 'error', { ttl: 3400 }); }
  }

  function bindEvents() {
    qsa('.nav-item').forEach(function (btn) {
      btn.addEventListener('click', function () { setView(btn.dataset.view); });
    });
    var aboutBtn = $('about-btn');
    if (aboutBtn) aboutBtn.addEventListener('click', openAbout);
    var aboutClose = $('about-close');
    if (aboutClose) aboutClose.addEventListener('click', closeAbout);
    var aboutDone = $('about-done');
    if (aboutDone) aboutDone.addEventListener('click', closeAbout);
    var modal = $('about-modal');
    if (modal) modal.addEventListener('mousedown', function (e) { if (e.target === modal) closeAbout(); });

    var form = $('transcribe-form');
    if (form) {
      form.addEventListener('submit', handleSubmit);
      form.addEventListener('change', onFormChanged);
      form.addEventListener('input', onFormInput);
      form.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); handleSubmit(); }
      });
    }
    var ta = $('source-input');
    if (ta) ta.addEventListener('input', onSourceInputChanged);
    var pick = $('btn-pick-file');
    if (pick) pick.addEventListener('click', pickLocalFile);
    var outPick = $('btn-pick-outdir');
    if (outPick) outPick.addEventListener('click', pickOutDir);
    var chipClear = $('file-chip-clear');
    if (chipClear) chipClear.addEventListener('click', clearAttachment);
    var adv = $('btn-advanced');
    if (adv) adv.addEventListener('click', function () { toggleAdvanced(); });

    qsa('.tab').forEach(function (t) {
      t.addEventListener('click', function () { setScope(t.dataset.scope); });
    });
    var search = $('library-search');
    if (search) {
      search.addEventListener('input', onSearchInput);
      search.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') {
          if (S.libSearchTimer) { clearTimeout(S.libSearchTimer); S.libSearchTimer = null; }
          S.library.q = search.value.trim();
          refreshLibrary({});
        } else if (e.key === 'Escape' && search.value) {
          e.preventDefault();
          e.stopPropagation();
          onSearchClear();
        }
      });
    }
    var searchClear = $('library-search-clear');
    if (searchClear) searchClear.addEventListener('click', onSearchClear);
    var list = $('library-list');
    if (list) {
      list.addEventListener('click', onLibraryListClick);
      var dragId = null, dragMoved = false;
      list.addEventListener('dragstart', function (e) {
        if (S.library.q) { e.preventDefault(); return; }
        var it = e.target && e.target.closest ? e.target.closest('.song-item') : null; if (!it) return;
        dragId = it.dataset.songId; dragMoved = false; S.libDragMoved = false; S.libDragId = dragId;
        it.classList.add('is-dragging');
        try { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', dragId); } catch (err) {}
      });
      list.addEventListener('dragover', function (e) {
        if (!dragId) return; e.preventDefault(); try { e.dataTransfer.dropEffect = 'move'; } catch (err) {}
        var it = e.target && e.target.closest ? e.target.closest('.song-item') : null; if (!it || it.dataset.songId === dragId) return;
        var dragging = qs('.song-item.is-dragging', list); if (!dragging) return;
        var r = it.getBoundingClientRect(); var after = e.clientY > r.top + r.height / 2; var next = after ? it.nextSibling : it;
        if (next === dragging || it === dragging) return;
        list.insertBefore(dragging, next); dragMoved = true; S.libDragMoved = true;
      });
      list.addEventListener('drop', function (e) { if (dragId) { e.preventDefault(); } });
      list.addEventListener('dragend', function (e) {
        var it = e.target && e.target.closest ? e.target.closest('.song-item') : null; if (it) it.classList.remove('is-dragging');
        var id = dragId; dragId = null; S.libDragId = null; if (!id || !dragMoved) { S.libDragMoved = false; return; }
        dragMoved = false;
        var ids = qsa('.song-item', list).map(function (x) { return x.dataset.songId; });
        var byId = {}; for (var i = 0; i < S.library.items.length; i++) byId[String(S.library.items[i].id)] = S.library.items[i];
        S.library.items = ids.map(function (x) { return byId[x]; }).filter(Boolean);
        persistLibraryOrder(ids);
        setTimeout(function () { S.libDragMoved = false; }, 120);
      });
    }

    var editBtn = $('btn-edit-song'); if (editBtn) editBtn.addEventListener('click', openEditMeta);
    var gpuReBtn = $('btn-gpu-recheck'); if (gpuReBtn) gpuReBtn.addEventListener('click', function () { refreshGpuBridgeStatus(true); });
    var gpuSetupBtn = $('btn-gpu-setup'); if (gpuSetupBtn) gpuSetupBtn.addEventListener('click', launchGpuBridgeSetup);
    setTimeout(function () { refreshGpuBridgeStatus(false); }, 700);
    var laCut = $('long-audio-cut'); if (laCut) laCut.addEventListener('click', function () { resubmitLongAudio({ autoClipLong: true }); });
    var laWhole = $('long-audio-whole'); if (laWhole) laWhole.addEventListener('click', function () { resubmitLongAudio({ allowLongArrangement: true }); });
    var laCancel = $('long-audio-cancel'); if (laCancel) laCancel.addEventListener('click', closeLongAudioDialog);
    var metaCancel = $('meta-edit-cancel'); if (metaCancel) metaCancel.addEventListener('click', closeEditMeta);
    var metaSave = $('meta-edit-save'); if (metaSave) metaSave.addEventListener('click', saveEditMeta);
    var metaModal = $('meta-modal'); if (metaModal) metaModal.addEventListener('click', function (e) { if (e.target === metaModal) closeEditMeta(); });
    var metaInputs = [$('meta-edit-title'), $('meta-edit-author')]; metaInputs.forEach(function (inp) { if (inp) inp.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); saveEditMeta(); } else if (e.key === 'Escape') { e.preventDefault(); closeEditMeta(); } }); });
    var fav = $('btn-favorite');
    if (fav) fav.addEventListener('click', toggleFavorite);
    var delSongBtn = $('btn-delete-song');
    if (delSongBtn) delSongBtn.addEventListener('click', function () { deleteSelectedSong(); });
    var bgToggle = $('opt-background-play');
    if (bgToggle) bgToggle.addEventListener('change', function () { setBackgroundMode(!!bgToggle.checked); });
    var guardSelect = $('opt-same-key-guard');
    if (guardSelect) guardSelect.addEventListener('change', function () { setSameKeyGuard(guardSelect.value); });
    var playModeSel = $('opt-play-mode');
    if (playModeSel) playModeSel.addEventListener('change', function () { setPlayMode(playModeSel.value); });
    var longHoldCb = $('opt-long-hold'); if (longHoldCb) longHoldCb.addEventListener('change', function () { setPlaybackSetting({ longHold: longHoldCb.checked }, longHoldCb.checked ? '已开启长按模式：适合小提琴、极光人声等持续音乐器，建议先试听/小音量验证' : '已关闭长按模式：恢复逐音短按（默认）'); });
    var preciseCb = $('opt-precise-timing'); if (preciseCb) preciseCb.addEventListener('change', function () { setPlaybackSetting({ preciseTiming: preciseCb.checked }, preciseCb.checked ? '已开启高精度计时（实验性）：更耗 CPU/电量，实际效果取决于电脑负载' : '已关闭高精度计时：恢复标准等待'); });
    var focusLossCb = $('opt-focus-loss'); if (focusLossCb) focusLossCb.addEventListener('change', function () { setPlaybackSetting({ focusLossPause: focusLossCb.checked }, focusLossCb.checked ? '已开启失焦自动暂停并松键' : '已关闭失焦自动暂停'); });
    var overlayCb = $('opt-overlay'); if (overlayCb) overlayCb.addEventListener('change', function () { setPlaybackSetting({ overlayEnabled: overlayCb.checked }, overlayCb.checked ? '已请求开启透明悬浮控制条（Windows 原生小窗）' : '已关闭透明悬浮控制条'); });
    var speedSel = $('opt-play-speed'); if (speedSel) speedSel.addEventListener('change', function () { setPlaybackSetting({ playbackSpeed: Number(speedSel.value) }, '演奏倍速：' + normalizePlaybackSpeed(speedSel.value) + '×'); });
    var vocalArrCb = $('opt-vocal-arrangement'), instArrCb = $('opt-instrument-arrangement');
    if (vocalArrCb) vocalArrCb.addEventListener('change', function () { if (vocalArrCb.checked && instArrCb) instArrCb.checked = false; syncArrangementUI(); });
    if (instArrCb) instArrCb.addEventListener('change', function () { if (instArrCb.checked && vocalArrCb) vocalArrCb.checked = false; syncArrangementUI(); });
    var auditBtn = $('btn-audition');
    if (auditBtn) auditBtn.addEventListener('click', function () { toggleAudition(); });
    var audLoopBtn = $('btn-audition-loop'); if (audLoopBtn) audLoopBtn.addEventListener('click', toggleAuditionLoop);
    var audSeekEl = $('audition-seek');
    if (audSeekEl) {
      audSeekEl.addEventListener('input', function () { S.auditionDragging = true; S.auditionDragMs = Number(audSeekEl.value) || 0; updateAuditionUI(); });
      audSeekEl.addEventListener('change', function () { var v = Number(audSeekEl.value) || 0; S.auditionDragging = false; seekAuditionTo(v); });
    }
    var playSeekEl = $('play-seek');
    if (playSeekEl) {
      playSeekEl.addEventListener('input', function () { S.playDragging = true; S.playDragMs = Number(playSeekEl.value) || 0; updatePlayerDisplay(); });
      playSeekEl.addEventListener('change', function () { var v = Number(playSeekEl.value) || 0; S.playDragMs = v; commitPlaySeek(v); });
    }
    var btnPlay = $('btn-play');
    if (btnPlay) btnPlay.addEventListener('click', function () { triggerPlay(); });
    var btnPause = $('btn-pause');
    if (btnPause) btnPause.addEventListener('click', function () { var st = S.player && S.player.state; if (st === 'paused') resumePlayback(); else if (st === 'playing') pausePlayback(); });
    var btnStop = $('btn-stop');
    if (btnStop) btnStop.addEventListener('click', function () { stopPlayback(); });
    var emptyAction = $('btn-empty-action');
    if (emptyAction) emptyAction.addEventListener('click', onEmptyActionClick);

    window.addEventListener('keydown', onGlobalKeyDown);
    document.addEventListener('visibilitychange', onVisibilityChange);
    initDropzone();
  }

  async function init() {
    S.pickBusy = false;
    try { S.auditionLoop = localStorage.getItem('sky.auditionLoop') === '1'; } catch (e) { S.auditionLoop = false; }
    S.keyEls = qsa('#sky-keyboard .key');
    initSteppers();
    applyRequestPrefs();
    syncOptionCards();
    updateAdvancedSummary();
    applyHotkeys();
    renderCounts();
    updateFileChip();
    updateSkyUI();
    syncTranscribeButtons();
    renderPlayerEmpty();
    bindEvents();
    setConn('connecting');
    if (!S.kbTimer) S.kbTimer = setInterval(tickKeyboard, 75);
    startElapsedTicker();
    loadBootstrap();
    refreshLibrary({});
    pollJobNow();
    queuePlayerRefresh(0);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
