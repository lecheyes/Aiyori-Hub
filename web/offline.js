/* Aiyori Hub — "Baixar para o celular": MP4 (legendas gravadas), MKV (softsub), PWA offline e lote.
 * window.AiyoriOffline: openSheet(fileId, label), openBatchSheet(title, files), view(el), isOffline(), isSaved(fileId).
 * O PWA offline só existe em contexto seguro (HTTPS, ex.: Tailscale Serve, ou localhost). */
(() => {
  'use strict';
  const T = (k, v) => window.t(k, v);
  const OFF = 'aiyori-offline-v1';
  const OPFS_DIR = 'aiyori-offline';
  const ACTIVE = ['queued', 'translating', 'rendering'];
  const BATCH_ACTIVE = ['queued', 'running'];
  const LOOPBACK = ['127.0.0.1', 'localhost', '[::1]', '::1'];
  let hubDown = false;
  let savedIds = new Set();
  let closeActiveSheet = null;
  let closeActiveBatch = null;

  const hub = () => window.AiyoriHub;
  const sleep = (ms) => new Promise((r) => { setTimeout(r, ms); });
  const canStore = () => window.isSecureContext && 'serviceWorker' in navigator && 'caches' in window;
  const fmtSize = (b) => (!b ? '0 MB' : b >= 1024 ** 3 ? `${(b / 1024 ** 3).toFixed(2)} GB` : `${Math.max(0.1, b / 1024 ** 2).toFixed(1)} MB`);
  const icon = (name) => hub().svgIcon(ICONS[name]);
  const ICONS = {
    phone: [['rect', { x: '7', y: '2', width: '10', height: '20', rx: '2' }], ['path', { d: 'M12 8v7' }], ['path', { d: 'm9 12 3 3 3-3' }]],
    film: [['rect', { x: '3', y: '4', width: '18', height: '16', rx: '2' }], ['path', { d: 'M3 15h18' }], ['path', { d: 'M7 18h4' }]],
    box: [['path', { d: 'M4 7l8-4 8 4v10l-8 4-8-4Z' }], ['path', { d: 'M4 7l8 4 8-4' }], ['path', { d: 'M12 11v10' }]],
    offline: [['path', { d: 'M12 3v12' }], ['path', { d: 'm7 10 5 5 5-5' }], ['path', { d: 'M5 21h14' }]],
    play: [['polygon', { points: '7 4 20 12 7 20 7 4' }]],
    trash: [['path', { d: 'M4 7h16' }], ['path', { d: 'M9 7V4h6v3' }], ['path', { d: 'M6 7l1 13h10l1-13' }]],
    close: [['path', { d: 'M6 6l12 12' }], ['path', { d: 'M18 6 6 18' }]],
  };

  // ---------- armazenamento compartilhado com o sw.js ----------
  async function readJson(key, fallback) {
    if (!('caches' in window)) return fallback;
    const hit = await (await caches.open(OFF)).match(key);
    if (!hit) return fallback;
    try { return await hit.json(); } catch { return fallback; }
  }
  async function writeJson(key, value) {
    await (await caches.open(OFF)).put(key, new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } }));
  }
  const readIndex = () => readJson('/__offline/index', []);
  async function writeIndex(list) {
    await writeJson('/__offline/index', list);
    savedIds = new Set(list.map((i) => i.fid));
    const reg = await navigator.serviceWorker.getRegistration();
    const sw = reg && (reg.active || reg.waiting || reg.installing);
    if (sw) sw.postMessage({ type: 'offline-index' });
  }
  async function opfsDir(create) {
    if (!navigator.storage || !navigator.storage.getDirectory) return null;
    const root = await navigator.storage.getDirectory();
    return root.getDirectoryHandle(OPFS_DIR, { create });
  }
  const canWriteOpfs = () => typeof FileSystemFileHandle !== 'undefined' && 'createWritable' in FileSystemFileHandle.prototype;

  async function registerSW() {
    if (!canStore()) return null;
    try {
      const reg = await navigator.serviceWorker.register('/sw.js', { scope: '/' });
      await navigator.serviceWorker.ready;
      return reg;
    } catch { return null; }
  }
  async function requestSync() {
    if (!canStore()) return;
    const reg = await navigator.serviceWorker.getRegistration();
    if (reg && reg.active) reg.active.postMessage({ type: 'sync' });
  }
  async function ping() {
    try {
      const r = await fetch('/api/offline/ping', { cache: 'no-store' });
      hubDown = !r.ok;
    } catch { hubDown = true; }
    return !hubDown;
  }

  async function boot() {
    if (!canStore()) return;
    const list = await readIndex().catch(() => []);
    savedIds = new Set(list.map((i) => i.fid));
    if (!LOOPBACK.includes(location.hostname) || list.length) await registerSW();
    navigator.serviceWorker.addEventListener('message', (e) => {
      if (e.data && e.data.type === 'synced' && e.data.applied) hub().toast(T('off.synced', { n: e.data.applied }), 'ok');
    });
    window.addEventListener('online', async () => { if (await ping()) requestSync(); });
    window.addEventListener('offline', () => { hubDown = true; });
    if (await ping()) requestSync();
  }

  // ---------- preparo no Hub ----------
  function lookPrefs() {
    let look = {};
    try { look = JSON.parse(localStorage.getItem('aiyori-hub-look') || '{}') || {}; } catch { look = {}; }
    const p = window.AiyoriPrefs ? window.AiyoriPrefs.get() : {};
    const out = { invert: p.invert !== false, gap: Number.isFinite(p.sub_gap) ? p.sub_gap : 8 };
    if (Number.isFinite(look.size)) out.size = look.size;
    if (Number.isFinite(look.bottom)) out.bottom = look.bottom;
    return out;
  }

  function querySuffix(kind, opts) {
    const q = new URLSearchParams({ kind });
    if (opts && opts.audio != null && opts.audio !== '') q.set('audio', String(opts.audio));
    if (opts && opts.lang_pair) q.set('lang', opts.lang_pair);
    return q.toString();
  }

  async function prepare(fid, mode, opts, ui) {
    const { api } = hub();
    const body = { mode, auto_translate: opts.autoTranslate !== false, ...lookPrefs() };
    if (opts.audio != null && opts.audio !== '') body.audio = Number(opts.audio);
    let st = await api(`/api/offline/${fid}/prepare`, { method: 'POST', body });
    const meta = { kind: st.kind || (mode === 'mkv_soft' ? 'mkv' : mode === 'pwa' ? 'video' : 'mp4'), audio: st.audio_index, lang_pair: st.lang_pair || '' };
    ui.activeJob = meta;
    const qs = querySuffix(meta.kind, meta);
    while (ACTIVE.includes(st.state)) {
      ui.show(st);
      await sleep(900);
      if (ui.closed) return { st, meta };
      st = await api(`/api/offline/${fid}/status?${qs}`);
    }
    ui.show(st);
    if (st.state === 'canceled') return { st, meta };
    if (st.state === 'error') throw new Error(st.error || T('off.failed'));
    return { st, meta };
  }

  function triggerDownload(fid, meta) {
    const a = hub().h('a', { href: `/api/offline/${fid}/file?${querySuffix(meta.kind, meta)}`, download: '' });
    document.body.append(a); a.click(); a.remove();
  }

  async function exportFile(fid, mode, opts, ui) {
    const { st, meta } = await prepare(fid, mode, opts, ui);
    if (st.state !== 'ready') return;
    triggerDownload(fid, meta);
    ui.message(T('off.ready_download'));
  }

  // ---------- salvar no aparelho (PWA) ----------
  async function savePreparedToDevice(fid, meta, totalHint, opts, onProgress) {
    if (!canStore()) throw new Error(T('off.need_https'));
    if (!await registerSW()) throw new Error(T('off.sw_fail'));
    const pkgParams = new URLSearchParams({ auto_translate: String(opts.autoTranslate !== false) });
    if (meta.audio != null && meta.audio !== '') pkgParams.set('audio', String(meta.audio));
    const pkg = await hub().api(`/api/offline/${fid}/package?${pkgParams}`);
    if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
    const res = await fetch(`/api/offline/${fid}/file?${querySuffix('video', meta)}`);
    if (!res.ok || !res.body) throw new Error(T('off.failed'));
    const total = Number(res.headers.get('content-length')) || totalHint || 0;
    if (navigator.storage && navigator.storage.estimate && total) {
      const est = await navigator.storage.estimate();
      if (est.quota && est.quota - (est.usage || 0) < total * 1.05) throw new Error(T('off.no_space'));
    }
    let done = 0;
    const counted = res.body.pipeThrough(new TransformStream({
      transform(chunk, ctl) {
        done += chunk.byteLength;
        if (onProgress) onProgress(total ? Math.min(99.9, (done / total) * 100) : 0);
        ctl.enqueue(chunk);
      },
    }));
    let store = 'cache';
    const dir = canWriteOpfs() ? await opfsDir(true).catch(() => null) : null;
    if (dir) {
      const fh = await dir.getFileHandle(`${fid}.mp4`, { create: true });
      await counted.pipeTo(await fh.createWritable());
      store = 'opfs';
    } else {
      await (await caches.open(OFF)).put(`/__offline/video/${fid}`, new Response(counted, { headers: { 'Content-Type': 'video/mp4' } }));
    }
    await writeJson(`/__offline/meta/${fid}`, pkg);
    const f = (pkg.info && pkg.info.file) || {};
    const media = pkg.media || {};
    const list = (await readIndex()).filter((i) => i.fid !== fid);
    list.unshift({ fid, title: (media.title && (media.title.romaji || media.title.english)) || f.title || '', episode: f.episode,
      media_id: f.media_id || null, size: done || total, saved_at: Date.now(), store });
    await writeIndex(list);
  }

  async function saveOffline(fid, opts, ui) {
    if (!canStore()) throw new Error(T('off.need_https'));
    if (!await registerSW()) throw new Error(T('off.sw_fail'));
    const { st, meta } = await prepare(fid, 'pwa', opts, ui);
    if (st.state !== 'ready') return;
    ui.message(T('off.st_package'));
    await savePreparedToDevice(fid, meta, st.size || 0, opts, (pct) => ui.show({ state: 'saving', percent: pct }));
    ui.show({ state: 'ready', percent: 100 });
    ui.message(T('off.saved'));
  }

  async function removeItem(fid) {
    try { const dir = await opfsDir(false); if (dir) await dir.removeEntry(`${fid}.mp4`); } catch { /* não estava no OPFS */ }
    const cache = await caches.open(OFF);
    await cache.delete(`/__offline/video/${fid}`);
    await cache.delete(`/__offline/meta/${fid}`);
    await writeIndex((await readIndex()).filter((i) => i.fid !== fid));
  }

  // ---------- sheet "Baixar para o celular" ----------
  const STAGES = {
    queued: 'off.st_queued',
    translating: 'off.st_translating',
    rendering: 'off.st_rendering',
    saving: 'off.st_saving',
    ready: 'off.st_ready',
    canceled: 'off.canceled',
    error: 'off.st_error',
  };

  function audioLabel(a) {
    const meta = [a.lang, a.codec ? String(a.codec).toUpperCase() : '', a.channels || ''].filter(Boolean).join(' · ');
    return `${a.label}${meta ? ` [${meta}]` : ''}`;
  }

  function openSheet(fid, label) {
    const { h, api } = hub();
    if (closeActiveSheet) closeActiveSheet();
    const secure = canStore();
    let mode = 'mp4_burn';
    let running = false;

    const fill = h('span', { class: 'off-fill' });
    const bar = h('div', { class: 'off-bar', hidden: true }, fill);
    const status = h('p', { class: 'off-status', role: 'status', 'aria-live': 'polite' });
    const audioSelect = h('select', { id: 'off-audio' });
    const audioRow = h('label', { class: 'off-ctrl', hidden: true },
      h('span', { text: T('off.audio_label') }), audioSelect);
    const autoTr = h('input', { id: 'off-autotr', type: 'checkbox' });
    autoTr.checked = true;
    const autoTrRow = h('label', { class: 'off-check' }, autoTr, h('span', { text: T('off.auto_translate') }));

    const ui = {
      closed: false,
      activeJob: null,
      show(st) {
        bar.hidden = false;
        const pct = Math.max(0, Math.min(100, Number(st.percent) || 0));
        fill.style.transform = `scaleX(${pct / 100})`;
        let text = T(STAGES[st.state] || 'off.st_queued');
        if (st.state === 'translating' && st.total) text += ` · ${st.done}/${st.total}`;
        else if (pct && !['ready', 'canceled'].includes(st.state)) text += ` · ${Math.round(pct)}%`;
        if (st.encoder) text += ` · ${st.encoder}`;
        if (st.speed) text += ` · ${st.speed}`;
        status.textContent = st.state === 'error' ? `${text}: ${st.error || ''}` : text;
        status.classList.toggle('bad', st.state === 'error');
      },
      message(text) { status.textContent = text; status.classList.remove('bad'); },
    };

    const cards = new Map();
    const sizePills = new Map();
    const startBtn = h('button', { type: 'button', class: 'btn primary', id: 'off-start-btn', text: T('off.start_btn') });
    const cancelBtn = h('button', { type: 'button', class: 'btn ghost', id: 'off-cancel-btn', hidden: true, text: T('off.cancel') });

    const syncModeUi = () => {
      for (const [m, btn] of cards.entries()) {
        const on = m === mode;
        btn.classList.toggle('on', on);
        btn.setAttribute('aria-checked', String(on));
      }
      startBtn.textContent = mode === 'pwa' ? T('off.save_btn') : T('off.start_btn');
    };

    const optionCard = (m, ico, title, desc, locked = false) => {
      const pill = h('span', { class: 'off-size-pill', hidden: true });
      const b = h('button', {
        type: 'button',
        role: 'radio',
        'aria-checked': String(m === mode),
        class: `off-opt${m === mode ? ' on' : ''}`,
        disabled: locked,
        onclick: () => { if (!running && !locked) { mode = m; syncModeUi(); } },
      },
      h('span', { class: 'off-ico' }, icon(ico)),
      h('span', { class: 'off-txt' },
        h('span', { class: 'off-opt-head' }, h('b', { text: title }), pill),
        h('small', { text: desc })));
      if (locked) b.dataset.locked = '1';
      cards.set(m, b);
      sizePills.set(m, pill);
      return b;
    };

    const setBusy = (busy) => {
      running = busy;
      startBtn.disabled = busy;
      cancelBtn.hidden = !busy;
      audioSelect.disabled = busy;
      autoTr.disabled = busy;
      for (const b of cards.values()) b.disabled = busy || !!b.dataset.locked;
    };

    startBtn.addEventListener('click', async () => {
      if (running) return;
      const opts = {
        audio: audioRow.hidden ? null : Number(audioSelect.value),
        autoTranslate: autoTr.checked,
      };
      setBusy(true);
      try {
        if (mode === 'pwa') await saveOffline(fid, opts, ui);
        else await exportFile(fid, mode, opts, ui);
      } catch (e) {
        bar.hidden = true;
        status.textContent = e.message;
        status.classList.add('bad');
      } finally {
        ui.activeJob = null;
        setBusy(false);
      }
    });

    cancelBtn.addEventListener('click', async () => {
      if (!ui.activeJob) return;
      cancelBtn.disabled = true;
      try {
        await api(`/api/offline/${fid}/cancel`, {
          method: 'POST',
          body: { kind: ui.activeJob.kind, audio: ui.activeJob.audio, lang_pair: ui.activeJob.lang_pair },
        });
        ui.message(T('off.canceled'));
      } catch (e) {
        hub().toast(e.message, 'bad');
      } finally {
        cancelBtn.disabled = false;
      }
    });

    const close = () => {
      if (ui.closed) return;
      ui.closed = true;
      if (closeActiveSheet === close) closeActiveSheet = null;
      scrim.remove();
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('hashchange', close);
    };
    const onKey = (e) => { if (e.key === 'Escape') close(); };
    closeActiveSheet = close;
    const scrim = h('div', { class: 'off-scrim', id: 'off-sheet', onclick: (e) => { if (e.target === scrim) close(); } },
      h('div', { class: 'off-sheet', role: 'dialog', 'aria-modal': 'true', 'aria-label': T('off.title') },
        h('div', { class: 'off-head' },
          h('div', {}, h('h3', { text: T('off.title') }), label ? h('small', { class: 'muted', text: label }) : null),
          h('button', { type: 'button', class: 'off-x', 'aria-label': T('off.close'), onclick: close }, icon('close'))),
        h('div', { class: 'off-opts', role: 'radiogroup', 'aria-label': T('off.title') },
          optionCard('mp4_burn', 'film', T('off.mp4'), T('off.mp4_desc')),
          optionCard('mkv_soft', 'box', T('off.mkv'), T('off.mkv_desc')),
          optionCard('pwa', 'offline', T('off.pwa'), secure ? T('off.pwa_desc') : T('off.need_https'), !secure)),
        audioRow,
        autoTrRow,
        bar,
        status,
        h('div', { class: 'off-acts' }, cancelBtn, startBtn),
        secure ? h('a', { class: 'off-link', href: '#/offline', onclick: close, text: T('off.open_list') }) : null));
    document.body.append(scrim);
    document.addEventListener('keydown', onKey);
    window.addEventListener('hashchange', close);
    if (hub().animateIn) hub().animateIn(scrim.firstChild);
    startBtn.focus();

    // Carrega faixas de áudio (pré-selecionando saved_audio) e estimativas de tamanho por modo
    (async () => {
      try {
        const [mp4Est, mkvEst, pwaEst] = await Promise.all([
          api('/api/offline/estimate', { method: 'POST', body: { file_ids: [fid], mode: 'mp4_burn' } }),
          api('/api/offline/estimate', { method: 'POST', body: { file_ids: [fid], mode: 'mkv_soft' } }),
          api('/api/offline/estimate', { method: 'POST', body: { file_ids: [fid], mode: 'pwa' } }),
        ]);
        if (ui.closed) return;
        const setEst = (m, bytes) => {
          const pill = sizePills.get(m);
          if (pill && bytes > 0) {
            pill.textContent = T('off.estimate', { size: fmtSize(bytes) });
            pill.hidden = false;
          }
        };
        setEst('mp4_burn', mp4Est.total_bytes);
        setEst('mkv_soft', mkvEst.total_bytes);
        setEst('pwa', pwaEst.total_bytes);
        const item = (mp4Est.items || [])[0];
        if (item && Array.isArray(item.audio) && item.audio.length >= 2) {
          audioSelect.replaceChildren(...item.audio.map((a) => h('option', { value: String(a.audio_index), text: audioLabel(a) })));
          const def = item.audio.find((a) => a.default) || item.audio[0];
          audioSelect.value = String(item.saved_audio != null ? item.saved_audio : def.audio_index);
          audioRow.hidden = false;
        }
      } catch { /* estimativa é informativa */ }
    })();
  }

  // ---------- sheet em lote: "Baixar vários para o celular" ----------
  function openBatchSheet(mediaTitle, files) {
    const sorted = [...(files || [])].sort((a, b) => (a.episode ?? 1e9) - (b.episode ?? 1e9));
    if (!sorted.length) return;
    const { h, put, api } = hub();
    if (closeActiveBatch) closeActiveBatch();
    const secure = canStore();
    let mode = 'mp4_burn';
    let batchId = null;
    let closed = false;
    let pollTimer = 0;
    let estReq = 0;
    const selected = new Set(sorted.slice(0, 20).map((f) => f.id));
    const deviceState = new Map();
    const estByFid = new Map();

    const selAllCb = h('input', { type: 'checkbox' });
    selAllCb.checked = selected.size === sorted.length;
    const modeSel = h('select', { id: 'off-batch-mode' }, [
      h('option', { value: 'mp4_burn', text: T('off.mp4') }),
      h('option', { value: 'mkv_soft', text: T('off.mkv') }),
      h('option', { value: 'pwa', text: T('off.pwa'), disabled: !secure }),
    ]);
    modeSel.value = mode;
    const autoTr = h('input', { type: 'checkbox' });
    autoTr.checked = true;
    const summaryEl = h('p', { class: 'off-status', role: 'status' });
    const listEl = h('div', { class: 'off-batch-list' });
    const startBtn = h('button', { type: 'button', class: 'btn primary', id: 'off-batch-start', text: T('off.batch_start') });
    const cancelBtn = h('button', { type: 'button', class: 'btn ghost', id: 'off-batch-cancel', hidden: true, text: T('off.cancel') });

    const byId = new Map(sorted.map((f) => [f.id, f]));
    const rowMap = new Map();

    const updateSummary = () => {
      let total = 0;
      for (const fid of selected) total += estByFid.get(fid) || 0;
      summaryEl.textContent = T('off.batch_total', { n: selected.size, size: fmtSize(total) });
      startBtn.disabled = selected.size === 0 || !!batchId;
      selAllCb.checked = selected.size > 0 && selected.size === Math.min(sorted.length, 50);
    };

    const renderSelectList = () => {
      put(listEl, sorted.map((f) => {
        const cb = h('input', { type: 'checkbox' });
        cb.checked = selected.has(f.id);
        cb.addEventListener('change', () => {
          if (cb.checked) selected.add(f.id); else selected.delete(f.id);
          updateSummary();
        });
        const epLbl = f.episode != null ? T('a.episode', { n: f.episode }) : (f.name || T('off.untitled'));
        const sz = estByFid.get(f.id);
        const stEl = h('small', { class: 'muted off-batch-st', text: sz ? fmtSize(sz) : '' });
        rowMap.set(f.id, { stEl, cb });
        return h('label', { class: 'off-batch-row' }, cb, h('span', { class: 'off-batch-name', text: epLbl }), stEl);
      }));
      updateSummary();
    };

    const fetchEstimates = async () => {
      const req = ++estReq;
      try {
        const est = await api('/api/offline/estimate', {
          method: 'POST',
          body: { file_ids: sorted.slice(0, 100).map((f) => f.id), mode },
        });
        if (closed || req !== estReq) return;
        estByFid.clear();
        for (const it of (est.items || [])) estByFid.set(it.file_id, it.bytes || 0);
        if (!batchId) renderSelectList();
      } catch { /* estimativa opcional */ }
    };

    selAllCb.addEventListener('change', () => {
      if (selAllCb.checked) sorted.slice(0, 50).forEach((f) => selected.add(f.id));
      else selected.clear();
      renderSelectList();
    });
    modeSel.addEventListener('change', () => {
      mode = modeSel.value;
      fetchEstimates();
    });

    const renderBatchProgress = async (bv) => {
      summaryEl.textContent = T('off.batch_progress', { done: bv.done, total: bv.total });
      const kind = bv.kind;
      const rows = [];
      for (const it of bv.items) {
        const f = byId.get(it.file_id) || {};
        const epLbl = f.episode != null ? T('a.episode', { n: f.episode }) : (f.name || it.file_id);
        let stTxt = T(STAGES[it.state] || 'off.st_queued');
        if (it.state === 'translating' && it.total) stTxt += ` · ${it.done}/${it.total}`;
        else if (it.state === 'rendering' && it.percent) stTxt += ` · ${Math.round(it.percent)}%`;
        else if (it.state === 'error' && it.error) stTxt += `: ${it.error}`;
        let stBad = it.state === 'error';
        if (mode === 'pwa' && it.state === 'ready' && !deviceState.has(it.file_id)) {
          deviceState.set(it.file_id, 'saving');
          stTxt = T('off.st_saving');
          savePreparedToDevice(
            it.file_id,
            { kind: 'video', audio: it.audio_index, lang_pair: it.lang_pair || '' },
            it.size || 0,
            { autoTranslate: autoTr.checked },
          ).then(() => {
            deviceState.set(it.file_id, 'saved');
            if (!closed) {
              const slot = rowMap.get(it.file_id);
              if (slot && slot.stEl) {
                slot.stEl.textContent = T('off.saved_short');
                slot.stEl.classList.remove('bad');
              }
            }
          }).catch((e) => {
            deviceState.set(it.file_id, `error:${e.message}`);
            if (!closed) {
              const slot = rowMap.get(it.file_id);
              if (slot && slot.stEl) {
                slot.stEl.textContent = e.message;
                slot.stEl.classList.add('bad');
              }
            }
          });
        } else if (mode === 'pwa' && deviceState.has(it.file_id) && it.state === 'ready') {
          const ds = deviceState.get(it.file_id);
          if (ds === 'saving') {
            stTxt = T('off.st_saving');
          } else if (ds === 'saved') {
            stTxt = T('off.saved_short');
          } else if (ds.startsWith('error:')) {
            stTxt = ds.slice(6);
            stBad = true;
          }
        }
        const stEl = h('small', { class: `off-batch-st${stBad ? ' bad' : ''}`, text: stTxt });
        rowMap.set(it.file_id, { stEl });
        const act = (mode !== 'pwa' && it.state === 'ready')
          ? h('a', {
            class: 'btn ghost small',
            href: `/api/offline/${it.file_id}/file?${querySuffix(kind, { audio: it.audio_index, lang_pair: it.lang_pair })}`,
            download: '',
            text: T('off.batch_download'),
          })
          : null;
        rows.push(h('div', { class: 'off-batch-row' }, h('span', { class: 'off-batch-name', text: epLbl }), stEl, act));
      }
      put(listEl, rows);
    };

    const pollBatch = async () => {
      if (closed || !batchId) return;
      try {
        const bv = await api(`/api/offline/batch/${batchId}`);
        if (closed) return;
        await renderBatchProgress(bv);
        if (BATCH_ACTIVE.includes(bv.state)) {
          pollTimer = setTimeout(pollBatch, 1000);
        } else {
          cancelBtn.hidden = true;
          startBtn.disabled = true;
        }
      } catch (e) {
        if (!closed) summaryEl.textContent = e.message;
      }
    };

    startBtn.addEventListener('click', async () => {
      if (!selected.size || batchId) return;
      startBtn.disabled = true;
      modeSel.disabled = true;
      selAllCb.disabled = true;
      autoTr.disabled = true;
      try {
        const bv = await api('/api/offline/batch', {
          method: 'POST',
          body: {
            file_ids: sorted.filter((f) => selected.has(f.id)).map((f) => f.id),
            mode,
            auto_translate: autoTr.checked,
            ...lookPrefs(),
          },
        });
        batchId = bv.id;
        cancelBtn.hidden = false;
        await renderBatchProgress(bv);
        pollTimer = setTimeout(pollBatch, 800);
      } catch (e) {
        summaryEl.textContent = e.message;
        summaryEl.classList.add('bad');
        startBtn.disabled = false;
        modeSel.disabled = false;
        selAllCb.disabled = false;
        autoTr.disabled = false;
      }
    });

    cancelBtn.addEventListener('click', async () => {
      if (!batchId) return;
      clearTimeout(pollTimer);
      cancelBtn.disabled = true;
      try {
        const bv = await api(`/api/offline/batch/${batchId}/cancel`, { method: 'POST' });
        clearTimeout(pollTimer);
        await renderBatchProgress(bv);
        cancelBtn.hidden = true;
      } catch (e) {
        hub().toast(e.message, 'bad');
      } finally {
        cancelBtn.disabled = false;
      }
    });

    const close = () => {
      if (closed) return;
      closed = true;
      if (closeActiveBatch === close) closeActiveBatch = null;
      clearTimeout(pollTimer);
      scrim.remove();
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('hashchange', close);
    };
    const onKey = (e) => { if (e.key === 'Escape') close(); };
    closeActiveBatch = close;
    const scrim = h('div', { class: 'off-scrim', id: 'off-batch-sheet', onclick: (e) => { if (e.target === scrim) close(); } },
      h('div', { class: 'off-sheet off-batch-sheet', role: 'dialog', 'aria-modal': 'true', 'aria-label': T('off.batch_title') },
        h('div', { class: 'off-head' },
          h('div', {}, h('h3', { text: T('off.batch_title') }), mediaTitle ? h('small', { class: 'muted', text: mediaTitle }) : null),
          h('button', { type: 'button', class: 'off-x', 'aria-label': T('off.close'), onclick: close }, icon('close'))),
        h('label', { class: 'off-ctrl' }, h('span', { text: T('off.title') }), modeSel),
        h('div', { class: 'off-batch-head' },
          h('label', { class: 'off-check' }, selAllCb, h('span', { text: T('off.batch_select_all') })),
          h('label', { class: 'off-check' }, autoTr, h('span', { text: T('off.auto_translate') }))),
        listEl,
        summaryEl,
        h('div', { class: 'off-acts' }, cancelBtn, startBtn)));
    document.body.append(scrim);
    document.addEventListener('keydown', onKey);
    window.addEventListener('hashchange', close);
    if (hub().animateIn) hub().animateIn(scrim.firstChild);
    renderSelectList();
    fetchEstimates();
  }

  // ---------- #/offline: Baixados no aparelho ----------
  async function view(el) {
    const { h, put, openPlayer } = hub();
    if (!canStore()) {
      put(el, h('section', { class: 'off-page' }, h('h2', { text: T('off.list_title') }),
        h('div', { class: 'empty glass' }, h('p', { text: T('off.need_https') }))));
      return;
    }
    const list = await readIndex();
    const used = list.reduce((s, i) => s + (i.size || 0), 0);
    let quota = '';
    if (navigator.storage && navigator.storage.estimate) {
      const est = await navigator.storage.estimate().catch(() => null);
      if (est && est.quota) quota = T('off.space_free', { size: fmtSize(Math.max(0, est.quota - (est.usage || 0))) });
    }
    const row = (item) => {
      const del = h('button', { type: 'button', class: 'btn ghost off-del', 'aria-label': T('off.delete') }, icon('trash'), h('span', { text: T('off.delete') }));
      del.addEventListener('click', async () => {
        if (!del.dataset.armed) { del.dataset.armed = '1'; del.lastChild.textContent = T('off.confirm_delete'); return; }
        del.disabled = true;
        await removeItem(item.fid);
        hub().toast(T('off.deleted'), 'ok');
        view(el);
      });
      return h('div', { class: 'off-item glass' },
        h('div', { class: 'off-item-txt' },
          h('b', { text: item.title || T('off.untitled') }),
          h('small', { class: 'muted', text: [item.episode != null ? T('a.episode', { n: item.episode }) : '', fmtSize(item.size || 0)].filter(Boolean).join(' · ') })),
        h('div', { class: 'off-item-acts' },
          h('button', { type: 'button', class: 'btn primary', onclick: () => openPlayer(item.fid) }, icon('play'), h('span', { text: T('off.watch') })),
          del));
    };
    put(el, h('section', { class: 'off-page' },
      h('div', { class: 'off-page-head' }, h('h2', { text: T('off.list_title') }),
        h('small', { class: 'muted', text: [T('off.space_used', { size: fmtSize(used) }), quota].filter(Boolean).join(' · ') })),
      hubDown ? h('p', { class: 'off-note', text: T('off.offline_mode') }) : null,
      list.length ? h('div', { class: 'off-list' }, list.map(row))
        : h('div', { class: 'empty glass' }, h('p', { text: T('off.empty') }))));
  }

  window.AiyoriOffline = {
    openSheet, openBatchSheet, view, removeItem,
    isOffline: () => navigator.onLine === false || hubDown,
    isSaved: (fid) => savedIds.has(fid),
    phoneIcon: () => icon('phone'),
  };
  boot().catch(() => {});
})();
