/* Aiyori Hub — Player de Estudo: auxílio (tradução) em cima + original clicável embaixo. */
'use strict';

(() => {
  const T = (key, params) => window.t(key, params);
  const $ = (id) => document.getElementById(id);
  // cues = linha original; aux = trilha de tradução independente (embutida/pronta/upload), com tempos próprios
  const S = { file: null, info: null, cues: [], cur: -1, aux: [], acur: -1, auxInfo: null, track: '', mediaId: null,
    student: true, invert: true, display: 'dual', forcePlay: false, swallow: false, saveTimer: 0, openReq: 0, skipped: new Set(), skipTo: 0, onMeta: null,
    wantPlay: true, idleTimer: 0, prepTimer: 0, prepReq: 0, audio: null, src: 'en', target: 'pt-BR', title: '', cueReq: 0,
    vocabMap: new Map(), preprepared: false, shadowing: false, shadowDelay: 'auto', shadowTimer: 0, shadowWaitCue: -1 };
  const sourceLabel = (src) => (['embedded', 'external', 'upload', 'ai'].includes(src) ? T(`cc.${src}`) : '');
  const LS_VOL = 'aiyori-hub-volume';
  const ISO = { jpn: 'ja', eng: 'en', por: 'pt', spa: 'es', fre: 'fr', fra: 'fr', ger: 'de', deu: 'de', ita: 'it', kor: 'ko', chi: 'zh', zho: 'zh', rus: 'ru' };

  const { api, h, toast, title } = window.AiyoriHub;
  const look = window.AiyoriLook;
  const bar = window.AiyoriBar;
  const menu = window.AiyoriMenu;
  const prefs = window.AiyoriPrefs;
  const v = () => $('pl-video');
  // tempo na legenda = tempo do vídeo − sincronia (positiva atrasa a legenda)
  const cueTime = () => v().currentTime - look.offset();
  const videoTime = (t) => Math.max(0, t + look.offset());

  function syncVocabMap(items) {
    S.vocabMap = new Map();
    for (const it of (items || [])) {
      const k = String(it.termo || '').trim().toLowerCase();
      if (!k) continue;
      const days = Number((it.srs && it.srs.interval_days) || 0);
      const lvl = days >= 14 ? 'mastered' : 'learning';
      if (S.vocabMap.get(k) !== 'mastered') S.vocabMap.set(k, lvl);
    }
  }

  function clearShadowTimer() {
    if (S.shadowTimer) { clearTimeout(S.shadowTimer); S.shadowTimer = 0; }
    updateShadowBadge(false);
  }

  function updateShadowBadge(waiting = false) {
    const el = $('pl-shadow');
    if (!el) return;
    el.hidden = !S.shadowing;
    el.classList.toggle('waiting', !!waiting);
    el.textContent = !S.shadowing ? '' : (waiting ? T('sh.repeat_now') : T('sh.active'));
  }

  function toggleShadowing() {
    S.shadowing = !S.shadowing;
    S.shadowWaitCue = -1;
    if (!S.shadowing) clearShadowTimer();
    else updateShadowBadge(false);
    toast(S.shadowing ? T('sh.enabled_toast') : T('sh.disabled_toast'));
    if (ccOpen()) renderCc();
  }

  // ---------- abrir / fechar ----------
  async function open(fileId) {
    const req = ++S.openReq;
    S.file = fileId; S.info = null; S.cues = []; S.cur = -1; S.audio = null;
    S.aux = []; S.acur = -1; S.auxInfo = null; S.track = ''; S.mediaId = null; S.skipped = new Set();
    S.preprepared = false; S.shadowWaitCue = -1; clearShadowTimer();
    api('/api/vocab').then((d) => { if (req === S.openReq) { syncVocabMap(d.items); renderCue(); } }).catch(() => {});
    look.bindFile(fileId); updateCcButton();
    $('player').hidden = false;
    document.body.style.overflow = 'hidden';
    $('pl-title').textContent = ''; $('pl-ep').textContent = ''; $('pl-sub').textContent = '';
    bar.destroy(); $('pl-skip').hidden = true; syncEpisodeButtons(); renderCue(); note(''); wake();
    loadingText(T('p.reading'));
    await prefs.load();
    if (req !== S.openReq) return;
    S.wantPlay = S.forcePlay || prefs.get().auto_play; S.forcePlay = false; applyPrefs();
    try {
      const info = await api(`/api/files/${fileId}`);
      if (req !== S.openReq) return;
      S.info = info;
    } catch (e) { if (req === S.openReq) { loadingText(null); note(e.message); } return; }
    const f = S.info.file;
    S.title = S.info.media ? title(S.info.media) : (f.title || f.name);
    S.mediaId = f.media_id || null;
    S.target = S.info.target || 'pt-BR';
    $('pl-title').textContent = S.title;
    $('pl-ep').textContent = f.episode != null ? T('p.episode', { n: f.episode }) : f.name;
    episodeTitle(req, f);
    S.audio = preferredAudio();
    bar.setChapters(S.info.chapters, S.info.duration);
    syncEpisodeButtons(); menu.refresh();
    await startVideo(f.position > 5 && (!f.duration || f.position / f.duration < 0.95) ? f.position : 0);
    if (req !== S.openReq) return;
    const def = S.info.subtitles.find((s) => s.text && s.key === S.info.original)
      || S.info.subtitles.find((s) => s.text && s.default) || S.info.subtitles.find((s) => s.text);
    if (def) loadCues(def.key);
    else note(T('p.no_text_sub'));
  }

  /** Título do episódio vem do AniList/AniZip; nunca atrasa a abertura. */
  async function episodeTitle(req, f) {
    if (!f.media_id || f.episode == null) return;
    try {
      const r = await api(`/api/media/${f.media_id}/episodes`);
      const item = r.items.find((x) => x.number === f.episode);
      if (req === S.openReq && item && item.title) $('pl-sub').textContent = item.title;
    } catch { /* sem título: o cabeçalho continua válido */ }
  }

  /** Para o vídeo atual sem fechar o player (fechar ou trocar de episódio). */
  function unload() {
    saveProgress();
    clearShadowTimer();
    S.prepReq++; S.openReq++; S.cueReq++;
    stopHls();
    clearTimeout(S.prepTimer); clearInterval(S.saveTimer);
    if (window.AiyoriTTS) window.AiyoriTTS.stop();
    const vid = v(); dropMeta(); vid.pause(); vid.removeAttribute('src'); vid.load();
    hidePop(); $('pl-helpbox').hidden = true; look.closePanel(); closeCc(); menu.close(); closeQueue();
    bar.destroy(); S.file = null;
  }

  function close() {
    unload();
    if (document.pictureInPictureElement) document.exitPictureInPicture().catch(() => {});
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    $('player').hidden = true;
    document.body.style.overflow = '';
    window.dispatchEvent(new Event('aiyori:player-closed'));
  }

  /** Sair do episódio: salva o progresso, libera o vídeo e volta para a obra (ou rota anterior, ou início). */
  function exitEpisode() {
    const mediaId = S.mediaId;
    const before = location.hash;
    close();
    if (mediaId) { if (before !== `#/media/${mediaId}`) location.hash = `#/media/${mediaId}`; return; }
    if (history.length > 1) history.back(); else location.hash = '#/';
  }

  // ---------- faixas ----------
  const KIND_SFX = { sidecar: 'cc.sfx_external', upload: 'cc.sfx_upload', external: 'cc.sfx_ready' };
  /** Nome da faixa de legenda: o servidor manda só o nome; o sufixo (externa/upload/pronta) é traduzido aqui. */
  const trackName = (s) => `${s.label || T('cc.track_n', { n: parseInt(String(s.key).slice(1), 10) || 0 })}${KIND_SFX[s.kind] ? ` (${T(KIND_SFX[s.kind])})` : ''}`;
  const trackOptions = () => ((S.info && S.info.subtitles) || []).map((s) =>
    [s.key, `${trackName(s)}${s.lang ? ` [${s.lang}]` : ''}${s.text ? '' : ` (${T('cc.image')})`}`, !s.text]);
  const audioOptions = () => ((S.info && S.info.audio) || []).map((x) => [x.index, `${x.label}${x.lang ? ` [${x.lang}]` : ''}`]);
  const defaultAudio = () => S.info.audio.find((x) => x.default) || S.info.audio[0];
  const currentAudio = () => (S.audio != null ? S.audio : S.info && defaultAudio() ? defaultAudio().index : null);

  /** `dub` = idioma nativo; `original` = idioma de estudo (ou japonês). null = faixa padrão. */
  function preferredAudio() {
    const list = S.info.audio;
    if (list.length < 2) return null;
    const cfg = prefs.config() || {};
    const source = (cfg.translation && cfg.translation.source) || 'auto';
    const want = (prefs.get().audio_pref === 'dub' ? S.target : source === 'auto' ? 'ja' : source).split('-')[0];
    const base = (lang) => { const l = (lang || '').toLowerCase().split('-')[0]; return ISO[l] || l; };
    const def = defaultAudio();
    if (base(def.lang) === want) return null;
    const hit = list.find((a) => base(a.lang) === want);
    return hit ? hit.index : null;
  }

  function setTrack(key) {
    if (key) api(`/api/files/${S.file}/subtitles/select`, { method: 'POST', body: { original: key } }).catch((e) => toast(T('p.track_unsaved', { err: e.message }), 'bad'));
    loadCues(key);
  }

  function setAudio(index) {
    const at = v().currentTime; S.wantPlay = !v().paused;
    S.audio = defaultAudio() && index === defaultAudio().index ? null : index;
    startVideo(at);
  }

  // ---------- fila de episódios ----------
  const queue = () => (S.info && S.info.queue) || [];
  const neighbor = (delta) => { const q = queue(); const i = q.findIndex((e) => e.current); return i < 0 ? null : q[i + delta] || null; };
  /** Próximo episódio não assistido: primeiro depois do atual; senão o primeiro anterior ainda não visto. */
  function nextUnwatched() {
    const q = queue(); const i = q.findIndex((e) => e.current);
    return q.slice(i + 1).find((e) => !e.watched) || q.slice(0, Math.max(i, 0)).find((e) => !e.watched) || null;
  }
  function syncEpisodeButtons() {
    $('pl-prevep').disabled = !neighbor(-1);
    $('pl-nextep').disabled = !neighbor(1);
    $('pl-queuebtn').disabled = queue().length < 2;
  }
  function switchTo(entry) { if (!entry || entry.id === S.file) return; unload(); open(entry.id); }

  const queueOpen = () => !$('pl-queue').hidden && !$('pl-queue').classList.contains('closing');
  function closeQueue() {
    if (!queueOpen()) return;
    if ($('pl-queue').contains(document.activeElement)) document.activeElement.blur();
    window.AiyoriHub.hideAnimated($('pl-queue')); $('pl-queuebtn').setAttribute('aria-expanded', 'false');
  }
  function toggleQueue() {
    if (queueOpen()) { closeQueue(); return; }
    menu.close(); closeCc(); look.closePanel(); wake();
    const unseen = nextUnwatched();
    $('pl-queue').replaceChildren(h('b', { class: 'pm-title', text: T('p.episodes') }),
      unseen ? h('button', { type: 'button', class: 'pm-row', onclick: () => { closeQueue(); switchTo(unseen); } },
        h('span', { class: 'pm-label', text: `▶ ${T('p.next_unwatched')}` }),
        h('span', { class: 'pm-value', text: unseen.episode != null ? T('p.episode', { n: unseen.episode }) : unseen.name })) : null,
      ...queue().map((e) =>
        h('button', { type: 'button', class: `pm-row${e.current ? ' current' : ''}`, 'aria-current': e.current ? 'true' : null,
          onclick: () => { closeQueue(); switchTo(e); } },
        h('span', { class: 'pm-label', text: `${e.watched ? '✓ ' : ''}${e.episode != null ? T('p.episode', { n: e.episode }) : e.name}` }),
        e.season > 1 ? h('span', { class: 'pm-value', text: `T${e.season}` }) : null)));
    window.AiyoriHub.showAnimated($('pl-queue')); $('pl-queuebtn').setAttribute('aria-expanded', 'true');
  }

  // ---------- vídeo (direto ou preparado em MP4) ----------
  /** Codecs que ESTE navegador toca (canPlayType) → o servidor faz remux com `-c:v copy` em vez de reencodar. */
  let capsCache = null;
  function clientCaps() {
    if (capsCache) return capsCache;
    const probe = document.createElement('video');
    const ok = (c) => /^(probably|maybe)$/.test(probe.canPlayType(`video/mp4; codecs="${c}"`));
    const caps = ['h264'];
    if (ok('av01.0.08M.08')) caps.push('av1');
    if (ok('av01.0.08M.10')) caps.push('av1_10');
    if (ok('hvc1.1.6.L93.B0')) caps.push('hevc');
    if (ok('hvc1.2.4.L93.B0')) caps.push('hevc_10');
    return (capsCache = caps.join(','));
  }

  /** Motor HLS: hls.js local (`/vendor/hls.min.js`, se presente) ou o nativo do navegador; null = sem HLS. */
  let hlsLib = null;
  async function hlsEngine() {
    if (hlsLib === null) {
      hlsLib = await new Promise((resolve) => {
        if (window.Hls) { resolve(true); return; }
        const s = document.createElement('script');
        s.src = '/vendor/hls.min.js';
        s.onload = () => resolve(!!window.Hls);
        s.onerror = () => resolve(false);
        document.head.appendChild(s);
      });
    }
    if (hlsLib && window.Hls && window.Hls.isSupported()) return 'hlsjs';
    return document.createElement('video').canPlayType('application/vnd.apple.mpegurl') ? 'native' : null;
  }

  /** Encerra a sessão HLS atual (FFmpeg + temporários no servidor). */
  function stopHls() {
    const h = S.hls; S.hls = null;
    if (!h) return;
    if (h.inst) { try { h.inst.destroy(); } catch { /* já destruído */ } }
    api(`/api/files/${h.fid}/hls/${h.sid}/stop`, { method: 'POST' }).catch(() => {});
  }
  window.addEventListener('pagehide', () => {
    if (S.hls && navigator.sendBeacon) navigator.sendBeacon(`/api/files/${S.hls.fid}/hls/${S.hls.sid}/stop`);
  });

  /** Transcode obrigatório → HLS progressivo. Devolve true se assumiu o vídeo; false = usar o MP4 completo. */
  async function startHls(at, req, audioQ) {
    const engine = await hlsEngine();
    if (!engine || req !== S.prepReq) return false;
    const fid = S.file; const base = `/api/files/${fid}`;
    let st;
    try { st = await api(`${base}/hls/start${audioQ}`, { method: 'POST' }); } catch { return false; }
    if (req !== S.prepReq) { api(`${base}/hls/${st.sid}/stop`, { method: 'POST' }).catch(() => {}); return true; }
    S.hls = { fid, sid: st.sid, inst: null };
    while (st.state === 'working') {
      loadingText(prepText({ ...st, phase: 'transcoding' }), st.percent);
      await new Promise((r) => { S.prepTimer = setTimeout(r, 400); });
      if (req !== S.prepReq) return true;
      try { st = await api(`${base}/hls/${st.sid}/status`); } catch { st = { state: 'error' }; }
    }
    if (req !== S.prepReq) return true;
    if (st.state !== 'ready') { stopHls(); return false; }
    loadingText(null);
    const vid = v(); dropMeta();
    S.onMeta = () => {
      S.onMeta = null;
      if (at) vid.currentTime = at;
      vid.playbackRate = prefs.get().speed;
      if (S.wantPlay) vid.play().catch(() => { note(T('p.click_play'), 4000); wake(); });
      else wake();
    };
    vid.addEventListener('loadedmetadata', S.onMeta, { once: true });
    const url = `${base}/hls/${st.sid}/index.m3u8`;
    if (engine === 'hlsjs') {
      const inst = new window.Hls({ startPosition: at || -1 });
      S.hls.inst = inst;
      inst.on(window.Hls.Events.ERROR, (_e, d) => { if (d.fatal) { loadingText(null); note(T('p.cannot_play')); } });
      inst.loadSource(url); inst.attachMedia(vid);
    } else {
      vid.src = url;
    }
    clearInterval(S.saveTimer);
    S.saveTimer = setInterval(saveProgress, 10000);
    return true;
  }

  async function startVideo(at) {
    if (!S.file) return;                  // player fechado antes do preparo começar
    stopHls();
    const audio = S.audio;
    const q = `?${audio != null ? `audio=${audio}&` : ''}caps=${clientCaps()}`;
    clearTimeout(S.prepTimer);
    const req = ++S.prepReq;              // fechar ou trocar o áudio descarta respostas antigas
    const base = `/api/files/${S.file}`;
    if (await startHls(at, req, `?${audio != null ? `audio=${audio}&` : ''}caps=${clientCaps()}`)) return;
    if (req !== S.prepReq) return;
    const poll = async (begin) => {
      let st;
      try { st = await api(begin ? `${base}/prepare${q}` : `${base}/prepare/status${q}`, begin ? { method: 'POST' } : {}); }
      catch (e) { if (req === S.prepReq) { loadingText(null); note(e.message); } return; }
      if (req !== S.prepReq) return;
      if (st.state === 'ready') {
        loadingText(null);
        const vid = v();
        dropMeta();
        S.onMeta = () => {
          S.onMeta = null;
          if (at) vid.currentTime = at;
          vid.playbackRate = prefs.get().speed;
          if (S.wantPlay) vid.play().catch(() => { note(T('p.click_play'), 4000); wake(); });
          else wake();
        };
        vid.addEventListener('loadedmetadata', S.onMeta, { once: true });
        vid.src = `${base}/stream${q}`;
        bar.setSource(vid.src);
        clearInterval(S.saveTimer);
        S.saveTimer = setInterval(saveProgress, 10000);
      } else if (st.state === 'error') {
        loadingText(null); note(T('p.prep_fail', { err: st.error || '' }));
      } else {
        const idle = st.state === 'idle';   // o preparo sumiu (Hub reiniciado): pede de novo
        if (!idle) loadingText(prepText(st), st.percent);
        S.prepTimer = setTimeout(() => poll(idle), 700);
      }
    };
    await poll(true);
  }

  function dropMeta() { if (S.onMeta) v().removeEventListener('loadedmetadata', S.onMeta); S.onMeta = null; }

  const CODEC_NAMES = { hevc: 'HEVC', h264: 'H.264', av1: 'AV1', mpeg4: 'MPEG-4', mpeg2video: 'MPEG-2' };

  function prepText(st) {
    const remux = (st.phase || st.state) === 'remuxing';
    const codec = CODEC_NAMES[st.source] || (st.source || T('p.video')).toUpperCase();
    const what = remux ? T('p.prep_mp4')
      : st.encoder ? T('p.convert_via', { codec, enc: st.encoder }) : T('p.convert_detect', { codec });
    return [what, `${Math.floor(st.percent || 0)}%`, st.speed || null].filter(Boolean).join(' · ');
  }

  function saveProgress() {
    const vid = v();
    if (!S.file || !vid.duration || !isFinite(vid.duration)) return;
    api('/api/progress', { method: 'POST', body: { file_id: S.file, position: vid.currentTime, duration: vid.duration }, keepalive: true }).catch(() => {});
  }

  // ---------- legendas ----------
  /** Carrega a linha original `key`; a tradução vem junto (faixa dupla, pronta, upload ou IA). */
  async function loadCues(key, request) {
    const req = ++S.cueReq;
    S.cues = []; S.cur = -1; S.aux = []; S.acur = -1; S.auxInfo = null; S.track = key || '';
    renderCue(); updateCcButton();
    if (!key) { note(''); return; }
    note(request ? T('p.retranslating') : T('p.loading_subs'));
    try {
      const r = await (request ? request() : api(`/api/files/${S.file}/cues?track=${encodeURIComponent(key)}`));
      if (req !== S.cueReq) return; // outra faixa ou vídeo foi escolhido enquanto a tradução rodava
      applyCues(r);
    } catch (e) { if (req === S.cueReq) note(e.message, 6000); }
  }

  function applyCues(r) {
    S.cues = r.cues; S.src = r.source || 'en';
    S.aux = r.aux_cues || []; S.acur = -1;
    S.auxInfo = r.aux_track ? { track: r.aux_track, source: r.aux_source, label: r.aux_label, lang: r.aux_lang } : null;
    updateCcButton();
    note(r.warning ? T('p.no_translation', { err: r.warning }) : (r.translated ? '' : (S.src.split('-')[0] === S.target.split('-')[0] ? '' : T('p.translation_off'))), r.warning ? 6000 : 0);
    S.cur = -1; tick();
  }

  function cueAt(list, t) {
    // busca binária pelo último cue que começou antes de t
    let lo = 0, hi = list.length - 1, ans = -1;
    while (lo <= hi) { const m = (lo + hi) >> 1; if (list[m].start <= t) { ans = m; lo = m + 1; } else hi = m - 1; }
    for (let i = ans; i >= 0 && i > ans - 4; i--) if (list[i].end >= t) return i;
    return -1;
  }

  function tick() {
    if (!S.file) return;
    const vid = v();
    if (!S.preprepared && vid.duration > 30 && (vid.currentTime / vid.duration) >= 0.6) {
      S.preprepared = true;
      const cfg = prefs.config();
      if (!cfg || cfg.preprepare_next_episode !== false) {
        api(`/api/files/${S.file}/preprepare-next`, { method: 'POST' }).catch(() => {});
      }
    }
    const t = cueTime() + 0.05;
    if (S.shadowing && !vid.paused && !S.shadowTimer && S.cur >= 0) {
      const curCue = S.cues[S.cur];
      if (curCue && t >= curCue.end && S.shadowWaitCue !== S.cur) {
        S.shadowWaitCue = S.cur;
        vid.pause();
        const ms = S.shadowDelay === 'auto' ? Math.min(6000, Math.max(2000, (curCue.end - curCue.start) * 1000)) : S.shadowDelay * 1000;
        updateShadowBadge(true);
        S.shadowTimer = setTimeout(() => {
          S.shadowTimer = 0;
          updateShadowBadge(false);
          if (S.file && S.shadowing) v().play().catch(() => {});
        }, ms);
        return;
      }
    }
    const i = cueAt(S.cues, t);
    const a = S.aux.length ? cueAt(S.aux, t - look.auxOffset()) : -1;   // tradução com sync próprio
    if (i !== S.cur || a !== S.acur) { S.cur = i; S.acur = a; renderCue(); }
  }

  /** Texto da tradução no instante atual: trilha independente ou `tr` pareado da IA. */
  function auxText() {
    if (S.aux.length) return S.acur >= 0 ? S.aux[S.acur].text : '';
    const c = S.cur >= 0 ? S.cues[S.cur] : null;
    return (c && c.tr) || '';
  }

  const seg = (lang) => { try { return new Intl.Segmenter(lang, { granularity: 'word' }); } catch { return null; } };

  function studyLine(text) {
    const frag = document.createDocumentFragment();
    const s = seg(S.src);
    if (!s) { frag.append(text); return frag; }
    for (const part of s.segment(text)) {
      if (part.isWordLike) {
        const lvl = S.vocabMap.get(part.segment.trim().toLowerCase());
        frag.append(h('span', { class: lvl ? `w srs-${lvl}` : 'w', 'data-w': part.segment, text: part.segment }));
      } else frag.append(part.segment);
    }
    return frag;
  }

  /** ✦ monocromático (SVG) para explicar a frase; só aparece no hover da legenda ou com o vídeo pausado. */
  function sparkle() {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M12 2c.4 4.6 2.4 7.6 7.6 8.6L22 12l-2.4.4C14.4 13.4 12.4 16.4 12 22c-.4-5.6-2.4-8.6-7.6-9.6L2 12l2.4-1.4C9.6 9.6 11.6 6.6 12 2z');
    svg.append(path);
    return h('button', { type: 'button', class: 'bulb', title: T('p.explain_phrase'), 'aria-label': T('p.explain_phrase'), 'data-bulb': '1' }, svg);
  }

  /** Modo Spoiler: marca qual linha é o auxílio (tradução) e limpa a revelação por toque a cada fala nova. */
  function markAux(auxEl) {
    $('pl-subs').classList.toggle('blur-aux', !!(window.AiyoriPrefs.get() || {}).sub_blur_aux);
    const fresh = S.revealCue !== S.cur;
    S.revealCue = S.cur;
    for (const el of [$('pl-support'), $('pl-study')]) {
      el.classList.toggle('is-aux', el === auxEl);
      if (el !== auxEl || fresh) el.classList.remove('reveal');
    }
  }

  function renderCue() {
    const c = S.cur >= 0 ? S.cues[S.cur] : null;
    const tr = auxText();
    const box = $('pl-subs');
    const dual = S.display === 'dual';
    box.hidden = !c && !tr;
    box.classList.toggle('plain', !S.student && !dual);
    const sup = $('pl-support'); const st = $('pl-study');
    if (!c && !tr) { sup.textContent = ''; st.textContent = ''; markAux(null); return; }
    if (!S.student) {
      sup.textContent = dual && tr && c ? c.text : '';
      st.replaceChildren(tr || c.text);
      markAux(tr ? st : null);
      return;
    }
    if (S.invert || !dual) {                 // linha única no Modo Estudante é sempre a original clicável
      sup.textContent = dual ? tr : '';
      if (c) st.replaceChildren(studyLine(c.text), sparkle());
      else st.textContent = '';
      markAux(dual && tr ? sup : null);
    } else {
      if (c) sup.replaceChildren(studyLine(c.text)); else sup.textContent = '';
      st.textContent = tr || (c ? c.text : '');
      markAux(tr ? st : null);
    }
    look.layout();
  }

  function syncChanged() { S.cur = -1; renderCue(); tick(); }

  // ---------- explicação / caderno ----------
  let popCtx = null;
  async function explain(word, anchor) {
    const c = S.cues[S.cur];
    if (!c) return;
    clearShadowTimer();
    const wasPlaying = popCtx ? popCtx.wasPlaying : !v().paused;
    v().pause();
    const mine = { word, cue: c, data: null, wasPlaying };
    popCtx = mine;
    const pop = $('pl-pop');
    $('pop-word').textContent = word;
    $('pop-body').replaceChildren(h('div', { class: 'loading' }, h('span', { class: 'spin' }), T('p.consulting')));
    window.AiyoriHub.showAnimated(pop);
    place(pop, anchor);
    try {
      const d = await api('/api/explain', { method: 'POST', body: { word, sentence: c.text, translation: auxText(), source: S.src, target: S.target } });
      if (popCtx !== mine) return;          // fechou ou trocou de palavra enquanto consultava
      mine.data = d;
      $('pop-body').replaceChildren(...[
        d.traducao ? h('div', { class: 'tr', text: d.traducao }) : null,
        d.pronunciation ? h('div', { class: 'muted', text: d.pronunciation }) : null,
        d.literal ? h('div', { class: 'muted', text: T('p.literal', { text: d.literal }) }) : null,
        d.nota ? h('div', { text: d.nota }) : null,
        d.exemplo ? h('div', { class: 'ex' }, h('div', { text: d.exemplo }), d.exemplo_traducao ? h('div', { class: 'muted', text: d.exemplo_traducao }) : null) : null,
        !d.traducao && !d.nota ? h('div', { class: 'muted', text: T('p.no_data') }) : null].filter(Boolean));
    } catch (e) {
      if (popCtx !== mine) return;
      const tr = auxText();
      $('pop-body').replaceChildren(...[h('div', { class: 'muted', text: e.message }), tr ? h('div', { class: 'tr', text: tr }) : null].filter(Boolean));
    }
  }

  // celular/tela pequena: explicação, Aa e Legendas viram bottom sheets dentro de #player (vale em tela cheia)
  const sheetMode = () => window.matchMedia('(max-width: 767px), (pointer: coarse) and (max-height: 540px)').matches;

  function place(pop, anchor) {
    if (sheetMode()) { pop.classList.add('sheet'); pop.style.left = ''; pop.style.top = ''; return; }
    pop.classList.remove('sheet');
    const pr = $('player').getBoundingClientRect();
    const r = anchor ? anchor.getBoundingClientRect() : { left: pr.width / 2, top: pr.height * 0.7, width: 0 };
    const w = pop.offsetWidth; const ph = pop.offsetHeight;
    pop.style.left = `${Math.max(10, Math.min(pr.width - w - 10, r.left + r.width / 2 - w / 2))}px`;
    pop.style.top = `${Math.max(64, r.top - ph - 14)}px`;
  }

  /** Fecha a explicação; no bottom sheet retoma o vídeo se ele estava tocando. */
  function hidePop(resume = false) {
    const pop = $('pl-pop');
    const ctx = popCtx; popCtx = null;
    // o sheet desliza a partir de onde o dedo soltou; a posição é limpa depois de fechar
    window.AiyoriHub.hideAnimated(pop, () => { pop.style.transform = ''; });
    if (pop.hidden) pop.style.transform = '';
    if (resume === true && ctx && ctx.wasPlaying && S.file) v().play().catch(() => {});
  }

  async function saveVocab(word) {
    const c = S.cues[S.cur];
    if (!c) return;
    const d = (popCtx && popCtx.data) || {};
    const tr = auxText();
    try {
      const r = await api('/api/vocab', { method: 'POST', body: {
        termo: word || c.text, frase: c.text, traducao: d.traducao || (word ? '' : tr), traducao_frase: tr,
        nota: d.nota || '', literal: d.literal || '', pronunciacao: d.pronunciation || '',
        exemplo: d.exemplo || '', exemplo_traducao: d.exemplo_traducao || '',
        idioma_origem: S.src, idioma_destino: S.target, fonte: 'Aiyori Hub', titulo: S.title,
        tempo: window.AiyoriHub.fmtTime(videoTime(c.start)) } });
      toast(T('p.saved_hub'), 'ok');
      const k = String(word || c.text).trim().toLowerCase();
      if (k && !S.vocabMap.has(k)) { S.vocabMap.set(k, 'learning'); renderCue(); }
    } catch (e) { toast(e.message, 'bad'); }
  }

  // ---------- navegação por falas ----------
  function jump(delta) {
    if (!S.cues.length) return;
    clearShadowTimer(); S.shadowWaitCue = -1;
    const t = cueTime();
    let i = S.cur;
    if (i < 0) { i = S.cues.findIndex((c) => c.start > t); i = delta > 0 ? i : i - 1; }
    else i += delta;
    i = Math.max(0, Math.min(S.cues.length - 1, i));
    v().currentTime = videoTime(S.cues[i].start + 0.01);
    v().play().catch(() => {});
  }
  function repeat() {
    clearShadowTimer(); S.shadowWaitCue = -1;
    const idx = S.cur >= 0 ? S.cur : cueAt(S.cues, cueTime());
    const c = idx >= 0 ? S.cues[idx] : null;
    if (c) { v().currentTime = videoTime(c.start + 0.01); v().play().catch(() => {}); }
  }

  // ---------- menu Legendas (fonte da tradução, legenda pronta, upload, IA, glossário) ----------
  const cc = { lang: '', role: 'aux', view: null, busy: false, input: null, list: null, run: null, pages: [] };
  const ccOpen = () => !$('pl-ccbox').hidden && !$('pl-ccbox').classList.contains('closing');

  function sourceText(a) {
    if (!a) return '—';
    if (a.track === 'none') return T('cc.no_tr');
    if (a.source === 'embedded') return `${T('cc.embedded')} ${(a.lang || '').toUpperCase()}`.trim();
    return sourceLabel(a.source) || a.source || '—';
  }

  function updateCcButton() {
    $('pl-cc-src').textContent = sourceText(S.auxInfo);
    $('pl-cc').title = T('cc.tip', { src: sourceText(S.auxInfo) });
    if (ccOpen()) renderCc();
    window.AiyoriMenu.refresh();
  }

  const ccRow = (text, value, onclick, o = {}) => h('button', { type: 'button', class: 'pm-row', role: 'menuitem', disabled: !!o.disabled, onclick },
    h('span', { class: 'pm-label', text }), value ? h('span', { class: 'pm-value', text: value }) : null,
    o.chev ? h('span', { class: 'pm-chev', 'aria-hidden': 'true', text: '›' }) : null);
  const ccRadio = (text, on, run) => h('button', { type: 'button', class: 'pm-row radio', role: 'menuitemradio', 'aria-checked': String(!!on), onclick: run },
    h('span', { class: 'pm-label', text }));
  const ccBack = () => { if (cc.view === 'page' && cc.pages.length > 1) cc.pages.pop(); else { cc.view = null; cc.pages = []; } renderCc(); };
  const ccNav = { push: (page) => { cc.pages.push(page); renderCc(); }, pop: () => { cc.pages.pop(); if (!cc.pages.length) cc.view = null; renderCc(); }, render: () => renderCc() };
  const ccPage = (page) => { cc.view = 'page'; cc.pages = [page]; renderCc(); };
  const ccHead = (title) => h('button', { type: 'button', class: 'pm-back', role: 'menuitem', onclick: ccBack },
    h('span', { 'aria-hidden': 'true', text: '‹' }), h('b', { text: title }));
  const auxName = (a) => (!a || a.source === 'ai' ? T('cc.ai_auto') : a.track === 'none' ? T('cc.none') : sourceText(a));
  const roleNames = () => ({ aux: T('cc.role_aux'), original: T('cc.role_orig') });

  function renderCc() {
    const subs = (S.info && S.info.subtitles) || [];
    const box = $('pl-ccbox');
    const pick = (fn) => () => { fn(); cc.view = null; renderCc(); };
    let kids;
    if (cc.view === 'page' && cc.pages.length) {
      const page = cc.pages[cc.pages.length - 1];
      kids = [ccHead(page.title), ...page.items().map((it) => window.AiyoriMenu.row(it, ccNav))];
    } else if (cc.view === 'aux') {
      const cur = (S.auxInfo && S.auxInfo.track) || 'ai';
      kids = [ccHead(T('cc.translation')), ccRadio(T('cc.ai_auto'), cur === 'ai', pick(() => chooseAux('ai'))),
        ccRadio(T('cc.none'), cur === 'none', pick(() => chooseAux('none'))),
        ...subs.filter((s) => s.text && s.key !== S.track).map((s) =>
          ccRadio(`${trackName(s)}${s.code ? ` [${s.code}]` : ''}`, cur === s.key, pick(() => chooseAux(s.key))))];
    } else if (cc.view === 'lang') {
      kids = [ccHead(T('cc.search_lang')), ...Object.entries(LANGS).map(([k, t]) =>
        ccRadio(t, (cc.lang || S.target) === k, pick(() => { cc.lang = k; })))];
    } else if (cc.view === 'shadow') {
      const delays = [['auto', T('sh.delay_auto')], [2, '2s'], [3, '3s'], [4, '4s']];
      kids = [ccHead(T('sh.title')),
        window.AiyoriMenu.row({ type: 'switch', text: T('sh.enable'), on: S.shadowing, run: toggleShadowing }, ccNav),
        { type: 'head', text: T('sh.pause_len') },
        ...delays.map(([val, lbl]) => ccRadio(lbl, S.shadowDelay === val, () => { S.shadowDelay = val; renderCc(); })),
        h('small', { class: 'pm-note muted', text: T('sh.note') })].map((it) => (it && it.nodeType ? it : window.AiyoriMenu.row(it, ccNav)));
    } else if (cc.view === 'role') {
      kids = [ccHead(T('cc.apply_to')), ...Object.entries(roleNames()).map(([k, t]) => ccRadio(t, cc.role === k, pick(() => { cc.role = k; })))];
    } else if (cc.view === 'search') {
      kids = [ccHead(T('cc.ready')),
        h('form', { class: 'pm-search', onsubmit: (e) => { e.preventDefault(); cc.run(); } }, cc.input,
          h('button', { class: 'pm-step', type: 'submit', text: T('common.search') })),
        h('small', { class: 'pm-note muted', text: T('cc.search_meta', { lang: LANGS[cc.lang || S.target] || cc.lang, role: cc.role === 'aux' ? T('cc.applies_aux') : T('cc.applies_orig') }) }),
        cc.list];
    } else {
      const { track, subs: style, delay } = window.AiyoriMenu.pages;
      kids = [h('b', { class: 'pm-title', text: T('cc.title') }),
        ccRow(track.title, track.value(), () => ccPage(track), { chev: true }),
        ccRow(T('cc.translation'), auxName(S.auxInfo), () => { cc.view = 'aux'; renderCc(); }, { chev: true }),
        window.AiyoriMenu.row({ type: 'switch', text: T('menu.blur_aux'), on: !!prefs.get().sub_blur_aux,
          run: () => prefs.set({ sub_blur_aux: !prefs.get().sub_blur_aux }) }, ccNav),
        ccRow(style.title, style.value(), () => ccPage(style), { chev: true }),
        ccRow(delay.title, delay.value(), () => ccPage(delay), { chev: true }),
        ccRow(T('sh.title'), S.shadowing ? (S.shadowDelay === 'auto' ? T('sh.delay_auto') : `${S.shadowDelay}s`) : T('common.off'),
          () => { cc.view = 'shadow'; renderCc(); }, { chev: true }),
        h('hr', { class: 'pm-sep' }),
        ccRow(T('cc.search_lang'), LANGS[cc.lang || S.target] || cc.lang, () => { cc.view = 'lang'; renderCc(); }, { chev: true }),
        ccRow(T('cc.apply_to'), roleNames()[cc.role], () => { cc.view = 'role'; renderCc(); }, { chev: true }),
        h('hr', { class: 'pm-sep' }),
        ccRow(T('cc.search_ready'), '', openSearch, { chev: true }),
        ccRow(T('cc.load_file'), '', () => $('cc-file').click()),
        ccRow(cc.busy ? T('cc.retranslating') : T('cc.retranslate'), '', retranslate, { disabled: !S.track || cc.busy }),
        ccRow(T('cc.glossary'), '', () => { closeCc(); window.AiyoriStudy.openGlossary(S.mediaId, S.title, $('player')); }, { chev: true, disabled: !S.mediaId }),
        h('small', { class: 'pm-note muted', text: T('cc.note') })];
    }
    box.replaceChildren(...kids);
  }

  function openCc() { cc.view = null; cc.pages = []; look.closePanel(); closeQueue(); menu.close(); wake(); renderCc(); window.AiyoriHub.showAnimated($('pl-ccbox')); $('pl-cc').classList.add('on'); }
  function closeCc() {
    if (!ccOpen()) return;
    if ($('pl-ccbox').contains(document.activeElement)) document.activeElement.blur();
    window.AiyoriHub.hideAnimated($('pl-ccbox')); $('pl-cc').classList.remove('on');
  }
  const toggleCc = () => (ccOpen() ? closeCc() : openCc());

  async function chooseAux(value) {
    try { await api(`/api/files/${S.file}/subtitles/select`, { method: 'POST', body: { aux: value } }); }
    catch (e) { toast(e.message, 'bad'); return; }
    loadCues(S.track);
  }

  /** Depois de aplicar/enviar: recarrega a lista de faixas e ativa a nova trilha. */
  async function afterApply(r) {
    try { S.info = { ...S.info, ...(await api(`/api/files/${S.file}`)) }; } catch { /* mantém a lista anterior */ }
    menu.refresh();
    const key = r.role === 'original' ? r.track : S.track;
    loadCues(key);
  }

  function openSearch() {
    cc.view = 'search';
    const lang = cc.lang || S.target; const role = cc.role;
    cc.input = h('input', { type: 'search', id: 'cc-q', class: 'pm-input', placeholder: T('cc.query_ph'), autocomplete: 'off' });
    cc.list = h('div', { class: 'pm-results', id: 'cc-results' });
    const use = async (r, button) => {
      button.disabled = true;
      try {
        const out = await api(`/api/files/${S.file}/subtitles/apply`, { method: 'POST', body: { token: r.token, role } });
        toast(T('cc.applied', { n: out.count }), 'ok');
        cc.view = null; closeCc();
        afterApply(out);
      } catch (e) { toast(e.message, 'bad'); button.disabled = false; }
    };
    const list = cc.list; const q = cc.input;
    cc.run = async () => {
      put(list, h('div', { class: 'loading' }, h('span', { class: 'spin' }), T('cc.searching')));
      let d;
      try { d = await api(`/api/files/${S.file}/subtitles/search?lang=${encodeURIComponent(lang)}${q.value.trim() ? `&q=${encodeURIComponent(q.value.trim())}` : ''}`); }
      catch (e) { put(list, h('p', { class: 'pm-note muted', text: e.message })); return; }
      if (!q.value) q.placeholder = `${T('cc.query_title', { title: d.query.title })}${d.query.episode != null ? T('cc.query_ep', { n: d.query.episode }) : ''}`;
      const rows = d.results.map((r) => {
        const meta = [r.provider_label, r.lang, r.episode != null ? `ep. ${r.episode}` : null, r.downloads ? T('cc.downloads', { n: r.downloads }) : null,
          r.hash_match ? T('cc.same_file') : null].filter(Boolean).join(' · ');
        const b = h('button', { type: 'button', class: 'pm-row pm-res', role: 'menuitem' },
          h('span', { class: 'pm-res-main' }, h('b', { text: r.name || T('cc.no_name') }), h('small', { class: 'muted', text: meta })),
          h('span', { class: 'pm-value', text: T('common.use') }));
        b.addEventListener('click', () => use(r, b));
        return b;
      });
      put(list, d.hint ? h('p', { class: 'pm-note muted', text: d.hint }) : null,
        ...d.errors.map((e) => h('p', { class: 'pm-note dl-err', text: `${e.provider}: ${e.error}` })),
        rows.length ? rows : (d.hint ? null : h('p', { class: 'pm-note muted', text: T('cc.none_found') })));
    };
    renderCc();
    cc.run();
  }

  async function uploadSub(file) {
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) { toast(T('cc.too_big'), 'bad'); return; }
    const buf = await file.arrayBuffer();
    let content;
    try { content = new TextDecoder('utf-8', { fatal: true }).decode(buf); }
    catch { content = new TextDecoder('windows-1252').decode(buf); }   // SRT antigo em ANSI
    try {
      const r = await api(`/api/files/${S.file}/subtitles/upload`, { method: 'POST',
        body: { name: file.name, content, role: cc.role, lang: cc.lang || S.target } });
      toast(T('cc.loaded', { n: r.count }), 'ok');
      closeCc();
      afterApply(r);
    } catch (e) { toast(e.message, 'bad'); }
  }

  async function retranslate() {
    if (!S.track) { toast(T('cc.pick_first'), 'bad'); return; }
    cc.busy = true; renderCc();
    try { await loadCues(S.track, () => api(`/api/files/${S.file}/subtitles/retranslate`, { method: 'POST', body: { track: S.track } })); }
    finally { cc.busy = false; if (ccOpen()) renderCc(); }
  }

  // ---------- UI ----------
  const FILTERS = { original: '', sharp: 'url(#pl-sharpen)', vivid: 'saturate(1.25) contrast(1.07)', soft: 'contrast(.95) saturate(.96) blur(.4px)' };

  /** Reflete as preferências (menu, wizard ou Alt+D/I) no player. */
  function applyPrefs() {
    const p = prefs.get();
    S.student = p.student_mode; S.invert = p.invert; S.display = p.sub_display === 'single' ? 'single' : 'dual';   // valor inválido/antigo cai no padrão ativo
    const vid = v();
    vid.defaultPlaybackRate = p.speed; vid.playbackRate = p.speed;
    vid.style.filter = FILTERS[p.visual_profile] || '';
    renderCue(); updateSkip();
    if (ccOpen()) renderCc();
  }

  /** Só capítulos nomeados como abertura/encerramento. O automático pula uma vez; se voltar, vira botão. */
  function updateSkip() {
    const b = $('pl-skip'); const t = v().currentTime; const mode = prefs.get().skip_mode;
    const ch = S.file && mode !== 'off' ? bar.chapterAt(t) : null;
    if (!ch || ch.kind === 'episode' || t > ch.end - 1) { b.hidden = true; return; }
    const name = ch.kind === 'op' ? T('p.skip_intro') : T('p.skip_outro');
    if (mode === 'auto' && !S.skipped.has(ch.start) && !v().paused && !bar.isDragging()) {
      S.skipped.add(ch.start); b.hidden = true; v().currentTime = ch.end;
      note(T('p.skipping', { name }), 2000);
      return;
    }
    S.skipTo = ch.end; b.textContent = T('p.skip_btn', { name }); b.hidden = false;
  }

  function onEnded() {
    saveProgress();
    const next = prefs.get().auto_next ? neighbor(1) : null;     // no último episódio simplesmente para
    if (next) { S.forcePlay = true; switchTo(next); } else wake();
  }

  function loadingText(t, percent) {
    $('pl-loading').hidden = !t;
    if (t) $('pl-loading-text').textContent = t;
    $('pl-prog').hidden = percent == null;
    $('pl-prog').firstElementChild.style.width = `${percent || 0}%`;
  }
  let noteTimer = 0;
  function note(t, ms = 0) {
    const n = $('pl-note'); clearTimeout(noteTimer);
    n.hidden = !t; n.textContent = t || '';
    if (t && ms) noteTimer = setTimeout(() => { n.hidden = true; }, ms);
  }
  let lastTouchAt = 0;
  const isTouchHud = () => $('player').classList.contains('touch') || window.matchMedia('(pointer: coarse)').matches;
  const idleDelay = () => (isTouchHud() ? 4800 : 2600);
  const hudHeld = () => !$('pl-pop').hidden || !$('pl-helpbox').hidden
    || menu.isOpen() || queueOpen() || ccOpen() || look.isOpen() || bar.isDragging()
    || (window.matchMedia('(hover: hover)').matches && !!document.querySelector('#player .pl-bottom:hover, #player .pl-top:hover'));
  function hideLater(ms) {
    clearTimeout(S.idleTimer);
    S.idleTimer = setTimeout(() => {
      if (v().paused) return;
      if (hudHeld()) hideLater(ms); else { $('player').classList.add('idle'); look.layout(); }
    }, ms);
  }
  function wake() { $('player').classList.remove('idle'); look.layout(); hideLater(idleDelay()); }
  function fullscreen() {
    const pl = $('player');
    const vid = v();
    if (document.fullscreenElement || document.webkitFullscreenElement) {
      (document.exitFullscreen || document.webkitExitFullscreen).call(document).catch(() => {});
      return;
    }
    if (pl.requestFullscreen) pl.requestFullscreen().catch(() => { if (vid.webkitEnterFullscreen) vid.webkitEnterFullscreen(); });
    else if (pl.webkitRequestFullscreen) pl.webkitRequestFullscreen();
    else if (vid.webkitEnterFullscreen) vid.webkitEnterFullscreen();
  }

  // ---------- toque: HUD, duplo toque ±10 s, scrim e arrastar o sheet para fechar ----------
  function setHud(show) {
    clearTimeout(S.idleTimer);
    $('player').classList.toggle('idle', !show);
    look.layout();
    if (show) hideLater(idleDelay());
  }

  function seekFlash(side, delta) {
    const el = $(side === 'l' ? 'pl-seek-l' : 'pl-seek-r');
    el.querySelector('b').textContent = `${delta > 0 ? '+' : '−'}${Math.abs(delta)}s`;
    el.classList.remove('show'); void el.offsetWidth; el.classList.add('show');
  }

  const SHEETS = ['pl-pop', 'pl-lookbox', 'pl-ccbox', 'pl-menu', 'pl-queue'];
  function syncScrim() {
    const open = sheetMode() && SHEETS.some((id) => !$(id).hidden);
    $('pl-scrim').hidden = !open;
  }

  function initTouch() {
    const gest = $('pl-gest');
    let lastTap = 0; let tapTimer = 0;
    gest.addEventListener('pointerup', (e) => {
      if (e.pointerType === 'mouse') { if (!S.swallow) togglePlay(); return; }
      lastTouchAt = performance.now();
      $('player').classList.add('touch');
      if (S.swallow) { S.swallow = false; wake(); return; }
      const now = performance.now();
      const r = gest.getBoundingClientRect();
      const x = (e.clientX - r.left) / r.width;
      const wasIdle = $('player').classList.contains('idle');
      if (now - lastTap < 280) {                   // duplo toque
        clearTimeout(tapTimer); lastTap = 0;
        if (x < 0.4) { v().currentTime = Math.max(0, v().currentTime - 10); seekFlash('l', -10); }
        else if (x > 0.6) { v().currentTime = Math.min(v().duration || Infinity, v().currentTime + 10); seekFlash('r', 10); }
        else v().paused ? v().play() : v().pause();
        if (!v().paused) wake();
        return;
      }
      lastTap = now;
      if (wasIdle) {
        setHud(true);
      } else {
        tapTimer = setTimeout(() => { if (!v().paused && !hudHeld()) setHud(false); }, 280);
      }
    });
    gest.addEventListener('dblclick', (e) => e.preventDefault());
    $('pl-scrim').addEventListener('click', () => { hidePop(true); closeCc(); look.closePanel(); menu.close(); closeQueue(); });
    const watch = new MutationObserver(syncScrim);
    for (const id of SHEETS) watch.observe($(id), { attributes: true, attributeFilter: ['hidden'] });
    // arrastar o bottom sheet da explicação para baixo fecha e retoma
    const pop = $('pl-pop');
    let y0 = null; let dy = 0;
    pop.addEventListener('pointerdown', (e) => {
      if (!pop.classList.contains('sheet') || !e.target.closest('.sheet-grip, .pop-head') || e.target.closest('button')) return;
      y0 = e.clientY; dy = 0; pop.classList.add('dragging');
      pop.setPointerCapture(e.pointerId);
    });
    pop.addEventListener('pointermove', (e) => {
      if (y0 == null) return;
      dy = Math.max(0, e.clientY - y0);
      pop.style.transform = `translateY(${dy}px)`;
    });
    const end = () => {
      if (y0 == null) return;
      y0 = null; pop.classList.remove('dragging');
      if (dy > 80) hidePop(true); else pop.style.transform = '';
    };
    pop.addEventListener('pointerup', end);
    pop.addEventListener('pointercancel', end);
    window.matchMedia('(max-width: 767px)').addEventListener('change', () => { syncScrim(); if (!pop.hidden) place(pop, null); });
  }

  function togglePlay() { if (v().paused) v().play().catch(() => {}); else v().pause(); }
  function toggleMute() { const vid = v(); vid.muted = !vid.muted; if (!vid.muted && !vid.volume) vid.volume = 0.5; }
  function syncVolume() {
    const vid = v(); const silent = vid.muted || !vid.volume;
    $('pl-vol').value = String(silent ? 0 : vid.volume);
    $('pl-mute').classList.toggle('muted', silent);
    localStorage.setItem(LS_VOL, JSON.stringify({ volume: vid.volume, muted: vid.muted }));
  }

  function initControls(vid) {
    try { const saved = JSON.parse(localStorage.getItem(LS_VOL)); if (saved) { vid.volume = saved.volume; vid.muted = !!saved.muted; } } catch { /* volume padrão */ }
    // quem solta a barra dentro de uma abertura quis ir para lá: vira botão, sem pulo automático
    bar.init(vid, { onWake: wake, onSeekEnd: (t) => { const ch = bar.chapterAt(t); if (ch) S.skipped.add(ch.start); updateSkip(); } });
    menu.init({
      tracks: trackOptions, track: () => S.track, setTrack, audios: audioOptions, audio: currentAudio, setAudio,
      chapters: () => (S.info && S.info.chapters) || [], delay: look.delay, setDelay: look.set,
      openCc, openLook: () => { closeCc(); closeQueue(); look.togglePanel(); wake(); },
      openHelp: () => { if (window.AiyoriShortcuts) window.AiyoriShortcuts.openModal($('player')); else $('pl-helpbox').hidden = false; },
      closePlayer: exitEpisode,
      redoOnboarding: () => { close(); window.AiyoriOnboarding.open(); },
    });
    prefs.onChange(applyPrefs);
    vid.addEventListener('volumechange', syncVolume);
    syncVolume();
    for (const ev of ['play', 'pause', 'emptied']) vid.addEventListener(ev, () => $('player').classList.toggle('playing', !vid.paused));
    vid.addEventListener('play', wake);
    vid.addEventListener('timeupdate', updateSkip);
    vid.addEventListener('click', () => { if (!S.swallow) togglePlay(); });
    vid.addEventListener('dblclick', fullscreen);
    $('pl-play').addEventListener('click', togglePlay);
    $('pl-mute').addEventListener('click', toggleMute);
    $('pl-vol').addEventListener('input', (e) => { vid.volume = Number(e.target.value); vid.muted = false; });
    $('pl-prevep').addEventListener('click', () => switchTo(neighbor(-1)));
    $('pl-nextep').addEventListener('click', () => switchTo(neighbor(1)));
    $('pl-queuebtn').addEventListener('click', toggleQueue);
    $('pl-skip').addEventListener('click', () => { S.skipped.add(bar.chapterAt(vid.currentTime)?.start); vid.currentTime = S.skipTo; $('pl-skip').hidden = true; });
    const pip = $('pl-pip');
    pip.hidden = !document.pictureInPictureEnabled;
    pip.addEventListener('click', async () => {
      try {
        if (document.pictureInPictureElement) { await document.exitPictureInPicture(); return; }
        await vid.requestPictureInPicture();
        note(T('p.pip_nosubs'), 5000);
      } catch (e) { note(T('p.pip_fail', { err: e.message }), 4000); }
    });
    // clique fora fecha os painéis sem também pausar o vídeo
    document.addEventListener('pointerdown', (e) => {
      const path = e.composedPath();
      const outside = (box, btn) => !path.includes($(box)) && !path.includes($(btn));
      if (menu.isOpen() && outside('pl-menu', 'pl-gear')) menu.close();
      if (queueOpen() && outside('pl-queue', 'pl-queuebtn')) closeQueue();
    }, true);
    $('pl-gear').addEventListener('click', () => { closeQueue(); closeCc(); look.closePanel(); wake(); });
  }

  function onKey(e) {
    if ($('player').hidden) return;
    const tgt = e.composedPath()[0];
    if (e.key === 'Escape' && look.isOpen()) { e.preventDefault(); look.closePanel(); return; }
    if (e.key === 'Escape' && ccOpen()) { e.preventDefault(); closeCc(); return; }
    if (e.key === 'Escape' && menu.isOpen()) { e.preventDefault(); menu.escape(); return; }
    if (e.key === 'Escape' && queueOpen()) { e.preventDefault(); closeQueue(); return; }
    if (document.querySelector('#player dialog[open]')) return;   // busca/glossário: o diálogo cuida das teclas
    const field = tgt && (tgt.tagName === 'INPUT' || tgt.tagName === 'SELECT' || tgt.tagName === 'TEXTAREA');
    // sliders, cores e caixas do painel não bloqueiam os atalhos Alt+*
    if (field && !(e.altKey && ['range', 'color', 'checkbox'].includes(tgt.type))) return;
    const k = e.key.toLowerCase();
    // Espaço num botão focado pelo teclado ativa o botão (menu, fila, controles)
    if (e.key === ' ' && tgt && tgt.tagName === 'BUTTON' && tgt.matches(':focus-visible')) return;
    if (e.key === 'Escape') { e.preventDefault(); if (!$('pl-pop').hidden) hidePop(); else if (!$('pl-helpbox').hidden) $('pl-helpbox').hidden = true; else if (!document.fullscreenElement) exitEpisode(); return; }
    const sc = window.AiyoriShortcuts;
    const act = sc ? sc.findAction(e) : null;
    if (act) {
      const stepSpeed = (delta) => {
        const list = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];
        const cur = prefs.get().speed;
        const idx = list.findIndex((x) => x >= cur);
        const next = list[Math.max(0, Math.min(list.length - 1, (idx < 0 ? 2 : idx) + delta))];
        prefs.set({ speed: next });
        note(`${next}x`, 1200);
      };
      const handlers = {
        play: togglePlay, seek_back: () => { v().currentTime -= 5; }, seek_fwd: () => { v().currentTime += 5; },
        speed_down: () => stepSpeed(-1), speed_up: () => stepSpeed(1),
        cc: toggleCc, student: () => prefs.set({ student_mode: !S.student }), shadowing: toggleShadowing,
        repeat, prev_cue: () => jump(-1), next_cue: () => jump(1), save_phrase: () => saveVocab(''),
        invert: () => prefs.set({ invert: !S.invert }),
        next_unwatched: () => { const u = nextUnwatched(); if (u) switchTo(u); else window.AiyoriHub.toast(T('p.all_watched')); },
        next_ep: () => switchTo(neighbor(1)), prev_ep: () => switchTo(neighbor(-1)),
        mute: toggleMute, fullscreen, help: () => sc.openModal($('player')),
      };
      if (handlers[act]) { e.preventDefault(); handlers[act](); wake(); return; }
    }
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (k === 'k') { e.preventDefault(); togglePlay(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); v().volume = Math.min(1, v().volume + 0.1); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); v().volume = Math.max(0, v().volume - 0.1); }
    wake();
  }

  document.addEventListener('DOMContentLoaded', () => {
    const vid = v();
    vid.controls = false;
    // registrado antes dos listeners de "clique fora" (Aa e Legendas), que fecham os painéis
    document.addEventListener('pointerdown', (e) => {
      const target = e.composedPath()[0];
      S.swallow = (menu.isOpen() || queueOpen() || ccOpen() || look.isOpen()) && (target === vid || target === $('pl-gest'));
    }, true);
    look.init(syncChanged);
    window.AiyoriI18n.onChange(() => { updateCcButton(); updateSkip(); if (S.file) $('pl-ep').textContent = S.info && S.info.file && S.info.file.episode != null ? T('p.episode', { n: S.info.file.episode }) : $('pl-ep').textContent; });
    $('pl-full').addEventListener('click', fullscreen);
    vid.addEventListener('timeupdate', tick);
    vid.addEventListener('seeked', () => { clearShadowTimer(); S.shadowWaitCue = -1; tick(); });
    vid.addEventListener('pause', () => { saveProgress(); wake(); });
    vid.addEventListener('ended', onEnded);
    vid.addEventListener('error', () => { if (S.file && vid.getAttribute('src')) note(T('p.cannot_play'), 6000); });
    $('pl-close').addEventListener('click', exitEpisode);
    $('pl-helpbox').addEventListener('click', () => { $('pl-helpbox').hidden = true; });
    $('pl-cc').addEventListener('click', toggleCc);
    const file = h('input', { type: 'file', id: 'cc-file', accept: '.srt,.ass,.ssa,.vtt', hidden: true });
    file.addEventListener('change', () => { uploadSub(file.files[0]); file.value = ''; });
    $('player').append(file);
    document.addEventListener('pointerdown', (e) => {
      const path = e.composedPath();
      if (ccOpen() && !path.includes($('pl-ccbox')) && !path.includes($('pl-cc'))) closeCc();
    }, true);
    /** Modo Spoiler: o 1º toque/clique numa linha borrada só a revela (não abre explicação). */
    const revealAux = (el) => {
      if (!el.classList.contains('is-aux') || !$('pl-subs').classList.contains('blur-aux') || el.classList.contains('reveal')) return false;
      if (el.dataset.ptr === 'mouse') return false;          // mouse: o hover já revelou
      el.classList.add('reveal');
      return true;
    };
    for (const el of [$('pl-support'), $('pl-study')]) el.addEventListener('pointerdown', (e) => { el.dataset.ptr = e.pointerType; });
    $('pl-study').addEventListener('click', (e) => {
      if (revealAux($('pl-study'))) return;
      const w = e.target.closest('.w'); const b = e.target.closest('[data-bulb]');
      if (w) explain(w.dataset.w, w);
      else if (b) { const c = S.cues[S.cur]; if (c) explain(c.text, b); }
    });
    $('pl-support').addEventListener('click', (e) => {
      if (revealAux($('pl-support'))) return;
      const w = e.target.closest('.w'); if (w) explain(w.dataset.w, w);
    });
    $('pop-close').addEventListener('click', () => hidePop(sheetMode()));
    $('pop-save').addEventListener('click', () => saveVocab(popCtx ? popCtx.word : ''));
    $('pop-speak').addEventListener('click', () => { if (popCtx) window.AiyoriHub.speak(popCtx.word, S.src); });
    initTouch();
    initControls(vid);
    const plTop = document.querySelector('#player .pl-top');
    for (const el of [plTop, $('pl-bottom')]) {
      if (el) el.addEventListener('pointerdown', (e) => { if (e.pointerType !== 'mouse') lastTouchAt = performance.now(); wake(); }, { passive: true });
    }
    $('player').addEventListener('pointermove', (e) => {
      if (e.pointerType === 'mouse' && performance.now() - lastTouchAt > 800) wake();
    });
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('beforeunload', saveProgress);
  });

  window.AiyoriPlayer = { open, close, next: () => switchTo(neighbor(1)), prev: () => switchTo(neighbor(-1)), openQueue: toggleQueue };
})();
