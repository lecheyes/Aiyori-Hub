/* Aiyori Hub — Controle Remoto Mobile em tempo real (Fase 1 MVP, rota #/remote). */
'use strict';

(() => {
  const T = (key, params) => window.t(key, params);
  const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 2];
  const HEARTBEAT_MS = 20000;
  const PONG_TIMEOUT_MS = 10000;
  const SYNC_GUARD_MS = 5000;
  const VOL_THROTTLE_MS = 80;
  const MAX_CUES = 5000;
  const PREV_CUE_THRESHOLD = 0.8;
  const AUTO_PAUSE_LS = 'aiyori-remote-autopause';
  const VIDEO_OFFSET_LS = 'aiyori-remote-video-offset';
  const VIDEO_FIT_LS = 'aiyori-remote-fit';
  const SUB_SIZE_LS = 'aiyori-remote-sub-size';
  const SUB_SWAP_LS = 'aiyori-remote-sub-swap';
  const SPOILER_REVEAL_PAUSE_LS = 'aiyori-remote-spoiler-reveal-pause';
  const HUD_IDLE_MS = 3000;
  const WATCHDOG_INTERVAL_MS = 2000;
  const FRAME_STALL_MS = 4000;
  const DISCONNECT_STALL_MS = 3000;
  const DOUBLE_TAP_MS = 280;
  const SINGLE_TAP_DELAY_MS = 230;
  const WORD_RE = /[\p{L}\p{N}]+(?:['’-][\p{L}\p{N}]+)?/gu;
  const segCache = new Map();

  function loadVideoOffsetPref() {
    try {
      const n = Number(localStorage.getItem(VIDEO_OFFSET_LS));
      if (!Number.isFinite(n)) return 0;
      return Math.max(-2000, Math.min(2000, Math.round(n / 100) * 100));
    } catch {
      return 0;
    }
  }

  function saveVideoOffsetPref(ms) {
    try { localStorage.setItem(VIDEO_OFFSET_LS, String(ms)); } catch { /* ignora */ }
  }

  function loadVideoFitPref() {
    try {
      return localStorage.getItem(VIDEO_FIT_LS) === 'cover' ? 'cover' : 'contain';
    } catch {
      return 'contain';
    }
  }

  function saveVideoFitPref(mode) {
    try { localStorage.setItem(VIDEO_FIT_LS, mode); } catch { /* ignora */ }
  }

  function loadSubSizePref() {
    try {
      const v = localStorage.getItem(SUB_SIZE_LS);
      return (v === 'sm' || v === 'lg') ? v : 'md';
    } catch {
      return 'md';
    }
  }

  function saveSubSizePref(size) {
    try { localStorage.setItem(SUB_SIZE_LS, size); } catch { /* ignora */ }
  }

  function loadSubSwapPref() {
    try {
      return localStorage.getItem(SUB_SWAP_LS) === '1';
    } catch {
      return false;
    }
  }

  function saveSubSwapPref(val) {
    try { localStorage.setItem(SUB_SWAP_LS, val ? '1' : '0'); } catch { /* ignora */ }
  }

  function loadRevealOnPausePref() {
    try {
      const raw = localStorage.getItem(SPOILER_REVEAL_PAUSE_LS);
      return raw === null ? true : raw === '1';
    } catch {
      return true;
    }
  }

  function saveRevealOnPausePref(val) {
    try { localStorage.setItem(SPOILER_REVEAL_PAUSE_LS, val ? '1' : '0'); } catch { /* ignora */ }
  }

  function getSegmenter(lang) {
    const key = String(lang || 'ja').trim() || 'ja';
    if (!segCache.has(key)) {
      let s = null;
      try { s = new Intl.Segmenter(key, { granularity: 'word' }); } catch { /* fallback regex */ }
      segCache.set(key, s);
    }
    return segCache.get(key);
  }

  function loadAutoPausePref() {
    try {
      const raw = localStorage.getItem(AUTO_PAUSE_LS);
      return raw === null ? true : raw === '1';
    } catch {
      return true;
    }
  }

  function saveAutoPausePref(val) {
    try { localStorage.setItem(AUTO_PAUSE_LS, val ? '1' : '0'); } catch { /* ignora */ }
  }

  function cueAt(list, t) {
    let lo = 0, hi = list.length - 1, ans = -1;
    while (lo <= hi) {
      const m = (lo + hi) >> 1;
      if (list[m].start <= t) { ans = m; lo = m + 1; }
      else hi = m - 1;
    }
    for (let i = ans; i >= 0 && i > ans - 4; i--) {
      if (list[i].end >= t) return i;
    }
    return -1;
  }

  function ico(nodes) {
    const s = window.AiyoriHub.svgIcon(nodes);
    s.setAttribute('class', 'ico-svg');
    return s;
  }

  const ICONS = {
    play: () => ico([['polygon', { points: '7 4 20 12 7 20 7 4' }]]),
    pause: () => ico([
      ['rect', { x: '6', y: '4', width: '4', height: '16', rx: '1' }],
      ['rect', { x: '14', y: '4', width: '4', height: '16', rx: '1' }],
    ]),
    back: () => ico([
      ['path', { d: 'M3 12a9 9 0 1 0 3-6.7L3 8' }],
      ['path', { d: 'M3 3v5h5' }],
    ]),
    fwd: () => ico([
      ['path', { d: 'M21 12a9 9 0 1 1-3-6.7L21 8' }],
      ['path', { d: 'M21 3v5h-5' }],
    ]),
    skip: () => ico([
      ['polygon', { points: '5 4 15 12 5 20 5 4' }],
      ['line', { x1: '19', y1: '5', x2: '19', y2: '19' }],
    ]),
    vol: () => ico([
      ['path', { d: 'M4 9v6h4l5 4V5L8 9z' }],
      ['path', { d: 'M16 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12' }],
    ]),
    mute: () => ico([
      ['path', { d: 'M4 9v6h4l5 4V5L8 9z' }],
      ['path', { d: 'm16 9 6 6m0-6-6 6' }],
    ]),
    sun: () => ico([
      ['circle', { cx: '12', cy: '12', r: '4' }],
      ['path', { d: 'M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41' }],
    ]),
    ext: () => ico([
      ['path', { d: 'M14 3h7v7' }],
      ['path', { d: 'M10 14 21 3' }],
      ['path', { d: 'M21 14v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5' }],
    ]),
    close: () => ico([['path', { d: 'M18 6 6 18M6 6l12 12' }]]),
    info: () => ico([
      ['circle', { cx: '12', cy: '12', r: '9' }],
      ['path', { d: 'M12 8h.01M12 12v4' }],
    ]),
    swap: () => ico([
      ['path', { d: 'M7 4v16M7 4l-3 3M7 4l3 3' }],
      ['path', { d: 'M17 20V4M17 20l-3-3M17 20l3-3' }],
    ]),
    eye: () => ico([
      ['path', { d: 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z' }],
      ['circle', { cx: '12', cy: '12', r: '3' }],
    ]),
    eyeOff: () => ico([
      ['path', { d: 'M9.88 9.88a3 3 0 1 0 4.24 4.24' }],
      ['path', { d: 'M10.73 5.08A10.43 10.43 0 0 1 12 5c6.5 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68' }],
      ['path', { d: 'M6.61 6.61A13.53 13.53 0 0 0 2 12s3.5 7 10 7a9.74 9.74 0 0 0 5.39-1.61' }],
      ['line', { x1: '2', y1: '2', x2: '22', y2: '22' }],
    ]),
    prevCue: () => ico([
      ['line', { x1: '5', y1: '5', x2: '5', y2: '19' }],
      ['polygon', { points: '19 5 9 12 19 19 19 5' }],
    ]),
    repeatCue: () => ico([
      ['path', { d: 'M17 2l4 4-4 4' }],
      ['path', { d: 'M3 11v-1a4 4 0 0 1 4-4h14' }],
      ['path', { d: 'M7 22l-4-4 4-4' }],
      ['path', { d: 'M21 13v1a4 4 0 0 1-4 4H3' }],
    ]),
    nextCue: () => ico([
      ['polygon', { points: '5 5 15 12 5 19 5 5' }],
      ['line', { x1: '19', y1: '5', x2: '19', y2: '19' }],
    ]),
    book: () => ico([
      ['path', { d: 'M4 19.5A2.5 2.5 0 0 1 6.5 17H20' }],
      ['path', { d: 'M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z' }],
    ]),
    check: () => ico([['polyline', { points: '20 6 9 17 4 12' }]]),
    pauseCircle: () => ico([
      ['circle', { cx: '12', cy: '12', r: '9' }],
      ['line', { x1: '10', y1: '9', x2: '10', y2: '15' }],
      ['line', { x1: '14', y1: '9', x2: '14', y2: '15' }],
    ]),
    mic: () => ico([
      ['rect', { x: '9', y: '2', width: '6', height: '12', rx: '3' }],
      ['path', { d: 'M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M8 22h8' }],
    ]),
    video: () => ico([
      ['rect', { x: '2', y: '5', width: '15', height: '14', rx: '2' }],
      ['polygon', { points: '23 7 17 12 23 17 23 7' }],
    ]),
    monitorOff: () => ico([
      ['rect', { x: '2', y: '5', width: '15', height: '14', rx: '2' }],
      ['line', { x1: '2', y1: '2', x2: '22', y2: '22' }],
    ]),
    fullscreen: () => ico([
      ['path', { d: 'M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5' }],
    ]),
    exitFullscreen: () => ico([
      ['path', { d: 'M9 4v5H4M20 9h-5V4M15 20v-5h5M4 15h5v5' }],
    ]),
    help: () => ico([
      ['circle', { cx: '12', cy: '12', r: '9' }],
      ['path', { d: 'M9.2 9a3 3 0 0 1 5.6 1c0 2-3 2.5-3 4' }],
      ['line', { x1: '12', y1: '17', x2: '12.01', y2: '17' }],
    ]),
    nextEp: () => ico([
      ['polygon', { points: '4 5 14 12 4 19 4 5' }],
      ['polygon', { points: '13 5 21 12 13 19 13 5' }],
    ]),
    sparkle: () => ico([
      ['path', { d: 'M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9L12 3z' }],
      ['path', { d: 'M19 15l.9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9L19 15z' }],
    ]),
    fit: () => ico([
      ['rect', { x: '3', y: '5', width: '18', height: '14', rx: '2' }],
      ['path', { d: 'M7 9l-2 3 2 3M17 9l2 3-2 3' }],
    ]),
    catalog: () => ico([
      ['rect', { x: '3', y: '3', width: '7', height: '7', rx: '1' }],
      ['rect', { x: '14', y: '3', width: '7', height: '7', rx: '1' }],
      ['rect', { x: '3', y: '14', width: '7', height: '7', rx: '1' }],
      ['rect', { x: '14', y: '14', width: '7', height: '7', rx: '1' }],
    ]),
    search: () => ico([
      ['circle', { cx: '11', cy: '11', r: '7' }],
      ['path', { d: 'm20 20-3.5-3.5' }],
    ]),
    refresh: () => ico([
      ['path', { d: 'M21 12a9 9 0 1 1-2.64-6.36' }],
      ['path', { d: 'M21 3v6h-6' }],
    ]),
    backArrow: () => ico([
      ['path', { d: 'M19 12H5' }],
      ['path', { d: 'm12 19-7-7 7-7' }],
    ]),
    sliders: () => ico([
      ['line', { x1: '4', y1: '6', x2: '20', y2: '6' }],
      ['line', { x1: '4', y1: '12', x2: '20', y2: '12' }],
      ['line', { x1: '4', y1: '18', x2: '20', y2: '18' }],
      ['circle', { cx: '9', cy: '6', r: '2' }],
      ['circle', { cx: '15', cy: '12', r: '2' }],
      ['circle', { cx: '10', cy: '18', r: '2' }],
    ]),
    alert: () => ico([
      ['path', { d: 'M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z' }],
      ['line', { x1: '12', y1: '9', x2: '12', y2: '13' }],
      ['line', { x1: '12', y1: '17', x2: '12.01', y2: '17' }],
    ]),
  };

  const CR_WATCH_URL_RE = /^https:\/\/www\.crunchyroll\.com\/(?:[a-z]{2}(?:-[a-z]{2})?\/)?watch\/[A-Za-z0-9]{4,32}(?:\/[A-Za-z0-9._-]+)?$/;
  const CR_IMG_URL_RE = /^https:\/\/(www|imgsrv|static|img1\.ak)\.crunchyroll\.com\//i;
  const CR_RPC_TIMEOUT_MS = 12000;

  function safeCrWatchUrl(raw) {
    if (typeof raw !== 'string') return '';
    const trimmed = raw.trim();
    if (!trimmed || trimmed.length > 300) return '';
    return CR_WATCH_URL_RE.test(trimmed) ? trimmed : '';
  }

  function safeCrThumbUrl(raw) {
    if (typeof raw !== 'string') return '';
    const trimmed = raw.trim();
    if (!trimmed || trimmed.length > 500) return '';
    return CR_IMG_URL_RE.test(trimmed) ? trimmed : '';
  }

  function safeHttpUrl(raw) {
    if (typeof raw !== 'string') return '';
    const trimmed = raw.trim();
    if (!trimmed) return '';
    try {
      const u = new URL(trimmed);
      return (u.protocol === 'http:' || u.protocol === 'https:') ? u.href : '';
    } catch {
      return '';
    }
  }

  // Sem informação do produtor (ou Hub antigo) nada é escondido.
  function supportsCap(info, kind, value) {
    const list = info && info.capabilities && info.capabilities[kind];
    return !Array.isArray(list) || list.includes(value);
  }

  function compatNotices(info) {
    const keys = [];
    if (!info) return keys;
    if (Number(info.protocol) < 2) keys.push('rem.ext_compat_legacy');
    if (info.has_key === false) keys.push('rem.ext_compat_no_key');
    return keys;
  }

  function clamp(n, lo, hi) {
    if (!Number.isFinite(n)) return lo;
    return Math.max(lo, Math.min(hi, n));
  }

  const TARGET_LANG_OPTIONS = [
    ['pt-BR', 'Português (BR)'],
    ['en', 'English'],
    ['es', 'Español'],
    ['ja', '日本語'],
    ['fr', 'Français'],
    ['de', 'Deutsch'],
    ['it', 'Italiano'],
    ['ko', '한국어'],
    ['zh-CN', '简体中文'],
    ['ru', 'Русский'],
  ];

  const LOCALE_LABELS = {
    'ja-JP': '日本語 (ja-JP)',
    'pt-BR': 'Português (pt-BR)',
    'en-US': 'English (en-US)',
    'es-419': 'Español LATAM (es-419)',
    'es-ES': 'Español ES (es-ES)',
    'fr-FR': 'Français (fr-FR)',
    'de-DE': 'Deutsch (de-DE)',
    'it-IT': 'Italiano (it-IT)',
    'ko-KR': '한국어 (ko-KR)',
    'zh-CN': '中文 (zh-CN)',
    'zh-TW': '繁體中文 (zh-TW)',
    'ru-RU': 'Русский (ru-RU)',
    'pl-PL': 'Polski (pl-PL)',
    'ar-SA': 'العربية (ar-SA)',
    'hi-IN': 'हिन्दी (hi-IN)',
  };

  function formatLocaleLabel(code) {
    const k = String(code || '').trim();
    if (!k) return '';
    return LOCALE_LABELS[k] || k;
  }

  function extractCrEpisodeIdFromUrl(url) {
    const m = String(url || '').match(/crunchyroll\.com\/(?:[a-z-]+\/)?watch\/([A-Z0-9]{4,32})/i);
    return m ? m[1].toUpperCase() : '';
  }

  async function viewRemote(view) {
    const { h, put, api, toast, speak, viewScope, fmtTime, setBackdrop, setRemoteActive } = window.AiyoriHub;
    setBackdrop(null);

    const state = {
      connected: false,
      hasProducer: false,
      playing: false,
      currentTime: 0,
      duration: 0,
      playbackRate: 1,
      volume: 1,
      muted: false,
      title: '',
      episodeUrl: '',
      hasSkipButton: false,
      hasNextEpisode: false,
      lastCommandSeq: 0,
      syncAt: performance.now(),
    };

    const sub = {
      episodeId: '',
      version: 0,
      cues: [],
      cuesById: new Map(),
      active: false,
      studentMode: false,
      swapEmphasis: false,
      localSwap: loadSubSwapPref(),
      spoilerMode: false,
      revealSpoilerOnPause: loadRevealOnPausePref(),
      lastCueId: null,
      srcLang: '',
      targetLang: '',
      offset: 0,
      status: '',
      translatedCount: 0,
      totalCount: 0,
      fontSize: loadSubSizePref(),
      lastRenderKey: '',
    };

    const vocabMap = new Map();
    let vocabVersion = 0;
    let autoPauseOnLookup = loadAutoPausePref();
    let pausedByStudy = false;
    let studyCtx = null;
    let shadowing = false;
    let shadowArmedCue = null;
    let shadowPausedCueId = null;
    let shadowNotice = false;

    const rtc = {
      controllerId: '',
      streaming: false,
      width: 0,
      height: 0,
      fps: 0,
      pcAudioMuted: false,
      reason: '',
      joined: false,
      userLeft: false,
      connected: false,
      quality: '720p',
      localMuted: false,
      localVolume: 1,
      needsUnmuteTap: false,
      pc: null,
      pendingIce: [],
      remoteDescSet: false,
      retryTimer: null,
      helpOpen: false,
      hudHidden: false,
      hudTimer: null,
      videoOffsetMs: loadVideoOffsetPref(),
      fitMode: loadVideoFitPref(),
      pseudoFs: false,
      reconnecting: false,
      watchdogTimer: null,
      lastFrames: -1,
      lastFrameAt: 0,
      disconnectedSince: 0,
      retryBackoff: 1500,
      lastReconnectAt: 0,
      tapTimer: null,
      lastTapAt: 0,
      lastTapSide: '',
      flashTimer: null,
    };

    let seq = 0;
    let lastSentSeq = 0;
    let lastSentAt = 0;
    let dragging = false;
    let dragTime = 0;
    let disposed = false;
    let ws = null;
    let reconnectTimer = null;
    let reconnectDelay = 1000;
    let heartbeatTimer = null;
    let pongTimer = null;
    let rafId = 0;
    let wakeLock = null;
    let wakeActive = false;
    let volTimer = null;
    let pendingVol = null;
    let lastVolSentAt = 0;
    let lastRenderedTime = -1;
    let lastRenderedDur = -1;

    // ---------- UI ----------
    const statusDot = h('span', { class: 'rm-dot', 'aria-hidden': 'true' });
    const statusText = h('span', { class: 'rm-status-txt', text: T('rem.status_connecting') });
    const statusBadge = h('div', { class: 'rm-status', role: 'status', 'aria-live': 'polite' }, statusDot, statusText);

    const wakeLabel = h('span', { text: T('rem.wake_off') });
    const wakeBtn = h('button', { class: 'rm-wake', type: 'button', 'aria-pressed': 'false' }, ICONS.sun(), wakeLabel);

    const noticeText = h('span', { class: 'rm-notice-txt' });
    const noticeClose = h('button', {
      class: 'rm-notice-close', type: 'button',
      'aria-label': T('rem.dismiss'), title: T('rem.dismiss'),
      onclick: () => { noticeEl.hidden = true; },
    }, ICONS.close());
    const noticeEl = h('div', { class: 'rm-notice', role: 'status', 'aria-live': 'polite', hidden: true },
      ICONS.info(), noticeText, noticeClose);

    // ---------- Palco de Legendas (Fase 2) ----------
    const stageLang = h('span', { class: 'rm-stage-lang', text: T('rem.sub_waiting') });
    const swapBtn = h('button', {
      class: 'rm-stage-btn', type: 'button', 'aria-pressed': 'false',
      title: T('rem.sub_swap'), 'aria-label': T('rem.sub_swap'),
      onclick: () => {
        sub.localSwap = !sub.localSwap;
        saveSubSwapPref(sub.localSwap);
        renderSubtitleStage(true);
      },
    }, ICONS.swap(), h('span', { text: T('rem.sub_swap') }));
    const spoilerIcoOn = ICONS.eyeOff();
    const spoilerIcoOff = ICONS.eye();
    const spoilerBtn = h('button', {
      class: 'rm-stage-btn', type: 'button', 'aria-pressed': 'false',
      title: T('rem.sub_spoiler'), 'aria-label': T('rem.sub_spoiler'),
      onclick: () => {
        sub.spoilerMode = !sub.spoilerMode;
        renderSubtitleStage(true);
      },
    }, spoilerIcoOff, h('span', { text: T('rem.sub_spoiler') }));
    const revealPauseBtn = h('button', {
      class: `rm-stage-btn${sub.revealSpoilerOnPause ? ' on' : ''}`, type: 'button',
      'aria-pressed': String(sub.revealSpoilerOnPause),
      title: T('rem.sub_reveal_pause_tip'), 'aria-label': T('rem.sub_reveal_pause'),
      onclick: () => {
        sub.revealSpoilerOnPause = !sub.revealSpoilerOnPause;
        saveRevealOnPausePref(sub.revealSpoilerOnPause);
        revealPauseBtn.classList.toggle('on', sub.revealSpoilerOnPause);
        revealPauseBtn.setAttribute('aria-pressed', String(sub.revealSpoilerOnPause));
        renderSubtitleStage(true);
      },
    }, ICONS.eye(), h('span', { text: T('rem.sub_reveal_pause') }));
    const watchBtnIcoOn = ICONS.video();
    const watchBtnIcoOff = ICONS.monitorOff();
    const watchBtnLabel = h('span', { text: T('rem.stream_watch') });
    const watchBtn = h('button', {
      class: 'rm-stage-btn rm-watch-btn', type: 'button', hidden: true,
      'aria-pressed': 'false',
      onclick: () => {
        if (rtc.joined) {
          rtc.userLeft = true;
          closePeerConnection(true);
        } else {
          rtc.userLeft = false;
          joinStream();
        }
      },
    }, watchBtnIcoOn, watchBtnLabel);
    const stageFsEnterIco = ICONS.fullscreen();
    const stageFsExitIco = ICONS.exitFullscreen();
    const stageFsBtn = h('button', {
      class: 'rm-stage-btn rm-stage-fs-btn', type: 'button',
      title: T('rem.stream_fullscreen'), 'aria-label': T('rem.stream_fullscreen'),
      onclick: (e) => { e.stopPropagation(); toggleFullscreen(); },
    }, stageFsEnterIco);
    const stageBar = h('div', { class: 'rm-stage-bar' },
      stageLang,
      h('div', { class: 'rm-stage-tools' }, watchBtn, swapBtn, spoilerBtn, stageFsBtn),
    );
    const autoPauseBtn = h('button', {
      class: `rm-stage-btn${autoPauseOnLookup ? ' on' : ''}`, type: 'button',
      'aria-pressed': String(autoPauseOnLookup),
      title: T('rem.auto_pause'), 'aria-label': T('rem.auto_pause'),
      onclick: () => {
        autoPauseOnLookup = !autoPauseOnLookup;
        saveAutoPausePref(autoPauseOnLookup);
        autoPauseBtn.classList.toggle('on', autoPauseOnLookup);
        autoPauseBtn.setAttribute('aria-pressed', String(autoPauseOnLookup));
      },
    }, ICONS.pauseCircle(), h('span', { text: T('rem.auto_pause') }));
    const shadowBtn = h('button', {
      class: 'rm-stage-btn', type: 'button', 'aria-pressed': 'false',
      title: T('rem.shadowing'), 'aria-label': T('rem.shadowing'),
      onclick: () => {
        shadowing = !shadowing;
        shadowArmedCue = null;
        shadowPausedCueId = null;
        shadowNotice = false;
        shadowBtn.classList.toggle('on', shadowing);
        shadowBtn.setAttribute('aria-pressed', String(shadowing));
        renderSubtitleStage(true);
      },
    }, ICONS.mic(), h('span', { text: T('rem.shadowing') }));
    const shadowBadgeEl = h('span', { class: 'rm-shadow-badge', text: T('rem.shadow_paused'), hidden: true });
    const sizeButtons = [
      ['sm', 'rem.sub_size_sm'],
      ['md', 'rem.sub_size_md'],
      ['lg', 'rem.sub_size_lg'],
    ].map(([sz, key]) => h('button', {
      class: `rm-size-btn${sub.fontSize === sz ? ' on' : ''}`, type: 'button',
      'data-sub-size': sz, 'aria-pressed': String(sub.fontSize === sz),
      text: T(key),
      onclick: () => {
        sub.fontSize = sz;
        saveSubSizePref(sz);
        stageEl.dataset.subSize = sz;
        for (const b of sizeButtons) {
          const on = b.dataset.subSize === sz;
          b.classList.toggle('on', on);
          b.setAttribute('aria-pressed', String(on));
        }
      },
    }));
    const sizeGroup = h('div', { class: 'rm-sub-size', role: 'group', 'aria-label': T('rem.sub_size_aria') }, sizeButtons);
    const explainLineBtn = h('button', {
      class: 'rm-stage-btn rm-explain-line', type: 'button', disabled: true,
      title: T('rem.study_explain_line'), 'aria-label': T('rem.study_explain_line'),
      onclick: (e) => {
        e.stopPropagation();
        const cue = activeCue();
        if (cue && cue.orig) openStudySheet(cue.orig, cue);
      },
    }, ICONS.sparkle(), h('span', { text: T('rem.study_explain_line') }));
    const studyBar = h('div', { class: 'rm-study-bar' },
      autoPauseBtn,
      shadowBtn,
      revealPauseBtn,
      explainLineBtn,
      sizeGroup,
      shadowBadgeEl,
    );
    const cueMainEl = h('p', { class: 'rm-cue-main', hidden: true });
    const cueSubEl = h('p', { class: 'rm-cue-sub', hidden: true });
    const stageEmptyEl = h('p', { class: 'rm-stage-empty', text: T('rem.sub_empty') });
    const subOverlayEl = h('div', { class: 'rm-sub-overlay is-empty' }, cueMainEl, cueSubEl, stageEmptyEl);

    // ---------- Player WebRTC ao vivo (Fase 4) ----------
    const videoEl = h('video', { class: 'rm-video', playsinline: true, autoplay: true });
    const videoStatusEl = h('div', { class: 'rm-video-status', text: T('rem.stream_connecting'), hidden: true });
    const seekFlashEl = h('div', { class: 'rm-seek-flash', hidden: true, 'aria-hidden': 'true' });
    const unmuteBtn = h('button', {
      class: 'rm-unmute-btn', type: 'button', hidden: true,
      onclick: (e) => {
        e.stopPropagation();
        rtc.localMuted = false;
        videoEl.muted = false;
        videoEl.volume = rtc.localVolume;
        rtc.needsUnmuteTap = false;
        videoEl.play().catch(() => {});
        syncVideoUi();
      },
    }, ICONS.vol(), h('span', { text: T('rem.stream_unmute') }));

    const fsPlayIco = ICONS.play();
    const fsPauseIco = ICONS.pause();
    const fsPlayBtn = h('button', {
      class: 'rm-fs-btn', type: 'button',
      'aria-label': T('rem.play'), title: T('rem.play'),
      onclick: (e) => { e.stopPropagation(); sendCommand('toggle', null); },
    }, fsPlayIco);
    const fsSkipLabelEl = h('span', { text: T('rem.skip_intro') });
    const fsSkipBtn = h('button', {
      class: 'rm-fs-btn rm-fs-skip', type: 'button', hidden: true, 'data-cap': 'skip_intro',
      onclick: (e) => { e.stopPropagation(); sendCommand('skip_intro', null); },
    }, ICONS.skip(), fsSkipLabelEl);
    const fsNextEpBtn = h('button', {
      class: 'rm-fs-btn rm-fs-skip', type: 'button', disabled: true, 'data-cap': 'next_episode',
      onclick: (e) => { e.stopPropagation(); sendCommand('next_episode', null); },
    }, ICONS.nextEp(), h('span', { text: T('rem.next_episode') }));
    const fsExplainBtn = h('button', {
      class: 'rm-fs-btn', type: 'button', disabled: true,
      'aria-label': T('rem.study_explain_line'), title: T('rem.study_explain_line'),
      onclick: (e) => {
        e.stopPropagation();
        const cue = activeCue();
        if (cue && cue.orig) openStudySheet(cue.orig, cue);
      },
    }, ICONS.sparkle());
    const fsTimeCur = h('span', { class: 'rm-fs-time', text: '00:00' });
    const fsTimeDur = h('span', { class: 'rm-fs-time', text: '00:00' });
    const fsProgFill = h('i', { class: 'rm-prog-fill' });
    const fsProgThumb = h('i', { class: 'rm-prog-thumb' });
    const fsProgTrack = h('div', { class: 'rm-prog-track' }, fsProgFill, fsProgThumb);
    const fsProgSlider = h('div', {
      class: 'rm-prog rm-fs-prog', role: 'slider', tabindex: '0',
      'aria-label': T('rem.seek_aria'),
      'aria-valuemin': '0', 'aria-valuemax': '0', 'aria-valuenow': '0',
    }, fsProgTrack);
    const fsExitIco = ICONS.exitFullscreen();
    const fsEnterIco = ICONS.fullscreen();
    const fsControlsExitIco = ICONS.exitFullscreen();
    const fsControls = h('div', { class: 'rm-fs-controls' },
      h('div', { class: 'rm-fs-seek-row' }, fsTimeCur, fsProgSlider, fsTimeDur),
      h('div', { class: 'rm-fs-btn-row' },
        h('button', {
          class: 'rm-fs-btn', type: 'button',
          'aria-label': T('rem.back_5'), title: T('rem.back_5'),
          onclick: (e) => { e.stopPropagation(); sendCommand('seek_relative', -5); },
        }, ICONS.back()),
        fsPlayBtn,
        h('button', {
          class: 'rm-fs-btn', type: 'button',
          'aria-label': T('rem.fwd_5'), title: T('rem.fwd_5'),
          onclick: (e) => { e.stopPropagation(); sendCommand('seek_relative', 5); },
        }, ICONS.fwd()),
        h('button', {
          class: 'rm-fs-btn', type: 'button',
          'aria-label': T('rem.cue_prev'), title: T('rem.cue_prev'),
          onclick: (e) => { e.stopPropagation(); seekPrevCue(); },
        }, ICONS.prevCue()),
        h('button', {
          class: 'rm-fs-btn', type: 'button',
          'aria-label': T('rem.cue_repeat'), title: T('rem.cue_repeat'),
          onclick: (e) => { e.stopPropagation(); seekRepeatCue(); },
        }, ICONS.repeatCue()),
        h('button', {
          class: 'rm-fs-btn', type: 'button',
          'aria-label': T('rem.cue_next'), title: T('rem.cue_next'),
          onclick: (e) => { e.stopPropagation(); seekNextCue(); },
        }, ICONS.nextCue()),
        fsExplainBtn,
        fsSkipBtn,
        fsNextEpBtn,
        h('button', {
          class: 'rm-fs-btn', type: 'button',
          'aria-label': T('rem.stream_exit_fullscreen'), title: T('rem.stream_exit_fullscreen'),
          onclick: (e) => { e.stopPropagation(); toggleFullscreen(); },
        }, fsControlsExitIco),
      ),
    );
    const videoWrapEl = h('div', { class: 'rm-video-wrap', hidden: true }, videoEl, seekFlashEl, videoStatusEl, unmuteBtn);

    const qualButtons = ['1080p', '720p', '480p'].map((q) => h('button', {
      class: `rm-qual-btn${rtc.quality === q ? ' on' : ''}`, type: 'button', 'data-quality': q,
      text: q, 'aria-pressed': String(rtc.quality === q),
      onclick: () => {
        rtc.quality = q;
        sendRtcControl('set_quality', q);
        syncVideoUi();
      },
    }));
    const pcAudioLabel = h('span', { text: T('rem.stream_pc_audio') });
    const pcAudioBtn = h('button', {
      class: 'rm-stage-btn', type: 'button', 'aria-pressed': 'false',
      onclick: () => sendRtcControl('set_pc_audio', !rtc.pcAudioMuted),
    }, ICONS.mute(), pcAudioLabel);
    const localMuteIcoOn = ICONS.vol();
    const localMuteIcoOff = ICONS.mute();
    const localMuteBtn = h('button', {
      class: 'rm-stage-btn rm-local-mute', type: 'button',
      'aria-label': T('rem.stream_phone_vol'), title: T('rem.stream_phone_vol'),
      onclick: () => {
        rtc.localMuted = !rtc.localMuted;
        rtc.needsUnmuteTap = false;
        videoEl.muted = rtc.localMuted;
        syncVideoUi();
      },
    }, localMuteIcoOn);
    const localVolRange = h('input', {
      class: 'rm-local-vol', type: 'range', min: '0', max: '1', step: '0.05', value: '1',
      'aria-label': T('rem.stream_phone_vol'),
      oninput: () => {
        const v = clamp(Number(localVolRange.value), 0, 1);
        rtc.localVolume = v;
        rtc.localMuted = v <= 0;
        rtc.needsUnmuteTap = false;
        videoEl.volume = v;
        videoEl.muted = rtc.localMuted;
        syncVideoUi();
      },
    });
    const helpBtn = h('button', {
      class: 'rm-stage-btn', type: 'button', 'aria-expanded': 'false',
      title: T('rem.stream_help_btn'), 'aria-label': T('rem.stream_help_btn'),
      onclick: (e) => {
        e.stopPropagation();
        rtc.helpOpen = !rtc.helpOpen;
        streamPopEl.hidden = !rtc.helpOpen;
        helpBtn.setAttribute('aria-expanded', String(rtc.helpOpen));
        revealHud(rtc.helpOpen);
      },
    }, ICONS.help());
    const fsBtn = h('button', {
      class: 'rm-stage-btn', type: 'button',
      title: T('rem.stream_fullscreen'), 'aria-label': T('rem.stream_fullscreen'),
      onclick: (e) => { e.stopPropagation(); revealHud(); toggleFullscreen(); },
    }, fsEnterIco);
    const telemetryEl = h('span', { class: 'rm-telemetry', text: '' });
    const videoOffsetValEl = h('span', { class: 'rm-offset-val', text: `${rtc.videoOffsetMs}ms` });
    const bumpVideoOffset = (delta) => {
      rtc.videoOffsetMs = delta === null ? 0 : clamp(rtc.videoOffsetMs + delta, -2000, 2000);
      saveVideoOffsetPref(rtc.videoOffsetMs);
      videoOffsetValEl.textContent = `${rtc.videoOffsetMs > 0 ? '+' : ''}${rtc.videoOffsetMs}ms`;
      renderSubtitleStage(true);
    };
    const fitBtnLabel = h('span', { text: T(rtc.fitMode === 'cover' ? 'rem.stream_fit_cover' : 'rem.stream_fit_contain') });
    const fitBtn = h('button', {
      class: `rm-stage-btn${rtc.fitMode === 'cover' ? ' on' : ''}`, type: 'button',
      'aria-pressed': String(rtc.fitMode === 'cover'),
      onclick: (e) => {
        e.stopPropagation();
        rtc.fitMode = rtc.fitMode === 'cover' ? 'contain' : 'cover';
        saveVideoFitPref(rtc.fitMode);
        syncVideoUi();
      },
    }, ICONS.fit(), fitBtnLabel);
    const blackHintEl = h('p', { class: 'rm-black-hint', text: T('rem.stream_black_hint') });
    const streamPopEl = h('div', { class: 'rm-stream-pop', hidden: true },
      h('div', { class: 'rm-pop-row' },
        h('span', { class: 'rm-pop-label', text: T('rem.stream_telemetry') }),
        telemetryEl,
      ),
      h('div', { class: 'rm-pop-row' },
        h('span', { class: 'rm-pop-label', text: T('rem.stream_video_offset') }),
        h('div', { class: 'rm-offset-group' },
          h('button', { class: 'rm-offset-btn', type: 'button', text: '-100ms', onclick: () => bumpVideoOffset(-100) }),
          videoOffsetValEl,
          h('button', { class: 'rm-offset-btn', type: 'button', text: '+100ms', onclick: () => bumpVideoOffset(100) }),
          h('button', { class: 'rm-offset-btn', type: 'button', text: T('rem.stream_offset_reset'), onclick: () => bumpVideoOffset(null) }),
        ),
      ),
      h('div', { class: 'rm-pop-row' }, fitBtn),
      blackHintEl,
    );
    const streamBar = h('div', { class: 'rm-stream-bar', hidden: true },
      h('div', { class: 'rm-stream-scroll' },
        h('div', { class: 'rm-qual-group', role: 'group', 'aria-label': T('rem.stream_quality') }, qualButtons),
        pcAudioBtn,
        h('div', { class: 'rm-local-vol-wrap' }, localMuteBtn, localVolRange),
      ),
      h('div', { class: 'rm-stream-actions' }, helpBtn, fsBtn),
    );
    const streamHudTop = h('div', {
      class: 'rm-hud-top', hidden: true,
      onpointerdown: (e) => { e.stopPropagation(); revealHud(rtc.helpOpen); },
      onclick: (e) => { e.stopPropagation(); revealHud(rtc.helpOpen); },
      onfocusin: () => { revealHud(rtc.helpOpen); },
    }, streamBar, streamPopEl);
    fsControls.addEventListener('pointerdown', (e) => { e.stopPropagation(); revealHud(); });
    fsControls.addEventListener('click', (e) => { e.stopPropagation(); revealHud(); });

    const flashSeek = (label) => {
      if (rtc.flashTimer) clearTimeout(rtc.flashTimer);
      seekFlashEl.textContent = label;
      seekFlashEl.hidden = false;
      rtc.flashTimer = setTimeout(() => {
        rtc.flashTimer = null;
        seekFlashEl.hidden = true;
      }, 650);
    };

    const stageBody = h('div', {
      class: 'rm-stage-body', role: 'region', 'aria-label': T('rem.sub_stage_aria'),
      onclick: (e) => {
        if (e.target && e.target.closest && e.target.closest('.rm-word, button, input, a, .rm-hud-top, .rm-fs-controls, .rm-sheet-scrim')) return;
        const inVideo = rtc.streaming && rtc.joined;
        if (!inVideo) return;
        const rect = stageBody.getBoundingClientRect();
        const side = (typeof e.clientX === 'number' && rect.width > 0 && (e.clientX - rect.left) < rect.width * 0.5) ? 'left' : 'right';
        const now = performance.now();
        if (rtc.lastTapSide === side && (now - rtc.lastTapAt) <= DOUBLE_TAP_MS) {
          if (rtc.tapTimer) { clearTimeout(rtc.tapTimer); rtc.tapTimer = null; }
          rtc.lastTapAt = 0;
          rtc.lastTapSide = '';
          const delta = side === 'left' ? -10 : 10;
          sendCommand('seek_relative', delta);
          flashSeek(delta < 0 ? '-10s' : '+10s');
          return;
        }
        rtc.lastTapAt = now;
        rtc.lastTapSide = side;
        if (rtc.tapTimer) clearTimeout(rtc.tapTimer);
        rtc.tapTimer = setTimeout(() => {
          rtc.tapTimer = null;
          if (rtc.hudHidden) revealHud(rtc.helpOpen);
          else { clearHudTimer(); setHudHidden(true); }
        }, SINGLE_TAP_DELAY_MS);
      },
    }, videoWrapEl, streamHudTop, subOverlayEl, fsControls);
    const stageEl = h('div', { class: 'rm-stage', 'data-sub-size': sub.fontSize }, stageBar, studyBar, stageBody);

    // ---------- Sheet/Popover de Estudo (Fase 3) ----------
    const studyWordEl = h('h3', { class: 'rm-study-word' });
    const studySpeakWordBtn = h('button', {
      class: 'rm-stage-btn', type: 'button',
      title: T('rem.study_speak_word'), 'aria-label': T('rem.study_speak_word'),
      onclick: () => {
        if (!studyCtx) return;
        speak(studyCtx.word, studyCtx.srcLang || 'ja');
      },
    }, ICONS.vol(), h('span', { text: T('rem.study_speak_word') }));
    const studyCloseBtn = h('button', {
      class: 'rm-notice-close', type: 'button',
      title: T('rem.dismiss'), 'aria-label': T('rem.dismiss'),
      onclick: () => closeStudySheet(),
    }, ICONS.close());
    const studyBodyEl = h('div', { class: 'rm-study-body' });
    const studySaveIco = ICONS.book();
    const studySavedIco = ICONS.check();
    const studySaveLabel = h('span', { text: T('rem.study_save') });
    const studySaveBtn = h('button', {
      class: 'btn primary rm-study-save', type: 'button',
      onclick: () => saveStudyVocab(),
    }, studySaveIco, studySaveLabel);
    const studySheet = h('div', {
      id: 'rm-study-sheet', class: 'rm-study-sheet', role: 'dialog', 'aria-modal': 'true',
      'aria-label': T('rem.study_aria'),
    },
      h('div', { class: 'sheet-grip', 'aria-hidden': 'true' }),
      h('div', { class: 'rm-study-head' },
        studyWordEl,
        h('div', { class: 'rm-study-tools' }, studySpeakWordBtn, studyCloseBtn),
      ),
      studyBodyEl,
      h('div', { class: 'rm-study-foot' }, studySaveBtn),
    );
    const studyScrim = h('div', {
      class: 'rm-sheet-scrim', hidden: true,
      onclick: (e) => { if (e.target === studyScrim) closeStudySheet(); },
    }, studySheet);
    // Dentro de stageEl para permanecer visível mesmo em tela cheia
    stageEl.append(studyScrim);

    const prevCueBtn = h('button', {
      class: 'rm-cue-btn', type: 'button', disabled: true,
      title: T('rem.cue_prev'), 'aria-label': T('rem.cue_prev'),
      onclick: () => seekPrevCue(),
    }, ICONS.prevCue(), h('span', { text: T('rem.cue_prev') }));
    const repeatCueBtn = h('button', {
      class: 'rm-cue-btn', type: 'button', disabled: true,
      title: T('rem.cue_repeat'), 'aria-label': T('rem.cue_repeat'),
      onclick: () => seekRepeatCue(),
    }, ICONS.repeatCue(), h('span', { text: T('rem.cue_repeat') }));
    const nextCueBtn = h('button', {
      class: 'rm-cue-btn', type: 'button', disabled: true,
      title: T('rem.cue_next'), 'aria-label': T('rem.cue_next'),
      onclick: () => seekNextCue(),
    }, ICONS.nextCue(), h('span', { text: T('rem.cue_next') }));
    const cueNavEl = h('div', { class: 'rm-cue-nav', role: 'group', 'aria-label': T('rem.cue_nav_aria') },
      prevCueBtn, repeatCueBtn, nextCueBtn);

    const mediaTitle = h('h2', { class: 'rm-media-title', text: T('rem.no_media') });
    const mediaHint = h('p', { class: 'rm-media-hint muted', text: T('rem.no_media_hint') });
    const epLink = h('a', {
      class: 'rm-ep-link', target: '_blank', rel: 'noopener noreferrer', hidden: true,
    }, ICONS.ext(), h('span', { text: T('rem.open_episode') }));

    const progFill = h('i', { class: 'rm-prog-fill' });
    const progThumb = h('i', { class: 'rm-prog-thumb' });
    const progTrack = h('div', { class: 'rm-prog-track' }, progFill, progThumb);
    const progSlider = h('div', {
      class: 'rm-prog', role: 'slider', tabindex: '0',
      'aria-label': T('rem.seek_aria'),
      'aria-valuemin': '0', 'aria-valuemax': '0', 'aria-valuenow': '0',
    }, progTrack);
    const timeCur = h('span', { class: 'rm-time-cur', text: '00:00' });
    const timeDur = h('span', { class: 'rm-time-dur', text: '00:00' });
    const timeRow = h('div', { class: 'rm-times' }, timeCur, timeDur);

    const skipLabelEl = h('span', { text: T('rem.skip_intro') });
    const skipBtn = h('button', {
      class: 'rm-skip-btn', type: 'button', hidden: true, 'data-cap': 'skip_intro',
      onclick: () => sendCommand('skip_intro', null),
    }, ICONS.skip(), skipLabelEl);
    const nextEpBtn = h('button', {
      class: 'rm-skip-btn', type: 'button', disabled: true, 'data-cap': 'next_episode',
      onclick: () => sendCommand('next_episode', null),
    }, ICONS.nextEp(), h('span', { text: T('rem.next_episode') }));

    const playIco = ICONS.play();
    const pauseIco = ICONS.pause();
    const playBtn = h('button', {
      class: 'rm-play-btn', type: 'button',
      'aria-label': T('rem.play'), title: T('rem.play'),
      onclick: () => sendCommand('toggle', null),
    }, playIco);

    const mkJumpBtn = (delta, labelKey, iconFn, shortTxt) => h('button', {
      class: 'rm-jump-btn', type: 'button',
      'aria-label': T(labelKey), title: T(labelKey),
      onclick: () => sendCommand('seek_relative', delta),
    }, iconFn(), h('span', { text: shortTxt }));

    const controlsRow = h('div', { class: 'rm-controls' },
      mkJumpBtn(-10, 'rem.back_10', ICONS.back, '-10'),
      mkJumpBtn(-5, 'rem.back_5', ICONS.back, '-5'),
      playBtn,
      mkJumpBtn(5, 'rem.fwd_5', ICONS.fwd, '+5'),
      mkJumpBtn(10, 'rem.fwd_10', ICONS.fwd, '+10'),
    );

    const speedButtons = SPEEDS.map((spd) => h('button', {
      class: 'rm-speed-pill', type: 'button', 'data-rate': String(spd),
      text: `${spd}x`,
      onclick: () => sendCommand('set_rate', spd),
    }));
    const speedGroup = h('div', { class: 'rm-section', 'data-cap': 'set_rate' },
      h('span', { class: 'rm-label', text: T('rem.speed') }),
      h('div', { class: 'rm-speeds', role: 'group', 'aria-label': T('rem.speed') }, speedButtons),
    );

    const volIconOn = ICONS.vol();
    const volIconOff = ICONS.mute();
    const muteBtn = h('button', {
      class: 'rm-mute-btn', type: 'button', 'data-cap': 'toggle_mute',
      'aria-label': T('rem.mute'), title: T('rem.mute'),
      onclick: () => sendCommand('toggle_mute', null),
    }, volIconOn);
    const volRange = h('input', {
      class: 'rm-vol-range', type: 'range', min: '0', max: '1', step: '0.05', value: '1', 'data-cap': 'set_volume',
      'aria-label': T('rem.volume'),
    });
    const volPct = h('span', { class: 'rm-vol-pct', text: '100%' });
    const volGroup = h('div', { class: 'rm-section' },
      h('span', { class: 'rm-label', text: T('rem.volume') }),
      h('div', { class: 'rm-vol-row' }, muteBtn, volRange, volPct),
    );

    // ---------- Estado e Drawer da Extensão (Etapa 2) ----------
    const ext = {
      open: false,
      provider: 'offline',
      providers: [],
      targetLang: 'pt-BR',
      tracks: [],
      audioEpId: '',
      audioVersions: [],
      audioLocale: '',
      audioLoading: false,
      cacheHit: false,
      keepalive: false,
      lastError: null,
      srsSync: { lastSyncAt: 0, total: 0, status: 'idle' },
      lastSeenSyncAt: 0,
    };
    let producerInfo = null;
    const extCompatEl = h('div', { class: 'rm-ext-compat', role: 'status', hidden: true });
    const extErrDot = h('span', { class: 'rm-ext-dot', hidden: true, 'aria-hidden': 'true' });
    const extToggleBtn = h('button', {
      class: 'rm-ext-toggle', type: 'button', 'aria-expanded': 'false',
      title: T('rem.ext_title'), 'aria-label': T('rem.ext_btn'),
      onclick: () => toggleExtDrawer(),
    }, ICONS.sliders(), h('span', { text: T('rem.ext_btn') }), extErrDot);

    const extAlertMsgEl = h('span', { text: '' });
    const extAlertDetailEl = h('p', { class: 'rm-ext-alert-detail', hidden: true });
    const extAlertEl = h('div', { class: 'rm-ext-alert', role: 'alert', hidden: true },
      h('div', { class: 'rm-ext-alert-head' }, ICONS.alert(), extAlertMsgEl),
      extAlertDetailEl,
      h('div', { class: 'rm-ext-alert-actions' },
        h('button', {
          class: 'rm-ext-act-btn primary', type: 'button', 'data-cap': 'retranslate',
          onclick: () => {
            sendCommand('retranslate', null);
            showNotice('retranslating', T('rem.ext_retranslating'));
          },
        }, ICONS.refresh(), h('span', { text: T('rem.ext_retranslate') })),
        h('button', {
          class: 'rm-ext-act-btn', type: 'button',
          onclick: () => toggleExtDrawer(true),
        }, ICONS.sliders(), h('span', { text: T('rem.ext_btn') })),
      ),
    );

    const extKeepaliveBadge = h('span', { class: 'rm-ext-badge', text: T('rem.ext_keepalive_off') });
    const extCacheBadge = h('span', { class: 'rm-ext-badge', text: T('rem.ext_cache_miss') });
    const extSrsBadge = h('span', { class: 'rm-ext-badge', text: T('rem.ext_srs_idle') });
    const extProviderSel = h('select', {
      class: 'rm-ext-sel',
      'aria-label': T('rem.ext_provider'),
      onchange: () => {
        const prov = String(extProviderSel.value || '');
        if (prov) sendCommand('set_provider', { provider: prov });
      },
    });
    const extAudioSel = h('select', {
      class: 'rm-ext-sel',
      'aria-label': T('rem.ext_audio'),
      onchange: () => {
        const chosenGuid = String(extAudioSel.value || '');
        const hit = ext.audioVersions.find((v) => v && v.guid === chosenGuid);
        if (!hit || !hit.url) return;
        ext.audioLocale = hit.audioLocale || ext.audioLocale;
        sendCommand('switch_audio_version', {
          guid: hit.guid,
          url: hit.url,
          audioLocale: hit.audioLocale || '',
        });
        showNotice('switching_audio', T('rem.ext_switching_audio'));
      },
    });
    const extTargetLangSel = h('select', {
      class: 'rm-ext-sel',
      'aria-label': T('rem.ext_target_lang'),
      onchange: () => {
        const lang = String(extTargetLangSel.value || '');
        if (!lang) return;
        ext.targetLang = lang;
        sendCommand('set_target_lang', { targetLang: lang });
      },
    }, TARGET_LANG_OPTIONS.map(([code, label]) => h('option', { value: code, text: label })));
    const extTrackSel = h('select', {
      class: 'rm-ext-sel',
      'aria-label': T('rem.ext_tracks'),
      onchange: () => {
        const tid = String(extTrackSel.value || '');
        if (tid) sendCommand('select_track', { trackId: tid });
      },
    });
    const extDrawer = h('div', {
      class: 'rm-ext-drawer', role: 'region', 'aria-label': T('rem.ext_title'), hidden: true,
    },
      h('div', { class: 'rm-ext-head' },
        h('h2', { class: 'rm-ext-title', text: T('rem.ext_title') }),
        h('button', {
          class: 'rm-notice-close', type: 'button',
          title: T('rem.dismiss'), 'aria-label': T('rem.dismiss'),
          onclick: () => toggleExtDrawer(false),
        }, ICONS.close()),
      ),
      h('div', { class: 'rm-ext-badges' }, extKeepaliveBadge, extCacheBadge, extSrsBadge),
      h('label', { class: 'rm-ext-field', 'data-cap': 'set_provider' },
        h('span', { class: 'rm-ext-label', text: T('rem.ext_provider') }),
        extProviderSel,
      ),
      h('label', { class: 'rm-ext-field', 'data-cap': 'switch_audio_version' },
        h('span', { class: 'rm-ext-label', text: T('rem.ext_audio') }),
        extAudioSel,
      ),
      h('label', { class: 'rm-ext-field', 'data-cap': 'select_track' },
        h('span', { class: 'rm-ext-label', text: T('rem.ext_tracks') }),
        extTrackSel,
      ),
      h('label', { class: 'rm-ext-field', 'data-cap': 'set_target_lang' },
        h('span', { class: 'rm-ext-label', text: T('rem.ext_target_lang') }),
        extTargetLangSel,
      ),
      h('div', { class: 'rm-ext-actions' },
        h('button', {
          class: 'rm-ext-act-btn primary', type: 'button', 'data-cap': 'retranslate',
          onclick: () => {
            sendCommand('retranslate', null);
            showNotice('retranslating', T('rem.ext_retranslating'));
          },
        }, ICONS.refresh(), h('span', { text: T('rem.ext_retranslate') })),
        h('button', {
          class: 'rm-ext-act-btn', type: 'button', 'data-cap': 'clear_sub_cache',
          onclick: () => {
            sendCommand('clear_sub_cache', null);
            showNotice('cache_cleared', T('rem.ext_cache_cleared'));
          },
        }, ICONS.close(), h('span', { text: T('rem.ext_clear_cache') })),
      ),
      h('button', {
        class: 'rm-ext-act-btn rm-ext-sync-btn', type: 'button', 'data-cap': 'sync_srs',
        onclick: () => {
          sendCommand('sync_srs', null);
          showNotice('syncing_srs', T('rem.ext_syncing_notice'));
        },
      }, ICONS.refresh(), h('span', { text: T('rem.ext_sync_srs') })),
    );

    const header = h('div', { class: 'rm-head' },
      h('div', { class: 'rm-head-titles' },
        h('h1', { class: 'rm-title', text: T('rem.title') }),
        h('p', { class: 'rm-sub muted', text: T('rem.subtitle') }),
      ),
      h('div', { class: 'rm-head-meta' }, statusBadge, wakeBtn, extToggleBtn),
    );

    const skipWrap = h('div', { class: 'rm-skip-wrap' }, skipBtn, nextEpBtn);

    // ---------- Abas Controle / Catálogo (Etapa 1) ----------
    const cat = {
      activeTab: 'control',
      loadedOnce: false,
      section: 'continue_watching',
      query: '',
      loading: false,
      error: '',
      items: [],
      series: null,
      searchTimer: null,
      reqSeq: 0,
      listSeq: 0,
      detailSeq: 0,
      browse: {
        sort: 'popular',
        category: '',
        categories: [],
        categoriesState: 'idle',
        total: 0,
        nextStart: 0,
        hasMore: false,
        loadingMore: false,
        moreError: '',
      },
    };
    const pendingCrReqs = new Map();

    const tabControlBtn = h('button', {
      class: 'rm-tab on', type: 'button', role: 'tab', 'aria-selected': 'true',
      onclick: () => switchMainTab('control'),
    }, ICONS.play(), h('span', { text: T('rem.tab_control') }));
    const tabCatalogBtn = h('button', {
      class: 'rm-tab', type: 'button', role: 'tab', 'aria-selected': 'false',
      onclick: () => switchMainTab('catalog'),
    }, ICONS.catalog(), h('span', { text: T('rem.tab_catalog') }));
    const tabsBar = h('div', { class: 'rm-tabs', role: 'tablist' }, tabControlBtn, tabCatalogBtn);

    const catContinueBtn = h('button', {
      class: 'rm-cat-pill on', type: 'button', 'aria-pressed': 'true',
      onclick: () => loadCatalogSection('continue_watching'),
    }, h('span', { text: T('rem.cat_continue') }));
    const catWatchlistBtn = h('button', {
      class: 'rm-cat-pill', type: 'button', 'aria-pressed': 'false',
      onclick: () => loadCatalogSection('watchlist'),
    }, h('span', { text: T('rem.cat_watchlist') }));
    const catExploreBtn = h('button', {
      class: 'rm-cat-pill', type: 'button', 'aria-pressed': 'false',
      onclick: () => loadCatalogSection('browse'),
    }, h('span', { text: T('rem.cat_explore') }));
    const BROWSE_SORT_KEYS = { popular: 'rem.cat_sort_popular', new: 'rem.cat_sort_new', simulcast: 'rem.cat_sort_simulcast' };
    const catSortBtns = Object.keys(BROWSE_SORT_KEYS).map((sort) => {
      const btn = h('button', {
        class: 'rm-cat-chip', type: 'button', 'aria-pressed': 'false',
        onclick: () => {
          if (cat.browse.sort === sort && cat.section === 'browse' && !cat.error) return;
          cat.browse.sort = sort;
          loadCatalogSection('browse');
        },
      }, h('span', { text: T(BROWSE_SORT_KEYS[sort]) }));
      btn.dataset.sort = sort;
      return btn;
    });
    const catGenreSel = h('select', {
      class: 'rm-cat-genre-sel', 'aria-label': T('rem.cat_genre'),
      onchange: () => {
        const next = String(catGenreSel.value || '');
        if (next === cat.browse.category) return;
        cat.browse.category = next;
        loadCatalogSection('browse');
      },
    }, h('option', { value: '', text: T('rem.cat_genre_all') }));
    const catFilterBar = h('div', {
      class: 'rm-cat-filters', role: 'group', 'aria-label': T('rem.cat_filters_aria'), hidden: true,
    }, h('div', { class: 'rm-cat-chips' }, catSortBtns), catGenreSel);
    const catRefreshBtn = h('button', {
      class: 'rm-cat-icon-btn', type: 'button',
      title: T('rem.cat_refresh'), 'aria-label': T('rem.cat_refresh'),
      onclick: () => refreshCatalog(),
    }, ICONS.refresh());
    const catSearchInput = h('input', {
      class: 'rm-cat-input', type: 'search', maxlength: '100',
      placeholder: T('rem.cat_search_ph'), 'aria-label': T('rem.cat_search_ph'),
    });
    const catClearBtn = h('button', {
      class: 'rm-cat-clear', type: 'button', hidden: true,
      'aria-label': T('rem.dismiss'), title: T('rem.dismiss'),
      onclick: () => {
        catSearchInput.value = '';
        cat.query = '';
        catClearBtn.hidden = true;
        if (cat.searchTimer) { clearTimeout(cat.searchTimer); cat.searchTimer = null; }
        loadCatalogSection('continue_watching');
      },
    }, ICONS.close());
    catSearchInput.addEventListener('input', () => {
      const q = String(catSearchInput.value || '').trim();
      cat.query = q;
      catClearBtn.hidden = !q;
      if (cat.searchTimer) { clearTimeout(cat.searchTimer); cat.searchTimer = null; }
      if (!q) {
        if (cat.section === 'search') loadCatalogSection('continue_watching');
        return;
      }
      cat.searchTimer = setTimeout(() => {
        cat.searchTimer = null;
        loadCatalogSection('search');
      }, 400);
    });
    catSearchInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        if (cat.searchTimer) { clearTimeout(cat.searchTimer); cat.searchTimer = null; }
        const q = String(catSearchInput.value || '').trim();
        cat.query = q;
        catClearBtn.hidden = !q;
        if (q) loadCatalogSection('search');
      }
    });

    const catListView = h('div', { class: 'rm-cat-list-view' });
    const catDetailView = h('div', { class: 'rm-cat-detail-view', hidden: true });
    const catBrowseBar = h('div', { class: 'rm-cat-top' },
      h('div', { class: 'rm-cat-pills', role: 'group' }, catContinueBtn, catWatchlistBtn, catExploreBtn),
      catRefreshBtn,
    );
    const catSearchWrap = h('div', { class: 'rm-cat-search' },
      h('span', { class: 'rm-cat-search-ico', 'aria-hidden': 'true' }, ICONS.search()),
      catSearchInput,
      catClearBtn,
    );

    const controlPane = h('div', { class: 'rm-pane-control', role: 'tabpanel' },
      stageEl,
      cueNavEl,
      h('div', { class: 'rm-now' }, mediaTitle, mediaHint, epLink),
      h('div', { class: 'rm-seek-wrap' }, progSlider, timeRow),
      skipWrap,
      controlsRow,
      h('div', { class: 'rm-extras' }, speedGroup, volGroup),
    );
    const catalogPane = h('div', { class: 'rm-pane-catalog', role: 'tabpanel', hidden: true },
      catBrowseBar,
      catSearchWrap,
      catFilterBar,
      catListView,
      catDetailView,
    );

    const card = h('div', { class: 'rm-card' },
      header,
      tabsBar,
      noticeEl,
      extCompatEl,
      extAlertEl,
      extDrawer,
      controlPane,
      catalogPane,
    );

    put(view, h('section', { class: 'rm-root' }, card));

    // ---------- Helpers de estado ----------
    function setStatus(kind, key) {
      statusBadge.dataset.state = kind;
      statusText.textContent = T(key);
    }

    function showNotice(code, message) {
      let text = '';
      if (code === 'autoplay_blocked') text = T('rem.notice_autoplay');
      else if (code === 'producer_offline') text = T('rem.notice_offline');
      else if (code === 'producer_disconnected') text = T('rem.notice_disconnected');
      else if (code === 'invalid_command') text = T('rem.notice_invalid');
      else if (code === 'next_episode_unavailable') text = T('rem.notice_next_ep_unavailable');
      else if (code === 'provider_fallback') text = T('rem.notice_provider_fallback', { detail: String(message || '').trim() });
      else if (typeof message === 'string' && message.trim()) text = message.trim();
      else if (typeof code === 'string' && code.trim()) text = code.trim();
      if (!text) return;
      noticeText.textContent = text;
      noticeEl.hidden = false;
    }

    function currentDisplayTime() {
      if (dragging) return dragTime;
      const elapsed = state.playing ? ((performance.now() - state.syncAt) / 1000) * state.playbackRate : 0;
      const raw = state.currentTime + Math.max(0, elapsed);
      return state.duration > 0 ? clamp(raw, 0, state.duration) : Math.max(0, raw);
    }

    function paintProgress(cur, dur) {
      const safeDur = dur > 0 ? dur : 0;
      const pct = safeDur > 0 ? clamp((cur / safeDur) * 100, 0, 100) : 0;
      progFill.style.width = `${pct}%`;
      progThumb.style.left = `${pct}%`;
      fsProgFill.style.width = `${pct}%`;
      fsProgThumb.style.left = `${pct}%`;
      const curSec = Math.floor(cur);
      const durSec = Math.floor(safeDur);
      if (curSec !== lastRenderedTime) {
        lastRenderedTime = curSec;
        const curTxt = fmtTime(curSec);
        timeCur.textContent = curTxt;
        fsTimeCur.textContent = curTxt;
        progSlider.setAttribute('aria-valuenow', String(curSec));
        fsProgSlider.setAttribute('aria-valuenow', String(curSec));
      }
      if (durSec !== lastRenderedDur) {
        lastRenderedDur = durSec;
        const durTxt = fmtTime(durSec);
        timeDur.textContent = durTxt;
        fsTimeDur.textContent = durTxt;
        progSlider.setAttribute('aria-valuemax', String(durSec));
        fsProgSlider.setAttribute('aria-valuemax', String(durSec));
      }
    }

    function renderMeta() {
      const hasMedia = Boolean(state.title || state.duration > 0 || state.hasProducer);
      mediaTitle.textContent = state.title || T('rem.no_media');
      mediaHint.hidden = hasMedia && Boolean(state.title);
      const safeUrl = safeHttpUrl(state.episodeUrl);
      if (safeUrl) {
        epLink.href = safeUrl;
        epLink.hidden = false;
      } else {
        epLink.hidden = true;
        epLink.removeAttribute('href');
      }

      const canSkip = Boolean(state.hasProducer && (state.duration > 0 || state.hasSkipButton));
      const skipTxt = state.hasSkipButton ? T('rem.skip_intro') : T('rem.skip_intro_fallback');
      skipBtn.hidden = !canSkip;
      skipBtn.classList.toggle('is-fallback', !state.hasSkipButton);
      skipLabelEl.textContent = skipTxt;
      skipBtn.setAttribute('aria-label', skipTxt);
      skipBtn.title = skipTxt;
      nextEpBtn.disabled = !state.hasNextEpisode;
      playBtn.replaceChildren(state.playing ? pauseIco : playIco);
      fsPlayBtn.replaceChildren(state.playing ? fsPauseIco : fsPlayIco);
      fsSkipBtn.hidden = !canSkip;
      fsSkipBtn.classList.toggle('is-fallback', !state.hasSkipButton);
      fsSkipLabelEl.textContent = skipTxt;
      fsSkipBtn.setAttribute('aria-label', skipTxt);
      fsSkipBtn.title = skipTxt;
      fsNextEpBtn.disabled = !state.hasNextEpisode;
      const pLabel = T(state.playing ? 'rem.pause' : 'rem.play');
      playBtn.setAttribute('aria-label', pLabel);
      playBtn.title = pLabel;
      fsPlayBtn.setAttribute('aria-label', pLabel);
      fsPlayBtn.title = pLabel;
      playBtn.classList.toggle('is-playing', state.playing);

      const effVol = state.muted ? 0 : clamp(state.volume, 0, 1);
      if (document.activeElement !== volRange) {
        volRange.value = String(effVol);
      }
      volPct.textContent = `${Math.round(effVol * 100)}%`;
      muteBtn.replaceChildren(state.muted || effVol <= 0 ? volIconOff : volIconOn);
      const mLabel = T(state.muted ? 'rem.unmute' : 'rem.mute');
      muteBtn.setAttribute('aria-label', mLabel);
      muteBtn.title = mLabel;

      for (const btn of speedButtons) {
        const rate = Number(btn.dataset.rate);
        const on = Math.abs(rate - state.playbackRate) < 0.01;
        btn.classList.toggle('on', on);
        btn.setAttribute('aria-pressed', String(on));
      }
    }

    function syncVocabMap(items) {
      vocabMap.clear();
      for (const it of (items || [])) {
        const k = String(it.termo || '').trim().toLowerCase();
        if (!k) continue;
        const days = Number((it.srs && it.srs.interval_days) || 0);
        const lvl = days >= 14 ? 'mastered' : 'learning';
        if (vocabMap.get(k) !== 'mastered') vocabMap.set(k, lvl);
      }
      vocabVersion += 1;
    }

    function renderStudyTokens(container, text, lang, cue) {
      const frag = document.createDocumentFragment();
      const seg = getSegmenter(lang);
      const mkBtn = (word) => {
        const lvl = vocabMap.get(word.trim().toLowerCase());
        return h('button', {
          type: 'button',
          class: lvl ? `rm-word srs-${lvl}` : 'rm-word',
          'data-word': word,
          text: word,
          onclick: (e) => {
            e.stopPropagation();
            openStudySheet(word, cue);
          },
        });
      };
      if (seg) {
        for (const part of seg.segment(text)) {
          if (part.isWordLike) frag.append(mkBtn(part.segment));
          else frag.append(part.segment);
        }
      } else {
        let last = 0;
        WORD_RE.lastIndex = 0;
        let m;
        while ((m = WORD_RE.exec(text)) !== null) {
          if (m.index > last) frag.append(text.slice(last, m.index));
          frag.append(mkBtn(m[0]));
          last = m.index + m[0].length;
        }
        if (last < text.length) frag.append(text.slice(last));
      }
      container.replaceChildren(frag);
    }

    function setSaveBtnState(saved) {
      studySaveBtn.disabled = false;
      studySaveBtn.classList.toggle('is-saved', saved);
      studySaveLabel.textContent = T(saved ? 'rem.study_saved_btn' : 'rem.study_save');
      studySaveBtn.replaceChildren(saved ? studySavedIco : studySaveIco, studySaveLabel);
    }

    function renderStudyBody(ctx, data, errMsg, loading) {
      const nodes = [];
      if (loading) {
        nodes.push(h('div', { class: 'rm-study-loading' }, h('span', { class: 'spin' }), h('span', { text: T('rem.study_loading') })));
      } else if (errMsg) {
        nodes.push(h('p', { class: 'rm-study-meta muted', text: errMsg || T('rem.study_error') }));
      } else if (data) {
        if (data.traducao) nodes.push(h('p', { class: 'rm-study-tr', text: data.traducao }));
        if (data.pronunciation) nodes.push(h('p', { class: 'rm-study-meta muted', text: data.pronunciation }));
        if (data.literal) nodes.push(h('p', { class: 'rm-study-meta muted', text: T('p.literal', { text: data.literal }) }));
        if (data.nota) nodes.push(h('p', { class: 'rm-study-note', text: data.nota }));
        if (data.exemplo) {
          nodes.push(h('div', { class: 'rm-study-ex' },
            h('p', { text: data.exemplo }),
            data.exemplo_traducao ? h('p', { class: 'muted', text: data.exemplo_traducao }) : null,
          ));
        }
        if (!data.traducao && !data.nota) {
          nodes.push(h('p', { class: 'rm-study-meta muted', text: T('p.no_data') }));
        }
      }
      if (ctx.cue && (ctx.cue.orig || ctx.cue.tr)) {
        const lineBtn = ctx.cue.orig ? h('button', {
          class: 'rm-stage-btn', type: 'button',
          title: T('rem.study_speak_line'), 'aria-label': T('rem.study_speak_line'),
          onclick: () => speak(ctx.cue.orig, ctx.srcLang || 'ja'),
        }, ICONS.vol(), h('span', { text: T('rem.study_speak_line') })) : null;
        nodes.push(h('div', { class: 'rm-study-ctx' },
          h('div', { class: 'rm-study-ctx-head' },
            h('span', { class: 'rm-label', text: T('rem.study_context') }),
            h('span', { class: 'rm-study-time', text: fmtTime(ctx.atTime) }),
          ),
          ctx.cue.orig ? h('p', { class: 'rm-study-ctx-orig', text: ctx.cue.orig }) : null,
          ctx.cue.tr ? h('p', { class: 'rm-study-ctx-tr muted', text: ctx.cue.tr }) : null,
          lineBtn,
        ));
      }
      put(studyBodyEl, nodes);
    }

    async function openStudySheet(word, cue) {
      const clean = String(word || '').trim();
      if (!clean || !cue) return;
      const wasOpen = studyCtx !== null;
      if (!wasOpen) {
        if (autoPauseOnLookup && state.playing) {
          pausedByStudy = true;
          sendCommand('pause', null, { fromStudy: true });
        } else {
          pausedByStudy = false;
        }
      }
      const srcLang = sub.srcLang || 'ja';
      const targetLang = sub.targetLang || 'pt-BR';
      const atTime = Math.max(0, cue.start + 0.01 - (Number(sub.offset) || 0));
      const mine = { word: clean, cue: { ...cue }, srcLang, targetLang, atTime, data: null };
      studyCtx = mine;
      clearHudTimer();
      if (rtc.streaming && rtc.joined) setHudHidden(true);
      studyWordEl.textContent = clean;
      setSaveBtnState(vocabMap.has(clean.toLowerCase()));
      renderStudyBody(mine, null, '', true);
      studyScrim.hidden = false;

      try {
        const d = await api('/api/explain', {
          method: 'POST',
          body: {
            word: clean,
            sentence: cue.orig || '',
            translation: cue.tr || '',
            source: srcLang,
            target: targetLang,
          },
        });
        if (studyCtx !== mine || disposed) return;
        mine.data = d;
        renderStudyBody(mine, d, '', false);
      } catch (e) {
        if (studyCtx !== mine || disposed) return;
        renderStudyBody(mine, null, (e && e.message) || T('rem.study_error'), false);
      }
    }

    function closeStudySheet() {
      if (window.AiyoriTTS) window.AiyoriTTS.stop();
      const shouldResume = pausedByStudy;
      pausedByStudy = false;
      studyCtx = null;
      studyScrim.hidden = true;
      if (rtc.streaming && rtc.joined && !disposed) revealHud(rtc.helpOpen);
      if (shouldResume && !disposed) {
        sendCommand('play', null, { fromStudy: true });
      }
    }

    async function saveStudyVocab() {
      const ctx = studyCtx;
      if (!ctx || !ctx.cue) return;
      studySaveBtn.disabled = true;
      const d = ctx.data || {};
      try {
        await api('/api/vocab', {
          method: 'POST',
          body: {
            termo: ctx.word,
            frase: ctx.cue.orig || '',
            traducao: d.traducao || '',
            traducao_frase: ctx.cue.tr || '',
            nota: d.nota || '',
            literal: d.literal || '',
            pronunciacao: d.pronunciation || '',
            exemplo: d.exemplo || '',
            exemplo_traducao: d.exemplo_traducao || '',
            idioma_origem: ctx.srcLang || 'ja',
            idioma_destino: ctx.targetLang || 'pt-BR',
            fonte: 'Controle Remoto',
            titulo: state.title || '',
            tempo: fmtTime(ctx.atTime),
          },
        });
        const k = ctx.word.toLowerCase();
        if (k && vocabMap.get(k) !== 'mastered') vocabMap.set(k, 'learning');
        vocabVersion += 1;
        setSaveBtnState(true);
        toast(T('rem.study_saved'), 'ok');
        sendCommand('sync_srs', null);
        renderSubtitleStage(true);
      } catch (e) {
        studySaveBtn.disabled = false;
        toast((e && e.message) || T('rem.study_error'), 'bad');
      }
    }

    viewScope.on(document, 'keydown', (e) => {
      if (e.key === 'Escape' && !studyScrim.hidden) {
        e.preventDefault();
        closeStudySheet();
      }
    });

    function clearSubtitleState() {
      sub.episodeId = '';
      sub.version = 0;
      sub.cues = [];
      sub.cuesById.clear();
      sub.active = false;
      sub.status = '';
      sub.translatedCount = 0;
      sub.totalCount = 0;
      sub.lastCueId = null;
      sub.lastRenderKey = '';
      shadowArmedCue = null;
      shadowPausedCueId = null;
      shadowNotice = false;
      renderSubtitleStage(true);
    }

    function normalizeClientCue(item) {
      if (!item || typeof item !== 'object') return null;
      const id = Number(item.id);
      if (!Number.isInteger(id) || id < 0) return null;
      const start = Math.max(0, Number(item.start) || 0);
      const end = Math.max(start, Number(item.end) || start);
      return {
        id,
        start,
        end,
        orig: typeof item.orig === 'string' ? item.orig : '',
        tr: typeof item.tr === 'string' ? item.tr : '',
      };
    }

    function handleCuesSync(msg) {
      const epId = typeof msg.episodeId === 'string' ? msg.episodeId.trim() : '';
      const mode = msg.mode;
      if (!epId || (mode !== 'full' && mode !== 'patch') || !Array.isArray(msg.cues)) return;

      if (mode === 'full') {
        if (msg.cues.length === 0 && !msg.forceClear && sub.episodeId === epId && sub.cues.length > 0) {
          return;
        }
        const sameEpisode = Boolean(sub.episodeId && sub.episodeId === epId);
        const prevById = sameEpisode ? new Map(sub.cuesById) : null;
        if (sub.episodeId && sub.episodeId !== epId) {
          sub.lastCueId = null;
        }
        sub.episodeId = epId;
        sub.version = Number(msg.version) || 0;
        sub.cuesById.clear();
        for (const raw of msg.cues) {
          const cue = normalizeClientCue(raw);
          if (!cue) continue;
          if (prevById && !cue.tr) {
            const oldCue = prevById.get(cue.id);
            if (oldCue && oldCue.tr && oldCue.orig === cue.orig) {
              cue.tr = oldCue.tr;
            }
          }
          sub.cuesById.set(cue.id, cue);
        }
        sub.cues = [...sub.cuesById.values()]
          .sort((a, b) => a.start - b.start || a.id - b.id)
          .slice(0, MAX_CUES);
        if (sub.cuesById.size > sub.cues.length) {
          sub.cuesById = new Map(sub.cues.map((c) => [c.id, c]));
        }
      } else {
        if (sub.episodeId && sub.episodeId !== epId) return;
        if (!sub.episodeId) sub.episodeId = epId;
        for (const raw of msg.cues) {
          const cue = normalizeClientCue(raw);
          if (cue) sub.cuesById.set(cue.id, cue);
        }
        sub.cues = [...sub.cuesById.values()]
          .sort((a, b) => a.start - b.start || a.id - b.id)
          .slice(0, MAX_CUES);
        sub.cuesById = new Map(sub.cues.map((c) => [c.id, c]));
        sub.version = Math.max(sub.version, Number(msg.version) || 0);
      }
      renderSubtitleStage(true);
    }

    function handleSubtitleState(msg) {
      const epId = typeof msg.episodeId === 'string' ? msg.episodeId.trim() : '';
      if (epId && sub.episodeId && epId !== sub.episodeId) {
        sub.lastCueId = null;
      }
      if (epId) sub.episodeId = epId;
      sub.active = Boolean(msg.active);
      sub.studentMode = Boolean(msg.studentMode);
      sub.swapEmphasis = Boolean(msg.swapEmphasis);
      sub.srcLang = typeof msg.srcLang === 'string' ? msg.srcLang : '';
      sub.targetLang = typeof msg.targetLang === 'string' ? msg.targetLang : '';
      sub.offset = clamp(Number(msg.offset) || 0, -30, 30);
      if (typeof msg.status === 'string') sub.status = msg.status;
      if (msg.translatedCount !== undefined) sub.translatedCount = Math.max(0, Number(msg.translatedCount) || 0);
      if (msg.totalCount !== undefined) sub.totalCount = Math.max(0, Number(msg.totalCount) || 0);
      renderSubtitleStage(true);
    }

    function effectiveSubOffset() {
      return (Number(sub.offset) || 0) + ((rtc.streaming && rtc.joined) ? (rtc.videoOffsetMs / 1000) : 0);
    }

    function activeCue() {
      if (!sub.cues.length) return null;
      const idx = cueAt(sub.cues, currentDisplayTime() + effectiveSubOffset());
      return idx >= 0 ? sub.cues[idx] : null;
    }

    function seekToCue(cue) {
      if (!cue) return;
      shadowArmedCue = null;
      shadowPausedCueId = null;
      shadowNotice = false;
      const offset = Number(sub.offset) || 0;
      const raw = Math.max(0, cue.start + 0.01 - offset);
      const target = state.duration > 0 ? clamp(raw, 0, state.duration) : raw;
      sendCommand('seek', Math.round(target * 100) / 100);
      renderSubtitleStage(true);
    }

    function seekPrevCue() {
      if (!sub.cues.length) return;
      const subTime = currentDisplayTime() + (Number(sub.offset) || 0);
      const idx = cueAt(sub.cues, subTime);
      let targetIdx = 0;
      if (idx >= 0) {
        targetIdx = (subTime - sub.cues[idx].start <= PREV_CUE_THRESHOLD) ? Math.max(0, idx - 1) : idx;
      } else {
        targetIdx = 0;
        for (let i = sub.cues.length - 1; i >= 0; i--) {
          if (sub.cues[i].start < subTime) { targetIdx = i; break; }
        }
      }
      seekToCue(sub.cues[targetIdx]);
    }

    function seekRepeatCue() {
      if (!sub.cues.length) return;
      const subTime = currentDisplayTime() + (Number(sub.offset) || 0);
      let targetIdx = cueAt(sub.cues, subTime);
      if (targetIdx < 0) {
        targetIdx = 0;
        for (let i = sub.cues.length - 1; i >= 0; i--) {
          if (sub.cues[i].start <= subTime) { targetIdx = i; break; }
        }
      }
      seekToCue(sub.cues[targetIdx]);
    }

    function seekNextCue() {
      if (!sub.cues.length) return;
      const subTime = currentDisplayTime() + (Number(sub.offset) || 0);
      const idx = cueAt(sub.cues, subTime);
      let targetIdx = sub.cues.length - 1;
      if (idx >= 0) {
        targetIdx = Math.min(sub.cues.length - 1, idx + 1);
      } else {
        const found = sub.cues.findIndex((c) => c.start > subTime);
        targetIdx = found >= 0 ? found : sub.cues.length - 1;
      }
      seekToCue(sub.cues[targetIdx]);
    }

    function renderSubtitleStage(force = false) {
      const hasCues = sub.cues.length > 0;
      prevCueBtn.disabled = !hasCues;
      repeatCueBtn.disabled = !hasCues;
      nextCueBtn.disabled = !hasCues;

      const subTime = currentDisplayTime() + effectiveSubOffset();
      let idx = hasCues ? cueAt(sub.cues, subTime) : -1;
      if (idx < 0 && hasCues && sub.lastCueId !== null && state.playing) {
        const prevCue = sub.cuesById.get(sub.lastCueId);
        if (prevCue && subTime >= prevCue.start && subTime <= prevCue.end + 0.08) {
          const pIdx = sub.cues.indexOf(prevCue);
          if (pIdx >= 0) idx = pIdx;
        }
      }
      const cue = idx >= 0 ? sub.cues[idx] : null;
      const canExplainLine = Boolean(cue && cue.orig);
      explainLineBtn.disabled = !canExplainLine;
      fsExplainBtn.disabled = !canExplainLine;
      const cueId = cue ? cue.id : null;
      if (cueId !== sub.lastCueId) {
        sub.lastCueId = cueId;
        shadowNotice = false;
      }

      const effectiveSwap = Boolean(sub.localSwap);
      const revealed = Boolean(sub.spoilerMode && sub.revealSpoilerOnPause && !state.playing);
      const langLabel = (sub.srcLang || sub.targetLang)
        ? [sub.srcLang, sub.targetLang].filter(Boolean).join(' -> ')
        : (hasCues ? `${sub.cues.length}` : T('rem.sub_waiting'));
      const renderKey = [
        hasCues ? '1' : '0',
        sub.cues.length,
        sub.status,
        sub.translatedCount,
        sub.totalCount,
        cueId === null ? '' : cueId,
        cue ? cue.orig : '',
        cue ? cue.tr : '',
        effectiveSwap ? '1' : '0',
        state.playing ? '1' : '0',
        sub.spoilerMode ? '1' : '0',
        sub.revealSpoilerOnPause ? '1' : '0',
        revealed ? '1' : '0',
        vocabVersion,
        shadowNotice ? '1' : '0',
        langLabel,
      ].join('\u0001');

      if (!force && renderKey === sub.lastRenderKey) return;
      sub.lastRenderKey = renderKey;

      shadowBadgeEl.hidden = !shadowNotice;
      stageLang.textContent = langLabel;
      swapBtn.classList.toggle('on', effectiveSwap);
      swapBtn.setAttribute('aria-pressed', String(effectiveSwap));
      spoilerBtn.classList.toggle('on', sub.spoilerMode);
      spoilerBtn.setAttribute('aria-pressed', String(sub.spoilerMode));
      spoilerBtn.replaceChildren(sub.spoilerMode ? spoilerIcoOn : spoilerIcoOff, h('span', { text: T('rem.sub_spoiler') }));
      revealPauseBtn.classList.toggle('on', sub.revealSpoilerOnPause);
      revealPauseBtn.setAttribute('aria-pressed', String(sub.revealSpoilerOnPause));
      revealPauseBtn.classList.toggle('is-armed', sub.spoilerMode && sub.revealSpoilerOnPause);

      if (!hasCues) {
        cueMainEl.classList.remove('is-spoiler', 'is-revealed', 'is-translating');
        cueSubEl.classList.remove('is-spoiler', 'is-revealed', 'is-translating');
        cueMainEl.hidden = true;
        cueSubEl.hidden = true;
        if (sub.status === 'translating') {
          stageEmptyEl.textContent = sub.totalCount > 0
            ? T('rem.sub_translating_progress', { done: sub.translatedCount, total: sub.totalCount })
            : T('rem.sub_translating_stage');
        } else {
          stageEmptyEl.textContent = T('rem.sub_waiting_track');
        }
        stageEmptyEl.hidden = false;
        subOverlayEl.classList.add('is-empty');
        return;
      }

      const orig = cue && cue.orig ? String(cue.orig).trim() : '';
      const tr = cue && cue.tr ? String(cue.tr).trim() : '';
      if (!cue || (!orig && !tr)) {
        cueMainEl.classList.remove('is-spoiler', 'is-revealed', 'is-translating');
        cueSubEl.classList.remove('is-spoiler', 'is-revealed', 'is-translating');
        cueMainEl.hidden = true;
        cueSubEl.hidden = true;
        stageEmptyEl.textContent = '';
        stageEmptyEl.hidden = true;
        subOverlayEl.classList.add('is-empty');
        return;
      }

      stageEmptyEl.hidden = true;
      subOverlayEl.classList.remove('is-empty');
      const studyLang = sub.srcLang || 'ja';
      let trTargetEl = null;
      let translating = false;

      if (!effectiveSwap) {
        if (orig) renderStudyTokens(cueMainEl, orig, studyLang, cue);
        else cueMainEl.textContent = tr;
        cueMainEl.hidden = !(orig || tr);
        if (orig && tr) {
          cueSubEl.textContent = tr;
          cueSubEl.hidden = false;
          trTargetEl = cueSubEl;
        } else if (orig && !tr) {
          cueSubEl.textContent = T('rem.sub_translating');
          cueSubEl.hidden = false;
          translating = true;
        } else {
          cueSubEl.textContent = '';
          cueSubEl.hidden = true;
          trTargetEl = cueMainEl;
        }
      } else {
        if (tr) {
          cueMainEl.textContent = tr;
          cueMainEl.hidden = false;
          trTargetEl = cueMainEl;
          if (orig) {
            renderStudyTokens(cueSubEl, orig, studyLang, cue);
            cueSubEl.hidden = false;
          } else {
            cueSubEl.textContent = '';
            cueSubEl.hidden = true;
          }
        } else {
          if (orig) renderStudyTokens(cueMainEl, orig, studyLang, cue);
          else cueMainEl.textContent = '';
          cueMainEl.hidden = !orig;
          cueSubEl.textContent = orig ? T('rem.sub_translating') : '';
          cueSubEl.hidden = !orig;
          translating = Boolean(orig);
        }
      }
      cueMainEl.classList.remove('is-translating');
      cueSubEl.classList.toggle('is-translating', translating);

      const showSpoiler = Boolean(sub.spoilerMode && trTargetEl && !translating);
      for (const el of [cueMainEl, cueSubEl]) {
        const isSp = showSpoiler && el === trTargetEl;
        el.classList.toggle('is-spoiler', isSp);
        el.classList.toggle('is-revealed', isSp && revealed);
      }
    }

    // ---------- Screen Wake Lock API (progressiva) ----------
    const wakeSupported = typeof navigator !== 'undefined'
      && Boolean(navigator.wakeLock)
      && typeof navigator.wakeLock.request === 'function';

    function syncWakeUi() {
      wakeBtn.hidden = !wakeSupported;
      wakeBtn.setAttribute('aria-pressed', String(wakeActive));
      wakeBtn.classList.toggle('on', wakeActive);
      wakeLabel.textContent = T(wakeActive ? 'rem.wake_on' : 'rem.wake_off');
    }

    async function acquireWakeLock() {
      if (!wakeSupported || disposed || document.visibilityState !== 'visible') return;
      try {
        if (wakeLock) return;
        const lock = await navigator.wakeLock.request('screen');
        if (disposed) {
          try { await lock.release(); } catch { /* ignora */ }
          return;
        }
        wakeLock = lock;
        wakeActive = true;
        lock.addEventListener('release', () => {
          if (wakeLock === lock) {
            wakeLock = null;
            wakeActive = false;
            syncWakeUi();
          }
        });
        syncWakeUi();
      } catch {
        wakeLock = null;
        wakeActive = false;
        syncWakeUi();
      }
    }

    async function releaseWakeLock() {
      const lock = wakeLock;
      wakeLock = null;
      wakeActive = false;
      syncWakeUi();
      if (lock) {
        try { await lock.release(); } catch { /* ignora */ }
      }
    }

    wakeBtn.addEventListener('click', () => {
      if (wakeActive) releaseWakeLock();
      else acquireWakeLock();
    });

    function checkWsHealthOnWake() {
      if (disposed) return;
      if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
        if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
        reconnectDelay = 1000;
        connect();
        return;
      }
      if (ws.readyState === WebSocket.OPEN) {
        sendRaw({ type: 'ping', ts: Date.now() });
        if (pongTimer) clearTimeout(pongTimer);
        pongTimer = setTimeout(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            try { ws.close(); } catch { /* ignora */ }
          }
        }, 4000);
      }
    }

    viewScope.on(document, 'visibilitychange', () => {
      if (document.visibilityState === 'visible' && !disposed) {
        acquireWakeLock();
        checkWsHealthOnWake();
        if (rtc.streaming && rtc.joined) checkRtcHealth(true);
      }
    });
    viewScope.on(window, 'online', checkWsHealthOnWake);

    syncWakeUi();
    acquireWakeLock();

    // ---------- RPC e UI do Catálogo Crunchyroll (Etapa 1) ----------
    function crErrorMessage(code) {
      if (code === 'not_authenticated') return T('rem.cat_err_auth');
      if (code === 'producer_offline') return T('rem.cat_err_offline');
      if (code === 'timeout') return T('rem.cat_err_timeout');
      return T('rem.cat_err_generic');
    }

    function rejectAllCrReqs(code = 'producer_offline') {
      for (const [, entry] of pendingCrReqs) {
        if (entry.timer) clearTimeout(entry.timer);
        entry.reject(new Error(code));
      }
      pendingCrReqs.clear();
    }

    function sendCrRequest(op, params = {}) {
      return new Promise((resolve, reject) => {
        if (!ws || ws.readyState !== WebSocket.OPEN) {
          reject(new Error('producer_offline'));
          return;
        }
        cat.reqSeq += 1;
        const reqId = `cr-${Date.now().toString(36)}-${cat.reqSeq}`;
        const timer = setTimeout(() => {
          const entry = pendingCrReqs.get(reqId);
          if (!entry) return;
          pendingCrReqs.delete(reqId);
          entry.reject(new Error('timeout'));
        }, CR_RPC_TIMEOUT_MS);
        pendingCrReqs.set(reqId, { resolve, reject, timer });
        const ok = sendRaw({ type: 'cr_request', reqId, op, params });
        if (!ok) {
          clearTimeout(timer);
          pendingCrReqs.delete(reqId);
          reject(new Error('producer_offline'));
        }
      });
    }

    function extErrorLabel(code) {
      if (code === 'rate_limit') return T('rem.ext_err_rate_limit');
      if (code === 'bad_key') return T('rem.ext_err_bad_key');
      if (code === 'no_key') return T('rem.ext_err_no_key');
      if (code === 'network') return T('rem.ext_err_network');
      if (code === 'no_track') return T('rem.ext_err_no_track');
      return T('rem.ext_err_generic');
    }

    function toggleExtDrawer(force) {
      ext.open = typeof force === 'boolean' ? force : !ext.open;
      extDrawer.hidden = !ext.open;
      extToggleBtn.classList.toggle('on', ext.open);
      extToggleBtn.setAttribute('aria-expanded', String(ext.open));
    }

    function applyCapabilities(info) {
      producerInfo = info && typeof info === 'object' ? info : null;
      for (const el of view.querySelectorAll('[data-cap]')) {
        el.classList.toggle('rm-unsupported', !supportsCap(producerInfo, 'actions', el.dataset.cap));
      }
      for (const opt of extTargetLangSel.options) {
        const off = !supportsCap(producerInfo, 'target_langs', opt.value);
        opt.hidden = off;
        opt.disabled = off;
      }
      const notices = compatNotices(producerInfo).map((key) => h('p', { text: T(key) }));
      put(extCompatEl, ...notices);
      extCompatEl.hidden = notices.length === 0;
      renderExtUi();
    }

    function renderExtUi() {
      extKeepaliveBadge.textContent = T(ext.keepalive ? 'rem.ext_keepalive_on' : 'rem.ext_keepalive_off');
      extKeepaliveBadge.classList.toggle('is-ok', ext.keepalive);
      extKeepaliveBadge.classList.toggle('is-warn', !ext.keepalive);

      extCacheBadge.textContent = T(ext.cacheHit ? 'rem.ext_cache_hit' : 'rem.ext_cache_miss');
      extCacheBadge.classList.toggle('is-ok', ext.cacheHit);
      extCacheBadge.classList.remove('is-warn');

      const srs = ext.srsSync || { lastSyncAt: 0, total: 0, status: 'idle' };
      const srsStatus = srs.status || 'idle';
      if (srsStatus === 'syncing') {
        extSrsBadge.textContent = T('rem.ext_srs_syncing');
      } else if (srsStatus === 'error') {
        extSrsBadge.textContent = T('rem.ext_srs_error');
      } else if (srsStatus === 'ok') {
        extSrsBadge.textContent = T('rem.ext_srs_synced', { n: srs.total || 0 });
      } else {
        extSrsBadge.textContent = T('rem.ext_srs_idle');
      }
      extSrsBadge.classList.toggle('is-ok', srsStatus === 'ok');
      extSrsBadge.classList.toggle('is-warn', srsStatus === 'error');

      const hasErr = Boolean(ext.lastError && typeof ext.lastError === 'object');
      extErrDot.hidden = !hasErr;
      extAlertEl.hidden = !hasErr;
      if (hasErr) {
        extAlertMsgEl.textContent = extErrorLabel(String(ext.lastError.code || ''));
        const detail = String(ext.lastError.message || '').trim();
        extAlertDetailEl.textContent = detail;
        extAlertDetailEl.hidden = !detail;
      }

      if (document.activeElement !== extProviderSel) {
        const provOpts = ext.providers.filter((p) => supportsCap(producerInfo, 'providers', p.id)).map((p) => {
          const suffix = p.id === 'offline' ? '' : ` (${T(p.configured ? 'rem.ext_configured' : 'rem.ext_unconfigured')})`;
          const opt = h('option', { value: p.id, text: `${p.label}${suffix}` });
          if (p.id === ext.provider) opt.selected = true;
          return opt;
        });
        put(extProviderSel, ...provOpts);
        extProviderSel.disabled = provOpts.length === 0;
      }

      if (document.activeElement !== extTargetLangSel) {
        const curTl = ext.targetLang || 'pt-BR';
        for (const opt of extTargetLangSel.options) {
          opt.selected = opt.value === curTl;
        }
      }

      if (document.activeElement !== extAudioSel) {
        if (!ext.audioVersions.length) {
          put(extAudioSel, h('option', { value: '', text: T('rem.ext_audio_none') }));
          extAudioSel.disabled = true;
        } else {
          const curEpId = extractCrEpisodeIdFromUrl(state.episodeUrl) || sub.episodeId || ext.audioEpId;
          const audOpts = ext.audioVersions.map((v) => {
            const label = formatLocaleLabel(v.audioLocale) || v.guid;
            const opt = h('option', { value: v.guid, text: label });
            if (curEpId && v.guid.toUpperCase() === curEpId.toUpperCase()) opt.selected = true;
            return opt;
          });
          put(extAudioSel, ...audOpts);
          extAudioSel.disabled = ext.audioVersions.length <= 1;
        }
      }

      if (document.activeElement !== extTrackSel) {
        if (!ext.tracks.length) {
          put(extTrackSel, h('option', { value: '', text: T('rem.ext_no_tracks') }));
          extTrackSel.disabled = true;
        } else {
          const trackOpts = ext.tracks.map((tr) => {
            const opt = h('option', { value: tr.id, text: tr.label || tr.id });
            if (tr.active) opt.selected = true;
            return opt;
          });
          put(extTrackSel, ...trackOpts);
          extTrackSel.disabled = false;
        }
      }
    }

    function markProducerOnline() {
      const wasOffline = !state.hasProducer;
      state.hasProducer = true;
      if (typeof setRemoteActive === 'function') setRemoteActive(true);
      setStatus('connected', 'rem.status_connected');
      if (noticeEl.hidden === false && (noticeText.textContent === T('rem.notice_offline') || noticeText.textContent === T('rem.notice_disconnected'))) {
        noticeEl.hidden = true;
      }
      if (wasOffline && cat.activeTab === 'catalog') {
        const hasOfflineErr = (cat.series && cat.series.error === 'producer_offline')
          || (!cat.series && cat.error === 'producer_offline');
        if (hasOfflineErr) refreshCatalog();
      }
    }

    async function refreshEpisodeAudioVersions(epId) {
      const cleanId = String(epId || '').trim().toUpperCase();
      if (!cleanId || !state.hasProducer || !state.connected) return;
      if (ext.audioEpId === cleanId && ext.audioVersions.length > 0) return;
      if (ext.audioVersions.some((v) => v && v.guid && v.guid.toUpperCase() === cleanId)) {
        ext.audioEpId = cleanId;
        renderExtUi();
        return;
      }
      if (ext.audioLoading) return;
      ext.audioLoading = true;
      ext.audioEpId = cleanId;
      try {
        const data = await sendCrRequest('episode_versions', { episodeId: cleanId });
        if (disposed) return;
        const vers = data && Array.isArray(data.versions) ? data.versions : [];
        if (vers.length > 0) {
          ext.audioVersions = vers.filter((v) => v && v.guid && safeCrWatchUrl(v.url));
          ext.audioLocale = typeof data.audioLocale === 'string' ? data.audioLocale : '';
          renderExtUi();
        }
      } catch {
        // Sem versões ou offline — mantém seletor desabilitado silenciosamente
      } finally {
        ext.audioLoading = false;
      }
    }

    function handleExtState(msg) {
      markProducerOnline();
      ext.provider = typeof msg.provider === 'string' ? msg.provider : 'offline';
      ext.providers = Array.isArray(msg.providers) ? msg.providers : [];
      if (typeof msg.targetLang === 'string' && msg.targetLang) ext.targetLang = msg.targetLang;
      ext.tracks = Array.isArray(msg.tracks) ? msg.tracks : [];
      ext.cacheHit = Boolean(msg.cacheHit);
      ext.keepalive = Boolean(msg.keepalive);
      ext.lastError = (msg.lastError && typeof msg.lastError === 'object') ? msg.lastError : null;
      const rawSrs = (msg.srsSync && typeof msg.srsSync === 'object') ? msg.srsSync : null;
      if (rawSrs) {
        const nextAt = Number(rawSrs.lastSyncAt) || 0;
        ext.srsSync = {
          lastSyncAt: nextAt,
          total: Number(rawSrs.total) || 0,
          status: typeof rawSrs.status === 'string' ? rawSrs.status : 'idle',
        };
        if (nextAt > ext.lastSeenSyncAt && rawSrs.status === 'ok') {
          ext.lastSeenSyncAt = nextAt;
          api('/api/vocab')
            .then((d) => {
              if (disposed) return;
              syncVocabMap(d && d.items);
              renderSubtitleStage(true);
            })
            .catch(() => { /* offline */ });
        }
      }
      renderExtUi();
    }

    function handleCrResponse(msg) {
      const reqId = typeof msg.reqId === 'string' ? msg.reqId : '';
      const entry = pendingCrReqs.get(reqId);
      if (!entry) return;
      pendingCrReqs.delete(reqId);
      if (entry.timer) clearTimeout(entry.timer);
      if (msg.ok) {
        markProducerOnline();
        entry.resolve((msg.data && typeof msg.data === 'object') ? msg.data : {});
      } else {
        entry.reject(new Error(typeof msg.error === 'string' && msg.error ? msg.error : 'api_error'));
      }
    }

    function syncCatPills() {
      const isCw = cat.section === 'continue_watching';
      const isWl = cat.section === 'watchlist';
      catContinueBtn.classList.toggle('on', isCw);
      catContinueBtn.setAttribute('aria-pressed', String(isCw));
      catWatchlistBtn.classList.toggle('on', isWl);
      catWatchlistBtn.setAttribute('aria-pressed', String(isWl));
      const isBr = cat.section === 'browse';
      catExploreBtn.classList.toggle('on', isBr);
      catExploreBtn.setAttribute('aria-pressed', String(isBr));
      for (const btn of catSortBtns) {
        const on = isBr && btn.dataset.sort === cat.browse.sort;
        btn.classList.toggle('on', on);
        btn.setAttribute('aria-pressed', String(on));
      }
      if (catGenreSel.value !== cat.browse.category) catGenreSel.value = cat.browse.category;
    }

    function renderGenreOptions() {
      const opts = [h('option', { value: '', text: T('rem.cat_genre_all') })];
      for (const g of cat.browse.categories) {
        opts.push(h('option', { value: g.id, text: g.title || g.id }));
      }
      put(catGenreSel, ...opts);
      catGenreSel.value = cat.browse.category;
    }

    async function ensureBrowseCategories() {
      if (cat.browse.categoriesState === 'loading' || cat.browse.categoriesState === 'ok') return;
      cat.browse.categoriesState = 'loading';
      try {
        const data = await sendCrRequest('categories', {});
        if (disposed) return;
        const list = Array.isArray(data.items) ? data.items : [];
        cat.browse.categories = list
          .filter((g) => g && typeof g.id === 'string' && /^[a-z0-9][a-z0-9 -]{0,31}$/.test(g.id))
          .slice(0, 32)
          .map((g) => ({ id: g.id, title: String(g.title || g.id).slice(0, 60) }));
        cat.browse.categoriesState = 'ok';
        renderGenreOptions();
      } catch (_) {
        if (!disposed) cat.browse.categoriesState = 'idle';
      }
    }

    function browseParams(start) {
      const params = { sort: cat.browse.sort, start, n: 24 };
      if (cat.browse.category) params.category = cat.browse.category;
      return params;
    }

    function applyBrowsePage(data) {
      cat.browse.total = Number.isFinite(data.total) ? Math.max(0, Math.trunc(data.total)) : 0;
      cat.browse.hasMore = data.hasMore === true;
      cat.browse.nextStart = cat.browse.hasMore && Number.isFinite(data.nextStart)
        ? clamp(Math.trunc(data.nextStart), 0, 2000)
        : 0;
    }

    async function loadMoreBrowse() {
      if (cat.section !== 'browse' || cat.loading || cat.browse.loadingMore || !cat.browse.hasMore) return;
      const seq = cat.listSeq;
      const start = cat.browse.nextStart;
      cat.browse.loadingMore = true;
      cat.browse.moreError = '';
      renderCatalogList();
      try {
        const data = await sendCrRequest('browse', browseParams(start));
        if (disposed || seq !== cat.listSeq || cat.section !== 'browse') return;
        const seen = new Set(cat.items.map((it) => it.id));
        const fresh = (Array.isArray(data.items) ? data.items : []).filter((it) => it && it.id && !seen.has(it.id));
        cat.items = cat.items.concat(fresh);
        applyBrowsePage(data);
      } catch (err) {
        if (disposed || seq !== cat.listSeq) return;
        cat.browse.moreError = String((err && err.message) || 'api_error');
      } finally {
        if (!disposed && seq === cat.listSeq) {
          cat.browse.loadingMore = false;
          if (!cat.series) renderCatalogList();
        }
      }
    }

    function switchMainTab(tab) {
      cat.activeTab = tab === 'catalog' ? 'catalog' : 'control';
      const isCat = cat.activeTab === 'catalog';
      tabControlBtn.classList.toggle('on', !isCat);
      tabControlBtn.setAttribute('aria-selected', String(!isCat));
      tabCatalogBtn.classList.toggle('on', isCat);
      tabCatalogBtn.setAttribute('aria-selected', String(isCat));
      controlPane.hidden = isCat;
      catalogPane.hidden = !isCat;
      if (isCat && !cat.loadedOnce) {
        cat.loadedOnce = true;
        loadCatalogSection('continue_watching');
      }
    }

    function openCatalogEpisode(item, preferredAudioLocale = '') {
      let url = safeCrWatchUrl(item && item.url);
      const wantLoc = String(preferredAudioLocale || '').trim();
      if (wantLoc && item && Array.isArray(item.versions)) {
        const hit = item.versions.find((v) => v && v.audioLocale === wantLoc && safeCrWatchUrl(v.url));
        if (hit) url = safeCrWatchUrl(hit.url);
      }
      if (!url) return;
      sendCommand('open_episode', { url });
      showNotice('opening_episode', T('rem.cat_opening'));
      switchMainTab('control');
    }

    function buildThumbEl(item, showProg) {
      const src = safeCrThumbUrl(item && item.thumb);
      const wrap = h('div', { class: 'rm-cat-thumb-wrap' });
      if (src) {
        wrap.append(h('img', {
          class: 'rm-cat-thumb',
          src,
          alt: String((item && (item.seriesTitle || item.title)) || ''),
          loading: 'lazy',
          referrerpolicy: 'no-referrer',
        }));
      }
      if (showProg && item && item.durationSec > 0 && item.playheadSec > 0) {
        const pct = clamp((item.playheadSec / item.durationSec) * 100, 0, 100);
        const bar = h('i');
        bar.style.width = `${pct}%`;
        wrap.append(h('div', { class: 'rm-cat-prog' }, bar));
      }
      return wrap;
    }

    function renderCatalogList() {
      catBrowseBar.hidden = Boolean(cat.series);
      catSearchWrap.hidden = Boolean(cat.series);
      catFilterBar.hidden = Boolean(cat.series) || cat.section !== 'browse';
      catListView.hidden = Boolean(cat.series);
      catDetailView.hidden = !cat.series;
      syncCatPills();
      if (cat.series) return;

      if (cat.loading) {
        put(catListView, h('p', { class: 'rm-cat-status', text: T('rem.cat_loading') }));
        return;
      }
      if (cat.error) {
        put(catListView, h('div', { class: 'rm-cat-status is-error' },
          h('p', { class: 'rm-cat-err-txt', text: crErrorMessage(cat.error) }),
          h('button', {
            class: 'rm-cat-retry', type: 'button',
            onclick: () => refreshCatalog(),
          }, ICONS.refresh(), h('span', { text: T('rem.cat_refresh') })),
        ));
        return;
      }
      if (!cat.items.length) {
        const emptyKey = cat.section === 'search' && !cat.query ? 'rem.cat_search_hint' : 'rem.cat_empty';
        put(catListView, h('p', { class: 'rm-cat-status', text: T(emptyKey) }));
        return;
      }

      const cards = cat.items.map((item) => {
        const isCw = cat.section === 'continue_watching';
        const badges = [];
        if (item.seasonNumber > 0 && item.episodeNumber > 0) {
          badges.push(h('span', { class: 'rm-cat-badge', text: `S${item.seasonNumber} · E${item.episodeNumber}` }));
        } else if (item.episodeCount > 0) {
          badges.push(h('span', { class: 'rm-cat-badge', text: `${item.episodeCount} ep` }));
        }
        if (item.audioLocale) {
          badges.push(h('span', { class: 'rm-cat-badge', text: String(item.audioLocale) }));
        }
        const seriesLine = isCw && item.seriesTitle && item.seriesTitle !== item.title
          ? h('span', { class: 'rm-cat-series', text: item.seriesTitle })
          : (!isCw && item.kind === 'episode' && item.seriesTitle && item.seriesTitle !== item.title
            ? h('span', { class: 'rm-cat-series', text: item.seriesTitle })
            : null);
        const titleTxt = isCw
          ? (item.title || item.seriesTitle || '')
          : (item.seriesTitle || item.title || '');
        return h('button', {
          class: 'rm-cat-card', type: 'button',
          onclick: () => {
            if (isCw) openCatalogEpisode(item);
            else openSeriesDetail(item);
          },
        },
        buildThumbEl(item, isCw),
        h('div', { class: 'rm-cat-meta' },
          seriesLine,
          h('span', { class: 'rm-cat-title', text: titleTxt }),
          badges.length ? h('div', { class: 'rm-cat-badges' }, badges) : null,
        ));
      });
      put(catListView, h('div', { class: 'rm-cat-grid' }, cards), cat.section === 'browse' ? buildLoadMoreEl() : null);
    }

    function buildLoadMoreEl() {
      const b = cat.browse;
      if (b.moreError) {
        return h('div', { class: 'rm-cat-more' },
          h('p', { class: 'rm-cat-err-txt', text: crErrorMessage(b.moreError) }),
          h('button', { class: 'rm-cat-retry', type: 'button', onclick: () => loadMoreBrowse() },
            ICONS.refresh(), h('span', { text: T('rem.cat_load_more') })));
      }
      if (!b.hasMore) return null;
      return h('div', { class: 'rm-cat-more' },
        h('button', {
          class: 'rm-cat-more-btn', type: 'button', disabled: b.loadingMore,
          'aria-busy': String(b.loadingMore),
          onclick: () => loadMoreBrowse(),
        }, h('span', { text: b.loadingMore ? T('rem.cat_loading') : T('rem.cat_load_more') })));
    }

    function renderSeriesDetail() {
      const s = cat.series;
      catBrowseBar.hidden = Boolean(s);
      catSearchWrap.hidden = Boolean(s);
      catListView.hidden = Boolean(s);
      catDetailView.hidden = !s;
      if (!s) return;

      const head = h('div', { class: 'rm-cat-detail-head' },
        h('button', {
          class: 'rm-cat-back', type: 'button',
          onclick: () => {
            cat.series = null;
            renderCatalogList();
          },
        }, ICONS.backArrow(), h('span', { text: T('rem.cat_back') })),
        h('h2', { class: 'rm-cat-detail-title', text: s.title }),
      );

      const parts = [head];
      catFilterBar.hidden = true;
      if (s.loadingSeasons) {
        parts.push(h('p', { class: 'rm-cat-status', text: T('rem.cat_loading') }));
        put(catDetailView, ...parts);
        return;
      }
      if (s.error && !s.seasons.length) {
        parts.push(h('p', { class: 'rm-cat-status is-error', text: crErrorMessage(s.error) }));
        put(catDetailView, ...parts);
        return;
      }
      if (s.seasons.length > 0) {
        const seasonRow = h('div', { class: 'rm-cat-seasons' });
        const sel = h('select', {
          class: 'rm-cat-season-sel',
          'aria-label': T('rem.cat_seasons'),
          onchange: () => {
            const nextId = String(sel.value || '');
            if (nextId && cat.series && cat.series.id === s.id) {
              loadSeasonEpisodes(s.id, nextId);
            }
          },
        }, s.seasons.map((se) => {
          const label = se.title || T('rem.cat_season_n', { n: se.seasonNumber || 1 });
          const opt = h('option', { value: se.id, text: se.episodeCount > 0 ? `${label} (${se.episodeCount})` : label });
          if (se.id === s.seasonId) opt.selected = true;
          return opt;
        }));
        seasonRow.append(sel);

        const audioLocales = [];
        const seenLoc = new Set();
        for (const ep of (s.episodes || [])) {
          for (const v of (ep.versions || [])) {
            if (v && v.audioLocale && !seenLoc.has(v.audioLocale)) {
              seenLoc.add(v.audioLocale);
              audioLocales.push(v.audioLocale);
            }
          }
        }
        if (audioLocales.length > 1) {
          if (!s.audioLocale || !seenLoc.has(s.audioLocale)) {
            s.audioLocale = audioLocales.includes('ja-JP') ? 'ja-JP' : audioLocales[0];
          }
          const audioSel = h('select', {
            class: 'rm-cat-audio-sel',
            'aria-label': T('rem.cat_audio'),
            onchange: () => {
              s.audioLocale = String(audioSel.value || '');
            },
          }, audioLocales.map((loc) => {
            const opt = h('option', { value: loc, text: formatLocaleLabel(loc) });
            if (loc === s.audioLocale) opt.selected = true;
            return opt;
          }));
          seasonRow.append(audioSel);
        }
        parts.push(seasonRow);
      }

      if (s.loadingEpisodes) {
        parts.push(h('p', { class: 'rm-cat-status', text: T('rem.cat_loading') }));
      } else if (s.error) {
        parts.push(h('p', { class: 'rm-cat-status is-error', text: crErrorMessage(s.error) }));
      } else if (!s.episodes.length) {
        parts.push(h('p', { class: 'rm-cat-status', text: T('rem.cat_empty') }));
      } else {
        const epCards = s.episodes.map((ep) => {
          const epBadge = ep.episodeNumber > 0 ? T('rem.cat_ep_n', { n: ep.episodeNumber }) : '';
          return h('button', {
            class: 'rm-cat-card', type: 'button',
            onclick: () => openCatalogEpisode(ep, s.audioLocale || ''),
          },
          buildThumbEl(ep, false),
          h('div', { class: 'rm-cat-meta' },
            epBadge ? h('span', { class: 'rm-cat-series', text: epBadge }) : null,
            h('span', { class: 'rm-cat-title', text: ep.title || epBadge }),
            ep.durationSec > 0
              ? h('div', { class: 'rm-cat-badges' }, h('span', { class: 'rm-cat-badge', text: fmtTime(ep.durationSec) }))
              : null,
          ));
        });
        parts.push(h('div', { class: 'rm-cat-ep-list' }, epCards));
      }
      put(catDetailView, ...parts);
    }

    async function loadCatalogSection(section) {
      if (section !== 'search' && cat.searchTimer) {
        clearTimeout(cat.searchTimer);
        cat.searchTimer = null;
      }
      cat.detailSeq += 1;
      cat.series = null;
      cat.section = section;
      cat.error = '';
      cat.browse.loadingMore = false;
      cat.browse.moreError = '';
      if (section === 'browse') {
        cat.browse.hasMore = false;
        cat.browse.nextStart = 0;
        ensureBrowseCategories();
      }
      if (section === 'search' && !cat.query) {
        cat.loading = false;
        cat.items = [];
        renderCatalogList();
        return;
      }
      const seq = ++cat.listSeq;
      cat.loading = true;
      renderCatalogList();
      try {
        const params = section === 'search' ? { q: cat.query } : (section === 'browse' ? browseParams(0) : {});
        const data = await sendCrRequest(section, params);
        if (disposed || seq !== cat.listSeq) return;
        cat.items = Array.isArray(data.items) ? data.items : [];
        if (section === 'browse') applyBrowsePage(data);
        cat.error = '';
      } catch (err) {
        if (disposed || seq !== cat.listSeq) return;
        cat.items = [];
        cat.error = String((err && err.message) || 'api_error');
      } finally {
        if (!disposed && seq === cat.listSeq) {
          cat.loading = false;
          renderCatalogList();
        }
      }
    }

    async function loadSeasonEpisodes(seriesId, seasonId) {
      if (!cat.series || cat.series.id !== seriesId) return;
      const seq = ++cat.detailSeq;
      cat.series.seasonId = seasonId;
      cat.series.loadingEpisodes = true;
      cat.series.episodes = [];
      cat.series.error = '';
      renderSeriesDetail();
      try {
        const data = await sendCrRequest('season_episodes', { seasonId });
        if (disposed || seq !== cat.detailSeq || !cat.series || cat.series.id !== seriesId) return;
        cat.series.episodes = Array.isArray(data.items) ? data.items : [];
        cat.series.error = '';
      } catch (err) {
        if (disposed || seq !== cat.detailSeq || !cat.series || cat.series.id !== seriesId) return;
        cat.series.episodes = [];
        cat.series.error = String((err && err.message) || 'api_error');
      } finally {
        if (!disposed && seq === cat.detailSeq && cat.series && cat.series.id === seriesId) {
          cat.series.loadingEpisodes = false;
          renderSeriesDetail();
        }
      }
    }

    async function openSeriesDetail(item) {
      const seriesId = String((item && (item.seriesId || item.id)) || '').trim();
      if (!seriesId) return;
      if (cat.searchTimer) {
        clearTimeout(cat.searchTimer);
        cat.searchTimer = null;
      }
      const seq = ++cat.detailSeq;
      cat.series = {
        id: seriesId,
        title: String((item && (item.seriesTitle || item.title)) || ''),
        seasons: [],
        seasonId: '',
        episodes: [],
        loadingSeasons: true,
        loadingEpisodes: false,
        error: '',
      };
      renderSeriesDetail();
      try {
        const data = await sendCrRequest('series_seasons', { seriesId });
        if (disposed || seq !== cat.detailSeq || !cat.series || cat.series.id !== seriesId) return;
        const seasons = Array.isArray(data.items) ? data.items : [];
        cat.series.seasons = seasons;
        cat.series.loadingSeasons = false;
        if (seasons.length > 0) {
          loadSeasonEpisodes(seriesId, seasons[0].id);
        } else {
          renderSeriesDetail();
        }
      } catch (err) {
        if (disposed || seq !== cat.detailSeq || !cat.series || cat.series.id !== seriesId) return;
        cat.series.loadingSeasons = false;
        cat.series.error = String((err && err.message) || 'api_error');
        renderSeriesDetail();
      }
    }

    function refreshCatalog() {
      if (cat.series) {
        if (cat.series.seasonId) loadSeasonEpisodes(cat.series.id, cat.series.seasonId);
        else openSeriesDetail({ id: cat.series.id, title: cat.series.title });
        return;
      }
      loadCatalogSection(cat.section);
    }

    // ---------- WebSocket & Comandos ----------
    function sendRaw(obj) {
      if (!ws || ws.readyState !== WebSocket.OPEN) return false;
      try {
        ws.send(JSON.stringify(obj));
        return true;
      } catch {
        return false;
      }
    }

    function applyOptimistic(action, value) {
      const now = performance.now();
      const cur = currentDisplayTime();
      if (action === 'play') {
        state.currentTime = cur;
        state.syncAt = now;
        state.playing = true;
      } else if (action === 'pause') {
        state.currentTime = cur;
        state.syncAt = now;
        state.playing = false;
      } else if (action === 'toggle') {
        state.currentTime = cur;
        state.syncAt = now;
        state.playing = !state.playing;
      } else if (action === 'seek') {
        const target = clamp(Number(value), 0, state.duration > 0 ? state.duration : Math.max(0, Number(value) || 0));
        state.currentTime = target;
        state.syncAt = now;
      } else if (action === 'seek_relative') {
        const delta = Number(value) || 0;
        const target = state.duration > 0 ? clamp(cur + delta, 0, state.duration) : Math.max(0, cur + delta);
        state.currentTime = target;
        state.syncAt = now;
      } else if (action === 'set_rate') {
        state.currentTime = cur;
        state.syncAt = now;
        state.playbackRate = clamp(Number(value) || 1, 0.25, 4);
      } else if (action === 'set_volume') {
        state.volume = clamp(Number(value), 0, 1);
        state.muted = state.volume <= 0;
      } else if (action === 'toggle_mute') {
        state.muted = !state.muted;
      }
      renderMeta();
      paintProgress(currentDisplayTime(), state.duration);
      renderSubtitleStage(false);
    }

    // Só estas voltam confirmadas em `lastCommandSeq`; esperar pelas outras congelava o progresso.
    const VIDEO_ACTIONS = new Set(['play', 'pause', 'toggle', 'seek', 'seek_relative', 'set_rate',
      'set_volume', 'toggle_mute', 'skip_intro', 'next_episode']);

    function sendCommand(action, value, opts = {}) {
      if (!supportsCap(producerInfo, 'actions', action)) return;
      if (!opts.fromStudy && (action === 'play' || action === 'pause' || action === 'toggle')) {
        pausedByStudy = false;
      }
      if (!opts.fromShadow && (action === 'play' || action === 'toggle')) {
        shadowPausedCueId = null;
        shadowNotice = false;
      }
      seq += 1;
      if (VIDEO_ACTIONS.has(action)) {
        lastSentSeq = seq;
        lastSentAt = performance.now();
      }
      applyOptimistic(action, value);
      sendRaw({ type: 'command', seq, action, value });
    }

    function clearHeartbeat() {
      if (heartbeatTimer) { clearInterval(heartbeatTimer); heartbeatTimer = null; }
      if (pongTimer) { clearTimeout(pongTimer); pongTimer = null; }
    }

    function startHeartbeat() {
      clearHeartbeat();
      heartbeatTimer = setInterval(() => {
        if (!ws || ws.readyState !== WebSocket.OPEN) return;
        sendRaw({ type: 'ping', ts: Date.now() });
        if (pongTimer) clearTimeout(pongTimer);
        pongTimer = setTimeout(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            try { ws.close(); } catch { /* ignora */ }
          }
        }, PONG_TIMEOUT_MS);
      }, HEARTBEAT_MS);
    }

    function handleStateSync(msg) {
      markProducerOnline();

      const incomingSeq = Number.isFinite(Number(msg.lastCommandSeq)) ? Number(msg.lastCommandSeq) : 0;
      const now = performance.now();
      const canAcceptTime = !dragging && (
        lastSentSeq === 0
        || incomingSeq >= lastSentSeq
        || (now - lastSentAt) > SYNC_GUARD_MS
      );

      state.duration = Math.max(0, Number(msg.duration) || 0);
      state.title = typeof msg.title === 'string' ? msg.title : '';
      state.episodeUrl = typeof msg.episodeUrl === 'string' ? msg.episodeUrl : '';
      state.hasSkipButton = Boolean(msg.hasSkipButton);
      state.hasNextEpisode = Boolean(msg.hasNextEpisode);
      state.lastCommandSeq = incomingSeq;

      if (canAcceptTime) {
        if (incomingSeq >= lastSentSeq) lastSentSeq = 0;
        const nextPlaying = Boolean(msg.playing);
        const nextRate = clamp(Number(msg.playbackRate) || 1, 0.25, 4);
        const nextTime = Math.max(0, Number(msg.currentTime) || 0);
        if (studyCtx && nextPlaying && incomingSeq >= lastSentSeq) {
          pausedByStudy = false;
        }
        const jitterGuard = (
          state.playing
          && nextPlaying
          && state.syncAt > 0
          && lastSentSeq === 0
          && Math.abs(nextRate - state.playbackRate) < 0.01
        );
        const prevDisp = jitterGuard ? currentDisplayTime() : nextTime;
        const diff = nextTime - prevDisp;
        state.playing = nextPlaying;
        state.playbackRate = nextRate;
        state.volume = clamp(Number(msg.volume), 0, 1);
        state.muted = Boolean(msg.muted);
        if (!jitterGuard || diff >= 0 || diff <= -0.6) {
          state.currentTime = nextTime;
          state.syncAt = now;
        }
      }

      const epIdNow = extractCrEpisodeIdFromUrl(state.episodeUrl);
      if (epIdNow && epIdNow !== ext.audioEpId) {
        refreshEpisodeAudioVersions(epIdNow);
      }

      renderMeta();
      paintProgress(currentDisplayTime(), state.duration);
      renderSubtitleStage(false);
    }

    function clearHudTimer() {
      if (rtc.hudTimer) { clearTimeout(rtc.hudTimer); rtc.hudTimer = null; }
    }

    function setHudHidden(hidden) {
      rtc.hudHidden = Boolean(hidden);
      stageEl.classList.toggle('hud-hidden', rtc.hudHidden);
    }

    function scheduleHudHide() {
      clearHudTimer();
      if (!rtc.streaming || !rtc.joined || studyCtx !== null || rtc.helpOpen || disposed) return;
      rtc.hudTimer = setTimeout(() => {
        rtc.hudTimer = null;
        if (rtc.streaming && rtc.joined && studyCtx === null && !rtc.helpOpen && !disposed) {
          setHudHidden(true);
        }
      }, HUD_IDLE_MS);
    }

    function revealHud(keepOpen = false) {
      setHudHidden(false);
      if (keepOpen) clearHudTimer();
      else scheduleHudHide();
    }

    function syncVideoUi() {
      const showWatchBtn = rtc.streaming;
      watchBtn.hidden = !showWatchBtn;
      watchBtn.classList.toggle('on', rtc.joined);
      watchBtn.setAttribute('aria-pressed', String(rtc.joined));
      watchBtnLabel.textContent = T(rtc.joined ? 'rem.stream_stop' : 'rem.stream_watch');
      watchBtn.replaceChildren(rtc.joined ? watchBtnIcoOff : watchBtnIcoOn, watchBtnLabel);

      const inVideo = rtc.streaming && rtc.joined;
      stageEl.classList.toggle('is-video', inVideo);
      videoWrapEl.hidden = !inVideo;
      streamHudTop.hidden = !inVideo;
      streamBar.hidden = !inVideo;
      stageEl.classList.toggle('rm-fit-cover', rtc.fitMode === 'cover');
      fitBtn.classList.toggle('on', rtc.fitMode === 'cover');
      fitBtn.setAttribute('aria-pressed', String(rtc.fitMode === 'cover'));
      fitBtnLabel.textContent = T(rtc.fitMode === 'cover' ? 'rem.stream_fit_cover' : 'rem.stream_fit_contain');
      videoOffsetValEl.textContent = `${rtc.videoOffsetMs > 0 ? '+' : ''}${rtc.videoOffsetMs}ms`;
      const telParts = [];
      if (rtc.width > 0 && rtc.height > 0) telParts.push(`${rtc.width}×${rtc.height}`);
      if (rtc.fps > 0) telParts.push(`${rtc.fps}fps`);
      telemetryEl.textContent = telParts.length ? telParts.join(' · ') : '—';
      if (!inVideo) {
        clearHudTimer();
        setHudHidden(false);
        rtc.helpOpen = false;
        streamPopEl.hidden = true;
        helpBtn.setAttribute('aria-expanded', 'false');
      }
      const showStatus = inVideo && (!rtc.connected || rtc.reconnecting);
      videoStatusEl.hidden = !showStatus;
      videoStatusEl.textContent = T(rtc.reconnecting ? 'rem.stream_reconnecting' : 'rem.stream_connecting');
      unmuteBtn.hidden = !(inVideo && rtc.needsUnmuteTap);

      pcAudioBtn.classList.toggle('on', rtc.pcAudioMuted);
      pcAudioBtn.setAttribute('aria-pressed', String(rtc.pcAudioMuted));
      pcAudioLabel.textContent = T(rtc.pcAudioMuted ? 'rem.stream_pc_audio_on' : 'rem.stream_pc_audio');

      localMuteBtn.replaceChildren(rtc.localMuted || rtc.localVolume <= 0 ? localMuteIcoOff : localMuteIcoOn);
      if (document.activeElement !== localVolRange) {
        localVolRange.value = String(rtc.localMuted ? 0 : rtc.localVolume);
      }

      for (const qb of qualButtons) {
        const on = qb.dataset.quality === rtc.quality;
        qb.classList.toggle('on', on);
        qb.setAttribute('aria-pressed', String(on));
      }

      const isFs = (document.fullscreenElement === stageEl) || rtc.pseudoFs;
      stageEl.classList.toggle('is-fullscreen', isFs);
      document.body.classList.toggle('rm-fs-lock', rtc.pseudoFs);
      fsBtn.replaceChildren(isFs ? fsExitIco : fsEnterIco);
      stageFsBtn.replaceChildren(isFs ? stageFsExitIco : stageFsEnterIco);
      stageFsBtn.classList.toggle('on', isFs);
      stageFsBtn.setAttribute('aria-pressed', String(isFs));
      const fsLabel = T(isFs ? 'rem.stream_exit_fullscreen' : 'rem.stream_fullscreen');
      fsBtn.setAttribute('aria-label', fsLabel);
      fsBtn.title = fsLabel;
      stageFsBtn.setAttribute('aria-label', fsLabel);
      stageFsBtn.title = fsLabel;
    }

    function lockLandscape() {
      try {
        if (screen.orientation && typeof screen.orientation.lock === 'function') {
          screen.orientation.lock('landscape').catch(() => {});
        }
      } catch { /* ignora */ }
    }

    function unlockOrientation() {
      try {
        if (screen.orientation && typeof screen.orientation.unlock === 'function') {
          screen.orientation.unlock();
        }
      } catch { /* ignora */ }
    }

    function toggleFullscreen() {
      const nativeFs = document.fullscreenElement === stageEl;
      if (nativeFs || rtc.pseudoFs) {
        rtc.pseudoFs = false;
        unlockOrientation();
        if (nativeFs && document.exitFullscreen) {
          document.exitFullscreen().catch(() => {});
        }
        syncVideoUi();
        return;
      }
      if (typeof stageEl.requestFullscreen === 'function') {
        stageEl.requestFullscreen().then(() => {
          lockLandscape();
          syncVideoUi();
          revealHud(false);
        }).catch(() => {
          rtc.pseudoFs = true;
          lockLandscape();
          syncVideoUi();
          revealHud(false);
        });
      } else {
        rtc.pseudoFs = true;
        lockLandscape();
        syncVideoUi();
        revealHud(false);
      }
    }

    viewScope.on(document, 'fullscreenchange', () => {
      if (document.fullscreenElement === stageEl) {
        rtc.pseudoFs = false;
      } else if (!rtc.pseudoFs) {
        unlockOrientation();
      }
      syncVideoUi();
      if (rtc.streaming && rtc.joined) revealHud(rtc.helpOpen);
    });

    function sendRtcControl(action, value) {
      if (!rtc.streaming) return;
      if (action === 'set_pc_audio') rtc.pcAudioMuted = Boolean(value);
      sendRaw({ type: 'rtc_control', action, value });
      syncVideoUi();
    }

    function tryPlayVideo() {
      videoEl.volume = rtc.localVolume;
      videoEl.muted = rtc.localMuted;
      const p = videoEl.play();
      if (p && typeof p.catch === 'function') {
        p.catch(() => {
          videoEl.muted = true;
          rtc.localMuted = true;
          rtc.needsUnmuteTap = true;
          videoEl.play().catch(() => {});
          syncVideoUi();
        });
      }
    }

    function stopRtcWatchdog() {
      if (rtc.watchdogTimer) { clearInterval(rtc.watchdogTimer); rtc.watchdogTimer = null; }
      rtc.lastFrames = -1;
      rtc.lastFrameAt = 0;
      rtc.disconnectedSince = 0;
    }

    function triggerRtcReconnect() {
      if (!rtc.streaming || rtc.userLeft || disposed || !state.connected) return;
      const now = performance.now();
      if (rtc.retryTimer || (now - rtc.lastReconnectAt) < rtc.retryBackoff) return;
      rtc.lastReconnectAt = now;
      rtc.reconnecting = true;
      const delay = rtc.retryBackoff;
      rtc.retryBackoff = Math.min(10000, rtc.retryBackoff * 2);
      syncVideoUi();
      rtc.retryTimer = setTimeout(() => {
        rtc.retryTimer = null;
        if (rtc.streaming && !rtc.userLeft && !disposed && state.connected) {
          closePeerConnection(false);
          joinStream();
        }
      }, delay);
    }

    async function checkRtcHealth(fromWake = false) {
      const pc = rtc.pc;
      if (!pc || !rtc.streaming || !rtc.joined || disposed) return;
      const now = performance.now();
      if (pc.connectionState === 'failed') {
        triggerRtcReconnect();
        return;
      }
      if (pc.connectionState === 'disconnected') {
        if (!rtc.disconnectedSince) rtc.disconnectedSince = now;
        if (fromWake || (now - rtc.disconnectedSince) > DISCONNECT_STALL_MS) {
          triggerRtcReconnect();
        }
        return;
      }
      rtc.disconnectedSince = 0;
      if (typeof pc.getStats !== 'function') return;
      try {
        const stats = await pc.getStats();
        if (rtc.pc !== pc || disposed) return;
        let frames = 0;
        let sawVideo = false;
        stats.forEach((rep) => {
          if (rep.type === 'inbound-rtp' && (rep.kind === 'video' || rep.mediaType === 'video')) {
            sawVideo = true;
            frames += Number(rep.framesDecoded) || 0;
          }
        });
        if (!sawVideo) return;
        if (frames > rtc.lastFrames) {
          rtc.lastFrames = frames;
          rtc.lastFrameAt = now;
          rtc.reconnecting = false;
          rtc.retryBackoff = 1500;
          syncVideoUi();
        } else if (state.playing && rtc.lastFrameAt > 0 && (now - rtc.lastFrameAt) > FRAME_STALL_MS) {
          triggerRtcReconnect();
        } else if (rtc.lastFrameAt === 0) {
          rtc.lastFrames = frames;
          rtc.lastFrameAt = now;
        }
      } catch { /* ignora falha pontual de stats */ }
    }

    function startRtcWatchdog() {
      stopRtcWatchdog();
      rtc.watchdogTimer = setInterval(() => {
        if (document.visibilityState === 'visible') checkRtcHealth(false);
      }, WATCHDOG_INTERVAL_MS);
    }

    function closePeerConnection(sendLeave) {
      stopRtcWatchdog();
      if (rtc.retryTimer) { clearTimeout(rtc.retryTimer); rtc.retryTimer = null; }
      const wasJoined = rtc.joined;
      rtc.joined = false;
      rtc.connected = false;
      rtc.reconnecting = false;
      rtc.remoteDescSet = false;
      rtc.pendingIce = [];
      rtc.needsUnmuteTap = false;
      rtc.pseudoFs = false;
      if (rtc.pc) {
        const oldPc = rtc.pc;
        rtc.pc = null;
        try { oldPc.close(); } catch { /* ignora */ }
      }
      if (videoEl.srcObject) {
        try {
          const tracks = videoEl.srcObject.getTracks ? videoEl.srcObject.getTracks() : [];
          for (const tr of tracks) tr.stop();
        } catch { /* ignora */ }
        videoEl.srcObject = null;
      }
      unlockOrientation();
      if (document.fullscreenElement === stageEl && document.exitFullscreen) {
        document.exitFullscreen().catch(() => {});
      }
      if (sendLeave && wasJoined) {
        sendRaw({ type: 'rtc_leave', controllerId: rtc.controllerId });
      }
      syncVideoUi();
    }

    function ensurePeerConnection() {
      if (rtc.pc) return rtc.pc;
      if (typeof RTCPeerConnection !== 'function') return null;
      const pc = new RTCPeerConnection({ iceServers: [] });

      pc.addEventListener('track', (ev) => {
        if (rtc.pc !== pc) return;
        try {
          if (ev.receiver && 'playoutDelayHint' in ev.receiver) {
            ev.receiver.playoutDelayHint = 0.05;
          }
        } catch { /* ignora se não suportado */ }
        const stream = (ev.streams && ev.streams[0]) || new MediaStream([ev.track]);
        if (videoEl.srcObject !== stream) {
          videoEl.srcObject = stream;
          tryPlayVideo();
        }
        rtc.connected = true;
        rtc.reconnecting = false;
        syncVideoUi();
      });

      pc.addEventListener('icecandidate', (ev) => {
        if (rtc.pc !== pc) return;
        sendRaw({
          type: 'rtc_ice',
          controllerId: rtc.controllerId,
          candidate: ev.candidate ? ev.candidate.toJSON() : null,
        });
      });

      pc.addEventListener('connectionstatechange', () => {
        if (rtc.pc !== pc) return;
        if (pc.connectionState === 'connected') {
          rtc.connected = true;
          rtc.reconnecting = false;
          rtc.retryBackoff = 1500;
          rtc.disconnectedSince = 0;
          syncVideoUi();
        } else if (pc.connectionState === 'failed' || pc.connectionState === 'disconnected') {
          rtc.connected = false;
          syncVideoUi();
          if (pc.connectionState === 'failed') triggerRtcReconnect();
        }
      });

      rtc.pc = pc;
      return pc;
    }

    function joinStream() {
      if (!rtc.streaming || !state.connected || disposed) return;
      if (typeof RTCPeerConnection !== 'function') return;
      rtc.joined = true;
      rtc.connected = false;
      rtc.remoteDescSet = false;
      rtc.pendingIce = [];
      ensurePeerConnection();
      startRtcWatchdog();
      sendRaw({ type: 'rtc_join', controllerId: rtc.controllerId });
      syncVideoUi();
      revealHud(rtc.helpOpen);
    }

    function handleWelcome(msg) {
      if (typeof msg.controllerId === 'string') rtc.controllerId = msg.controllerId;
      if (msg.producerConnected === true) markProducerOnline();
      applyCapabilities(msg.producer);
      const meta = (msg.streamMeta && typeof msg.streamMeta === 'object') ? msg.streamMeta : {};
      rtc.streaming = Boolean(msg.streaming);
      rtc.width = Number(meta.width) || 0;
      rtc.height = Number(meta.height) || 0;
      rtc.fps = Number(meta.fps) || 0;
      rtc.pcAudioMuted = Boolean(meta.pcAudioMuted);
      rtc.reason = typeof meta.reason === 'string' ? meta.reason : '';
      if (rtc.streaming && !rtc.userLeft) joinStream();
      else syncVideoUi();
    }

    function handleRtcState(msg) {
      const wasStreaming = rtc.streaming;
      rtc.streaming = Boolean(msg.streaming);
      rtc.width = Number(msg.width) || 0;
      rtc.height = Number(msg.height) || 0;
      rtc.fps = Number(msg.fps) || 0;
      rtc.pcAudioMuted = Boolean(msg.pcAudioMuted);
      rtc.reason = typeof msg.reason === 'string' ? msg.reason : '';
      if (rtc.streaming && rtc.width > 0) {
        rtc.quality = rtc.width >= 1900 ? '1080p' : (rtc.width <= 900 ? '480p' : '720p');
      }
      if (!rtc.streaming) {
        rtc.userLeft = false;
        closePeerConnection(false);
      } else if (!wasStreaming && !rtc.userLeft) {
        joinStream();
      } else {
        syncVideoUi();
      }
    }

    async function handleRtcOffer(msg) {
      if (!rtc.streaming || typeof msg.sdp !== 'string' || !msg.sdp) return;
      const pc = ensurePeerConnection();
      if (!pc) return;
      try {
        await pc.setRemoteDescription({ type: 'offer', sdp: msg.sdp });
        rtc.remoteDescSet = true;
        const buffered = rtc.pendingIce.splice(0);
        for (const cand of buffered) {
          try { await pc.addIceCandidate(cand); } catch { /* ignora candidato antigo */ }
        }
        const answer = await pc.createAnswer();
        await pc.setLocalDescription(answer);
        if (rtc.pc === pc && answer.sdp) {
          sendRaw({ type: 'rtc_answer', controllerId: rtc.controllerId, sdp: answer.sdp });
        }
      } catch {
        closePeerConnection(false);
      }
    }

    async function handleRtcIce(msg) {
      const pc = rtc.pc;
      if (!pc) return;
      const cand = msg.candidate;
      if (cand === null) {
        try { await pc.addIceCandidate(null); } catch { /* ignora */ }
        return;
      }
      if (!cand || typeof cand !== 'object') return;
      if (!rtc.remoteDescSet) {
        if (rtc.pendingIce.length < 200) rtc.pendingIce.push(cand);
        return;
      }
      try { await pc.addIceCandidate(cand); } catch { /* ignora */ }
    }

    function handleMessage(ev) {
      let msg = null;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (!msg || typeof msg !== 'object') return;
      if (msg.type === 'pong') {
        if (pongTimer) { clearTimeout(pongTimer); pongTimer = null; }
        return;
      }
      if (msg.type === 'welcome') {
        handleWelcome(msg);
        return;
      }
      if (msg.type === 'rtc_state') {
        handleRtcState(msg);
        return;
      }
      if (msg.type === 'rtc_offer') {
        handleRtcOffer(msg);
        return;
      }
      if (msg.type === 'rtc_ice') {
        handleRtcIce(msg);
        return;
      }
      if (msg.type === 'cr_response') {
        handleCrResponse(msg);
        return;
      }
      if (msg.type === 'producer_capabilities') {
        applyCapabilities(msg);
        return;
      }
      if (msg.type === 'ext_state') {
        handleExtState(msg);
        return;
      }
      if (msg.type === 'state_sync') {
        handleStateSync(msg);
        return;
      }
      if (msg.type === 'cues_sync') {
        handleCuesSync(msg);
        return;
      }
      if (msg.type === 'subtitle_state') {
        handleSubtitleState(msg);
        return;
      }
      if (msg.type === 'notice') {
        const code = String(msg.code || '');
        if (code === 'invalid_command' && msg.seq === lastSentSeq) lastSentSeq = 0;
        if (code === 'producer_offline' || code === 'producer_disconnected') {
          state.hasProducer = false;
          state.playing = false;
          state.hasSkipButton = false;
          rejectAllCrReqs('producer_offline');
          rtc.streaming = false;
          rtc.userLeft = false;
          closePeerConnection(false);
          if (typeof setRemoteActive === 'function') setRemoteActive(false);
          if (state.connected) setStatus('waiting', 'rem.status_waiting');
          ext.keepalive = false;
          ext.tracks = [];
          ext.audioEpId = '';
          ext.audioVersions = [];
          ext.audioLocale = '';
          ext.cacheHit = false;
          ext.lastError = null;
          applyCapabilities(null);
          renderMeta();
          clearSubtitleState();
        }
        showNotice(code, msg.message);
      }
    }

    function scheduleReconnect() {
      if (disposed || reconnectTimer) return;
      setStatus('reconnecting', 'rem.status_reconnecting');
      const delay = reconnectDelay;
      reconnectDelay = Math.min(8000, reconnectDelay * 2);
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        connect();
      }, delay);
    }

    function connect() {
      if (disposed) return;
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const wsUrl = `${proto}//${location.host}/ws/remote?role=controller`;
      setStatus(reconnectDelay > 1000 ? 'reconnecting' : 'connecting',
        reconnectDelay > 1000 ? 'rem.status_reconnecting' : 'rem.status_connecting');
      try {
        ws = new WebSocket(wsUrl);
      } catch {
        setStatus('offline', 'rem.status_offline');
        scheduleReconnect();
        return;
      }

      ws.addEventListener('open', () => {
        if (disposed) { try { ws.close(); } catch { /* ignora */ } return; }
        state.connected = true;
        reconnectDelay = 1000;
        setStatus(state.hasProducer ? 'connected' : 'waiting',
          state.hasProducer ? 'rem.status_connected' : 'rem.status_waiting');
        startHeartbeat();
      });

      ws.addEventListener('message', handleMessage);

      ws.addEventListener('close', () => {
        state.connected = false;
        rejectAllCrReqs('producer_offline');
        clearHeartbeat();
        closePeerConnection(false);
        ws = null;
        if (!disposed) scheduleReconnect();
      });

      ws.addEventListener('error', () => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          try { ws.close(); } catch { /* ignora */ }
        }
      });
    }

    // ---------- Drag nas barras de progresso (anti-elástico) ----------
    function bindSlider(sliderEl, trackEl) {
      const fromPtr = (clientX) => {
        const rect = trackEl.getBoundingClientRect();
        if (rect.width <= 0 || state.duration <= 0) return 0;
        return clamp((clientX - rect.left) / rect.width, 0, 1) * state.duration;
      };
      sliderEl.addEventListener('pointerdown', (e) => {
        e.stopPropagation();
        if (state.duration <= 0) return;
        dragging = true;
        sliderEl.classList.add('dragging');
        try { sliderEl.setPointerCapture(e.pointerId); } catch { /* ignora */ }
        dragTime = fromPtr(e.clientX);
        paintProgress(dragTime, state.duration);
        revealHud();
      });
      sliderEl.addEventListener('pointermove', (e) => {
        if (!dragging) return;
        dragTime = fromPtr(e.clientX);
        paintProgress(dragTime, state.duration);
      });
      const finish = (e) => {
        if (!dragging) return;
        if (typeof e.clientX === 'number') dragTime = fromPtr(e.clientX);
        const target = dragTime;
        dragging = false;
        sliderEl.classList.remove('dragging');
        try { sliderEl.releasePointerCapture(e.pointerId); } catch { /* ignora */ }
        sendCommand('seek', Math.round(target * 100) / 100);
      };
      sliderEl.addEventListener('pointerup', finish);
      sliderEl.addEventListener('pointercancel', finish);
      sliderEl.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowLeft') { e.preventDefault(); sendCommand('seek_relative', -5); }
        else if (e.key === 'ArrowRight') { e.preventDefault(); sendCommand('seek_relative', 5); }
      });
    }
    bindSlider(progSlider, progTrack);
    bindSlider(fsProgSlider, fsProgTrack);

    // ---------- Volume com throttle ----------
    function flushVolume(forceVal) {
      const val = forceVal !== undefined ? forceVal : pendingVol;
      pendingVol = null;
      if (val === null || val === undefined) return;
      lastVolSentAt = performance.now();
      sendCommand('set_volume', Math.round(clamp(val, 0, 1) * 100) / 100);
    }

    volRange.addEventListener('input', () => {
      const v = clamp(Number(volRange.value), 0, 1);
      state.volume = v;
      state.muted = v <= 0;
      volPct.textContent = `${Math.round(v * 100)}%`;
      muteBtn.replaceChildren(v <= 0 ? volIconOff : volIconOn);
      pendingVol = v;
      const elapsed = performance.now() - lastVolSentAt;
      if (elapsed >= VOL_THROTTLE_MS) {
        if (volTimer) { clearTimeout(volTimer); volTimer = null; }
        flushVolume(v);
      } else if (!volTimer) {
        volTimer = setTimeout(() => {
          volTimer = null;
          flushVolume();
        }, VOL_THROTTLE_MS - elapsed);
      }
    });

    volRange.addEventListener('change', () => {
      if (volTimer) { clearTimeout(volTimer); volTimer = null; }
      flushVolume(clamp(Number(volRange.value), 0, 1));
    });

    function checkShadowing(curTime) {
      if (!shadowing || !state.playing || dragging || !sub.cues.length) return;
      const subTime = curTime + (Number(sub.offset) || 0);
      const idx = cueAt(sub.cues, subTime);
      if (idx >= 0) {
        const cue = sub.cues[idx];
        if (cue.id !== shadowPausedCueId && subTime < cue.end - 0.2) {
          shadowArmedCue = cue;
        }
      }
      if (shadowArmedCue && subTime >= shadowArmedCue.end - 0.05 && shadowPausedCueId !== shadowArmedCue.id) {
        shadowPausedCueId = shadowArmedCue.id;
        shadowArmedCue = null;
        shadowNotice = true;
        sendCommand('pause', null, { fromShadow: true });
        renderSubtitleStage(true);
      }
    }

    // ---------- Interpolação suave (60fps) ----------
    function tick() {
      if (disposed || !card.isConnected) return;
      if (!dragging && state.playing) {
        const cur = currentDisplayTime();
        paintProgress(cur, state.duration);
        renderSubtitleStage(false);
        checkShadowing(cur);
      }
      rafId = requestAnimationFrame(tick);
    }

    // ---------- Limpeza no unmount / troca de rota ----------
    viewScope.onAbort(() => {
      disposed = true;
      pausedByStudy = false;
      studyCtx = null;
      shadowArmedCue = null;
      shadowPausedCueId = null;
      shadowNotice = false;
      studyScrim.hidden = true;
      if (window.AiyoriTTS) window.AiyoriTTS.stop();
      clearHeartbeat();
      if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
      if (cat.searchTimer) { clearTimeout(cat.searchTimer); cat.searchTimer = null; }
      rejectAllCrReqs('producer_offline');
      if (volTimer) { clearTimeout(volTimer); volTimer = null; }
      if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
      if (rtc.tapTimer) { clearTimeout(rtc.tapTimer); rtc.tapTimer = null; }
      if (rtc.flashTimer) { clearTimeout(rtc.flashTimer); rtc.flashTimer = null; }
      clearHudTimer();
      closePeerConnection(true);
      document.body.classList.remove('rm-fs-lock');
      if (ws) {
        const sock = ws;
        ws = null;
        try { sock.close(1000); } catch { /* ignora */ }
      }
      releaseWakeLock();
    });

    api('/api/vocab')
      .then((d) => {
        if (disposed) return;
        syncVocabMap(d && d.items);
        renderSubtitleStage(true);
      })
      .catch(() => { /* offline ou sem itens */ });

    renderMeta();
    renderSubtitleStage(true);
    paintProgress(0, 0);
    connect();
    rafId = requestAnimationFrame(tick);
  }

  window.AiyoriRemote = { view: viewRemote, supportsCap, compatNotices };
})();
