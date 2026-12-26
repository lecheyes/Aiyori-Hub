/* Aiyori Hub — Player de Estudo: auxílio (tradução) em cima + original clicável embaixo. */
'use strict';

(() => {
  const T = (key, params) => window.t(key, params);
  const $ = (id) => document.getElementById(id);
  // cues = linha original; aux = trilha de tradução independente (embutida/pronta/upload), com tempos próprios
  const S = { file: null, info: null, cues: [], cur: -1, aux: [], acur: -1, auxInfo: null, track: '', lastTrack: '', mediaId: null,
    student: true, invert: true, display: 'dual', subOff: false, forcePlay: false, swallow: false, saveTimer: 0, openReq: 0, skipped: new Set(), skipTo: 0, onMeta: null,
    wantPlay: true, idleTimer: 0, prepTimer: 0, prepReq: 0, audio: null, src: 'en', target: 'pt-BR', title: '', cueReq: 0,
    vocabMap: new Map(), prewarmed: false, pw: null, shadowing: false, shadowDelay: 'auto', shadowTimer: 0, shadowWaitCue: -1,
    autoNextTriggered: false, autoNextTimer: 0, autoNext: null, autoNextNotified: false, autoNextToastTimer: 0, stallTimer: 0, stallRecoverTimer: 0, stalledSent: false,
    cueLoading: false, cueSeekPending: false, discordSeekTimer: 0, anilistNotified: new Set(),
    ms: null, streamInfo: null, msFallbackTried: false, msUsingDirect: false };
  const LS_VOL = 'aiyori-hub-volume';
  const AUDIO_LS = 'aiyori-hub-audio';
  const ISO = { jpn: 'ja', eng: 'en', por: 'pt', spa: 'es', fre: 'fr', fra: 'fr', ger: 'de', deu: 'de', ita: 'it', kor: 'ko', chi: 'zh', zho: 'zh', rus: 'ru' };

  function readAudioMap() {
    try {
      const raw = JSON.parse(localStorage.getItem(AUDIO_LS) || '{}');
      return raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
    } catch { return {}; }
  }
  function savedLocalAudio(fileId) {
    const v = readAudioMap()[fileId];
    return typeof v === 'number' && Number.isFinite(v) ? v : null;
  }
  function saveLocalAudio(fileId, index) {
    if (!fileId) return;
    try {
      const map = readAudioMap();
      delete map[fileId];
      map[fileId] = index;
      const keys = Object.keys(map);
      if (keys.length > 200) keys.slice(0, keys.length - 200).forEach((k) => { delete map[k]; });
      localStorage.setItem(AUDIO_LS, JSON.stringify(map));
    } catch { /* localStorage indisponível */ }
  }

  const { api, h, toast, title } = window.AiyoriHub;
  const look = window.AiyoriLook;
  const bar = window.AiyoriBar;
  const menu = window.AiyoriMenu;
  const prefs = window.AiyoriPrefs;
  const v = () => $('pl-video');
  const playTime = () => ((S.ms && S.ms.kind === 'fmp4') ? S.ms.offset : 0) + (v().currentTime || 0);
  const playDuration = () => {
    if (S.ms && S.ms.duration > 0) return S.ms.duration;
    const vd = v().duration;
    if (Number.isFinite(vd) && vd > 0) return vd;
    return (S.info && S.info.duration) || 0;
  };
  function seekTo(targetSec) {
    const dur = playDuration();
    const clamped = Math.max(0, dur > 0 ? Math.min(dur, targetSec) : targetSec);
    if (S.ms && S.ms.kind === 'fmp4') {
      const vid = v();
      const buf = vid.buffered;
      let localEnd = 0;
      for (let i = 0; i < buf.length; i++) {
        if (buf.start(i) <= (vid.currentTime || 0) + 0.5 && buf.end(i) >= (vid.currentTime || 0)) {
          localEnd = buf.end(i);
          break;
        }
      }
      if (clamped >= S.ms.offset && clamped <= S.ms.offset + Math.max(0, localEnd - 0.5)) {
        vid.currentTime = clamped - S.ms.offset;
        return;
      }
      S.wantPlay = !vid.paused;
      startMediastream(clamped, ++S.prepReq, S.ms.requestedMode);
      return;
    }
    v().currentTime = clamped;
  }
  // tempo na legenda = tempo do vídeo − sincronia (positiva atrasa a legenda)
  const cueTime = () => playTime() - look.offset();
  const videoTime = (t) => Math.max(0, t + look.offset());
  // celular/tela pequena: explicação, Aa e Legendas viram bottom sheets dentro de #player (vale em tela cheia e paisagem)
  const sheetMode = () => window.matchMedia('(max-width: 767px), (max-height: 540px)').matches;

  let study = null;
  const subs = window.AiyoriPlayerSubs.create({
    S, $, T, v, api, h, put: window.AiyoriHub.put, toast, look, menu, prefs, LANGS: window.AiyoriHub.LANGS,
    cueTime, note, wake, closeQueue,
    trackName: (s) => trackName(s),
    audioOptions: () => audioOptions(),
    setSubOff,
    onToggleShadowing: () => study.toggleShadowing(),
    onTick: () => tick(),
  });
  study = window.AiyoriPlayerStudy.create({
    S, $, T, v, api, h, toast, cueTime, videoTime, subs, sheetMode,
  });

  const { loadCues, stopCueChain, refreshCues, cueAt, renderCue, syncChanged, ccOpen, updateCcButton, renderCc, openCc, closeCc, toggleCc, uploadSub } = subs;
  const { syncVocabMap, clearShadowTimer, toggleShadowing, checkShadowing, explain, place, hidePop, saveVocab, jump, repeat } = study;

  // ---------- abrir / fechar ----------
  async function open(fileId) {
    const req = ++S.openReq;
    stopCueChain();
    S.file = fileId; S.info = null; S.cues = []; S.cur = -1; S.audio = null;
    S.aux = []; S.acur = -1; S.auxInfo = null; S.track = ''; S.lastTrack = ''; S.mediaId = null; S.skipped = new Set();
    S.prewarmed = false; dropPrewarm(); S.shadowWaitCue = -1; clearShadowTimer();
    S.autoNextTriggered = false; dropAutoNext();
    S.streamInfo = null; S.msFallbackTried = false; S.msUsingDirect = false; setStreamBadge('');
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
    S.cinema = S.info.cinema ? fileId : null;
    $('pl-keep').hidden = !S.cinema; $('pl-keep').disabled = false;
    $('pl-ep').textContent = f.episode != null ? T('p.episode', { n: f.episode }) : (S.info.origin ? '' : f.name);
    episodeTitle(req, f);
    if (!S.cinema && !S.info.origin) {
      try {
        const si = await api(`/api/episodes/${fileId}/stream-info`);
        if (req !== S.openReq) return;
        S.streamInfo = si || null;
      } catch { S.streamInfo = null; }
    }
    const list = (S.info && S.info.audio) || [];
    const valid = (idx) => idx != null && list.some((a) => a.index === idx);
    const chosen = valid(S.info.saved_audio) ? S.info.saved_audio
      : (valid(savedLocalAudio(fileId)) ? savedLocalAudio(fileId) : preferredAudio());
    const defA = list.length ? defaultAudio() : null;
    S.audio = (chosen != null && defA && chosen === defA.index) ? null : (chosen != null ? chosen : null);
    bar.setChapters(S.info.chapters, S.info.duration);
    if (!S.cinema && !S.info.origin) {
      api(`/api/episodes/${fileId}/skip-times`).then((r) => {
        if (req !== S.openReq || !S.info) return;
        const segs = (r && r.segments) || [];
        if (!segs.length) return;
        S.info.chapters = mergeSkipTimeline(S.info.chapters || [], segs, S.info.duration || v().duration || 0);
        bar.setChapters(S.info.chapters, S.info.duration);
        menu.refresh();
        updateSkip();
      }).catch(() => {});
    }
    syncEpisodeButtons(); menu.refresh();
    S.startPos = f.position > 5 && (!f.duration || f.position / f.duration < 0.95) ? f.position : 0;
    await startVideo(S.startPos);
    if (req !== S.openReq) return;
    sendDiscordPresence('switch');
    const def = defaultSubTrack();
    if (def) {
      S.lastTrack = def.key;
      if (S.subOff) { S.track = def.key; renderCue(); updateCcButton(); }
      else loadCues(def.key);
    } else note(T('p.no_text_sub'));
  }

  /** Título do episódio vem do AniList/AniZip; nunca atrasa a abertura. */
  async function episodeTitle(req, f) {
    if (!f.media_id || f.episode == null) return;
    try {
      const r = await api(`/api/media/${f.media_id}/episodes`);
      const item = r.items.find((x) => x.number === f.episode);
      if (req === S.openReq && item && item.title) { $('pl-sub').textContent = item.title; syncMediaSession(); }
    } catch { /* sem título: o cabeçalho continua válido */ }
  }

  /** Para o vídeo atual sem fechar o player (fechar ou trocar de episódio). */
  function unload() {
    saveProgress();
    clearShadowTimer();
    S.prepReq++; S.openReq++; S.cueReq++;
    stopCueChain();
    stopHls();
    stopMediastream();
    stopCinema();
    setStreamBadge('');
    S.streamInfo = null; S.msFallbackTried = false; S.msUsingDirect = false;
    clearTimeout(S.prepTimer); clearInterval(S.saveTimer);
    clearTimeout(S.discordSeekTimer); S.discordSeekTimer = 0;
    clearAutoNextTimers(); dropAutoNext();
    if (window.AiyoriTTS) window.AiyoriTTS.stop();
    S.file = null; S.info = null;
    media.clear();
    const vid = v(); dropMeta(); vid.pause(); vid.removeAttribute('src'); vid.load();
    hidePop(); $('pl-helpbox').hidden = true; look.closePanel(); closeCc(); menu.close(); closeQueue();
    bar.destroy();
  }

  function discordPayload(event) {
    if (!S.file || !S.info) return null;
    const f = S.info.file || {};
    const o = S.info.origin || null;
    const m = S.info.media || null;
    const isCinema = Boolean(S.cinema || o);
    const kind = o ? (o.type === 'series' ? 'series' : 'movie') : (isCinema ? 'movie' : 'anime');
    const vid = v();
    const duration = playDuration() || f.duration || 0;
    const position = playTime();
    const paused = event === 'pause' ? true : (event === 'play' ? false : Boolean(vid.paused));
    return {
      kind,
      is_cinema: isCinema,
      title: S.title || (o && o.title) || f.title || f.name || '',
      year: o ? (o.year ?? null) : null,
      season: o ? (o.season ?? null) : (f.season ?? null),
      episode: o ? (o.episode ?? null) : (f.episode ?? null),
      episode_title: (($('pl-sub') && $('pl-sub').textContent) || '').trim(),
      poster_url: (o && o.poster) || (m && m.cover) || '',
      position,
      duration,
      paused,
      event,
    };
  }

  function sendDiscordPresence(event) {
    const body = discordPayload(event);
    if (!body) return;
    if (S.discordSeekTimer) { clearTimeout(S.discordSeekTimer); S.discordSeekTimer = 0; }
    if (event === 'seek') {
      S.discordSeekTimer = setTimeout(() => {
        S.discordSeekTimer = 0;
        const latest = discordPayload('seek');
        if (latest) api('/api/discord/presence', { method: 'POST', body: latest }).catch(() => {});
      }, 3000);
      return;
    }
    api('/api/discord/presence', { method: 'POST', body }).catch(() => {});
  }

  function clearDiscordPresence(useBeacon = false) {
    if (S.discordSeekTimer) { clearTimeout(S.discordSeekTimer); S.discordSeekTimer = 0; }
    if (useBeacon && navigator.sendBeacon) {
      navigator.sendBeacon('/api/discord/clear', new Blob(['{}'], { type: 'application/json' }));
      return;
    }
    api('/api/discord/clear', { method: 'POST', keepalive: true }).catch(() => {});
  }

  /** Fim da sessão de streaming: o servidor para o torrent/proxy e apaga os temporários. */
  function stopCinema() {
    const sid = S.cinema; S.cinema = null;
    $('pl-keep').hidden = true;
    // encerra só depois do último progresso: sem a sessão, o servidor recusaria a posição final
    if (sid) Promise.resolve(S.saving).then(() => api(`/api/cinema/play/${sid}/stop`, { method: 'POST', keepalive: true })).catch(() => {});
  }
  window.addEventListener('pagehide', () => {
    if (S.cinema && navigator.sendBeacon) navigator.sendBeacon(`/api/cinema/play/${S.cinema}/stop`);
    if (S.file) clearDiscordPresence(true);
  });
  $('pl-keep').addEventListener('click', async () => {
    if (!S.cinema) return;
    $('pl-keep').disabled = true;
    try { await api(`/api/cinema/play/${S.cinema}/keep`, { method: 'POST' }); toast(T('movies.keep_ok'), 'ok'); }
    catch (e) { toast(e.message, 'bad'); $('pl-keep').disabled = false; }
  });

  function close() {
    cancelPrewarm();
    clearDiscordPresence(false);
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
    if (before.startsWith('#/movies')) return;   // o player abriu sobre a página do título
    if (mediaId) { if (before !== `#/media/${mediaId}`) location.hash = `#/media/${mediaId}`; return; }
    if (history.length > 1) history.back(); else location.hash = '#/';
  }

  // ---------- faixas ----------
  const KIND_SFX = { sidecar: 'cc.sfx_external', upload: 'cc.sfx_upload', external: 'cc.sfx_ready' };
  /** Nome da faixa de legenda: o servidor manda só o nome; o sufixo (externa/upload/pronta) é traduzido aqui. */
  const trackName = (s) => `${s.label || T('cc.track_n', { n: parseInt(String(s.key).slice(1), 10) || 0 })}${KIND_SFX[s.kind] ? ` (${T(KIND_SFX[s.kind])})` : ''}`;
  const defaultSubTrack = () => {
    const subs = (S.info && S.info.subtitles) || [];
    return subs.find((s) => s.text && s.key === S.info.original)
      || subs.find((s) => s.text && s.default) || subs.find((s) => s.text) || null;
  };
  const trackMeta = (s) => [s.lang || s.code, s.codec ? String(s.codec).toUpperCase() : ''].filter(Boolean).join(' · ');
  const trackOptions = () => ((S.info && S.info.subtitles) || []).map((s) => {
    const meta = trackMeta(s);
    return [s.key, `${trackName(s)}${meta ? ` [${meta}]` : ''}${s.text ? '' : ` (${T('cc.image')})`}`, !s.text];
  });
  const audioOptions = () => ((S.info && S.info.audio) || []).map((x) => {
    const meta = [x.lang, x.codec ? String(x.codec).toUpperCase() : '', x.channels || ''].filter(Boolean).join(' · ');
    return [x.index, `${x.label}${meta ? ` [${meta}]` : ''}`];
  });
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

  function setSubOff(off, showNote = false) {
    const next = !!off;
    prefs.set({ sub_off: next });
    if (showNote) note(next ? T('p.subs_off') : T('p.subs_on'), 1200);
  }

  function setTrack(key) {
    if (!key) { setSubOff(true); return; }
    S.lastTrack = key;
    if (S.subOff) prefs.set({ sub_off: false });
    api(`/api/files/${S.file}/subtitles/select`, { method: 'POST', body: { original: key } }).catch((e) => toast(T('p.track_unsaved', { err: e.message }), 'bad'));
    loadCues(key);
  }

  function setAudio(index) {
    if (index === currentAudio()) return;
    const at = playTime(); S.wantPlay = !v().paused;
    S.audio = defaultAudio() && index === defaultAudio().index ? null : index;
    saveLocalAudio(S.file, index);
    api(`/api/files/${S.file}/audio`, { method: 'POST', body: { audio: index } }).catch(() => {});
    const found = audioOptions().find(([k]) => k === index);
    note(T('p.audio_switched', { name: found ? found[1] : String(index) }), 1800);
    menu.refresh();
    if (ccOpen()) renderCc();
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
  // teclas de mídia do teclado/fones: título, capa e ações no sistema
  const media = window.AiyoriUX.createMediaSession(navigator.mediaSession, window.MediaMetadata);
  function syncMediaSession() {
    if (!S.file || !S.info) return;
    const f = S.info.file || {};
    const o = S.info.origin || null;
    const m = S.info.media || null;
    const skip = (dir) => (d) => seekTo(playTime() + dir * ((d && d.seekOffset) || 10));
    const jump = (delta) => (neighbor(delta) ? () => switchTo(neighbor(delta)) : null);
    media.set({
      title: S.title || f.name || '',
      artist: [f.episode != null ? T('p.episode', { n: f.episode }) : '', $('pl-sub').textContent].filter(Boolean).join(' · '),
      album: 'Aiyori Hub',
      artwork: (o && o.poster) || (m && ((m.coverImage && (m.coverImage.extraLarge || m.coverImage.large)) || m.cover)) || '',
    }, {
      play: () => { v().play().catch(() => {}); }, pause: () => v().pause(),
      seekbackward: skip(-1), seekforward: skip(1), previoustrack: jump(-1), nexttrack: jump(1),
    });
  }

  function syncEpisodeButtons() {
    syncMediaSession();
    $('pl-prevep').disabled = !neighbor(-1);
    $('pl-nextep').disabled = !neighbor(1);
    $('pl-queuebtn').disabled = queue().length < 2;
  }
  function switchTo(entry) {
    if (!entry || entry.id === S.file) return;
    if (S.pw && S.pw.id !== entry.id) cancelPrewarm();   // indo para o próprio próximo: aproveita o job
    unload(); open(entry.id);
  }

  // ---------- pré-preparo do próximo episódio ----------
  function dropPrewarm() {
    if (S.pw) clearTimeout(S.pw.timer);
    S.pw = null;
    const b = $('pl-nextep');
    b.classList.remove('next-ready');
    b.title = T('pl.next'); b.setAttribute('aria-label', T('pl.next'));
  }

  function cancelPrewarm() {
    const pw = S.pw;
    if (pw && !pw.ready) api(`/api/player/prewarm/cancel?file_id=${pw.id}`, { method: 'POST', keepalive: true }).catch(() => {});
    dropPrewarm();
  }
  window.addEventListener('pagehide', () => {
    if (S.pw && !S.pw.ready && navigator.sendBeacon) navigator.sendBeacon(`/api/player/prewarm/cancel?file_id=${S.pw.id}`);
  });

  async function startPrewarm() {
    const next = neighbor(1);
    if (!next || S.cinema || prefs.get().prewarm_next === false) return;
    const pw = S.pw = { id: next.id, ready: false, timer: 0 };
    const check = (st) => {
      if (S.pw !== pw) return;
      if (st.state === 'ready') {
        pw.ready = true;
        const b = $('pl-nextep');
        b.classList.add('next-ready');
        b.title = T('p.next_ready'); b.setAttribute('aria-label', `${T('pl.next')}: ${T('p.next_ready')}`);
      } else if (['waiting', 'video', 'subtitles'].includes(st.state)) {
        pw.timer = setTimeout(() => api(`/api/player/prewarm/status?file_id=${pw.id}`).then(check).catch(() => {}), 3000);
      }
    };
    try {
      check(await api('/api/player/prewarm', { method: 'POST',
        body: { file_id: next.id, caps: clientCaps(), audio_pref: prefs.get().audio_pref, target: S.target } }));
    } catch { /* sem pré-preparo: o próximo abre normalmente */ }
  }

  // ---------- auto-download do próximo episódio (aria2) ----------
  function bufferedAhead() {
    const vid = v();
    const t = vid.currentTime || 0;
    for (let i = 0; i < vid.buffered.length; i++) {
      if (vid.buffered.start(i) <= t + 0.5 && vid.buffered.end(i) >= t) {
        return Math.max(0, vid.buffered.end(i) - t);
      }
    }
    return 0;
  }

  function clearAutoNextTimers() {
    if (S.autoNextTimer) { clearTimeout(S.autoNextTimer); S.autoNextTimer = 0; }
    if (S.autoNextToastTimer) { clearTimeout(S.autoNextToastTimer); S.autoNextToastTimer = 0; }
    if (S.stallTimer) { clearTimeout(S.stallTimer); S.stallTimer = 0; }
    if (S.stallRecoverTimer) { clearTimeout(S.stallRecoverTimer); S.stallRecoverTimer = 0; }
    S.stalledSent = false;
  }

  function hideAutoNextToast() {
    if (S.autoNextToastTimer) { clearTimeout(S.autoNextToastTimer); S.autoNextToastTimer = 0; }
    const box = $('pl-next-toast');
    if (box) box.hidden = true;
  }

  function showAutoNextToast(ep) {
    const box = $('pl-next-toast');
    const txt = $('pl-next-toast-text');
    if (!box || !txt) return;
    if (S.autoNextToastTimer) clearTimeout(S.autoNextToastTimer);
    txt.textContent = T('p.next_auto_started', { ep });
    box.hidden = false;
    S.autoNextToastTimer = setTimeout(() => {
      S.autoNextToastTimer = 0;
      box.hidden = true;
    }, 3200);
  }

  function dropAutoNext() {
    clearAutoNextTimers();
    S.autoNext = null;
    S.autoNextNotified = false;
    hideAutoNextToast();
    const pill = $('pl-next-status');
    const txt = $('pl-next-status-text');
    if (pill) { pill.hidden = true; pill.classList.remove('ready', 'paused'); }
    if (txt) txt.textContent = '';
  }

  function refreshQueueAfterAutoNext(fid) {
    if (!fid || S.file !== fid) return;
    api(`/api/files/${fid}`).then((fresh) => {
      if (S.file !== fid || !S.info || !fresh) return;
      if (Array.isArray(fresh.queue) && fresh.queue.length) {
        S.info.queue = fresh.queue;
        syncEpisodeButtons();
      }
    }).catch(() => {});
  }

  function applyAutoNextStatus(st, fileId) {
    if (!st || S.file !== fileId) return;
    S.autoNext = st;
    const pill = $('pl-next-status');
    const txt = $('pl-next-status-text');
    if (!pill || !txt) return;
    const ep = st.next_episode != null ? st.next_episode : '';
    const pct = Math.max(0, Math.min(100, Math.round(Number(st.progress || 0) * 100)));
    pill.classList.remove('ready', 'paused');
    if (st.state === 'searching') {
      pill.hidden = false;
      txt.textContent = T('p.next_searching', { ep });
      pollAutoNext(fileId);
    } else if (st.state === 'throttled' || st.state === 'full_speed') {
      pill.hidden = false;
      txt.textContent = T('p.next_downloading', { ep, pct });
      if (!S.autoNextNotified && ep !== '') {
        S.autoNextNotified = true;
        showAutoNextToast(ep);
      }
      pollAutoNext(fileId);
    } else if (st.state === 'paused_on_stall') {
      pill.hidden = false;
      pill.classList.add('paused');
      txt.textContent = T('p.next_paused_stall', { ep });
      pollAutoNext(fileId);
    } else if (st.state === 'prewarm') {
      pill.hidden = false;
      txt.textContent = T('p.next_preparing', { ep });
      pollAutoNext(fileId);
    } else if (st.state === 'ready') {
      pill.hidden = false;
      pill.classList.add('ready');
      txt.textContent = T('p.next_ready');
      const b = $('pl-nextep');
      b.classList.add('next-ready');
      b.title = T('p.next_ready'); b.setAttribute('aria-label', `${T('pl.next')}: ${T('p.next_ready')}`);
      if (st.next_file_id && !queue().some((q) => q.id === st.next_file_id)) refreshQueueAfterAutoNext(fileId);
    } else if (st.state === 'waiting_stream') {
      pill.hidden = true;
      S.autoNextTimer = setTimeout(() => {
        if (S.file === fileId) triggerAutoNext(v().duration ? v().currentTime / v().duration : 0.45);
      }, 15000);
    } else {
      if (st.state === 'low_disk_space') note(T('p.next_low_disk'), 5000);
      pill.hidden = true;
    }
  }

  function pollAutoNext(fileId) {
    clearTimeout(S.autoNextTimer);
    S.autoNextTimer = setTimeout(() => {
      if (S.file !== fileId) return;
      api(`/api/player/auto-next/status?file_id=${encodeURIComponent(fileId)}`)
        .then((st) => applyAutoNextStatus(st, fileId))
        .catch(() => {});
    }, 3000);
  }

  async function triggerAutoNext(done) {
    const fileId = S.file;
    if (!fileId) return;
    try {
      const st = await api('/api/player/auto-next/trigger', {
        method: 'POST',
        body: {
          file_id: fileId,
          progress: done,
          buffered_ahead: bufferedAhead(),
          caps: clientCaps(),
          audio_pref: prefs.get().audio_pref,
          target: S.target,
        },
      });
      applyAutoNextStatus(st, fileId);
    } catch { /* erro transitório não interfere na reprodução */ }
  }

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
      if (window.Hls) hlsLib = true;
      else if (!(S.info && S.info.hls_js)) hlsLib = false;
      else {
        hlsLib = await new Promise((resolve) => {
          const s = document.createElement('script');
          s.src = '/vendor/hls.min.js';
          s.onload = () => resolve(!!window.Hls);
          s.onerror = () => resolve(false);
          document.head.appendChild(s);
        });
      }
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

  function setStreamBadge(kind) {
    const el = $('pl-stream-badge');
    if (!el) return;
    el.classList.remove('is-remux', 'is-transcode');
    if (!kind) { el.hidden = true; el.textContent = ''; return; }
    const map = { direct: 'ms.badge_direct', remux: 'ms.badge_remux', transcode: 'ms.badge_transcode' };
    el.textContent = T(map[kind] || 'ms.badge_direct');
    if (kind === 'remux') el.classList.add('is-remux');
    else if (kind === 'transcode') el.classList.add('is-transcode');
    el.hidden = false;
  }

  function stopMediastream() {
    const ms = S.ms; S.ms = null;
    if (!ms) return;
    if (ms.inst) { try { ms.inst.destroy(); } catch { /* já destruído */ } }
    api(`/api/mediastream/${ms.sessionId}/stop`, { method: 'POST', keepalive: true }).catch(() => {});
  }
  window.addEventListener('pagehide', () => {
    if (S.ms && navigator.sendBeacon) navigator.sendBeacon(`/api/mediastream/${S.ms.sessionId}/stop`);
  });

  function effectiveVideoQuality() {
    const p = prefs.get();
    const q = p.video_quality || 'source';
    if (!prefs.isLocal() && q === 'source') {
      const cfg = prefs.config() || {};
      if (cfg.mediastream_lan_quality && cfg.mediastream_lan_quality !== 'source') return cfg.mediastream_lan_quality;
    }
    return q;
  }

  async function startMediastream(at, req, forcedMode = null) {
    stopHls();
    stopMediastream();
    S.msUsingDirect = false;
    const fid = S.file;
    const audio = currentAudio();
    const quality = effectiveVideoQuality();
    const mode = forcedMode || (quality !== 'source' ? 'transcode' : 'auto');
    loadingText(T('ms.starting'));
    let res;
    try {
      res = await api('/api/mediastream/start', {
        method: 'POST',
        body: {
          episode_id: fid,
          audio_index: audio,
          start_seconds: Math.max(0, Number(at || 0)),
          quality,
          mode,
        },
      });
    } catch (e) {
      if (req === S.prepReq) { loadingText(null); note(e.message || T('p.cannot_play')); }
      return false;
    }
    if (req !== S.prepReq) {
      api(`/api/mediastream/${res.session_id}/stop`, { method: 'POST', keepalive: true }).catch(() => {});
      return true;
    }
    const engine = await hlsEngine();
    if (req !== S.prepReq) {
      api(`/api/mediastream/${res.session_id}/stop`, { method: 'POST', keepalive: true }).catch(() => {});
      return true;
    }
    const vid = v(); dropMeta();
    const kind = engine ? 'hls' : 'fmp4';
    S.ms = {
      sessionId: res.session_id,
      kind,
      offset: kind === 'fmp4' ? Number(res.start_offset || 0) : 0,
      duration: Number(res.duration || (S.info && S.info.duration) || 0),
      mode: res.mode,
      requestedMode: mode,
      quality: res.quality,
      inst: null,
    };
    setStreamBadge(res.mode === 'transcode' ? 'transcode' : 'remux');
    S.onMeta = () => {
      S.onMeta = null;
      loadingText(null);
      if (kind === 'hls' && at) vid.currentTime = at;
      vid.playbackRate = prefs.get().speed;
      if (S.wantPlay) vid.play().catch(() => { note(T('p.click_play'), 4000); wake(); });
      else wake();
    };
    vid.addEventListener('loadedmetadata', S.onMeta, { once: true });
    if (engine === 'hlsjs') {
      const inst = new window.Hls({ startPosition: at || -1 });
      S.ms.inst = inst;
      inst.on(window.Hls.Events.ERROR, (_e, d) => { if (d.fatal) { loadingText(null); note(T('p.cannot_play')); } });
      inst.loadSource(res.playlist_url); inst.attachMedia(vid);
    } else if (engine === 'native') {
      vid.src = res.playlist_url;
    } else {
      vid.src = res.stream_url;
      bar.setSource('');
    }
    clearInterval(S.saveTimer);
    S.saveTimer = setInterval(saveProgress, 10000);
    return true;
  }

  async function startVideo(at) {
    if (!S.file) return;                  // player fechado antes do preparo começar
    stopHls();
    stopMediastream();
    S.msUsingDirect = false;
    const audio = S.audio;
    const q = `?${audio != null ? `audio=${audio}&` : ''}caps=${clientCaps()}`;
    clearTimeout(S.prepTimer);
    const req = ++S.prepReq;              // fechar ou trocar o áudio descarta respostas antigas
    const base = `/api/files/${S.file}`;
    const isLocalFile = !S.cinema && !(S.info && S.info.origin);
    if (isLocalFile && S.streamInfo) {
      const vMode = prefs.get().video_mode || 'auto';
      const vQuality = effectiveVideoQuality();
      const dec = S.streamInfo.decision || 'direct';
      const canMs = !!S.streamInfo.available;
      if (canMs && (vMode === 'hls' || vQuality !== 'source' || (vMode === 'auto' && (dec === 'remux' || dec === 'transcode')) || (vMode === 'auto' && S.audio != null))) {
        const started = await startMediastream(at, req, vMode === 'hls' ? 'auto' : null);
        if (started) return;
        if (req !== S.prepReq) return;
      } else if (vMode === 'direct' || (vMode === 'auto' && dec === 'direct' && S.audio == null)) {
        if (S.info && S.info.mode === 'direct') {
          loadingText(null);
          S.msUsingDirect = true;
          setStreamBadge('direct');
          const vid = v(); dropMeta();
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
          return;
        }
      }
    }
    const needHls = !S.info || S.info.mode === 'transcode'
      || (S.info.cinema && (audio != null || S.info.mode !== 'direct'));
    if (needHls && await startHls(at, req, q)) return;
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
    const dur = playDuration();
    if (!S.file || !dur || !isFinite(dur)) return;
    S.saving = api('/api/progress', { method: 'POST', body: { file_id: S.file, position: playTime(), duration: dur }, keepalive: true })
      .then((res) => {
        const al = res && res.anilist;
        if (!al || !al.triggered) return;
        const ep = al.progress;
        if (al.token_expired) toast(T('al.toast_expired', { ep }), 'bad');
        else if (al.queued) toast(T('al.toast_queued', { ep }), '');
        else if (al.synced) toast(T('al.toast_synced', { ep }), 'ok');
      })
      .catch(() => {});
    return S.saving;
  }

  // ---------- legendas ----------
  function tick() {
    if (!S.file) return;
    const vid = v();
    const dur = playDuration();
    const curPos = playTime();
    const done = dur ? curPos / dur : 0;
    if (!S.autoNextTriggered && dur > 30 && done >= 0.45) {
      S.autoNextTriggered = true;
      triggerAutoNext(done);
    }
    // 70% ou menos de 4 min restantes (nunca antes de 30%, para vídeos curtos)
    if (!S.prewarmed && dur > 30 && done >= 0.3 && (done >= 0.7 || dur - curPos < 240)) {
      S.prewarmed = true;
      startPrewarm();
    }
    // Sincronização automática AniList (apenas animes, uma vez por episódio por sessão aos >= 85%)
    if (!S.cinema && !(S.info && S.info.origin) && S.mediaId && S.info && S.info.file && S.info.file.episode != null
        && dur > 30 && done >= 0.85 && !S.anilistNotified.has(S.file)) {
      S.anilistNotified.add(S.file);
      saveProgress();
    }
    const t = cueTime() + 0.05;
    if (checkShadowing(vid, t)) return;
    const i = cueAt(S.cues, t);
    const a = S.aux.length ? cueAt(S.aux, t - look.auxOffset()) : -1;   // tradução com sync próprio
    if (i !== S.cur || a !== S.acur) { S.cur = i; S.acur = a; renderCue(); }
  }

  // ---------- UI ----------
  const FILTERS = { original: '', sharp: 'url(#pl-sharpen)', vivid: 'saturate(1.25) contrast(1.07)', soft: 'contrast(.95) saturate(.96) blur(.4px)' };

  /** Reflete as preferências (menu, wizard ou Alt+D/I) no player. */
  function applyPrefs() {
    const p = prefs.get();
    const prevOff = S.subOff;
    S.student = p.student_mode; S.invert = p.invert; S.display = p.sub_display === 'single' ? 'single' : 'dual';   // valor inválido/antigo cai no padrão ativo
    S.subOff = !!p.sub_off;
    const vid = v();
    vid.defaultPlaybackRate = p.speed; vid.playbackRate = p.speed;
    vid.style.filter = FILTERS[p.visual_profile] || '';
    if (S.file && S.subOff !== prevOff) {
      if (S.subOff) {
        S.cueReq++;
        stopCueChain();
        S.cueLoading = false; S.cueSeekPending = false;
        note('');
      } else {
        const key = S.track || S.lastTrack || (defaultSubTrack() && defaultSubTrack().key) || '';
        if (key) loadCues(key);
      }
    }
    renderCue(); updateSkip(); updateCcButton();
  }

  const skipSegKey = (ch) => (ch ? `${ch.kind}:${Math.round(ch.start)}` : '');

  function mergeSkipTimeline(baseChapters, segments, duration) {
    const skips = (segments || [])
      .filter((s) => s && typeof s.start === 'number' && typeof s.end === 'number' && s.end > s.start && s.type)
      .map((s) => ({
        start: Math.max(0, s.start),
        end: duration > 0 ? Math.min(s.end, duration) : s.end,
        title: s.title || '',
        kind: s.type,
        source: s.source || 'aniskip',
      }))
      .filter((s) => s.end - s.start >= 1);
    if (!skips.length) return baseChapters || [];
    const skipKinds = new Set(skips.map((s) => s.kind));
    const kept = (baseChapters || []).filter((c) => c && !skipKinds.has(c.kind) && !skips.some((s) => c.start < s.end && c.end > s.start));
    return [...kept, ...skips].sort((a, b) => a.start - b.start);
  }

  /** Capítulos embutidos e trechos AniSkip (op/ed/recap/preview). O automático pula uma vez; se voltar, vira botão. */
  function updateSkip() {
    const b = $('pl-skip'); const t = playTime(); const mode = prefs.get().skip_mode;
    const ch = S.file && mode !== 'off' ? bar.chapterAt(t) : null;
    if (!ch || ch.kind === 'episode' || t < ch.start || t >= ch.end - 0.5) { if (!b.hidden) b.hidden = true; return; }
    const name = ch.kind === 'op' ? T('p.skip_intro')
      : ch.kind === 'ed' ? T('p.skip_outro')
      : ch.kind === 'recap' ? T('p.skip_recap')
      : ch.kind === 'preview' ? T('p.skip_preview')
      : T('p.skip_intro');
    const segKey = skipSegKey(ch);
    const canAuto = mode === 'auto' && (ch.kind === 'op' || ch.kind === 'ed');
    if (canAuto && !S.skipped.has(segKey) && !v().paused && !bar.isDragging()) {
      S.skipped.add(segKey); b.hidden = true; seekTo(ch.end);
      note(T('p.skipping', { name }), 2000);
      return;
    }
    S.skipTo = ch.end;
    const label = T('p.skip_btn', { name });
    if (b.textContent !== label) b.textContent = label;   // timeupdate: sem reescrever o mesmo texto
    if (b.hidden) b.hidden = false;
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
        if (x < 0.4) { seekTo(playTime() - 10); seekFlash('l', -10); }
        else if (x > 0.6) { seekTo(playTime() + 10); seekFlash('r', 10); }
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
    bar.init(vid, {
      onWake: wake,
      getTime: playTime,
      getDuration: playDuration,
      onSeek: (t) => seekTo(t),
      onSeekEnd: (t) => { const ch = bar.chapterAt(t); if (ch) S.skipped.add(skipSegKey(ch)); updateSkip(); },
    });
    menu.init({
      tracks: trackOptions, track: () => S.track, setTrack, audios: audioOptions, audio: currentAudio, setAudio,
      hasMediastream: () => Boolean(S.file && !S.cinema && !(S.info && S.info.origin)),
      videoMode: () => prefs.get().video_mode || 'auto',
      setVideoMode: (m) => { prefs.set({ video_mode: m }); if (S.file) { S.msFallbackTried = false; startVideo(playTime()); } },
      videoQuality: () => prefs.get().video_quality || 'source',
      setVideoQuality: (q) => { prefs.set({ video_quality: q }); if (S.file) { S.msFallbackTried = false; startVideo(playTime()); } },
      chapters: () => (S.info && S.info.chapters) || [], delay: look.delay, setDelay: look.set,
      openCc, openLook: () => { closeCc(); closeQueue(); look.togglePanel(); wake(); },
      openHelp: () => { if (window.AiyoriShortcuts) window.AiyoriShortcuts.openModal($('player')); else $('pl-helpbox').hidden = false; },
      closePlayer: exitEpisode,
      downloadPhone: window.AiyoriOffline ? () => { if (S.file) window.AiyoriOffline.openSheet(S.file, $('pl-title') ? $('pl-title').textContent : ''); } : null,
      redoOnboarding: () => { close(); window.AiyoriOnboarding.open(); },
    });
    prefs.onChange(applyPrefs);
    vid.addEventListener('volumechange', syncVolume);
    syncVolume();
    for (const ev of ['play', 'pause', 'emptied']) vid.addEventListener(ev, () => $('player').classList.toggle('playing', !vid.paused));
    vid.addEventListener('play', () => { wake(); sendDiscordPresence('play'); media.state('playing'); });
    vid.addEventListener('waiting', () => {
      if (!S.file || !S.cinema || !S.autoNext) return;
      if (!['throttled', 'full_speed'].includes(S.autoNext.state)) return;
      if (S.stallRecoverTimer) { clearTimeout(S.stallRecoverTimer); S.stallRecoverTimer = 0; }
      if (S.stallTimer || S.stalledSent) return;
      const fid = S.file;
      S.stallTimer = setTimeout(() => {
        S.stallTimer = 0;
        if (S.file !== fid || !S.cinema) return;
        S.stalledSent = true;
        api('/api/player/auto-next/stall', { method: 'POST', body: { file_id: fid, stalled: true } })
          .then((st) => applyAutoNextStatus(st, fid))
          .catch(() => {});
      }, 2000);
    });
    vid.addEventListener('playing', () => {
      if (S.stallTimer) { clearTimeout(S.stallTimer); S.stallTimer = 0; }
      if (!S.stalledSent || !S.file) return;
      if (S.stallRecoverTimer) clearTimeout(S.stallRecoverTimer);
      const fid = S.file;
      S.stallRecoverTimer = setTimeout(() => {
        S.stallRecoverTimer = 0;
        if (S.file !== fid || vid.paused || vid.readyState < 3) return;
        if (S.cinema && bufferedAhead() < 3) return;
        S.stalledSent = false;
        api('/api/player/auto-next/stall', { method: 'POST', body: { file_id: fid, stalled: false } })
          .then((st) => applyAutoNextStatus(st, fid))
          .catch(() => {});
      }, 1500);
    });
    vid.addEventListener('timeupdate', updateSkip);
    vid.addEventListener('click', () => { if (!S.swallow) togglePlay(); });
    vid.addEventListener('dblclick', fullscreen);
    $('pl-play').addEventListener('click', togglePlay);
    $('pl-mute').addEventListener('click', toggleMute);
    $('pl-vol').addEventListener('input', (e) => { vid.volume = Number(e.target.value); vid.muted = false; });
    $('pl-prevep').addEventListener('click', () => switchTo(neighbor(-1)));
    $('pl-nextep').addEventListener('click', () => switchTo(neighbor(1)));
    $('pl-queuebtn').addEventListener('click', toggleQueue);
    $('pl-skip').addEventListener('click', () => { const ch = bar.chapterAt(playTime()); if (ch) S.skipped.add(skipSegKey(ch)); seekTo(S.skipTo); $('pl-skip').hidden = true; });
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
        play: togglePlay, play_alt: togglePlay,
        seek_back: () => { seekTo(playTime() - 5); }, seek_fwd: () => { seekTo(playTime() + 5); },
        vol_up: () => { v().volume = Math.min(1, v().volume + 0.1); },
        vol_down: () => { v().volume = Math.max(0, v().volume - 0.1); },
        speed_down: () => stepSpeed(-1), speed_up: () => stepSpeed(1),
        sub_toggle: () => setSubOff(!S.subOff, true),
        cc: toggleCc, student: () => prefs.set({ student_mode: !S.student }), shadowing: toggleShadowing,
        repeat, prev_cue: () => jump(-1), next_cue: () => jump(1), save_phrase: () => saveVocab(''),
        invert: () => prefs.set({ invert: !S.invert }),
        skip_segment: () => { const b = $('pl-skip'); if (!b.hidden) b.click(); },
        next_unwatched: () => { const u = nextUnwatched(); if (u) switchTo(u); else window.AiyoriHub.toast(T('p.all_watched')); },
        next_ep: () => switchTo(neighbor(1)), prev_ep: () => switchTo(neighbor(-1)),
        mute: toggleMute, fullscreen, help: () => sc.openModal($('player')),
      };
      if (handlers[act]) { e.preventDefault(); handlers[act](); wake(); return; }
    }
    if (e.altKey || e.ctrlKey || e.metaKey) return;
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
    vid.addEventListener('seeked', () => { clearShadowTimer(); S.shadowWaitCue = -1; tick(); sendDiscordPresence('seek'); if (S.cueChain) refreshCues(); else if (S.cueLoading) S.cueSeekPending = true; });
    vid.addEventListener('pause', () => { saveProgress(); wake(); sendDiscordPresence('pause'); media.state('paused'); });
    vid.addEventListener('ended', onEnded);
    vid.addEventListener('error', () => {
      if (!S.file || !vid.getAttribute('src')) return;
      if (S.msUsingDirect && !S.msFallbackTried && S.streamInfo && S.streamInfo.available) {
        S.msFallbackTried = true;
        startMediastream(playTime(), ++S.prepReq, 'transcode');
        return;
      }
      note(T('p.cannot_play'), 6000);
    });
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
    $('pop-save').addEventListener('click', () => saveVocab(study.getPopCtx() ? study.getPopCtx().word : ''));
    $('pop-speak').addEventListener('click', () => { const p = study.getPopCtx(); if (p) window.AiyoriHub.speak(p.word, S.src); });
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
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) { clearTimeout(S.cueTimer); S.cueTimer = 0; }
      else if (S.cueChain && !S.cueChain.busy) refreshCues();
    });
    document.addEventListener('aiyori:lang', () => {
      updateCcButton();
      if (S.file) syncEpisodeButtons();
    });
    window.addEventListener('beforeunload', saveProgress);
  });

  window.AiyoriPlayer = { open, close, next: () => switchTo(neighbor(1)), prev: () => switchTo(neighbor(-1)), openQueue: toggleQueue };
})();
