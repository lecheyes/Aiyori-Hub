/* Aiyori Hub — Fases 2/3: provedores de busca, “Buscar episódios” e Downloads (aria2c).
   Usa os utilitários globais de app.js (h, put, api, toast, go, openPlayer, setBackdrop). */
'use strict';

// rótulos resolvidos na hora (idioma da interface pode mudar): DL_STATUS.downloading → texto atual
const DL_STATUS = new Proxy({}, { get: (_, k) => (typeof k === 'string' ? T(`dl.st_${k}`) : undefined) });
const REUSED_MSG = new Proxy({}, { get: (_, k) => (k === 'active' || k === 'retried' ? T(`dl.reused_${k}`) : undefined) });
const DONE_SEEN = new Set();
const DL_ACTIVE = new Set(['metadata', 'choose', 'downloading', 'paused', 'registering', 'translating', 'converting']);

function fmtSize(b) {
  if (!b) return '–';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b.toFixed(i > 1 ? 1 : 0)} ${u[i]}`;
}
function fmtEta(s) {
  if (s == null) return '';
  if (s >= 3600) return `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}`;
  return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, '0')}s`;
}
const chip = (text, cls = '') => h('span', { class: `chip ${cls}`, text });
const checkRow = (input, text) => h('label', { class: 'inline' }, input, h('span', { text }));

// ---------- downloads ----------
async function refreshDlBadge() {
  try {
    const d = await api('/api/downloads');
    for (const id of ['dl-badge', 'dl-badge-mob']) {
      const b = document.getElementById(id);
      if (b) {
        b.textContent = d.active ? String(d.active) : '';
        b.hidden = !d.active;
      }
    }
    // download iniciado por uma ação: o badge passa logo ao ritmo rápido
    if (d.active && !dlBadgeFast && typeof dlBadgeSchedule === 'function') dlBadgeSchedule(d);
    return d;
  } catch { return null; }
}

async function dlAction(id, action, body) {
  try { await api(`/api/downloads/${id}/${action}`, { method: 'POST', body }); return true; }
  catch (e) { toast(e.message, 'bad'); return false; }
}

