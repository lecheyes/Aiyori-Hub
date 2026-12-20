// Fluxo "Assistir" em 1 clique (só anime): pede ao Hub a release, mostra o progresso e abre o player.
(() => {
  'use strict';
  const T = (key, params) => window.t(key, params);
  const POLL_MS = 2000;
  const CHOOSE_REASONS = new Set(['no_providers', 'no_results', 'no_candidate']);
  const FAILED = new Set(['error', 'canceled', 'interrupted']);
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const ICONS = {
    download: ['M12 4v10', 'M7 10l5 5 5-5', 'M5 19h14'],
    close: ['M6 6l12 12', 'M18 6L6 18'],
  };

  let cur = null;   // { card, timer, gen, ... } — no máximo um cartão por vez

  function icon(name) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', '16');
    svg.setAttribute('height', '16');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    for (const d of ICONS[name]) {
      const p = document.createElementNS(SVG_NS, 'path');
      p.setAttribute('d', d);
      svg.append(p);
    }
    return svg;
  }

  function close() {
    if (!cur) return;
    const c = cur;
    cur = null;
    c.gen = -1;
    clearTimeout(c.timer);
    window.removeEventListener('hashchange', close);
    c.card.remove();
  }

  async function postJson(path, body) {
    const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    let data = null;
    try { data = await r.json(); } catch { /* corpo vazio */ }
    if (!r.ok) throw new Error((data && typeof data.detail === 'string' && data.detail) || `HTTP ${r.status}`);
    return data;
  }

  function buildCard(c) {
    const btn = (label, cls, fn, ic) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = `btn ${cls}`;
      if (ic) b.append(icon(ic));
      b.append(document.createTextNode(label));
      b.addEventListener('click', fn);
      return b;
    };
    c.titleEl = document.createElement('div');
    c.titleEl.className = 'watch-card-title';
    c.statusEl = document.createElement('div');
    c.statusEl.className = 'watch-card-status';
    c.statusEl.setAttribute('role', 'status');
    const track = document.createElement('div');
    track.className = 'watch-card-track';
    c.bar = document.createElement('div');
    c.bar.className = 'watch-card-bar';
    track.append(c.bar);
    c.actions = document.createElement('div');
    c.actions.className = 'watch-card-actions';
    c.btnChoose = btn(T('w.choose_file'), 'primary', () => { const go = window.go; close(); if (go) go('#/downloads'); });
    c.btnSources = btn(T('w.see_sources'), 'ghost', () => { const n = c.episode; close(); c.opts.onChoose(n); });
    c.btnCancel = btn(T('w.cancel'), 'ghost', () => cancel(c), 'close');
    c.actions.append(c.btnChoose, c.btnSources, c.btnCancel);
    const head = document.createElement('div');
    head.className = 'watch-card-head';
    head.append(icon('download'), c.titleEl);
    c.card = document.createElement('div');
    c.card.className = 'watch-card';
    c.card.setAttribute('role', 'dialog');
    c.card.setAttribute('aria-label', T('w.watch'));
    c.card.append(head, c.statusEl, track, c.actions);
  }

  // Estados: picking | running | choose | failed
  function render(c, view, text, pct) {
    c.statusEl.textContent = text;
    const indet = view === 'picking' || (view === 'running' && !pct);
    c.bar.style.transform = indet ? '' : `scaleX(${Math.max(0, Math.min(1, pct || 0))})`;
    c.card.classList.toggle('failed', view === 'failed');
    c.card.classList.toggle('indeterminate', indet);
    c.btnChoose.hidden = view !== 'choose';
    c.btnCancel.hidden = view === 'failed';
    c.btnSources.hidden = view === 'picking';
  }

  async function cancel(c) {
    const id = c.itemId;
    c.cancelled = true;
    close();
    if (id == null) return;
    try { await postJson(`/api/downloads/${encodeURIComponent(id)}/cancel`); }
    catch (e) { if (window.toast) window.toast(e.message, 'bad'); }
  }

  function fail(c) {
    clearTimeout(c.timer);
    render(c, 'failed', T('w.failed'), 0);
  }

  async function tick(c) {
    if (cur !== c) return;
    if (!document.body.contains(c.card)) { close(); return; }
    let item = null;
    try {
      const r = await fetch('/api/downloads');
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const data = await r.json();
      item = ((data && data.items) || []).find((i) => i.id === c.itemId);
    } catch { if (cur === c) fail(c); return; }
    if (cur !== c) return;
    if (!item || FAILED.has(item.status)) { fail(c); return; }
    const done = item.status === 'ready' || item.status === 'downloaded' || item.status === 'translating';
    if (done && item.file_id) { const fid = item.file_id; close(); c.opts.onPlay(fid); return; }
    if (item.status === 'translating' || (item.status === 'converting' && item.file_id)) {
      render(c, 'running', T('w.translating'), 1);
    } else if (item.status === 'choose') {
      render(c, 'choose', T('w.choose_file'), item.progress);
    } else {
      const pct = Math.round((item.progress || 0) * 100);
      render(c, 'running', T('w.downloading', { n: pct }), item.progress);
    }
    c.timer = setTimeout(() => tick(c), POLL_MS);
  }

  async function start(mediaId, episode, opts) {
    if (cur && cur.mediaId === mediaId && cur.episode === episode && !cur.card.classList.contains('failed')) return;
    close();
    const c = { mediaId, episode, opts, itemId: null, timer: 0, picking: true, cancelled: false };
    cur = c;
    buildCard(c);
    c.titleEl.textContent = T('a.episode', { n: episode });
    render(c, 'picking', T('w.picking'), 0);
    document.body.append(c.card);
    window.addEventListener('hashchange', close);
    let res;
    const payload = { episode };
    if (opts && opts.audio) payload.audio = opts.audio;
    if (opts && opts.release) {
      if (opts.release.release_id) payload.release_id = opts.release.release_id;
      if (opts.release.uri) payload.uri = opts.release.uri;
      if (opts.release.provider) payload.provider = opts.release.provider;
      if (opts.release.title) payload.title = opts.release.title;
      if (opts.release.resolution) payload.resolution = opts.release.resolution;
      if (opts.release.group) payload.group = opts.release.group;
    }
    try { res = await postJson(`/api/media/${encodeURIComponent(mediaId)}/watch`, payload); }
    catch (e) {
      c.picking = false;
      if (cur !== c) return;
      if (window.toast) window.toast(e.message, 'bad');
      fail(c);
      return;
    }
    c.picking = false;
    if (cur !== c) {
      // cancelado pelo usuário durante a escolha: o servidor já criou o download, então cancela-o também
      if (c.cancelled && res && res.action === 'download' && res.item) {
        postJson(`/api/downloads/${encodeURIComponent(res.item.id)}/cancel`).catch(() => {});
      }
      return;
    }
    if (res.audio_fallback && window.toast) window.toast(T('rp.fallback_toast'), 'warn');
    if (res.action === 'play' && res.file_id) { close(); opts.onPlay(res.file_id); return; }
    if (res.action === 'choose') {
      close();
      if (window.toast) window.toast(T(`w.choose_${CHOOSE_REASONS.has(res.reason) ? res.reason : 'no_candidate'}`));
      opts.onChoose(episode);
      return;
    }
    if (res.action === 'download' && res.item) {
      c.itemId = res.item.id;
      if (res.release && res.release.title) c.titleEl.textContent = res.release.title;
      c.timer = setTimeout(() => tick(c), 0);
      return;
    }
    fail(c);
  }

  window.AiyoriWatch = { start, close };
})();
