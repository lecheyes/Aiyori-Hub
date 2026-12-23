'use strict';
/* Aiyori Hub — Modo Cinema com o protocolo de addons do Stremio: início, detalhes, fontes e addons. */
(() => {
  const H = () => window.AiyoriHub;
  const U = () => window.AiyoriMovies.ui;
  const h = (...a) => H().h(...a);
  const put = (...a) => H().put(...a);
  const api = (...a) => H().api(...a);
  const toast = (...a) => H().toast(...a);
  const go = (...a) => H().go(...a);
  const T = (k, p) => window.t(k, p);
  const enc = encodeURIComponent;
  const MODE_LS = 'aiyori-hub-cinema-mode';
  const GENRES = ['Action', 'Adventure', 'Animation', 'Biography', 'Comedy', 'Crime', 'Documentary', 'Drama', 'Family',
    'Fantasy', 'History', 'Horror', 'Mystery', 'Romance', 'Sci-Fi', 'Sport', 'Thriller', 'War', 'Western'];
  const typeLabel = (t) => T(t === 'movie' ? 'movies.type_movie' : 'movies.type_tv');
  const errorLine = (addon, err) => h('p', { class: 'cinema-warn', text: T('movies.addon_error', { addon, err: window.tErr(err) }) });
  const empty = (text) => h('div', { class: 'empty glass' }, h('p', { text }));

  // ---------- preferência: assistir na hora ou baixar ----------
  async function playbackMode() {
    await window.AiyoriPrefs.load();
    const cfg = window.AiyoriPrefs.config() || {};
    let local = null;
    try { local = localStorage.getItem(MODE_LS); } catch { /* sem storage */ }
    const mode = (!window.AiyoriPrefs.isLocal() && local) || (cfg.cinema && cfg.cinema.playback_mode) || 'stream';
    return mode === 'stream' ? 'stream' : 'aria2';     // 'download' = nome antigo
  }

  async function saveMode(mode) {
    if (!window.AiyoriPrefs.isLocal()) {
      try { localStorage.setItem(MODE_LS, mode); } catch { /* sem storage */ }
      return;
    }
    await api('/api/config', { method: 'POST', body: { cinema: { playback_mode: mode } } });
    await window.AiyoriPrefs.load(true);
  }

  /** <img> do Cinema que, se falhar (404 do addon), vira um bloco com texto: nunca o ícone de imagem quebrada. */
  function art(attrs, fallback, cls = 'cinema-card-ph') {
    const img = H().fadeImg(attrs);
    const swap = () => {
      if (img.isConnected) img.replaceWith(h('div', { class: `${cls} ${attrs.class || ''}`.trim(), text: fallback || '' }));
    };
    img.addEventListener('error', swap, { once: true });
    if (img.complete && img.naturalWidth === 0) queueMicrotask(swap);
    return img;
  }
  const initials = (n) => n.split(/\s+/).map((w) => w[0]).join('').slice(0, 2).toUpperCase();

  // ---------- início ----------
  function card(item) {
    return U().posterCard({ ...item, media_type: item.type });
  }

  function slide(item) {
    const bg = item.backdrop || item.poster;
    return [
      bg ? art({ class: 'hero-art', src: bg, alt: '', loading: 'eager' }) : null,
      h('div', { class: 'hero-fade' }),
      h('div', { class: 'hero-body hero-slide-in' },
        h('div', { class: 'hero-text' },
          h('div', { class: 'pills' },
            h('span', { class: 'pill', text: typeLabel(item.type) }),
            item.year ? h('span', { class: 'pill pill-soft', text: String(item.year) }) : null,
            item.rating ? h('span', { class: 'pill pill-score', text: `IMDb ★ ${item.rating}` }) : null),
          h('h1', { text: item.title }),
          item.overview ? h('p', { class: 'hero-desc', text: item.overview }) : null,
          h('div', { class: 'hero-actions' },
            h('a', { class: 'btn primary', href: `#/movies/${item.type}/${item.id}`, text: T('movies.open_details') }),
            h('a', { class: 'btn ghost', href: '#/movies/library', text: T('movies.nav_library') })))),
    ];
  }

  /** Até 6 destaques, alternando as fileiras (filmes/séries) e sem repetir título. */
  function highlights(rows) {
    const out = new Map();
    const max = Math.max(0, ...rows.map((r) => r.items.length));
    for (let i = 0; i < max && out.size < 6; i += 1) {
      for (const r of rows) {
        const it = r.items[i];
        if (it && (it.backdrop || it.poster) && out.size < 6) out.set(`${it.type}/${it.id}`, it);
      }
    }
    const list = [...out.values()];
    return list.sort((a, b) => Number(!!b.backdrop) - Number(!!a.backdrop));
  }

  /** Mesma mecânica do hero de Animes: 7 s, pausa no hover/foco, barras e setas. */
  function heroCarousel(items) {
    let idx = 0;
    let paused = false;
    let timer = 0;
    const many = items.length > 1;
    const stage = h('div', { class: 'hero-stage' });
    const bars = many ? h('div', { class: 'hero-bars', role: 'tablist', 'aria-label': T('a.highlights') },
      ...items.map((it, i) => h('button', { class: 'hero-bar-btn', type: 'button', role: 'tab', 'aria-label': it.title, onclick: () => select(i, true) }))) : null;
    const arrow = (key, d, step) => h('button', { class: 'icon hero-arrow', type: 'button', 'aria-label': T(key),
      onclick: () => select((idx + step + items.length) % items.length, true) }, H().svgIcon([['path', { d }]]));
    const el = h('section', { class: 'hero hero-carousel cinema-hero' }, bars, stage,
      many ? h('div', { class: 'hero-arrows' }, arrow('a.prev', 'm15 6-6 6 6 6', -1), arrow('a.next', 'm9 6 6 6-6 6', 1)) : null);

    const stop = () => { if (timer) { clearInterval(timer); timer = 0; } };
    function start() {
      stop();
      const cinema = (window.AiyoriPrefs.config() || {}).cinema || {};
      if (!many || H().reducedMotion() || cinema.hero_autoplay === false) return;
      timer = H().viewScope.interval(() => {
        if (!el.isConnected) { stop(); return; }
        if (!paused && !document.hidden) select((idx + 1) % items.length, false);
      }, 7000);
    }
    H().viewScope.onAbort(stop);
    function select(next, manual) {
      idx = next;
      const item = items[idx];
      H().setBackdrop(item.backdrop || item.poster, 'cinema');
      if (bars) bars.querySelectorAll('.hero-bar-btn').forEach((b, i) => {
        b.classList.toggle('active', i === idx);
        b.setAttribute('aria-selected', String(i === idx));
      });
      put(stage, ...slide(item));
      if (manual) start();
    }

    el.addEventListener('mouseenter', () => { paused = true; });
    el.addEventListener('mouseleave', () => { paused = false; });
    el.addEventListener('focusin', () => { paused = true; });
    el.addEventListener('focusout', () => { paused = false; });
    select(0, false);
    start();
    return el;
  }

  /** Fileira com o mesmo carrossel de setas da aba de Animes. */
  function strip(items, cards) {
    const track = h('div', { class: 'cinema-strip no-scrollbar' }, ...(cards || items.map(card)));
    return H().createCarousel(track).wrap;
  }

  const epCode = (s, e) => (s == null ? '' : `S${String(s).padStart(2, '0')}E${String(e).padStart(2, '0')}`);
  const resumeAt = (r) => [epCode(r.season, r.episode), H().fmtTime(r.position)].filter(Boolean).join(' · ');

  /** Fileira "Continuar estudando": arquivo local abre direto; streaming volta aos detalhes para escolher a fonte. */
  function continueRow(items) {
    const cards = items.map((r) => {
      const fill = h('span', {});
      const pct = r.duration > 0 ? Math.min(100, Math.max(0, (100 * (r.position || 0)) / r.duration)) : 0;
      fill.style.width = `${pct}%`;
      const baseId = String(r.vid || '').split(':')[0];
      const href = `#/movies/${r.type}/${baseId}`;
      return h('a', { class: 'cinema-card cinema-resume', href, onclick: r.file_id ? (e) => { e.preventDefault(); H().openPlayer(r.file_id); } : null },
        h('div', { class: 'cinema-card-art' },
          r.poster ? art({ src: r.poster, alt: r.title, loading: 'lazy' }, r.title) : h('div', { class: 'cinema-card-ph', text: r.title }),
          h('div', { class: 'cinema-progress' }, fill)),
        h('div', { class: 'cinema-card-title', text: r.title, title: r.title }),
        h('div', { class: 'cinema-card-sub', text: resumeAt(r) }));
    });
    const track = h('div', { class: 'cinema-strip no-scrollbar' }, ...cards);
    return h('section', { class: 'cinema-row', id: 'cinema-continue' },
      h('h2', { text: T('movies.continue_title') }), H().createCarousel(track).wrap);
  }

  function chevronDownIcon() {
    const NS = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('class', 'ico-svg cinema-select-chev');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(NS, 'path');
    path.setAttribute('d', 'm6 9 6 6 6-6');
    svg.appendChild(path);
    return svg;
  }

  function toolbar(q, type, genre) {
    const link = (params) => {
      const p = new URLSearchParams();
      for (const [k, v] of Object.entries(params)) if (v) p.set(k, v);
      const qs = p.toString();
      return qs ? `#/movies?${qs}` : '#/movies';
    };
    const pills = [['', 'movies.filter_all'], ['movie', 'movies.nav_movies'], ['tv', 'movies.nav_series']]
      .map(([id, key]) => h('a', { class: `cinema-pill ${type === id ? 'active' : ''}`, href: link({ type: id, q, genre }), text: T(key) }));
    const select = h('select', { class: 'cinema-select', 'aria-label': T('movies.genre_all') }, h('option', { value: '', text: T('movies.genre_all') }),
      ...GENRES.map((g) => h('option', { value: g, text: g })));
    select.value = genre;
    select.addEventListener('change', () => go(link({ type, genre: select.value })));
    const selectWrap = h('span', { class: 'cinema-select-wrap' }, select, chevronDownIcon());
    return h('div', { class: 'cinema-toolbar' },
      h('div', { class: 'cinema-pills' }, ...pills, selectWrap));
  }

  async function home(view, queryParams) {
    const { signal } = H().viewScope;
    const q = (queryParams.get('q') || '').trim();
    const topSearch = document.getElementById('search-input');
    if (topSearch && document.activeElement !== topSearch) topSearch.value = q;
    const type = ['movie', 'tv'].includes(queryParams.get('type')) ? queryParams.get('type') : '';
    const genre = queryParams.get('genre') || '';
    const stype = type === 'tv' ? 'series' : type;
    const bar = toolbar(q, type, genre);
    H().setBackdrop(null, 'cinema');
    await window.AiyoriPrefs.load();
    if (!view.isConnected || signal.aborted) return;
    const body = h('div', {}, h('p', { class: 'muted', text: T('a.loading') }));
    put(view, bar, body);

    const load = async () => {
      try {
        if (q) {
          const res = await api(`/api/cinema/search?q=${enc(q)}&type=${enc(stype)}`, { signal });
          if (!view.isConnected || signal.aborted) return;
          const items = Array.isArray(res && res.items) ? res.items : [];
          const errors = Array.isArray(res && res.errors) ? res.errors : [];
          put(body, h('h2', { text: T('movies.results_for', { q }) }),
            ...errors.map((e) => errorLine(e.addon, e.error)),
            items.length ? h('div', { class: 'cinema-grid' }, ...items.map(card)) : empty(T('movies.empty_search')));
          return;
        }
        const res = await api(`/api/cinema/home?type=${enc(stype)}&genre=${enc(genre)}`, { signal });
        if (!view.isConnected || signal.aborted) return;
        const rawRows = Array.isArray(res && res.rows) ? res.rows : [];
        const rows = rawRows.map((r) => {
          const items = Array.isArray(r.items) ? r.items : [];
          const name = r.official ? T(r.type === 'movie' ? 'movies.row_popular_movies' : 'movies.row_popular_series')
            : `${r.name} · ${r.addon} (${typeLabel(r.type)})`;
          return h('section', { class: 'cinema-row' },
            h('h2', { text: name }),
            r.error ? errorLine(r.addon, r.error) : null,
            r.stale ? h('p', { class: 'cinema-warn', text: T('movies.stale_cache') }) : null,
            items.length ? strip(items) : null);
        });
        const top = highlights(rawRows.map((r) => ({ ...r, items: Array.isArray(r.items) ? r.items : [] })));
        const [seenRes, favsRes] = genre ? [{ items: [] }, { items: [] }] : await Promise.all([
          api('/api/cinema/continue', { signal }).catch(() => ({ items: [] })),
          api('/api/cinema/favorites', { signal }).catch(() => ({ items: [] })),
        ]);
        if (!view.isConnected || signal.aborted) return;
        const seen = (Array.isArray(seenRes && seenRes.items) ? seenRes.items : []).filter((r) => !stype || r.type === stype);
        const favs = (Array.isArray(favsRes && favsRes.items) ? favsRes.items : []).filter((r) => !stype || r.type === stype);
        const favRow = favs.length ? h('section', { class: 'cinema-row', id: 'cinema-favorites' },
          h('h2', { text: T('movies.fav_title') }), strip(favs)) : null;
        put(body, top.length ? heroCarousel(top) : null, seen.length ? continueRow(seen) : null, favRow, ...(rows.length ? rows : [empty(T('movies.no_addon_rows'))]));
      } catch (e) {
        if ((e && e.name === 'AbortError') || !view.isConnected || signal.aborted) return;
        put(body, empty(e.message), h('button', { class: 'btn', type: 'button', text: T('a.retry'), onclick: load }));
      }
    };
    await load();
  }

  // ---------- reprodução ----------
  async function watch(token, opts = {}) {
    const spin = h('span', { class: 'spin', 'aria-hidden': 'true' });
    const status = h('p', { class: 'cinema-buf-status', role: 'status', text: T('movies.starting') });
    const note = h('p', { class: 'cinema-warn' });
    const acts = h('div', { class: 'cinema-dlg-acts' });
    const cancel = h('button', { class: 'btn ghost', type: 'button', text: T('common.cancel') });
    acts.appendChild(cancel);
    const dlg = h('dialog', { class: 'glass' },
      h('div', { class: 'dlg' },
        h('div', { class: 'cinema-buf-head' }, spin, status),
        note,
        acts));
    let sid = null;
    let done = false;
    let stopped = false;
    const stop = () => {
      if (sid && !stopped) {
        stopped = true;
        api(`/api/cinema/play/${sid}/stop`, { method: 'POST' }).catch(() => {});
      }
    };
    const onHash = () => { if (dlg.open) dlg.close(); };
    cancel.addEventListener('click', () => dlg.close());
    dlg.addEventListener('close', () => {
      window.removeEventListener('hashchange', onHash);
      if (!done) { done = true; stop(); }
      dlg.remove();
    });
    window.addEventListener('hashchange', onHash, { once: true });
    document.body.appendChild(dlg);
    dlg.showModal();
    try {
      let st = await api('/api/cinema/play', { method: 'POST', body: { token } });
      sid = st.sid;
      if (done) { stop(); return; }
      while (st.state !== 'ready') {
        if (st.state === 'error') throw new Error(window.tErr(st.error_code || st.error));
        const spd = st.download_speed || st.speed || 0;
        const peers = st.peers || 0;
        if (st.state === 'connecting' || st.state === 'starting') {
          status.textContent = T('movies.connecting_peers', { peers });
        } else {
          status.textContent = T('movies.buffering_detail', {
            pct: Math.floor(st.percent || 0),
            peers,
            speed: spd ? `${U().fmtBytes(spd)}/s` : '—',
          });
        }
        if (st.engine === 'aria2') note.textContent = T('movies.aria2_note');
        await new Promise((r) => setTimeout(r, 800));
        if (done) return;
        st = await api(`/api/cinema/play/${sid}`);
      }
      done = true;
      dlg.close();
      window.AiyoriPlayer.open(sid);
    } catch (e) {
      if (done) return;
      done = true;
      stop();
      spin.hidden = true;
      status.classList.add('bad');
      status.textContent = window.tErr(e.message);
      note.textContent = '';
      cancel.textContent = T('common.close');
      const queue = Array.isArray(opts.queue) ? opts.queue : [];
      const nextIdx = (typeof opts.index === 'number' ? opts.index : queue.indexOf(token)) + 1;
      const buttons = [];
      if (nextIdx > 0 && nextIdx < queue.length) {
        buttons.push(h('button', {
          class: 'btn primary',
          type: 'button',
          text: T('movies.try_next_source'),
          onclick: () => {
            dlg.close();
            watch(queue[nextIdx], { ...opts, queue, index: nextIdx });
          },
        }));
      }
      buttons.push(h('button', {
        class: 'btn ghost',
        type: 'button',
        text: T('movies.bg_download_aria2'),
        onclick: async () => {
          await download(token, opts.dlBtn || null);
          dlg.close();
        },
      }));
      buttons.push(cancel);
      acts.replaceChildren(...buttons);
    }
  }

  async function download(token, btn) {
    if (btn) btn.disabled = true;
    try {
      const res = await api('/api/cinema/download', { method: 'POST', body: { token } });
      const msg = res && res.reused ? T(`dl.reused_${res.reused}`) : T('dl.queued');
      toast(msg, 'ok');
      if (btn) btn.textContent = T('movies.queued_btn');
      if (typeof window.refreshDlBadge === 'function') window.refreshDlBadge();
    } catch (e) {
      toast(e.message, 'bad');
      if (btn) btn.disabled = false;
    }
  }

  // ---------- filtros de streams ----------
  const AUDIO = [['pt', 'filters.audio_pt'], ['en', 'filters.en'], ['ja', 'filters.ja'], ['es', 'filters.es'], ['multi', 'filters.multi_audio']];
  const SUBS = [['pt', 'filters.sub_pt'], ['en', 'filters.en'], ['multi', 'filters.multi_sub'], ['subbed', 'filters.subbed'], ['addon', 'filters.addon_subs']];
  const hasAudio = (s, v) => !v || s.tags.audio.includes(v) || (v === 'pt' && s.tags.audio.includes('dual'));
  const hasSub = (s, v, external) => !v || (v === 'addon' ? external : s.tags.subs.includes(v));

  /** Barra acima da lista. O estado dura enquanto a página está aberta (vale ao trocar de episódio). */
  function streamFilters(onChange) {
    const state = { audio: '', sub: '', quality: '', addon: '' };
    let touched = false;
    let data = { groups: [], addon_subs: [] };
    const el = h('div', { class: 'cinema-filterbar', id: 'cinema-filterbar', hidden: true });
    const all = () => data.groups.flatMap((g) => g.streams.map((s) => ({ ...s, addon: g.addon })));
    const match = (s) => hasAudio(s, state.audio) && hasSub(s, state.sub, data.addon_subs.length > 0)
      && (!state.quality || s.tags.quality === state.quality) && (!state.addon || s.addon === state.addon);
    const set = (patch) => { touched = true; Object.assign(state, patch); draw(); onChange(); };
    const pick = (key, label, options, count) => {
      const sel = h('select', { 'aria-label': T(label), 'data-filter': key }, h('option', { value: '', text: T(label) }),
        ...options.map(([v, name]) => {
          const n = count(v);
          return n || state[key] === v ? h('option', { value: v, text: `${name} (${n})` }) : null;
        }));
      sel.value = state[key];
      sel.addEventListener('change', () => set({ [key]: sel.value }));
      return sel;
    };
    function draw() {
      const list = all();
      el.hidden = !list.length;
      const ext = data.addon_subs.length > 0;
      const named = (options) => options.map(([v, k]) => [v, T(k)]);
      const uniq = (xs) => [...new Set(xs.filter(Boolean))].map((v) => [v, v]);
      el.replaceChildren(
        h('div', { class: 'cinema-filter-set' },
          pick('audio', 'filters.audio', named(AUDIO), (v) => list.filter((s) => hasAudio(s, v)).length),
          pick('sub', 'filters.subs', named(SUBS), (v) => list.filter((s) => hasSub(s, v, ext)).length),
          pick('quality', 'filters.quality', uniq(list.map((s) => s.tags.quality)), (v) => list.filter((s) => s.tags.quality === v).length),
          pick('addon', 'filters.addon', uniq(list.map((s) => s.addon)), (v) => list.filter((s) => s.addon === v).length),
          h('button', { class: 'btn ghost small', type: 'button', id: 'cinema-filter-clear', text: T('filters.clear'),
            disabled: !Object.values(state).some(Boolean), onclick: () => set({ audio: '', sub: '', quality: '', addon: '' }) })),
        h('span', { class: 'muted', id: 'cinema-filter-count', text: T('filters.count', { x: list.filter(match).length, y: list.length }) }));
    }
    const load = (next) => {
      data = next;
      if (!touched) {   // preferência salva vira filtro inicial só se houver algum stream que combine
        const want = { 'pt-BR': 'pt', en: 'en' }[next.preferred_audio] || '';
        state.audio = want && all().some((s) => hasAudio(s, want)) ? want : '';
      }
      draw();
    };
    const apply = () => data.groups.map((g) => ({ ...g, streams: g.streams.filter((s) => match({ ...s, addon: g.addon })) }));
    const empty_ = () => all().length > 0 && !all().some(match);
    return { el, load, apply, emptied: empty_, clear: () => set({ audio: '', sub: '', quality: '', addon: '' }) };
  }

  // ---------- fontes ----------
  const LANG = { pt: 'PT-BR', en: 'EN', ja: 'JA', es: 'ES' };
  const langs = (tags) => {
    const known = tags.filter((t) => LANG[t]).map((t) => LANG[t]);
    if (known.length) return known.join(', ');
    return tags.includes('dual') ? 'Dual' : tags.includes('multi') ? 'Multi' : '';
  };

  /** Faixa horizontal: qualidade + release à esquerda, metadados numa linha, ações à direita. */
  function streamRow(s, addon, external, queue, idx) {
    const names = (s.name || '').split('\n').filter(Boolean);
    const quality = names.slice(1).join(' ') || s.tags.quality;
    const first = (s.title || '').split('\n')[0];
    const release = (/^Seeds\b/.test(first) ? '' : first) || s.filename || names[0] || addon;
    const seeds = /Seeds\s+(\d+)/.exec(s.title || '');
    const size = /\d+(?:[.,]\d+)?\s*[KMGT]B\b/i.exec(s.title || '');
    const audio = langs(s.tags.audio);
    const subs = langs(s.tags.subs) || (s.tags.subs.includes('subbed') ? T('filters.subbed') : external ? T('streams.external') : '');
    const meta = [seeds && T('streams.seeds', { n: seeds[1] }), size ? size[0] : U().fmtBytes(s.size), addon,
      audio && `${T('filters.audio')}: ${audio}`, subs && `${T('filters.subs')}: ${subs}`].filter(Boolean).join(' · ');
    const dl = h('button', { class: 'btn ghost', type: 'button', title: T('movies.download_aria2'), 'aria-label': T('movies.download_aria2') },
      U().iconDownload(), h('span', { text: 'aria2' }));
    const play = h('button', { class: 'btn primary', type: 'button', onclick: () => watch(s.token, { queue, index: idx, dlBtn: dl }) },
      U().iconPlay(), h('span', { text: T('movies.watch_now') }));
    dl.addEventListener('click', () => download(s.token, dl));
    return h('div', { class: 'cinema-rel cinema-stream-row glass' },
      h('div', { class: 'cinema-stream-info', title: [s.title, s.filename].filter(Boolean).join('\n') },
        h('div', { class: 'cinema-stream-top' },
          quality ? h('span', { class: 'tbadge cinema-stream-quality', text: quality }) : null,
          h('span', { class: 'cinema-stream-name', text: release })),
        h('div', { class: 'cinema-stream-meta' },
          h('span', { text: meta }),
          h('span', { class: 'tbadge', text: s.kind === 'torrent' ? 'Torrent' : 'HTTP' }))),
      h('div', { class: 'cinema-stream-acts' }, play, dl));
  }

  function sourcesPanel(mtype, key) {
    const out = h('div', { class: 'cinema-stream-list' });
    const quick = h('div', { class: 'cinema-quick' });
    const select = h('select', { 'aria-label': T('movies.mode_label') },
      h('option', { value: 'stream', text: T('movies.mode_stream') }),
      h('option', { value: 'aria2', text: T('movies.mode_download') }));
    let current = null;
    let seq = 0;

    const count = h('span', { class: 'count' });
    const filters = streamFilters(() => draw(groups));
    const draw = (all) => {
      const mode = select.value;
      const groups = filters.apply();
      if (filters.emptied()) {
        quick.replaceChildren();
        out.replaceChildren(empty(T('filters.empty')), h('button', { class: 'btn ghost', type: 'button', text: T('filters.clear'), onclick: filters.clear }));
        return;
      }
      const visible = groups.flatMap((g) => g.streams);
      const queue = visible.map((s) => s.token);
      const first = visible[0];
      quick.replaceChildren();
      if (first) {
        const btn = h('button', { class: 'btn primary', type: 'button' }, mode === 'stream' ? U().iconPlay() : null,
          h('span', { text: T(mode === 'stream' ? 'movies.watch_instant' : 'movies.download_aria2') }));
        btn.addEventListener('click', () => (mode === 'stream' ? watch(first.token, { queue, index: 0 }) : download(first.token, btn)));
        quick.appendChild(btn);
      }
      let idx = 0;
      const rows = groups.flatMap((g) => [
        g.error ? errorLine(g.addon, g.error) : null,
        !g.error && !all.find((x) => x.addon === g.addon).streams.length ? h('p', { class: 'muted', text: `${g.addon}: ${T('movies.streams_none')}` }) : null,
        ...g.streams.map((s) => streamRow(s, g.addon, external, queue, idx++)),
      ]).filter(Boolean);
      const hasRows = rows.length > 0;
      if (hasRows) {
        out.replaceChildren(...rows);
        provBar.hidden = false;
      } else {
        provBar.hidden = true;
        out.replaceChildren(
          empty(T('movies.no_stream_addons')),
          h('div', { class: 'cinema-nostream-actions' },
            h('a', { class: 'btn ghost', href: '#/movies/plugins', text: T('nav.plugins') }),
            h('button', { class: 'btn ghost', type: 'button', text: T('movies.providers_search'), onclick: () => runProviderSearch() })),
        );
      }
    };

    let groups = [];
    let external = false;
    const { signal } = H().viewScope;
    const load = async (vid, season, episode) => {
      current = { vid, season, episode };
      const mine = ++seq;
      quick.replaceChildren();
      count.textContent = '';
      filters.el.hidden = true;
      out.replaceChildren(h('p', { class: 'muted', text: T('a.loading') }));
      try {
        const res = await api(`/api/cinema/streams/${mtype}/${enc(vid)}`, { signal });
        if (mine !== seq || signal.aborted || !out.isConnected) return;
        groups = Array.isArray(res && res.groups) ? res.groups : [];
        external = Array.isArray(res && res.addon_subs) && res.addon_subs.length > 0;
        count.textContent = `(${groups.reduce((n, g) => n + (g.streams || []).length, 0)})`;
        filters.load({ ...res, groups, addon_subs: Array.isArray(res && res.addon_subs) ? res.addon_subs : [] });
        draw(groups);
      } catch (e) {
        if ((e && e.name === 'AbortError') || signal.aborted || !out.isConnected || mine !== seq) return;
        out.replaceChildren(empty(e.message));
      }
    };

    const provOut = h('div', {});
    const provBtn = h('button', { class: 'btn ghost', type: 'button', text: T('movies.providers_search') });
    const provBar = h('div', { class: 'cinema-nostream-actions' }, provBtn);
    const runProviderSearch = async () => {
      if (!current) return;
      provBtn.disabled = true;
      provOut.replaceChildren(h('p', { class: 'muted', text: T('a.loading') }));
      const qs = new URLSearchParams();
      if (current.season != null) { qs.set('season', current.season); qs.set('episode', current.episode); }
      try {
        const res = await api(`/api/cinema/provider-sources/${mtype}/${enc(current.vid.split(':')[0])}?${qs}`);
        U().renderReleaseList(provOut, res.results || [], { tmdb_key: key }, { season: current.season, episode: current.episode });
      } catch (e) { provOut.replaceChildren(empty(e.message)); }
      finally { provBtn.disabled = false; }
    };
    provBtn.addEventListener('click', runProviderSearch);

    playbackMode().then((m) => { if (!select.isConnected || signal.aborted) return; select.value = m; if (groups.length) draw(groups); }).catch(() => {});
    select.addEventListener('change', () => {
      draw(groups);
      saveMode(select.value).catch((e) => toast(e.message, 'bad'));
    });

    const el = h('aside', { class: 'cinema-sources' },
      h('div', { class: 'cinema-sources-head' }, h('h2', {}, T('movies.streams_title'), ' ', count),
        h('div', { class: 'cinema-head-acts' }, select, quick)),
      filters.el, out, provBar, provOut);
    return { el, load, hint: (text) => { out.replaceChildren(h('p', { class: 'muted', text })); } };
  }

  // ---------- elenco, relacionados e recomendações (mesmas classes da página de Animes) ----------
  function extraCard(item, badge) {
    return h('a', { class: 'cinema-card', href: `#/movies/${item.type}/${item.id}` },
      h('div', { class: 'cinema-card-art' },
        item.poster ? art({ src: item.poster, alt: item.title, loading: 'lazy' }, item.title) : h('div', { class: 'cinema-card-ph', text: item.title }),
        badge ? h('span', { class: 'cinema-card-badge', text: badge }) : null,
        item.score ? h('span', { class: 'cinema-card-score top', text: `★ ${item.score}` }) : null),
      h('div', { class: 'cinema-card-title', text: item.title, title: item.title }),
      h('div', { class: 'cinema-card-sub', text: item.year ? String(item.year) : typeLabel(item.type) }));
  }

  function renderExtraSections(box, res) {
    if (!box.isConnected || !res) return;
    const sec = (name, label, count, body) => h('section', { class: 'media-sec', id: `cinema-${name}` },
      h('h2', {}, T(label), h('span', { class: 'count', text: String(count) })), body);
    const ROLES = { MAIN: 'extras.main', SUPPORTING: 'extras.supporting', CAST: 'extras.role_cast', DIRECTOR: 'extras.role_director' };
    const person = (p) => h('div', { class: 'char' },
      h('div', { class: 'char-img' }, p.image ? art({ src: p.image, alt: '', loading: 'lazy' }, initials(p.name), 'epc-ph')
        : h('div', { class: 'epc-ph', text: initials(p.name) })),
      h('div', { class: 'char-txt' },
        h('div', { class: 'char-name', text: p.name }),
        p.actor ? h('div', { class: 'char-age', text: p.actor }) : null,
        ROLES[p.role] ? h('div', { class: 'char-role', text: T(ROLES[p.role]) }) : null));
    const cast = res.cast || [];
    const related = res.related || [];
    const recs = res.recommendations || [];
    const out = [];
    if (cast.length) out.push(sec('cast', 'extras.cast', cast.length, h('div', { class: 'char-grid' }, cast.map(person))));
    if (related.length) {
      out.push(sec('related', 'extras.related', related.length, h('div', { class: 'cinema-grid' },
        related.map((i) => extraCard(i, T(i.relation === 'collection' ? 'extras.collection' : 'extras.franchise'))))));
    }
    if (recs.length) {
      out.push(sec('recs', 'extras.recs', recs.length, strip([], recs.map((i) => extraCard(i)))));
    }
    box.replaceChildren(...out);
    box.querySelectorAll('.char, .cinema-card').forEach((c, i) => c.style.setProperty('--i', String(Math.min(i, 14))));
  }

  async function extraSections(box, mtype, id) {
    const { signal } = H().viewScope;
    let res;
    try { res = await api(`/api/cinema/extras/${mtype}/${enc(id)}`, { signal }); } catch { return; }   // seções opcionais
    if (!box.isConnected || signal.aborted) return;
    renderExtraSections(box, res);
  }

  // ---------- detalhes ----------
  async function detail(view, mtype, id) {
    const { signal } = H().viewScope;
    if (id.startsWith('tmdb-')) {
      const tmdbId = id.slice(5);
      let r = null;
      try {
        r = await api(`/api/cinema/resolve/${mtype}/${enc(tmdbId)}`, { signal });
      } catch (e) {
        if ((e && e.name === 'AbortError') || signal.aborted || !view.isConnected) return;
      }
      if (!view.isConnected || signal.aborted) return;
      if (r && r.imdb_id) { location.replace(`#/movies/${mtype}/${r.imdb_id}`); return; }
      if (/^\d+$/.test(tmdbId) && window.AiyoriMovies && window.AiyoriMovies.viewDetail) {
        await window.AiyoriMovies.viewDetail(view, mtype === 'series' ? 'tv' : 'movie', tmdbId);
        return;
      }
      put(view, empty(T('movies.meta_unavailable')));
      return;
    }
    const res = await api(`/api/cinema/meta/${mtype}/${enc(id)}`, { signal });
    if (!view.isConnected || signal.aborted) return;
    const m = res && res.item;
    if (!m) {
      const errors = Array.isArray(res && res.errors) ? res.errors : [];
      put(view, empty(T('movies.meta_unavailable')), ...errors.map((e) => errorLine(e.addon, e.error)));
      return;
    }
    m.genres = Array.isArray(m.genres) ? m.genres : [];
    m.cast = Array.isArray(m.cast) ? m.cast : [];
    m.director = Array.isArray(m.director) ? m.director : [];
    m.videos = Array.isArray(m.videos) ? m.videos : [];
    H().setBackdrop(m.backdrop || m.poster, 'cinema');
    const linkType = mtype === 'series' ? 'tv' : 'movie';
    const linkMedia = { media_type: linkType, id: m.id, title: m.title, year: m.year, poster: m.poster };
    let files = res.files || [];

    const local = h('div', { class: 'inline' });
    const drawLocal = () => {
      const play = mtype === 'movie' && files.length
        ? h('button', { class: 'btn primary', type: 'button', onclick: () => H().openPlayer(files[0].id) }, U().iconPlay(), h('span', { text: T('movies.watch_local') }))
        : null;
      const r = res.resume;
      const again = r && r.type === mtype ? h('button', { class: 'btn primary', type: 'button', id: 'cinema-resume',
        text: T('movies.resume_btn', { at: resumeAt(r) }), onclick: () => {
          if (r.file_id) { H().openPlayer(r.file_id); return; }
          panel.load(r.vid, r.season, r.episode);
          panel.el.scrollIntoView({ block: 'start' });
        } }) : null;
      put(local, again, play, h('button', { class: 'btn ghost', type: 'button', text: T('movies.link_file'), onclick: () => U().openLinkModal(linkMedia, {}, (next) => { files = next; drawLocal(); }) }));
    };
    drawLocal();

    let fav = Boolean(res.favorite);
    const favBtn = h('button', { class: 'btn ghost', type: 'button', id: 'cinema-fav' });
    const drawFav = () => {
      favBtn.textContent = T(fav ? 'movies.fav_saved' : 'movies.fav_add');
      favBtn.setAttribute('aria-pressed', String(fav));
    };
    favBtn.addEventListener('click', async () => {
      favBtn.disabled = true;
      try {
        await api(`/api/cinema/favorites/${enc(m.id)}`, fav ? { method: 'DELETE' }
          : { method: 'POST', body: { type: mtype, title: m.title, year: m.year, poster: m.poster || '' } });
        fav = !fav;
        drawFav();
      } catch (e) { toast(e.message, 'bad'); }
      favBtn.disabled = false;
    });
    drawFav();
    const ext = (href, text) => h('a', { class: 'btn ghost', href, target: '_blank', rel: 'noopener noreferrer', text });
    const pill = (text, cls = '') => h('span', { class: `pill ${cls}`.trim(), text });
    const sub = [m.original_title !== m.title && m.original_title, m.release_info || m.year, m.runtime].filter(Boolean).join(' · ');
    const backdrop = m.backdrop || m.poster;

    const top = [
      h('div', { class: 'media-hero' },
        backdrop ? art({ class: `media-hero-art${m.backdrop ? '' : ' blur'}`, src: backdrop, alt: '', loading: 'eager' }) : null,
        h('div', { class: 'media-hero-fade' })),
      h('div', { class: 'detail-head' },
        m.poster ? art({ class: 'poster', src: m.poster, alt: m.title, loading: 'eager' }, m.title, 'cinema-card-ph')
          : h('div', { class: 'poster cinema-card-ph', text: m.title }),
        h('div', { class: 'detail-info' },
          h('h1', { text: m.title }),
          sub ? h('div', { class: 'muted', text: sub }) : null,
          h('div', { class: 'pills' }, pill(typeLabel(mtype)), m.year ? pill(String(m.year)) : null, m.runtime ? pill(m.runtime) : null,
            m.rating ? pill(`IMDb ★ ${m.rating}`, 'pill-score') : null),
          h('div', { class: 'pills' }, m.genres.slice(0, 6).map((g) => pill(g, 'pill-soft'))),
          h('div', { class: 'hero-actions' }, local, favBtn,
            m.imdb_id ? ext(`https://www.imdb.com/title/${m.imdb_id}/`, 'IMDb ↗') : null,
            m.imdb_id ? ext(`https://www.themoviedb.org/redirect?external_source=imdb_id&external_id=${m.imdb_id}`, 'TMDB ↗') : null),
          h('p', { class: 'desc', text: m.overview || T('movies.no_synopsis') }),
          m.cast.length ? h('p', { class: 'muted', text: `${T('movies.cast')}: ${m.cast.slice(0, 6).join(', ')}` }) : null,
          m.director.length ? h('p', { class: 'muted', text: `${T('movies.director')}: ${m.director.join(', ')}` }) : null)),
    ];

    const panel = sourcesPanel(mtype, res.media_key);
    const main = h('div', { class: 'cinema-main' });

    if (mtype === 'series' && m.videos.length) {
      const seasons = [...new Set(m.videos.map((v) => v.season))].sort((a, b) => a - b);
      const pills = h('div', { class: 'cinema-seasons' });
      const list = h('div', { class: 'cinema-eps' });
      const showSeason = (season) => {
        pills.querySelectorAll('button').forEach((b) => b.classList.toggle('active', Number(b.dataset.season) === season));
        list.replaceChildren(...m.videos.filter((v) => v.season === season).map((v) => {
          const code = `S${String(v.season).padStart(2, '0')}E${String(v.episode).padStart(2, '0')}`;
          const mine = files.find((f) => f.season === v.season && f.episode === v.episode);
          const el = h('div', { class: `cinema-ep ${mine ? 'have' : ''}` },
            h('div', { class: 'cinema-ep-top' },
              h('div', { class: 'cinema-ep-thumb' }, v.still ? art({ src: v.still, alt: v.name, loading: 'lazy' }, code) : h('span', { text: code })),
              h('div', { class: 'cinema-ep-info' },
                h('div', { class: 'cinema-ep-num', text: code }),
                h('div', { class: 'cinema-ep-name', text: v.name, title: v.name }),
                v.overview ? h('div', { class: 'cinema-ep-ov', text: v.overview }) : null)));
          el.appendChild(h('div', { class: 'cinema-ep-acts' },
            mine ? h('button', { class: 'btn primary', type: 'button', text: T('movies.watch_local'), onclick: () => H().openPlayer(mine.id) }) : null,
            h('button', { class: 'btn ghost', type: 'button', text: T('movies.find_ep'), onclick: () => {
              list.querySelectorAll('.cinema-ep').forEach((x) => x.classList.toggle('sel', x === el));
              panel.load(v.id, v.season, v.episode);
            } }),
            h('button', { class: 'btn ghost', type: 'button', text: T('movies.link_short'), onclick: () => U().openLinkModal(linkMedia, { season: v.season, episode: v.episode }, (next) => { files = next; showSeason(season); }) })));
          return el;
        }));
      };
      seasons.forEach((s) => pills.appendChild(h('button', { class: 'cinema-pill', type: 'button', 'data-season': String(s), text: s === 0 ? T('movies.specials') : T('movies.season_n', { n: s }), onclick: () => showSeason(s) })));
      put(main, h('h2', { text: T('movies.episodes_title') }), pills, list);
      showSeason(seasons.find((s) => s > 0) ?? seasons[0]);
      panel.hint(T('movies.pick_episode'));
    } else {
      panel.load(m.id, null, null);
    }

    const more = h('div', { class: 'cinema-extras' });
    put(view, ...top, h('div', { class: `cinema-detail ${main.childElementCount ? 'split' : ''}` }, main.childElementCount ? main : null, panel.el), more);
    if ('cast' in res || 'related' in res || 'recommendations' in res) {
      renderExtraSections(more, res);
    } else {
      extraSections(more, mtype, m.id);
    }
  }

  // ---------- descobrir ----------
  async function discover(view, queryParams) {
    H().setBackdrop(null, 'cinema');
    const icons = H().FILTER_ICONS;
    const select = (label, ...options) => h('select', { 'aria-label': label }, ...options);
    const option = (value, text) => h('option', { value: String(value), text });
    const typeSel = select(T('movies.disc_type'), option('movie', T('movies.nav_movies')), option('series', T('movies.nav_series')));
    const catSel = select(T('movies.disc_catalog'));
    const genreSel = select(T('a.genre'));
    const now = new Date().getFullYear() + 1;
    const yearSel = select(T('a.year'), option('', T('a.any_year')),
      ...Array.from({ length: now - 1919 }, (_, i) => option(now - i, String(now - i))));
    const ctrl = (icon, sel) => h('div', { class: 'f-ctrl' }, h('span', { class: 'f-ico' }, H().svgIcon(icons[icon])), sel,
      h('span', { class: 'f-chev' }, H().svgIcon(icons.chev)));
    const ctrls = [[ctrl('format', typeSel), typeSel], [ctrl('sort', catSel), catSel],
      [ctrl('genre', genreSel), genreSel], [ctrl('year', yearSel), yearSel]];
    const clear = h('button', { class: 'disc-reset', type: 'button' }, H().svgIcon(icons.trash), h('span', { text: T('a.clear_filters') }));
    const side = h('aside', { class: 'disc-side', 'aria-label': T('a.filters_aria') }, ...ctrls.map(([el]) => el), clear);
    const toggle = h('button', { class: 'btn ghost disc-filter-toggle', type: 'button', 'aria-expanded': 'false', text: T('a.filters') });
    toggle.addEventListener('click', () => toggle.setAttribute('aria-expanded', String(side.classList.toggle('open'))));
    const count = h('span', { class: 'count', text: '…' });
    const warn = h('p', { class: 'cinema-warn' });
    const grid = h('div', { class: 'disc-grid' });
    const more = h('button', { class: 'btn', type: 'button', text: T('a.load_more'), hidden: true });
    put(view, h('div', { class: 'discover-layout' }, side, h('div', { class: 'disc-main' },
      h('div', { class: 'row-head disc-head' }, h('h2', {}, T('movies.nav_discover'), count), toggle),
      warn, grid, h('div', { class: 'disc-more-wrap' }, more))));

    let catalogs = [];
    let skip = 0;
    let seq = 0;
    const seen = new Set();
    const current = () => catalogs.find((c) => c.key === catSel.value);

    const fillGenres = (wanted) => {
      const genres = (current() && current().genres) || [];
      genreSel.replaceChildren(option('', T('a.all_genres')), ...genres.map((g) => option(g, g)));
      genreSel.value = genres.includes(wanted) ? wanted : '';
    };

    const sync = () => {
      let any = false;
      ctrls.forEach(([el, sel], i) => {
        const on = i === 1 ? sel.selectedIndex > 0 : sel.value !== (i === 0 ? 'movie' : '');
        el.classList.toggle('active', on);
        any = any || on;
      });
      clear.disabled = !any;
      clear.classList.toggle('active', any);
      const p = new URLSearchParams();
      for (const [k, v] of [['type', typeSel.value], ['catalog', catSel.value], ['genre', genreSel.value], ['year', yearSel.value]]) if (v) p.set(k, v);
      if (view.isConnected) history.replaceState(null, '', `#/movies/discover?${p}`);
    };

    const { signal } = H().viewScope;
    async function run(append) {
      sync();
      const mine = ++seq;
      if (!append) {
        skip = 0;
        seen.clear();
        count.textContent = '…';
        put(grid, ...Array.from({ length: 12 }, () => h('div', { class: 'sk sk-card' })));
        more.hidden = true;
      }
      more.disabled = true;
      const params = new URLSearchParams({ type: typeSel.value, catalog: catSel.value, genre: genreSel.value, skip: String(skip) });
      if (yearSel.value) params.set('year', yearSel.value);
      try {
        const res = await api(`/api/cinema/discover?${params}`, { signal });
        if (mine !== seq || signal.aborted || !view.isConnected) return;
        skip = res.skip_next;
        const fresh = (Array.isArray(res && res.items) ? res.items : []).filter((i) => !seen.has(i.id) && seen.add(i.id));
        if (!append) grid.replaceChildren();
        grid.append(...fresh.map(card));
        if (!seen.size) put(grid, h('div', { class: 'empty glass disc-empty', text: T('movies.disc_empty') }));
        count.textContent = String(seen.size);
        warn.textContent = res.error || (res.stale ? T('movies.stale_cache') : '');
        more.hidden = !res.has_more;
      } catch (e) {
        if ((e && e.name === 'AbortError') || mine !== seq || signal.aborted || !view.isConnected) return;
        if (!append) put(grid, h('div', { class: 'empty glass disc-empty', text: e.message }));
        else toast(e.message, 'bad');
      } finally { if (mine === seq && !signal.aborted) more.disabled = false; }
    }

    async function loadCatalogs(wantedCatalog, wantedGenre) {
      const mine = ++seq;
      try {
        const res = await api(`/api/cinema/catalogs?type=${enc(typeSel.value)}`, { signal });
        if (mine !== seq || signal.aborted || !view.isConnected) return;
        catalogs = Array.isArray(res && res.catalogs) ? res.catalogs : [];
      } catch (e) {
        if ((e && e.name === 'AbortError') || mine !== seq || signal.aborted || !view.isConnected) return;
        put(grid, h('div', { class: 'empty glass disc-empty', text: e.message }));
        return;
      }
      catSel.replaceChildren(...catalogs.map((c) => option(c.key, c.official ? c.name : `${c.name} · ${c.addon}`)));
      if (catalogs.some((c) => c.key === wantedCatalog)) catSel.value = wantedCatalog;
      fillGenres(wantedGenre);
      await run(false);
    }

    typeSel.addEventListener('change', () => loadCatalogs('', genreSel.value));
    catSel.addEventListener('change', () => { fillGenres(genreSel.value); run(false); });
    genreSel.addEventListener('change', () => run(false));
    yearSel.addEventListener('change', () => run(false));
    clear.addEventListener('click', () => { typeSel.value = 'movie'; yearSel.value = ''; loadCatalogs('', ''); });
    more.addEventListener('click', () => run(true));

    typeSel.value = ['series', 'tv'].includes(queryParams.get('type')) ? 'series' : 'movie';
    yearSel.value = queryParams.get('year') || '';
    await loadCatalogs(queryParams.get('catalog'), queryParams.get('genre'));
  }

  // ---------- gerenciador de addons ----------
  async function addons(view) {
    const { signal } = H().viewScope;
    H().setBackdrop(null, 'cinema');
    await window.AiyoriPrefs.load();
    if (!view.isConnected || signal.aborted) return;
    const title = h('h2', { text: T('movies.addons_title') });
    if (!window.AiyoriPrefs.isLocal()) { put(view, h('div', { class: 'cinema-addon-page' }, title, empty(T('movies.addons_local_only')))); return; }
    const cfg = window.AiyoriPrefs.config() || {};
    const list = h('div', { class: 'cinema-addons' });
    const status = h('p', { class: 'test-result', role: 'status', 'aria-live': 'polite' });
    const say = (el, text, bad) => { el.className = `test-result ${bad ? 'bad' : ''}`; el.textContent = text; };
    const input = h('input', { type: 'text', placeholder: 'https://…/manifest.json  ·  stremio://…', 'aria-label': T('movies.addons_help'), autocomplete: 'off' });
    const install = h('button', { class: 'btn primary', type: 'submit', text: T('movies.addons_install') });
    const restore = h('button', { class: 'btn ghost', type: 'button', text: T('movies.addons_restore'), hidden: true });

    const draw = (data) => {
      restore.hidden = data.addons.some((a) => a.official);
      list.replaceChildren(...data.addons.map((a, i) => {
        const act = async (opts) => {
          try { draw(await api(`/api/cinema/addons/${a.id}`, opts)); } catch (e) { toast(e.message, 'bad'); }
        };
        const patch = (body) => act({ method: 'PATCH', body });
        const on = h('input', { type: 'checkbox', role: 'switch', 'aria-label': `${T('movies.addons_enable')}: ${a.name}` });
        on.checked = a.enabled;
        on.addEventListener('change', () => patch({ enabled: on.checked }));
        return h('div', { class: `cinema-rel glass ${a.enabled ? '' : 'off'}` },
          h('div', {},
            h('div', { class: 'cinema-rel-title', text: `${a.name} ${a.version}` }),
            h('div', { class: 'cinema-stream-desc', text: a.description }),
            h('div', { class: 'cinema-rel-meta' },
              h('span', { class: 'tbadge', text: a.host }),
              a.official ? h('span', { class: 'tbadge ep', text: T('movies.addons_official') }) : null,
              ...a.resources.map((r) => h('span', { class: 'tbadge', text: r })))),
          h('div', { class: 'cinema-rel-acts' },
            h('label', { class: 'switch-row' }, on, h('span', { class: 'switch', 'aria-hidden': 'true' })),
            h('button', { class: 'btn ghost', type: 'button', text: '↑', 'aria-label': T('movies.addons_up'), disabled: i === 0 ? true : null, onclick: () => patch({ move: -1 }) }),
            h('button', { class: 'btn ghost', type: 'button', text: '↓', 'aria-label': T('movies.addons_down'), disabled: i === data.addons.length - 1 ? true : null, onclick: () => patch({ move: 1 }) }),
            a.official ? null : h('button', { class: 'btn ghost', type: 'button', text: T('movies.addons_remove'), onclick: () => act({ method: 'DELETE' }) })));
      }));
    };

    const form = h('form', { class: 'cinema-addon-form', onsubmit: async (e) => {
      e.preventDefault();
      if (!input.value.trim()) return;
      install.disabled = true;
      say(status, T('a.loading'));
      try {
        draw(await api('/api/cinema/addons', { method: 'POST', body: { url: input.value.trim() } }));
        input.value = '';
        say(status, T('movies.addons_installed'));
      } catch (err) { say(status, err.message, true); }
      finally { install.disabled = false; }
    } }, input, install);
    restore.addEventListener('click', async () => {
      try { draw(await api('/api/cinema/addons/restore', { method: 'POST' })); } catch (e) { toast(e.message, 'bad'); }
    });

    const mode = h('select', { 'aria-label': T('movies.mode_label') },
      h('option', { value: 'stream', text: T('movies.mode_stream') }),
      h('option', { value: 'aria2', text: T('movies.mode_download') }));
    mode.value = await playbackMode();
    mode.addEventListener('change', () => saveMode(mode.value).catch((e) => toast(e.message, 'bad')));

    const torr = h('input', { type: 'text', value: (cfg.cinema && cfg.cinema.torrserver_url) || '', placeholder: 'http://127.0.0.1:8090', autocomplete: 'off' });
    const hasKey = !!(cfg.tmdb && cfg.tmdb.has_api_key);
    const key = h('input', { type: 'password', name: 'aiyori-tmdb-key', autocomplete: 'new-password', placeholder: T(hasKey ? 'set.key_saved' : 'set.tmdb_key_ph') });
    const saved = h('p', { class: 'test-result', role: 'status', 'aria-live': 'polite' });
    const engine = h('form', { onsubmit: async (e) => {
      e.preventDefault();
      const body = { cinema: { torrserver_url: torr.value.trim() } };
      if (key.value.trim()) body.tmdb = { api_key: key.value.trim() };
      try {
        await api('/api/config', { method: 'POST', body });
        await window.AiyoriPrefs.load(true);
        key.value = '';
        say(saved, T('movies.addons_saved'));
      } catch (err) { say(saved, err.message, true); }
    } },
    h('div', { class: 'field' }, h('label', { text: T('movies.addons_torr') }), torr),
    h('div', { class: 'field' }, h('label', { text: T('movies.addons_tmdb') }), key),
    h('button', { class: 'btn', type: 'submit', text: T('movies.addons_save') }), saved);

    put(view, h('div', { class: 'cinema-addon-page' }, title, h('p', { class: 'muted', text: T('movies.addons_help') }),
      h('div', { class: 'cinema-addon-box install glass' }, form, status),
      h('div', { class: 'field' }, h('label', { text: T('movies.mode_label') }), mode),
      list, restore,
      h('details', { class: 'cinema-addon-box glass' }, h('summary', { text: T('movies.addons_engine') }), engine)));
    const data = await api('/api/cinema/addons', { signal });
    if (!view.isConnected || signal.aborted) return;
    draw({ addons: Array.isArray(data && data.addons) ? data.addons : [] });
  }

  window.AiyoriCinema = { home, detail, addons, discover, watch };
})();
