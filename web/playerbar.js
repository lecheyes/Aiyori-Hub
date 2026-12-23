/* Aiyori Hub — barra de reprodução segmentada por capítulos, com preview no hover. */
'use strict';

(() => {
  const $ = (id) => document.getElementById(id);
  const kindName = (k) => (k === 'op' ? window.t('bar.opening')
    : k === 'ed' ? window.t('bar.ending')
    : k === 'recap' ? window.t('bar.recap')
    : k === 'preview' ? window.t('bar.preview') : '');
  const PREVIEW_TIMEOUT = 400;

  let video = null;
  let chapters = [];
  let segments = [];          // cobre [0, duração] sem buracos
  let duration = 0;
  let src = '';
  let dragging = false;
  let wanted = 0;             // instante pedido ao preview
  let previewTimer = 0;
  let previewBroken = false;
  let wake = () => {};
  let seekEnd = () => {};
  let getTime = null;
  let getDuration = null;
  let onSeek = null;

  const fmt = (s) => window.AiyoriHub.fmtTime(s);
  const curTime = () => (getTime ? getTime() : (video ? video.currentTime || 0 : 0));
  const total = () => (getDuration ? getDuration() : ((video && isFinite(video.duration) && video.duration) || duration));
  const chapterAt = (t) => chapters.find((c) => t >= c.start && t < c.end) || null;
  const chapterName = (c) => (c ? kindName(c.kind) || c.title || window.t('bar.episode') : window.t('bar.episode'));

  function build() {
    const { h } = window.AiyoriHub;
    const end = total();
    segments = [];
    let at = 0;
    for (const c of chapters) {
      if (c.start - at > 0.5) segments.push({ start: at, end: c.start });
      segments.push({ start: c.start, end: c.end, kind: c.kind });
      at = c.end;
    }
    if (!segments.length || end - at > 0.5) segments.push({ start: at, end: end || 1 });
    $('pl-segs').replaceChildren(...segments.map((s) => {
      s.buf = h('i', { class: 'buf' }); s.fill = h('i', { class: 'fill' });
      const el = h('div', { class: `pl-seg${s.kind && s.kind !== 'episode' ? ` ${s.kind}` : ''}` }, s.buf, s.fill);
      el.style.flexGrow = String(Math.max(0.001, s.end - s.start));
      return el;
    }));
    update();
  }

  function bufferedEnd() {
    const b = video.buffered;
    const raw = video.currentTime || 0;
    const offset = curTime() - raw;
    for (let i = 0; i < b.length; i++) if (b.start(i) <= raw + 0.5 && b.end(i) >= raw) return b.end(i) + offset;
    return 0;
  }

  // hot path (timeupdate/progress): só escreve no DOM o que mudou — larguras arredondadas a 0,05% e
  // texto/ARIA uma vez por segundo visível, em vez de ~10 escritas de estilo/atributo a cada evento
  const setW = (el, key, v) => { if (el[key] !== v) { el[key] = v; el.style.width = v; } };
  let lastSec = -1, lastEnd = -1, lastKnob = '';
  function update() {
    if (!video) return;
    const t = curTime(); const buf = bufferedEnd(); const end = total();
    const pct = (s, x) => `${Math.round(Math.max(0, Math.min(1, (x - s.start) / (s.end - s.start || 1))) * 2000) / 20}%`;
    for (const s of segments) { setW(s.fill, '_w', pct(s, t)); setW(s.buf, '_w', pct(s, buf)); }
    const knob = `${end ? Math.round(Math.min(100, (t / end) * 100) * 20) / 20 : 0}%`;
    if (knob !== lastKnob) { lastKnob = knob; $('pl-knob').style.left = knob; }
    const sec = Math.floor(t); const endSec = Math.floor(end || 0);
    if (sec === lastSec && endSec === lastEnd) return;
    lastSec = sec; lastEnd = endSec;
    const bar = $('pl-bar');
    bar.setAttribute('aria-valuemax', String(endSec));
    bar.setAttribute('aria-valuenow', String(sec));
    bar.setAttribute('aria-valuetext', `${fmt(t)} de ${fmt(end)}`);
    $('pl-time').textContent = `${fmt(t)} / ${fmt(end)}`;
  }

  function timeAt(e) {
    const r = $('pl-bar').getBoundingClientRect();
    const x = Math.max(0, Math.min(1, (e.clientX - r.left) / (r.width || 1)));
    return { t: x * total(), x: x * r.width, width: r.width };
  }

  // ---- preview: segundo <video> mudo no mesmo stream; sem quadro, fica só o selo -------------
  const canPreview = () => !previewBroken && window.AiyoriPrefs.isLocal()
    && window.matchMedia('(hover: hover) and (pointer: fine)').matches;

  function requestFrame(t) {
    wanted = t;
    const p = $('pl-prev');
    if (!canPreview() || !src) return;
    if (p.getAttribute('src') !== src) { p.src = src; p.load(); }
    if (p.readyState < 1 || p.seeking) return;      // o 'seeked'/'loadedmetadata' retoma o pedido
    if (Math.abs(p.currentTime - t) < 1) { $('pl-hover').classList.add('framed'); return; }
    p.currentTime = t;
    clearTimeout(previewTimer);
    previewTimer = setTimeout(() => $('pl-hover').classList.remove('framed'), PREVIEW_TIMEOUT);
  }

  function hover(e) {
    if (!total()) return;
    const { t, x, width } = timeAt(e);
    const card = $('pl-hover');
    card.hidden = false;
    const c = chapterAt(t);
    $('pl-hover-label').textContent = chapters.length ? `${chapterName(c)} · ${fmt(t)}` : fmt(t);
    const half = card.offsetWidth / 2;
    card.style.left = `${Math.max(half, Math.min(width - half, x))}px`;
    requestFrame(t);
  }

  const hideHover = () => { if (!dragging) $('pl-hover').hidden = true; };

  function setChapters(list, length) {
    chapters = list || []; duration = length || 0;
    build();
  }

  function setSource(url) {
    src = url || ''; previewBroken = false;
    const p = $('pl-prev');
    p.removeAttribute('src'); p.load();
    $('pl-hover').classList.remove('framed'); $('pl-hover').hidden = true;
  }

  function destroy() { clearTimeout(previewTimer); dragging = false; setSource(''); setChapters([], 0); }

  function init(vid, opts = {}) {
    video = vid; wake = opts.onWake || wake; seekEnd = opts.onSeekEnd || seekEnd;
    getTime = opts.getTime || null; getDuration = opts.getDuration || null; onSeek = opts.onSeek || null;
    const bar = $('pl-bar'); const p = $('pl-prev');
    for (const ev of ['timeupdate', 'progress', 'seeked', 'emptied']) video.addEventListener(ev, update);
    video.addEventListener('durationchange', build);
    const applySeek = (t, commit = false) => {
      if (onSeek) { if (commit) onSeek(t); }
      else video.currentTime = t;
    };
    bar.addEventListener('pointerdown', (e) => {
      if (!total()) return;
      dragging = true; bar.classList.add('dragging'); bar.setPointerCapture(e.pointerId);
      const t = timeAt(e).t;
      applySeek(t, false); update(); hover(e);
    });
    bar.addEventListener('pointermove', (e) => { hover(e); if (dragging) { applySeek(timeAt(e).t, false); update(); wake(); } });
    const stop = (e) => {
      if (!dragging) return;
      dragging = false; bar.classList.remove('dragging'); $('pl-hover').hidden = true;
      const target = e && typeof e.clientX === 'number' ? timeAt(e).t : curTime();
      applySeek(target, true);
      seekEnd(target);
    };
    bar.addEventListener('pointerup', stop);
    bar.addEventListener('pointercancel', stop);
    bar.addEventListener('pointerleave', hideHover);
    p.addEventListener('loadedmetadata', () => requestFrame(wanted));
    p.addEventListener('seeked', () => {
      clearTimeout(previewTimer);
      $('pl-hover').classList.add('framed');
      if (Math.abs(p.currentTime - wanted) >= 1) requestFrame(wanted);
    });
    p.addEventListener('error', () => { if (p.getAttribute('src')) { previewBroken = true; $('pl-hover').classList.remove('framed'); } });
  }

  window.AiyoriBar = { init, setChapters, setSource, destroy, chapterAt, isDragging: () => dragging };
})();