function chooseFiles(item, onDone) {
  const rows = item.files.map((f) => {
    const cb = h('input', { type: 'checkbox', value: String(f.index) });
    cb.checked = item.episode_number != null && f.episode === item.episode_number;
    return h('label', { class: 'file-row' }, cb, h('span', { class: 'fn', text: f.name }),
      h('span', { class: 'muted', text: fmtSize(f.length) }));
  });
  const dlg = h('dialog', { class: 'glass' });
  const ok = h('button', { class: 'btn primary', type: 'button', text: T('dl.download_selected') });
  ok.addEventListener('click', async () => {
    const idx = rows.map((r) => r.querySelector('input')).filter((c) => c.checked).map((c) => Number(c.value));
    if (!idx.length) { toast(T('dl.pick_one'), 'bad'); return; }
    if (await dlAction(item.id, 'select', { indexes: idx })) { dlg.close(); if (onDone) onDone(); }
  });
  dlg.append(h('div', { class: 'dlg' }, h('h3', { text: T('dl.pick_pack') }),
    h('p', { class: 'muted', text: item.title }), h('div', { class: 'file-list' }, rows),
    h('div', { class: 'dlg-actions' }, h('button', { class: 'btn', type: 'button', text: T('common.close'), onclick: () => dlg.close() }), ok)));
  dlg.addEventListener('close', () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
}

function dlWidth(it) {
  const finished = it.status === 'ready' || it.status === 'downloaded';
  return `${finished ? 100 : Math.round((it.progress || 0) * 100)}%`;
}

function dlMeta(it) {
  return [DL_STATUS[it.status] || it.status,
    it.status === 'downloading' || it.status === 'converting' ? `${Math.round((it.progress || 0) * 100)}%` : null,
    it.speed_bps ? `${fmtSize(it.speed_bps)}/s` : null,
    it.eta_seconds ? T('dl.eta_left', { t: fmtEta(it.eta_seconds) }) : null,
    it.total_bytes ? fmtSize(it.total_bytes) : null,
    it.episode_number != null ? T('dl.ep_short', { n: it.episode_number }) : null].filter(Boolean).join(' · ');
}

/** O que muda os botões do card; se não mudou, o card é só atualizado (botões intactos). */
const dlSig = (it) => [it.status, it.error || '', it.file_id || '', it.file_name || '', (it.files || []).length].join('|');

function dlCard(it, refresh) {
  const finished = it.status === 'ready' || it.status === 'downloaded';
  const bar = h('div', { class: 'bar' }, h('i'));
  bar.firstChild.style.width = dlWidth(it);
  const act = (text, action) => h('button', { class: 'btn ghost', type: 'button', text,
    onclick: async () => { await dlAction(it.id, action); refresh(); } });
  const acts = [];
  if (finished && it.file_id) acts.push(h('button', { class: 'btn primary', type: 'button', text: T('a.study'), onclick: () => openPlayer(it.file_id) }));
  if (it.status === 'choose') acts.push(h('button', { class: 'btn primary', type: 'button', text: T('dl.choose_files'), onclick: () => chooseFiles(it, refresh) }));
  if (it.status === 'downloading' || it.status === 'metadata') acts.push(act(`❚❚ ${T('dl.pause')}`, 'pause'));
  if (['paused', 'interrupted'].includes(it.status)) acts.push(act(`▶ ${T('dl.resume')}`, 'resume'));
  if (['error', 'canceled'].includes(it.status)) acts.push(act(`↻ ${T('dl.retry')}`, 'resume'));
  if (['metadata', 'choose', 'downloading', 'paused'].includes(it.status)) acts.push(act(`✕ ${T('common.cancel')}`, 'cancel'));
  if (!DL_ACTIVE.has(it.status)) {
    acts.push(h('button', { class: 'btn ghost', type: 'button', text: T('a.remove'), onclick: async () => {
      try { await api(`/api/downloads/${it.id}`, { method: 'DELETE' }); } catch (e) { toast(e.message, 'bad'); }
      refresh();
    } }));
  }
  return h('div', { class: `dl glass st-${it.status}` },
    h('div', { class: 'dl-main' }, h('b', { text: it.title || it.file_name || 'Download' }),
      h('div', { class: 'muted dl-meta', text: dlMeta(it) }),
      it.file_name && it.file_name.trim() !== String(it.title || '').trim() ? h('div', { class: 'muted dl-file', text: it.file_name }) : null,
      it.error ? h('div', { class: 'dl-err', text: it.error }) : null, bar),
    h('div', { class: 'dl-acts' }, acts));
}

function createAria2Control({ isLocal = true, idPrefix = 'aria2', initial = null, onReady = null } = {}) {
  const statusEl = h('p', { class: 'muted', id: `${idPrefix}-status`, 'aria-live': 'polite', text: T('a.loading') });
  const barFill = h('div', { class: 'tool-progress-fill' });
  const bar = h('div', { class: 'tool-progress', id: `${idPrefix}-progress`, hidden: true }, barFill);
  const installBtn = h('button', { type: 'button', class: 'btn', id: `${idPrefix}-install`, text: T('dl.aria_install'), hidden: true });
  let pollTimer = 0;
  let wasBusy = false;

  const formatError = (s) => {
    if (s && s.error_code === 'unsupported_platform') return T('dl.aria_unsupported');
    return T('dl.aria_err', { err: (s && (s.error || s.error_code)) || 'error' });
  };

  const render = (s) => {
    clearTimeout(pollTimer);
    if (!s) return;
    const busy = s.state === 'downloading' || s.state === 'extracting';
    if (busy) {
      wasBusy = true;
      const pct = Math.max(0, Math.min(100, Math.round(Number(s.percent) || 0)));
      statusEl.textContent = T('dl.aria_busy', { pct });
      bar.hidden = false;
      barFill.style.width = `${pct}%`;
      installBtn.hidden = !isLocal;
      installBtn.disabled = true;
      installBtn.setAttribute('aria-busy', 'true');
      pollTimer = setTimeout(() => { if (el.isConnected) refresh(); }, 1200);
    } else if (s.available) {
      const sizeText = s.bytes ? fmtSize(s.bytes) : '—';
      statusEl.textContent = s.running ? T('dl.aria_running') : T('dl.aria_ready', { size: sizeText });
      bar.hidden = true;
      barFill.style.width = '0%';
      installBtn.hidden = true;
      installBtn.disabled = false;
      installBtn.removeAttribute('aria-busy');
      if (wasBusy) {
        wasBusy = false;
        toast(T('dl.aria_installed'), 'ok');
        if (typeof onReady === 'function') onReady(s);
      }
    } else if (s.state === 'error') {
      wasBusy = false;
      statusEl.textContent = formatError(s);
      bar.hidden = true;
      barFill.style.width = '0%';
      installBtn.hidden = !isLocal || s.supported === false;
      installBtn.disabled = false;
      installBtn.removeAttribute('aria-busy');
    } else {
      statusEl.textContent = isLocal
        ? (s.supported === false ? T('dl.aria_unsupported') : T('dl.aria_missing_desc'))
        : T('dl.aria_local_only');
      bar.hidden = true;
      barFill.style.width = '0%';
      installBtn.hidden = !isLocal || s.supported === false;
      installBtn.disabled = false;
      installBtn.removeAttribute('aria-busy');
    }
  };

  const refresh = async () => {
    try { render(await api('/api/tools/aria2/status')); }
    catch (e) { statusEl.textContent = e.message; }
  };

  installBtn.addEventListener('click', async () => {
    installBtn.disabled = true;
    installBtn.setAttribute('aria-busy', 'true');
    try {
      const st = await api('/api/tools/aria2/install', { method: 'POST' });
      render(st);
    } catch (e) {
      toast(e.message, 'bad');
      installBtn.disabled = false;
      installBtn.removeAttribute('aria-busy');
    }
  });

  const el = h('div', { class: 'tool-install', id: `${idPrefix}-box` },
    statusEl,
    bar,
    isLocal ? h('div', { class: 'inline' }, installBtn) : null);

  if (initial) render(initial);
  else refresh();
  return { el, refresh, render };
}

window.AiyoriAria2Control = createAria2Control;

function aria2Panel(a, { isLocal = true, onReady = null } = {}) {
  if (!a || a.available) return null;
  const ctrl = createAria2Control({ isLocal, idPrefix: 'dl-aria2', initial: a, onReady });
  return h('div', { class: 'panel glass', id: 'dl-aria2-panel' },
    h('h3', { text: T('dl.no_aria') }),
    h('p', { text: T('dl.no_aria_d') }),
    ctrl.el,
    h('small', { class: 'muted', text: T('dl.no_aria_alt') }));
}

const DL_TABS = [
  ['all', 'dl.tab_all', () => true],
  ['active', 'dl.tab_active', (s) => ['metadata', 'choose', 'downloading'].includes(s)],
  ['processing', 'dl.tab_processing', (s) => ['registering', 'translating', 'converting'].includes(s)],
  ['ready', 'dl.tab_ready', (s) => ['ready', 'downloaded'].includes(s)],
  ['paused', 'dl.tab_paused', (s) => ['paused', 'interrupted'].includes(s)],
  ['failed', 'dl.tab_failed', (s) => ['error', 'canceled'].includes(s)],
];

function openAddDownloadModal(onAdded) {
  const uriIn = h('input', { id: 'dl-add-uri', type: 'text', spellcheck: 'false',
    placeholder: T('dl.ph_uri') });
  const titleIn = h('input', { id: 'dl-add-title', type: 'text', placeholder: T('dl.ph_title') });
  const modeSel = h('select', { id: 'dl-add-mode' },
    h('option', { value: 'auto', text: T('dl.mode_auto') }),
    h('option', { value: 'choose', text: T('dl.pick_pack') }));
  const dlg = h('dialog', { class: 'glass' });
  const submit = h('button', { class: 'btn primary', id: 'dl-add-go', type: 'button', text: T('dl.start') });
  submit.addEventListener('click', async () => {
    const uri = uriIn.value.trim();
    if (!uri) { toast(T('dl.paste_link'), 'bad'); return; }
    submit.disabled = true;
    try {
      const r = await api('/api/downloads', { method: 'POST', body: { uri, title: titleIn.value.trim(), mode: modeSel.value } });
      toast(REUSED_MSG[r.reused] || T('dl.queued'), 'ok');
      dlg.close();
      refreshDlBadge();
      if (onAdded) onAdded();
    } catch (e) { toast(e.message, 'bad'); submit.disabled = false; }
  });
  dlg.append(h('div', { class: 'dlg' },
    h('h3', { text: T('dl.add_title') }),
    h('div', { class: 'field' }, h('label', { for: 'dl-add-uri', text: T('dl.link_label') }), uriIn),
    h('div', { class: 'field' }, h('label', { for: 'dl-add-title', text: T('dl.title_opt') }), titleIn),
    h('div', { class: 'field' }, h('label', { for: 'dl-add-mode', text: T('dl.mode') }), modeSel),
    h('div', { class: 'dlg-actions' },
      h('button', { class: 'btn ghost', type: 'button', text: T('common.cancel'), onclick: () => dlg.close() }),
      submit)));
  dlg.addEventListener('close', () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
  uriIn.focus();
}

async function viewDownloads(view) {
  setBackdrop(null);
  const head = h('div', {});
  const tabsEl = h('div', { class: 'tabs dl-tabs', role: 'tablist' });
  const list = h('div', { class: 'dls' });
  const cards = new Map();   // id → { el, sig }
  let aria2Shown = null;
  let isLocalClient = true;
  let activeTab = 'all';
  let lastItems = [];
  api('/api/config').then((c) => { isLocalClient = !(c && c.is_local === false); }).catch(() => {});

  const renderList = () => {
    const tabDef = DL_TABS.find((t) => t[0] === activeTab) || DL_TABS[0];
    put(tabsEl, DL_TABS.map(([id, labelKey, pred]) => {
      const cnt = lastItems.filter((it) => pred(it.status)).length;
      return h('button', { class: `tab${id === activeTab ? ' on' : ''}`, type: 'button', role: 'tab',
        'aria-selected': String(id === activeTab),
        onclick: () => { activeTab = id; renderList(); } },
      T(labelKey), h('span', { class: 'count', text: String(cnt) }));
    }));

    const filtered = lastItems.filter((it) => tabDef[2](it.status));
    if (!filtered.length) {
      put(list, h('div', { class: 'empty glass',
        text: lastItems.length ? T('dl.none_cat') : T('dl.none_all') }));
      return;
    }
    const nodes = filtered.map((it) => {
      const sig = dlSig(it);
      const c = cards.get(it.id);
      if (c && c.sig === sig) {            // só texto e barra: os botões sob o mouse continuam os mesmos
        c.el.querySelector('.dl-meta').textContent = dlMeta(it);
        c.el.querySelector('.bar > i').style.width = dlWidth(it);
        return c.el;
      }
      const el = dlCard(it, refresh);
      cards.set(it.id, { el, sig });
      return el;
    });
    const ids = new Set(lastItems.map((it) => it.id));
    for (const id of [...cards.keys()]) if (!ids.has(id)) cards.delete(id);
    if (nodes.length !== list.children.length || nodes.some((n, i) => list.children[i] !== n)) put(list, nodes);
  };

  const refresh = async () => {
    const d = await refreshDlBadge();
    if (!d) return;
    if (aria2Shown !== d.aria2.available) {
      aria2Shown = d.aria2.available;
      put(head, aria2Panel(d.aria2, { isLocal: isLocalClient, onReady: () => refresh() }));
    }
    lastItems = d.items || [];
    renderList();
  };

  const addBtn = h('button', { class: 'btn primary', id: 'dl-add-btn', type: 'button', text: T('dl.add_btn'),
    onclick: () => openAddDownloadModal(refresh) });
  const openDirBtn = h('button', { class: 'btn ghost', id: 'dl-open-dir', type: 'button', text: T('dl.open_dir'),
    onclick: async () => {
      try { await api('/api/system/open-downloads', { method: 'POST' }); toast(T('dl.dir_opened'), 'ok'); }
      catch (e) { toast(e.message, 'bad'); }
    } });
  const clear = h('button', { class: 'btn ghost', type: 'button', text: T('dl.clear_done'), onclick: async () => {
    try { const r = await api('/api/downloads/clear', { method: 'POST' }); toast(T('dl.removed_n', { n: r.removed }), 'ok'); }
    catch (e) { toast(e.message, 'bad'); }
    refresh();
  } });

  put(view,
    h('div', { class: 'dl-head' },
      h('div', { class: 'dl-title-wrap' },
        h('h2', { text: T('dl.active_title') }),
        h('p', { class: 'muted', text: T('dl.active_sub') })),
      h('div', { class: 'dl-head-acts' }, addBtn, openDirBtn, clear)),
    head, tabsEl, list);
  await refresh();
  const timer = setInterval(() => {
    if (!list.isConnected) { clearInterval(timer); return; }
    if (!document.querySelector('dialog[open]')) refresh();
  }, 1500);
}

// ---------- provedores ----------
const CAT_TAG_KEYS = {
  'inglês': 'cat.tag.en', 'softsub': 'cat.tag.softsub', 'recomendado': 'cat.tag.recommended',
  'confiáveis': 'cat.tag.trusted', 'pt-br': 'cat.tag.pt_br', 'outros idiomas': 'cat.tag.other_langs',
  'temporada atual': 'cat.tag.airing', '1080p': 'cat.tag.1080p', 'avançado': 'cat.tag.advanced',
  'local': 'cat.tag.local',
};
const catText = (key, fallback) => { const v = T(key); return v === key ? fallback : v; };
const catName = (c) => catText(`cat.${c.id}.name`, c.name);
const catDesc = (c) => catText(`cat.${c.id}.desc`, c.description || '');
const catTag = (tag) => {
  const k = CAT_TAG_KEYS[String(tag || '').toLowerCase()];
  return k ? catText(k, tag) : tag;
};

const ANIME_MODE_LS = 'aiyori-hub-anime-addon-mode';
const animeAddonMode = () => { try { return localStorage.getItem(ANIME_MODE_LS) === 'aria2' ? 'aria2' : 'stream'; } catch { return 'stream'; } };

/** Aba "Addons" de #/providers (só Animes). Em aparelho pareado a lista é 403: devolve null e não há abas. */
async function animeAddonsPane() {
  let list;
  try { list = (await api('/api/anime/addons')).addons; } catch { return null; }
  const mode = h('select', { id: 'anime-addon-mode' }, h('option', { value: 'stream', text: T('movies.mode_stream') }),
    h('option', { value: 'aria2', text: T('movies.mode_download') }));
  mode.value = animeAddonMode();
  mode.addEventListener('change', () => { try { localStorage.setItem(ANIME_MODE_LS, mode.value); } catch { /* sem storage */ } });
  const rows = h('div', { class: 'provs' });
  const url = h('input', { type: 'text', id: 'anime-addon-url', placeholder: 'https://…/manifest.json  ·  stremio://…', spellcheck: 'false', autocomplete: 'off' });
  const act = async (path, opts) => {
    try { list = (await api(`/api/anime/addons${path}`, opts)).addons; draw(); return true; }
    catch (e) { toast(e.message, 'bad'); return false; }
  };
  const draw = () => put(rows, list.length ? list.map((a) => {
    const toggle = h('input', { type: 'checkbox' });
    toggle.checked = a.enabled;
    toggle.addEventListener('change', () => act(`/${a.id}`, { method: 'PATCH', body: { enabled: toggle.checked } }));
    return h('div', { class: 'prov glass' },
      h('div', { class: 'prov-head' }, h('b', { text: a.name }), a.resources.map((r) => chip(r)), checkRow(toggle, T('dl.active'))),
      h('div', { class: 'muted prov-url', text: a.host }),
      h('div', { class: 'inline' }, h('button', { class: 'btn ghost', type: 'button', text: T('a.remove'),
        onclick: () => act(`/${a.id}`, { method: 'DELETE' }) })));
  }) : h('div', { class: 'empty glass', text: T('anime_addons.none') }));
  const add = async () => {
    if (url.value.trim() && await act('', { method: 'POST', body: { url: url.value.trim() } })) url.value = '';
  };
  url.addEventListener('keydown', (e) => { if (e.key === 'Enter') add(); });
  draw();
  return h('section', { class: 'anime-addons', id: 'anime-addons' },
    h('h3', { text: T('anime_addons.title') }),
    h('p', { class: 'muted', text: T('anime_addons.note') }),
    h('div', { class: 'field' }, h('label', { text: T('movies.mode_label') }), mode),
    h('div', { class: 'inline' }, url, h('button', { class: 'btn primary', type: 'button', id: 'anime-addon-add', text: T('anime_addons.add'), onclick: add })),
    rows);
}

async function viewProviders(view, queryParams) {
  setBackdrop(null);
  const d = await api('/api/providers');
  const listEl = h('div', { class: 'provs' });
  const editor = h('textarea', { id: 'prov-editor', class: 'json-editor', rows: '12', spellcheck: 'false',
    placeholder: T('dl.ph_editor') });
  const reload = () => refreshAll();

  const provCard = (p) => {
    let armed = 0;
    const del = h('button', { class: 'btn ghost', type: 'button', text: T('a.remove') });
    del.addEventListener('click', async () => {
      if (!armed) {
        armed = setTimeout(() => { armed = 0; del.textContent = T('a.remove'); }, 3000);
        del.textContent = T('dl.confirm_remove');
        return;
      }
      clearTimeout(armed);
      try { await api(`/api/providers/${encodeURIComponent(p.id)}`, { method: 'DELETE' }); toast(T('dl.provider_removed'), 'ok'); }
      catch (e) { toast(e.message, 'bad'); }
      reload();
    });
    if (p.invalid) {
      return h('div', { class: 'prov glass' }, h('b', { text: p.name }),
        h('div', { class: 'dl-err', text: T('dl.invalid_profile', { err: p.error }) }), h('div', { class: 'inline' }, del));
    }
    const out = h('div', { class: 'test-result', 'aria-live': 'polite' });
    const toggle = h('input', { type: 'checkbox' });
    toggle.checked = p.enabled;
    toggle.addEventListener('change', async () => {
      try { await api(`/api/providers/${encodeURIComponent(p.id)}`, { method: 'PATCH', body: { enabled: toggle.checked } }); refreshCatalog(); }
      catch (e) { toast(e.message, 'bad'); toggle.checked = !toggle.checked; }
    });
    const q = h('input', { type: 'search', placeholder: T('dl.ph_test') });
    const test = h('button', { class: 'btn', type: 'button', text: T('dl.test') });
    test.addEventListener('click', async () => {
      test.disabled = true;
      out.className = 'test-result'; out.textContent = T('dl.testing');
      try {
        const r = await api(`/api/providers/${encodeURIComponent(p.id)}/test`, { method: 'POST', body: { query: q.value.trim() } });
        out.className = `test-result ${r.ok ? '' : 'bad'}`;
        const sample = r.sample && r.sample.length ? `: ${r.sample.slice(0, 3).join(' · ')}` : '';
        out.textContent = r.ok ? `✓ ${T('dl.test_ok', { n: r.count })}${sample}` : `✗ ${r.error}`;
      } catch (e) { out.className = 'test-result bad'; out.textContent = e.message; }
      test.disabled = false;
    });
    const edit = h('button', { class: 'btn ghost', type: 'button', text: T('dl.edit_json'), onclick: () => {
      const copy = { ...p };
      delete copy.has_apikey;
      if (p.driver === 'torznab') copy.apikey = p.has_apikey ? '••••••••' : '';
      editor.value = JSON.stringify(copy, null, 2);
      advanced.open = true;
      editor.focus();
    } });
    const dispName = catName(p);
    return h('div', { class: 'prov glass' },
      h('div', { class: 'prov-head' }, h('b', { text: dispName }), chip(p.driver), p.local ? chip(T('cat.tag.local')) : null,
        p.driver === 'torznab' ? chip(p.has_apikey ? T('dl.apikey_ok') : T('dl.no_apikey')) : null,
        checkRow(toggle, T('dl.active'))),
      h('div', { class: 'muted prov-url', text: p.url }),
      h('div', { class: 'inline' }, q, test, extLink(p.site_url, T('dl.open_site')), edit, del), out);
  };
  const render = (provs) => put(listEl, provs.length ? provs.map(provCard)
    : h('div', { class: 'empty glass', text: T('dl.no_providers') }));

  // ---- catálogo (1 clique) ----
  const catEl = h('div', { class: 'catalog', id: 'prov-catalog' });
  const renderCatalog = (items) => put(catEl, items.map((c) => {
    const label = catName(c);
    const act = c.enabled
      ? h('span', { class: 'chip seeds', text: T('dl.activated') })
      : h('button', { class: 'btn primary', type: 'button', text: c.requires_setup && !c.installed ? T('dl.configure') : T('dl.enable'),
        onclick: async (e) => {
          if (c.requires_setup && !c.installed) { prefill(c); return; }
          e.currentTarget.disabled = true;
          try {
            const r = await api(`/api/providers/catalog/${encodeURIComponent(c.id)}/install`, { method: 'POST' });
            toast(T(r.created ? 'dl.cat_enabled' : 'dl.cat_reenabled', { name: catName(r.provider) }), 'ok');
            refreshAll();
          } catch (err) { toast(err.message, 'bad'); e.currentTarget.disabled = false; }
        } });
    return h('div', { class: 'cat glass' },
      h('div', { class: 'prov-head' }, h('b', { text: label })),
      h('p', { class: 'muted', text: catDesc(c) }),
      h('div', { class: 'inline' }, (c.tags || []).map((t) => chip(catTag(t)))),
      h('div', { class: 'inline cat-acts' }, act, extLink(c.site_url, T('dl.open_site'))));
  }));

  // ---- formulário simples ----
  const fName = h('input', { id: 'pf-name', type: 'text', placeholder: T('dl.ph_name') });
  const fUrl = h('input', { id: 'pf-url', type: 'url', spellcheck: 'false', placeholder: T('dl.ph_feed') });
  const fKey = h('input', { id: 'pf-key', name: 'aiyori-prov-key', type: 'password', autocomplete: 'new-password',
    'data-lpignore': 'true', 'data-1p-ignore': 'true', spellcheck: 'false', placeholder: T('dl.ph_apikey') });
  const keyRow = h('div', { class: 'field' }, h('label', { text: T('dl.apikey') }), fKey);
  const kind = h('small', { class: 'muted', id: 'pf-kind' });
  const syncKind = () => {
    const drv = guessDriver(fUrl.value.trim());
    keyRow.hidden = drv !== 'torznab';
    kind.textContent = drv ? T('dl.detected_type', { driver: DRIVER_LABEL[drv],
      extra: /[?&](q|query|search|term)=($|&)/.test(fUrl.value) ? T('dl.empty_q') : '' }) : '';
  };
  fUrl.addEventListener('input', syncKind);
  const prefill = (c) => {
    fName.value = catName(c).replace(/\s*\(.*\)$/, '');
    fUrl.value = c.url;
    fKey.value = '';
    syncKind();
    form.scrollIntoView({ behavior: 'smooth', block: 'center' });
    fUrl.focus();
  };
  const addBtn = h('button', { class: 'btn primary', type: 'button', id: 'pf-save', text: T('dl.add_provider') });
  addBtn.addEventListener('click', async () => {
    const body = { name: fName.value.trim(), url: fUrl.value.trim() };
    if (!body.url) { toast(T('dl.enter_url'), 'bad'); return; }
    if (!keyRow.hidden && fKey.value.trim()) body.apikey = fKey.value.trim();
    try {
      const r = await api('/api/providers', { method: 'POST', body });
      toast(T('dl.added_toast', { name: r.saved[0].name, driver: DRIVER_LABEL[r.saved[0].driver] }), 'ok');
      fName.value = ''; fUrl.value = ''; fKey.value = ''; syncKind();
      refreshAll();
    } catch (e) { toast(e.message, 'bad'); }
  });
  syncKind();
  const form = h('div', { class: 'panel glass', id: 'prov-form' }, h('h3', { text: T('dl.add_provider') }),
    h('div', { class: 'field' }, h('label', { text: T('dl.name') }), fName),
    h('div', { class: 'field' }, h('label', { text: T('dl.feed_url') }), fUrl, kind),
    keyRow, h('div', { class: 'inline' }, addBtn),
    h('small', { class: 'muted', text: T('dl.local_note') }));

  // ---- importar (URL / arquivo) ----
  const impUrl = h('input', { id: 'pi-url', type: 'url', spellcheck: 'false', placeholder: T('dl.ph_import_url') });
  const postProfiles = async (path, body) => {
    try {
      const r = await api(path, { method: 'POST', body });
      const errMsg = r.errors.length ? T('dl.imported_err', { n: r.errors.length, msg: r.errors[0].error }) : '';
      toast(T('dl.imported_n', { n: r.saved.length, err: errMsg }), r.errors.length ? '' : 'ok');
      refreshAll();
      return true;
    } catch (e) { toast(e.message, 'bad'); return false; }
  };
  const impBtn = h('button', { class: 'btn', type: 'button', id: 'pi-go', text: T('dl.import_url'),
    onclick: async () => { if (await postProfiles('/api/providers/import-url', { url: impUrl.value.trim() })) impUrl.value = ''; } });
  const file = h('input', { type: 'file', accept: '.json,application/json', hidden: true });
  file.addEventListener('change', async () => {
    const f = file.files[0];
    file.value = '';
    if (!f) return;
    let body;
    try { body = JSON.parse(await f.text()); } catch { toast(T('dl.not_json'), 'bad'); return; }
    postProfiles('/api/providers', body);
  });

  // ---- modo avançado (JSON), fechado por padrão ----
  const save = h('button', { class: 'btn primary', type: 'button', id: 'prov-save', text: T('dl.save_json') });
  save.addEventListener('click', async () => {
    let body;
    try { body = JSON.parse(editor.value); } catch { toast(T('dl.bad_json'), 'bad'); return; }
    if (await postProfiles('/api/providers', body)) editor.value = '';
  });
  const advanced = h('details', { class: 'panel glass advanced' }, h('summary', { text: T('dl.advanced') }),
    h('div', { class: 'inline' }, Object.keys(d.templates).map((k) => h('button', { class: 'btn ghost', type: 'button', text: T('dl.template_n', { name: k }),
      onclick: () => { editor.value = JSON.stringify(d.templates[k], null, 2); } }))),
    editor, h('div', { class: 'inline' }, save),
    h('ul', { class: 'help' }, [['json_feed', T('dl.help_json')], ['rss_xml', T('dl.help_rss')], ['torznab', T('dl.help_torznab')]]
      .map(([k, txt]) => h('li', {}, h('b', { text: `${k}: ` }), txt))));

  const refreshCatalog = async () => renderCatalog((await api('/api/providers/catalog')).items);
  const refreshAll = async () => {
    const [x, cat] = await Promise.all([api('/api/providers'), api('/api/providers/catalog')]);
    render(x.providers);
    renderCatalog(cat.items);
  };
  render(d.providers);
  renderCatalog((await api('/api/providers/catalog')).items);
  const provPane = [
    h('p', { class: 'muted', text: T('dl.providers_sub') }),
    h('h3', { class: 'sec', text: T('dl.catalog') }), catEl,
    h('h3', { class: 'sec', text: T('dl.yours') }), listEl,
    form,
    h('div', { class: 'panel glass' }, h('h3', { text: T('dl.import') }),
      h('div', { class: 'inline' }, impUrl, impBtn,
        h('button', { class: 'btn ghost', type: 'button', text: T('dl.json_file'), onclick: () => file.click() }), file)),
    advanced];
  const addons = await animeAddonsPane();
  put(view, h('h2', { text: T('dl.providers_title') }), addons
    ? settingsTabs([['providers', 'anime_addons.tab_providers', provPane], ['addons', 'anime_addons.tab_addons', [addons]]],
      (queryParams && queryParams.get('tab')) || (location.hash.includes('add') && !location.hash.includes('addons') ? 'providers' : ''), 'aiyori-hub-provtab')
    : h('div', {}, provPane));
  if (location.hash.includes('add')) form.scrollIntoView({ block: 'center' });
}

const DRIVER_LABEL = { rss_xml: 'RSS', json_feed: 'JSON', torznab: 'Torznab' };

/** Mesma heurística do servidor (registry.detect_driver), só para mostrar/esconder a chave API. */
function guessDriver(url) {
  try {
    const u = new URL(url.replace('{query}', 'x'));
    const p = u.pathname.toLowerCase(); const q = u.search.toLowerCase();
    if (p.includes('torznab') || /\/api\/?$/.test(p) || /[?&]t=(search|caps)/.test(q) || q.includes('apikey=')) return 'torznab';
    if (p.endsWith('.json') || p.includes('/json') || /(format|type)=json/.test(q)) return 'json_feed';
    return 'rss_xml';
  } catch { return ''; }
}

/** Link externo seguro (só http/https; nova aba sem opener/referrer). */
function extLink(href, text, cls = 'btn ghost') {
  if (!/^https?:\/\//i.test(href || '') || href.includes('{apikey}')) return null;
  return h('a', { class: cls, href, target: '_blank', rel: 'noopener noreferrer', text });
}

// ---------- “Buscar episódios” (página da obra, padrão Seanime) ----------
function parseReleaseTags(raw) {
  const s = raw || '';
  const tags = [];
  if (/\b(hevc|x265|h\.?265)\b/i.test(s)) tags.push(['HEVC', 'codec']);
  else if (/\bav1\b/i.test(s)) tags.push(['AV1', 'codec']);
  else if (/\b(avc|x264|h\.?264)\b/i.test(s)) tags.push(['AVC', '']);
  if (/\b10[- ]?bit\b|hi10p/i.test(s)) tags.push(['10-bit', '']);
  if (/dual[- ]?audio|multi[- ]?audio/i.test(s)) tags.push(['Dual-Audio', 'audio']);
  else if (/\bdub(bed|lado)?\b/i.test(s)) tags.push(['Dub', 'audio']);
  if (/multi[- ]?subs?|multiple subtitle/i.test(s)) tags.push(['Multi-Subs', 'sub']);
  if (/\b(bd|bluray|blu-ray|bdrip)\b/i.test(s)) tags.push(['Blu-ray', '']);
  else if (/\bweb[- ]?(dl|rip)\b/i.test(s)) tags.push(['WEB-DL', '']);
  return tags;
}

let activeSearchEp = null;   // um só listener 'aiyori:search-ep' vivo (não prende telas antigas)
function mediaSources(m, files) {
  const box = h('section', { class: 'sources', id: 'sources' });
  const epIn = h('input', { id: 'src-ep', class: 'ep-in', type: 'number', min: '0', max: '9999', placeholder: T('dl.ph_all') });
  const qual = h('select', { id: 'src-qual' }, [['', T('dl.any_quality')], ['1080p', '1080p'], ['2160p', '4K / 2160p'], ['720p', '720p'], ['480p', '480p']]
    .map(([v, t]) => h('option', { value: v, text: t })));
  const prov = h('select', { id: 'src-prov' }, h('option', { value: '', text: T('dl.all_providers') }));
  const noSeed = h('input', { id: 'src-noseed', type: 'checkbox' });
  noSeed.checked = true;
  const noPack = h('input', { id: 'src-nopack', type: 'checkbox' });
  const batchBar = h('div', { class: 'batch-bar glass', id: 'src-batch-bar', hidden: true });
  const results = h('div', { class: 'src-results' });
  const addonBox = h('div', { class: 'src-results src-addons' });
  const grid = h('div', { class: 'ep-grid' });
  const local = new Map();
  files.forEach((f) => { if (f.episode != null && !local.has(f.episode)) local.set(f.episode, f); });
  let last = null;
  let dls = [];
  const selected = new Map();
  let pendingConfirmAll = null;

  const fmtEpNum = (n) => (n < 10 ? `0${n}` : String(n));

  const renderGrid = () => {
    const total = Math.min(500, m.episodes || Math.max(0, ...files.map((f) => f.episode || 0)));
    if (!total) { grid.hidden = true; return; }
    grid.hidden = false;
    const selectedEp = epIn.value !== '' ? Number(epIn.value) : null;
    const active = new Map(dls.filter((x) => x.anilist_id === m.id && x.episode_number != null && DL_ACTIVE.has(x.status))
      .map((x) => [x.episode_number, x]));
    // o poll de 3 s chamava isto com o mesmo estado: até 500 botões recriados a cada volta. Só reconstrói
    // quando algo visível muda (total, seleção, status/% de algum episódio em download).
    const sig = `${total}|${selectedEp}|${[...active].map(([n, d]) => `${n}:${d.status}:${Math.round((d.progress || 0) * 100)}`).join(',')}`;
    if (sig === grid._sig) return;
    grid._sig = sig;
    put(grid, Array.from({ length: total }, (_, i) => i + 1).map((n) => {
      const f = local.get(n);
      const d = active.get(n);
      const isSel = selectedEp === n;
      if (f) {
        return h('button', { class: `epb have${isSel ? ' sel' : ''}`, type: 'button',
          title: T('dl.ep_ready', { n }),
          onclick: () => openPlayer(f.id) },
        h('span', { text: fmtEpNum(n) }),
        h('i', { class: 'epb-dot ok', 'aria-hidden': 'true' }));
      }
      if (d) {
        const pct = d.status === 'downloading' ? ` ${Math.round((d.progress || 0) * 100)}%` : '';
        return h('button', { class: 'epb busy', type: 'button',
          title: `${DL_STATUS[d.status]}${pct}`,
          onclick: () => go('#/downloads') },
        h('span', { text: fmtEpNum(n) }),
        h('i', { class: 'epb-dot busy', 'aria-hidden': 'true' }));
      }
      return h('button', { class: `epb${isSel ? ' sel' : ''}`, type: 'button',
        title: T('dl.filter_ep', { n }),
        onclick: () => { epIn.value = String(n); renderGrid(); search(); } },
      h('span', { text: fmtEpNum(n) }));
    }));
  };
  let pollTimer = 0;
  const loadDls = async () => {
    clearTimeout(pollTimer);
    try { dls = (await api('/api/downloads')).items; } catch { dls = []; }
    renderGrid();
    const busy = dls.some((x) => x.anilist_id === m.id && DL_ACTIVE.has(x.status));
    const done = dls.filter((x) => x.anilist_id === m.id && x.file_id && !DONE_SEEN.has(x.id)
      && (x.status === 'ready' || x.status === 'downloaded') && !files.some((f) => f.id === x.file_id));
    done.forEach((x) => DONE_SEEN.add(x.id));
    if (done.length) { route(); return; }      // episódio novo na biblioteca: recarrega a página
    if (busy) pollTimer = setTimeout(function again() {
      if (!box.isConnected) return;
      if (document.hidden) { pollTimer = setTimeout(again, 3000); return; }   // aba oculta: sem rede nem DOM
      loadDls();
    }, 3000);
  };
  if (window.AiyoriHub && window.AiyoriHub.viewScope) window.AiyoriHub.viewScope.onAbort(() => clearTimeout(pollTimer));

  async function download(r, btn, mode) {
    btn.disabled = true;
    try {
      const ep = epIn.value !== '' ? Number(epIn.value) : r.episode;
      const res = await api('/api/downloads', { method: 'POST', body: { uri: r.uri, provider: r.provider, title: r.title,
        media_id: m.id, episode: ep ?? null, mode } });
      toast(REUSED_MSG[res.reused] || (mode === 'choose' ? T('dl.read_pack') : T('dl.started')), 'ok');
      refreshDlBadge();
      loadDls();
    } catch (e) { toast(e.message, 'bad'); btn.disabled = false; }
  }

  const filteredRows = () => {
    if (!last) return [];
    return last.results.filter((r) => (!qual.value || r.resolution === qual.value)
      && (!prov.value || ((r.extra && r.extra.providers) || [r.provider]).includes(prov.value))
      && (!noSeed.checked || (r.seeders || 0) > 0) && (!noPack.checked || !r.is_batch));
  };

  async function submitBatch(itemsList, btn) {
    if (!itemsList.length) return;
    if (btn) btn.disabled = true;
    try {
      const payload = itemsList.map((r) => ({
        uri: r.uri, provider: r.provider, title: r.title,
        episode: epIn.value !== '' ? Number(epIn.value) : (r.episode ?? null),
        mode: 'auto',
      }));
      const res = await api('/api/downloads/batch', { method: 'POST', body: { media_id: m.id, items: payload } });
      selected.clear();
      pendingConfirmAll = null;
      toast(T('dl.batch_done', { added: res.added, skipped: (res.skipped_local || 0) + (res.skipped_active || 0) }),
        res.added ? 'ok' : '');
      refreshDlBadge();
      loadDls();
      render();
    } catch (e) { toast(e.message, 'bad'); }
    finally { if (btn) btn.disabled = false; }
  }

  const pickBestAll = (rows, fromEp, toEp) => {
    const byEp = new Map();
    const loose = [];
    for (const r of rows) {
      if (r.is_batch) continue;
      if (r.episode != null) {
        if (local.has(r.episode)) continue;
        if (fromEp != null && r.episode < fromEp) continue;
        if (toEp != null && r.episode > toEp) continue;
        const cur = byEp.get(r.episode);
        if (!cur || (r.seeders || 0) > (cur.seeders || 0)) byEp.set(r.episode, r);
      } else if (fromEp == null && toEp == null) {
        loose.push(r);
      }
    }
    const ordered = [...byEp.entries()].sort((a, b) => a[0] - b[0]).map(([, r]) => r);
    return ordered.length ? ordered : loose;
  };

  const renderBatchBar = (rows) => {
    const visible = rows.slice(0, 100);
    if (!visible.length) { batchBar.hidden = true; return; }
    batchBar.hidden = false;
    const allVisChecked = visible.every((r) => selected.has(r.uri));
    const selAllCb = h('input', { type: 'checkbox', class: 'src-chk', id: 'src-sel-all' });
    selAllCb.checked = allVisChecked;
    selAllCb.addEventListener('change', () => {
      if (selAllCb.checked) visible.forEach((r) => selected.set(r.uri, r));
      else visible.forEach((r) => selected.delete(r.uri));
      render();
    });
    const fromIn = h('input', { type: 'number', id: 'batch-from', min: '1', max: '9999', placeholder: T('dl.batch_from') });
    const toIn = h('input', { type: 'number', id: 'batch-to', min: '1', max: '9999', placeholder: T('dl.batch_to') });
    const applyRange = h('button', { type: 'button', class: 'btn ghost small', id: 'batch-range-btn', text: T('dl.batch_range_btn'),
      onclick: () => {
        const fromV = fromIn.value !== '' ? Number(fromIn.value) : null;
        const toV = toIn.value !== '' ? Number(toIn.value) : null;
        let picked;
        if (fromV != null || toV != null) {
          picked = pickBestAll(rows, fromV, toV);
          if (!picked.length && fromV == null && toV != null) picked = pickBestAll(rows, null, null).slice(0, toV);
        } else {
          picked = pickBestAll(rows, null, null);
        }
        selected.clear();
        picked.forEach((r) => selected.set(r.uri, r));
        if (!picked.length) toast(T('dl.batch_none_match'), '');
        render();
      } });
    const dlSelBtn = h('button', { type: 'button', class: 'btn primary small', id: 'src-batch-sel',
      text: T('dl.batch_dl_sel', { n: selected.size }), disabled: selected.size === 0,
      onclick: (e) => submitBatch([...selected.values()], e.currentTarget) });
    const dlAllBtn = h('button', { type: 'button', class: 'btn ghost small', id: 'src-batch-all',
      text: T('dl.batch_dl_all'),
      onclick: (e) => {
        const items = pickBestAll(rows, null, null);
        if (!items.length) { toast(T('dl.batch_none_match'), ''); return; }
        if (items.length > 10) { pendingConfirmAll = items; renderBatchBar(rows); return; }
        submitBatch(items, e.currentTarget);
      } });
    const confirmRow = pendingConfirmAll ? h('div', { class: 'batch-confirm' },
      h('span', { text: T('dl.batch_confirm', { n: pendingConfirmAll.length }) }),
      h('button', { type: 'button', class: 'btn primary small', id: 'src-batch-confirm-go', text: T('dl.batch_confirm_go'),
        onclick: (e) => submitBatch(pendingConfirmAll, e.currentTarget) }),
      h('button', { type: 'button', class: 'btn ghost small', text: T('common.cancel'),
        onclick: () => { pendingConfirmAll = null; renderBatchBar(rows); } })) : null;
    put(batchBar,
      h('div', { class: 'batch-left' },
        h('label', { class: 'inline' }, selAllCb, h('span', { text: T('dl.batch_sel_all') })),
        h('div', { class: 'batch-range' }, fromIn, h('span', { text: '–' }), toIn, applyRange)),
      h('div', { class: 'batch-right' }, dlSelBtn, dlAllBtn),
      confirmRow);
  };

  const resultRow = (r) => {
    const provs = (r.extra && r.extra.providers) || [r.provider];
    const ep = epIn.value !== '' ? Number(epIn.value) : null;
    const seeds = r.seeders ?? 0;
    const seedCls = seeds >= 20 ? 'hi' : (seeds > 0 ? 'mid' : 'zero');
    const resCls = r.resolution ? (r.resolution.includes('2160') || r.resolution.toLowerCase().includes('4k') ? 'uhd' : (r.resolution.includes('1080') ? 'fhd' : 'hd')) : '';
    const extraTags = parseReleaseTags(r.title);
    const acts = [];
    const ext = extLink(r.link, '↗', 'icon src-ext');
    if (ext) ext.title = T('dl.open_provider');
    if (r.is_batch) {
      acts.push(h('button', { class: 'btn primary', type: 'button', text: T('dl.choose_files'), onclick: (e) => download(r, e.currentTarget, 'choose') }));
      if (ep != null) acts.push(h('button', { class: 'btn ghost small', type: 'button', text: T('dl.only_ep', { n: ep }), onclick: (e) => download(r, e.currentTarget, 'auto') }));
    } else {
      acts.push(h('button', { class: 'btn primary', type: 'button', text: T('dl.download'), onclick: (e) => download(r, e.currentTarget, 'auto') }));
    }
    const chk = h('input', { type: 'checkbox', class: 'src-chk', 'aria-label': r.clean_title || r.title });
    chk.checked = selected.has(r.uri);
    chk.addEventListener('change', () => {
      if (chk.checked) selected.set(r.uri, r); else selected.delete(r.uri);
      renderBatchBar(filteredRows());
    });
    return h('div', { class: 'src glass src-with-chk' },
      chk,
      h('div', { class: 'src-main' },
        h('div', { class: 'src-top' },
          r.group ? h('span', { class: 'src-grp', text: r.group }) : null,
          h('b', { class: 'src-ttl', text: r.clean_title || r.title }),
          r.is_batch
            ? h('span', { class: 'tbadge pack', text: 'Pack' })
            : (r.episode != null ? h('span', { class: 'tbadge ep', text: `Ep. ${r.episode}` }) : null)),
        h('div', { class: 'muted src-raw', text: r.title }),
        h('div', { class: 'src-meta-row' },
          r.audio_badge ? h('span', { class: `tbadge audio audio-${String(r.audio_badge).toLowerCase().includes('pt') ? 'pt' : (String(r.audio_badge).toLowerCase().includes('dual') ? 'dual' : (String(r.audio_badge).toLowerCase().includes('en') ? 'en' : 'ja'))}`, text: r.audio_badge }) : null,
          r.resolution ? h('span', { class: `tbadge res ${resCls}`, text: r.resolution }) : null,
          extraTags.map(([lbl, kind]) => h('span', { class: `tbadge ${kind}`, text: lbl })),
          h('span', { class: 'src-stat', text: fmtSize(r.size) }),
          h('span', { class: `src-seeds ${seedCls}`, text: `▲ ${r.seeders ?? 0} seed${r.seeders === 1 ? '' : 's'}` }),
          h('span', { class: 'src-prov-lbl', text: provs.join(' · ') }))),
      h('div', { class: 'src-acts' }, ext, acts));
  };
  const addonRow = (s) => {
    const first = animeAddonMode();
    const dl = h('button', { class: `btn ${first === 'aria2' ? 'primary' : 'ghost'}`, type: 'button', text: T('dl.download') });
    dl.addEventListener('click', async () => {
      dl.disabled = true;
      try {
        const res = await api('/api/cinema/download', { method: 'POST', body: { token: s.token } });
        toast(REUSED_MSG[res.reused] || T('dl.started'), 'ok');
        refreshDlBadge();
        loadDls();
      } catch (e) { toast(e.message, 'bad'); dl.disabled = false; }
    });
    return h('div', { class: 'src glass' },
      h('div', { class: 'src-main' },
        h('div', { class: 'src-top' }, h('span', { class: 'tbadge', text: 'Addon' }), h('b', { class: 'src-ttl', text: s.name || s.addon })),
        h('div', { class: 'muted src-raw', text: s.filename || s.title }),
        h('div', { class: 'src-meta-row' }, s.size ? h('span', { class: 'src-stat', text: fmtSize(s.size) }) : null,
          h('span', { class: 'src-prov-lbl', text: s.addon }))),
      h('div', { class: 'src-acts' },
        h('button', { class: `btn ${first === 'stream' ? 'primary' : 'ghost'}`, type: 'button', 'data-watch': '', text: T('movies.watch_now'),
          onclick: () => window.AiyoriCinema.watch(s.token) }), dl));
  };
  const renderAddons = (data) => {
    if (!data || !data.addon_count) { put(addonBox); return; }
    const rows = data.addons.flatMap((g) => [g.error ? h('div', { class: 'dl-err', text: `${g.addon}: ${window.tErr(g.error)}` }) : null,
      ...g.streams.map(addonRow)]).filter(Boolean);
    const hint = epIn.value === '' && m.format !== 'MOVIE' ? T('anime_addons.pick_ep') : T('dl.none_found');
    put(addonBox, h('h3', { text: T('anime_addons.sources') }), rows.length ? rows : h('p', { class: 'muted', text: hint }));
  };
  const render = () => {
    if (!last) return;
    const rows = filteredRows();
    renderBatchBar(rows);
    put(results, last.errors.map((e) => h('div', { class: 'dl-err', text: `${e.provider}: ${e.error}` })),
      rows.length ? rows.slice(0, 100).map(resultRow)
        : h('div', { class: 'empty glass', text: last.results.length ? T('dl.none_filtered') : T('dl.none_found') }));
  };
  async function search() {
    batchBar.hidden = true;
    pendingConfirmAll = null;
    put(addonBox);
    put(results, h('div', { class: 'loading' }, h('span', { class: 'spin' }), T('dl.searching')));
    const params = new URLSearchParams();
    if (epIn.value !== '') params.set('episode', String(Number(epIn.value)));
    try {
      last = await api(`/api/media/${m.id}/sources?${params}`);
      renderAddons(last);
      if (!last.providers) {
        const only = last.addon_count;   // sem Provider, mas com addons: não manda configurar nada
        last = null;
        if (only) { put(results); return; }
        put(results, h('div', { class: 'empty glass' }, h('p', { text: T('dl.no_active_provider') }),
          h('a', { class: 'btn primary', href: '#/plugins', text: T('dl.enable_provider') })));
        return;
      }
      render();
    } catch (e) { put(results, h('div', { class: 'empty glass', text: e.message })); }
  }
  for (const el of [qual, prov, noSeed, noPack]) el.addEventListener('change', render);
  epIn.addEventListener('input', renderGrid);
  const onSearchEp = (e) => {            // vindo da grade rica de episódios (card/⋮): filtra e busca
    if (!box.isConnected) { document.removeEventListener('aiyori:search-ep', onSearchEp); if (activeSearchEp === onSearchEp) activeSearchEp = null; return; }
    epIn.value = String(e.detail.episode);
    renderGrid();
    search();
  };
  if (activeSearchEp) document.removeEventListener('aiyori:search-ep', activeSearchEp);
  activeSearchEp = onSearchEp;
  document.addEventListener('aiyori:search-ep', onSearchEp);
  epIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') search(); });
  api('/api/providers').then((d) => {
    d.providers.filter((p) => p.enabled && !p.invalid).forEach((p) => prov.append(h('option', { value: p.id, text: catName(p) })));
  }).catch((e) => window.AiyoriHub.toast(T('dl.provider_fail', { err: e.message }), 'bad'));

  const pillCheck = (input, label) => h('label', { class: 'src-pill-chk' }, input, h('span', { text: label }));

  put(box,
    h('div', { class: 'src-ep-head' },
      h('div', { class: 'src-ep-title' },
        h('h3', { text: T('dl.pick_episode') }),
        h('span', { class: 'src-legend' },
          h('span', { class: 'leg-it' }, h('i', { class: 'epb-dot ok' }), T('dl.in_library')),
          h('span', { class: 'leg-it' }, h('i', { class: 'epb-dot busy' }), T('dl.downloading')))),
      h('button', { class: 'btn ghost small', type: 'button', text: T('dl.whole_series'),
        onclick: () => { epIn.value = ''; renderGrid(); search(); } })),
    grid,
    h('div', { class: 'src-toolbar' },
      h('label', { class: 'src-ep-box', title: T('dl.ep_title') }, h('span', { class: 'muted', text: 'Ep.' }), epIn),
      qual,
      prov,
      pillCheck(noSeed, T('dl.with_seeds')),
      pillCheck(noPack, T('dl.no_packs')),
      h('button', { class: 'btn primary', type: 'button', id: 'src-search', text: T('dl.search_releases'), onclick: search })),
    batchBar,
    results,
    addonBox);
  loadDls();
  return box;
}

// ---------- Configurações: painel de downloads ----------
function downloadsSettings(cfg, st) {
  const dir = h('input', { id: 'cfg-dl-dir', type: 'text', value: cfg.downloads.dir || '', spellcheck: 'false',
    placeholder: cfg.library.paths[0] ? T('dl.default_path', { path: cfg.library.paths[0] }) : T('dl.default_dir') });
  const pre = h('input', { id: 'cfg-dl-pre', type: 'checkbox' });
  pre.checked = cfg.downloads.pretranslate !== false;
  const autoNext = h('input', { id: 'cfg-dl-autonext', type: 'checkbox' });
  autoNext.checked = !!cfg.downloads.auto_next_enabled;
  const bwOpts = [['1500K', '1.5 MB/s'], ['3000K', '3 MB/s'], ['5000K', '5 MB/s'], ['0', T('dl.bw_unlimited')]];
  const bwLimit = h('select', { id: 'cfg-dl-autonext-limit' },
    bwOpts.map(([v, text]) => h('option', { value: v, text })));
  bwLimit.value = cfg.downloads.auto_next_stream_limit || '1500K';
  const syncAuto = () => { bwLimit.disabled = !autoNext.checked; };
  autoNext.addEventListener('change', syncAuto);
  syncAuto();
  const prefRes = h('select', { id: 'cfg-dl-pref-res' },
    ['2160p', '1080p', '720p', '480p'].map((v) => h('option', { value: v, text: v })));
  prefRes.value = cfg.downloads.preferred_resolution || '1080p';
  const prefGroups = h('input', { id: 'cfg-dl-pref-groups', type: 'text', spellcheck: 'false',
    value: (cfg.downloads.preferred_groups || []).join(', '), placeholder: T('dl.pref_groups_ph') });
  const audioPrefOpts = [
    ['any', T('dl.audio_any')],
    ['ja', T('dl.audio_ja')],
    ['dual', T('dl.audio_dual')],
    ['en', T('dl.audio_en')],
    ['pt-br', T('dl.audio_ptbr')],
  ];
  const audioPref = h('select', { id: 'cfg-audio-pref' },
    audioPrefOpts.map(([v, text]) => h('option', { value: v, text })));
  audioPref.value = cfg.audio_preference || 'any';
  const a = (st.downloaders || []).find((x) => x.id === 'aria2') || {};
  const aria2Ctrl = createAria2Control({ isLocal: !!cfg.is_local, idPrefix: 'cfg-aria2', initial: a });
  const el = h('div', { class: 'panel glass' }, h('h3', { text: T('dl.downloads') }),
    h('div', { class: 'field' }, h('label', { text: T('dl.downloads_dir') }), dir,
      h('small', { text: T('dl.dir_help') })),
    h('div', { class: 'field' }, h('label', { text: T('dl.pref_res') }), prefRes),
    h('div', { class: 'field' }, h('label', { text: T('dl.audio_pref') }), audioPref,
      h('small', { text: T('dl.audio_pref_d') })),
    h('div', { class: 'field' }, h('label', { text: T('dl.pref_groups') }), prefGroups),
    checkRow(pre, T('dl.pretranslate')),
    checkRow(autoNext, T('dl.auto_next')),
    h('small', { class: 'muted', text: T('dl.auto_next_d') }),
    h('div', { class: 'field' }, h('label', { text: T('dl.auto_next_limit') }), bwLimit,
      h('small', { text: T('dl.auto_next_limit_d') })),
    h('hr', { class: 'tts-sep' }),
    h('strong', { text: T('dl.aria_title') }),
    aria2Ctrl.el,
    h('p', { class: 'muted', text: T('dl.search_providers', { list: ((st.providers || []).filter((p) => p.enabled !== false && !p.invalid)).length ? (st.providers || []).filter((p) => p.enabled !== false && !p.invalid).map((p) => catName(p)).join(', ') : T('dl.none') }) },
      h('a', { href: '#/plugins', text: T('dl.manage') })));
  return {
    el,
    audioPref: () => audioPref.value,
    value: () => ({
      dir: dir.value.trim(),
      pretranslate: pre.checked,
      auto_next_enabled: autoNext.checked,
      auto_next_stream_limit: bwLimit.value,
      preferred_resolution: prefRes.value,
      preferred_groups: prefGroups.value.split(',').map((g) => g.trim()).filter(Boolean),
    }),
  };
}

// Badge: 5 s com download ativo, 20 s em repouso; nada com a aba oculta (volta ao ficar visível).
let dlBadgeTimer = 0;
let dlBadgeFast = false;
function dlBadgeSchedule(d) {
  clearTimeout(dlBadgeTimer);
  if (document.hidden) return;
  dlBadgeFast = !!(d && d.active);
  dlBadgeTimer = setTimeout(dlBadgeTick, dlBadgeFast ? 5000 : 20000);
}
async function dlBadgeTick() {
  clearTimeout(dlBadgeTimer);
  if (document.hidden) return;
  dlBadgeSchedule(await refreshDlBadge());
}
document.addEventListener('DOMContentLoaded', () => {
  dlBadgeTick();
  document.addEventListener('visibilitychange', () => { if (!document.hidden) dlBadgeTick(); });
  window.addEventListener('hashchange', () => { if (location.hash.startsWith('#/downloads')) dlBadgeTick(); });
});
