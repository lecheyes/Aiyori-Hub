/* Aiyori Hub — Telas de catálogo e estudo: Biblioteca, Continuar, Descobrir, Listas, Caderno e pasta local. */
'use strict';

(() => {
  const T = (key, params) => window.t(key, params);

  function trendingCarouselSection(disc) {
    let activeGenre = 'Todos';
    let seq = 0;
    const track = h('div', { class: 'trend-row' });
    const pagesEl = h('div', { class: 'car-pages', 'aria-label': T('a.carousel_pages') });
    const ind = h('span', { class: 'genre-pill-ind no-anim', 'aria-hidden': 'true' });
    const gTrack = h('div', { class: 'genre-track', role: 'tablist', 'aria-label': T('a.filter_genre') }, ind);
    const gLeft = h('button', { class: 'genre-arrow left', type: 'button', 'aria-label': T('a.genres_prev'), text: '‹' });
    const gRight = h('button', { class: 'genre-arrow right', type: 'button', 'aria-label': T('a.genres_more'), text: '›' });
    const gWrap = h('div', { class: 'genre-bar-wrap' }, gLeft, gTrack, gRight);

    const syncPages = () => {
      const vw = Math.max(1, track.clientWidth);
      const maxS = Math.max(0, track.scrollWidth - vw);
      const count = maxS <= 6 ? 1 : Math.max(2, Math.min(8, Math.ceil(track.scrollWidth / vw)));
      const active = maxS <= 0 ? 0 : Math.min(count - 1, Math.round((track.scrollLeft / maxS) * (count - 1)));
      if (count <= 1) { put(pagesEl); return; }
      put(pagesEl, Array.from({ length: count }, (_, i) => h('button', {
        class: `car-page-bar${i === active ? ' on' : ''}`, type: 'button',
        'aria-label': T('a.page', { n: i + 1 }),
        onclick: () => {
          const target = count <= 1 ? 0 : (i === count - 1 ? maxS : (i / (count - 1)) * maxS);
          track.scrollTo({ left: target, behavior: reducedMotion() ? 'auto' : 'smooth' });
        },
      })));
    };

    const car = createCarousel(track, { onSync: syncPages });

    const syncGenreScroll = () => {
      gWrap.classList.toggle('can-left', gTrack.scrollLeft > 4);
      gWrap.classList.toggle('can-right', gTrack.scrollLeft + gTrack.clientWidth < gTrack.scrollWidth - 4);
    };
    const moveIndicator = (btn, immediate = false) => {
      if (!btn) return;
      if (immediate) ind.classList.add('no-anim');
      else ind.classList.remove('no-anim');
      ind.style.width = `${btn.offsetWidth}px`;
      ind.style.transform = `translateX(${btn.offsetLeft}px)`;
      if (immediate) { void ind.offsetWidth; ind.classList.remove('no-anim'); }
    };

    gLeft.addEventListener('click', () => gTrack.scrollBy({ left: -240, behavior: reducedMotion() ? 'auto' : 'smooth' }));
    gRight.addEventListener('click', () => gTrack.scrollBy({ left: 240, behavior: reducedMotion() ? 'auto' : 'smooth' }));
    gTrack.addEventListener('scroll', syncGenreScroll, { passive: true });
    enableDragScroll(gTrack, { onScroll: syncGenreScroll });
    if (typeof ResizeObserver === 'function') {
      viewScope.observe(new ResizeObserver(() => {
        syncGenreScroll();
        moveIndicator(gTrack.querySelector('.gitem.on'), true);
      })).observe(gTrack);
    }

    const renderCards = (items) => {
      if (!items.length) {
        put(track, h('div', { class: 'empty-slim glass', text: disc.error ? T('a.anilist_down', { err: disc.error }) : T('a.none_genre') }));
        requestAnimationFrame(car.sync);
        return;
      }
      put(track, items.map((m) => mediaCard(m, {
        badge: statusLabel(m.status) || null,
        scorePrefix: '♡ ',
        meta: [FORMAT[m.format] || m.format, seasonYearLabel(m) || m.seasonYear].filter(Boolean).join(' · '),
      })));
      animateIn(track);
      requestAnimationFrame(() => car.sync());
    };

    const selectGenre = async (genre, btnEl) => {
      activeGenre = genre;
      gTrack.querySelectorAll('.gitem').forEach((b) => {
        const on = b.dataset.genre === genre;
        b.classList.toggle('on', on);
        b.setAttribute('aria-selected', String(on));
      });
      moveIndicator(btnEl || gTrack.querySelector('.gitem.on'), false);
      const mySeq = ++seq;
      if (genre === 'Todos') {
        renderCards(disc.trending || []);
        return;
      }
      const localMatches = (disc.trending || []).filter((m) => (m.genres || []).includes(genre));
      try {
        const r = await api(`/api/anilist/discover?genre=${encodeURIComponent(genre)}&sort=TRENDING_DESC&per_page=20`);
        if (mySeq !== seq) return;
        const items = (r.items && r.items.length) ? r.items : localMatches;
        renderCards(items);
      } catch {
        if (mySeq !== seq) return;
        renderCards(localMatches);
      }
    };

    for (const g of TRENDING_GENRES) {
      gTrack.append(h('button', {
        class: `gitem${g === activeGenre ? ' on' : ''}`, type: 'button', role: 'tab',
        'data-genre': g, 'aria-selected': String(g === activeGenre), text: g === 'Todos' ? T('rp.filter_all') : g,
        onclick: (e) => selectGenre(g, e.currentTarget),
      }));
    }
    renderCards(disc.trending || []);
    requestAnimationFrame(() => {
      syncGenreScroll();
      moveIndicator(gTrack.querySelector('.gitem.on'), true);
      car.sync();
    });

    return h('section', { class: 'home-sec' },
      h('div', { class: 'sec-head' },
        h('h2', {}, T('a.trending_now'), offlineChip(disc)),
        pagesEl),
      gWrap,
      car.wrap);
  }

  async function viewLibrary(view) {
    const { signal } = viewScope;
    const [lib, cont, disc, provResp, st] = await Promise.all([
      api('/api/library', { signal }),
      api('/api/continue', { signal }),
      api('/api/discover', { signal }).catch((e) => (e && e.name === 'AbortError' ? null : { trending: [], offline: true, error: e.message })),
      api('/api/providers', { signal }).catch(() => ({ providers: [] })),
      api('/api/status', { signal }).catch(() => null),
    ]);
    if (!view.isConnected || signal.aborted || !disc) return;

    syncLocalMediaMap(lib.entries);
    const out = [];
    const slides = [];
    const seen = new Set();
    const localByMedia = new Map();
    for (const e of lib.entries) {
      if (e.media && e.files.length) localByMedia.set(e.media.id, e.files[0]);
    }
    for (const it of cont.items) {
      if (it.media && !seen.has(it.media.id)) {
        seen.add(it.media.id);
        slides.push({ media: it.media, file: it.file, chip: T('a.keep_studying') });
      }
    }
    for (const m of (disc.trending || [])) {
      if (slides.length >= 5) break;
      if (m && !seen.has(m.id)) {
        seen.add(m.id);
        slides.push({ media: m, file: localByMedia.get(m.id) || null, chip: T('a.trending') });
      }
    }

    const hasProv = (provResp.providers || []).some((p) => p.enabled && !p.invalid);
    const engineReady = !!(st && st.engine && st.engine.ready);
    const quickPill = !hasProv
      ? { href: '#/plugins', text: T('a.enable_provider') }
      : (!engineReady ? { href: '#/settings', text: T('a.setup_ai') } : null);

    if (slides.length) out.push(heroCarousel(slides, quickPill));
    else setBackdrop(null);

    // Ordem Seanime: Hero -> Em alta agora -> Continuar estudando -> Biblioteca local
    out.push(trendingCarouselSection(disc));

    if (cont.items.length) {
      const cwTrack = h('div', { class: 'row no-scrollbar' }, cont.items.map(cwCard));
      const cwCar = createCarousel(cwTrack);
      out.push(h('h2', {}, T('a.keep_studying'), h('span', { class: 'count', text: cont.items.length })));
      out.push(cwCar.wrap);
      requestAnimationFrame(() => cwCar.sync());
    }
    if (!lib.entries.length) out.push(localFolderCta(lib));

    if (lib.entries.length || lib.unmatched.length) {
      out.push(h('h2', {}, T('a.local_library'), h('span', { class: 'count', text: T('a.n_titles', { n: lib.entries.length }) }), localAddButton()));
      if (lib.entries.length) {
        out.push(h('div', { class: 'grid' }, lib.entries.map((e) => {
          const eps = e.files.filter((f) => f.episode != null).length || e.files.length;
          // progresso da obra = média do quanto cada arquivo local já foi assistido (≥92% conta como visto)
          const watched = e.files.reduce((s, f) => s + (f.duration ? Math.min(1, f.position / f.duration / 0.92) : 0), 0);
          return mediaCard(e.media, { badge: `${eps} local`, progress: e.files.length ? watched / e.files.length : 0,
            unwatched: window.AiyoriUX.unwatchedCount(e.files), meta: e.media.title ? undefined : T('a.no_data_offline') });
        })));
      }
    }

    if (lib.unmatched.length) {
      out.push(h('h2', {}, T('a.unmatched'), h('span', { class: 'count', text: lib.unmatched.length })));
      out.push(h('div', { class: 'unmatched' }, lib.unmatched.map((f) => h('div', { class: 'u glass' },
        h('span', { class: 'f', title: f.name, text: f.name }),
        h('span', { class: 'chip', text: f.title || '?' }),
        h('button', { class: 'btn ghost', onclick: () => openPlayer(f.id), text: '▶', title: T('epinfo.play_file'), 'aria-label': T('epinfo.play_file') }),
        h('button', { class: 'btn', onclick: () => openMatch([f]), text: T('a.link') })))));
    }
    if (!view.isConnected || signal.aborted) return;
    view.replaceChildren(...out);
  }

  async function viewContinue(view) {
    setBackdrop(null);
    const cont = await api('/api/continue');
    view.replaceChildren(h('h2', {}, T('a.keep_studying')),
      cont.items.length ? h('div', { class: 'cw-grid' }, cont.items.map((it) => cwCard(it)))
        : h('div', { class: 'empty glass', text: T('a.nothing_going') }));
  }

  async function viewDiscover(view, q) {
    setBackdrop(null);
    let curQ = (q || '').trim();
    const topSearch = document.getElementById('search-input');
    if (topSearch) topSearch.value = curQ;

    const opts = (pairs, placeholder) => [
      placeholder ? h('option', { value: '', text: placeholder }) : null,
      ...pairs.map(([v, t]) => h('option', { value: String(v), text: t })),
    ].filter(Boolean);

    const sortSel = h('select', { id: 'disc-sort', 'aria-label': T('a.sort') }, opts([
      ['TRENDING_DESC', T('a.trending')],
      ['SCORE_DESC', T('a.best_score')],
      ['POPULARITY_DESC', T('a.popular')],
      ['START_DATE_DESC', T('a.newest')],
    ]));
    const genreSel = h('select', { id: 'disc-genre', 'aria-label': T('a.genre') }, opts(DISCOVER_GENRES.map((g) => [g, g]), T('a.all_genres')));
    const fmtSel = h('select', { id: 'disc-format', 'aria-label': T('a.format') }, opts([
      ['TV', 'TV'], ['MOVIE', T('a.movie')], ['OVA', 'OVA'], ['ONA', 'ONA'], ['TV_SHORT', T('a.tv_short')], ['SPECIAL', T('a.special')],
    ], T('a.all_formats')));
    const seasonSel = h('select', { id: 'disc-season', 'aria-label': T('a.season') }, opts([
      ['WINTER', T('a.winter')], ['SPRING', T('a.spring')], ['SUMMER', T('a.summer')], ['FALL', T('a.fall')],
    ], T('a.all_seasons')));
    const curYear = new Date().getFullYear() + 1;
    const years = Array.from({ length: curYear - 1969 }, (_, i) => [curYear - i, String(curYear - i)]);
    const yearSel = h('select', { id: 'disc-year', 'aria-label': T('a.year') }, opts(years, T('a.any_year')));
    const statusSel = h('select', { id: 'disc-status', 'aria-label': T('a.status') }, opts([
      ['RELEASING', T('a.releasing')], ['FINISHED', T('a.finished')], ['NOT_YET_RELEASED', T('a.upcoming')], ['HIATUS', T('a.hiatus')],
    ], T('a.any_status')));
    const scoreSel = h('select', { id: 'disc-score', 'aria-label': T('a.min_score') }, opts([
      ['60', '60%+'], ['70', '70%+'], ['75', '75%+'], ['80', '80%+'], ['85', '85%+'], ['90', '90%+'],
    ], T('a.any_score')));

    const makeCtrl = (iconKey, sel, defVal = '') => {
      const wrap = h('div', { class: 'f-ctrl' },
        h('span', { class: 'f-ico' }, svgIcon(FILTER_ICONS[iconKey])),
        sel,
        h('span', { class: 'f-chev' }, svgIcon(FILTER_ICONS.chev)));
      return { wrap, sel, defVal };
    };

    const ctrls = [
      makeCtrl('sort', sortSel, 'TRENDING_DESC'),
      makeCtrl('genre', genreSel, ''),
      makeCtrl('format', fmtSel, ''),
      makeCtrl('season', seasonSel, ''),
      makeCtrl('year', yearSel, ''),
      makeCtrl('status', statusSel, ''),
      makeCtrl('score', scoreSel, ''),
    ];

    const clearBtn = h('button', { class: 'disc-reset', id: 'disc-clear', type: 'button', disabled: true },
      svgIcon(FILTER_ICONS.trash), h('span', { text: T('a.clear_filters') }));
    const side = h('aside', { class: 'disc-side', id: 'disc-side', 'aria-label': T('a.filters_aria') },
      ctrls.map((c) => c.wrap),
      clearBtn);

    const toggleBtn = h('button', { class: 'btn ghost disc-filter-toggle', type: 'button', 'aria-expanded': 'false', text: T('a.filters') });
    toggleBtn.addEventListener('click', () => {
      const open = side.classList.toggle('open');
      toggleBtn.setAttribute('aria-expanded', String(open));
    });

    const countEl = h('span', { class: 'count', text: '…' });
    const qBadgeWrap = h('span', {});
    const statusWrap = h('span', {});
    const grid = h('div', { class: 'disc-grid' });
    const moreBtn = h('button', { class: 'btn', id: 'disc-more', type: 'button', text: T('a.load_more'), hidden: true });
    const main = h('div', { class: 'disc-main' },
      h('div', { class: 'row-head disc-head' },
        h('h2', {}, T('a.discover'), countEl, qBadgeWrap, statusWrap),
        toggleBtn),
      grid,
      h('div', { class: 'disc-more-wrap' }, moreBtn));

    view.replaceChildren(h('div', { class: 'discover-layout' }, side, main));

    const syncFilterState = () => {
      let anyActive = !!curQ;
      for (const c of ctrls) {
        const act = c.sel.value !== c.defVal;
        c.wrap.classList.toggle('active', act);
        if (act) anyActive = true;
      }
      clearBtn.disabled = !anyActive;
      clearBtn.classList.toggle('active', anyActive);
      put(qBadgeWrap, curQ ? h('button', { class: 'disc-q-chip', type: 'button', title: T('a.remove_search'),
        onclick: () => { curQ = ''; if (topSearch) topSearch.value = ''; if (location.hash.startsWith('#/discover/')) history.replaceState(history.state, '', '#/discover'); run(false); } },
      h('span', { text: `“${curQ}”` }), h('b', { text: '✕' })) : null);
    };

    let curPage = 1;
    let reqSeq = 0;
    let deb = 0;

    async function run(append) {
      syncFilterState();
      const mySeq = ++reqSeq;
      const p = append ? curPage + 1 : 1;
      if (!append) {
        put(grid, Array.from({ length: 12 }, () => h('div', { class: 'sk sk-card' })));
        moreBtn.hidden = true;
      } else {
        moreBtn.disabled = true;
        moreBtn.textContent = T('a.loading');
      }
      const params = new URLSearchParams({ sort: sortSel.value, page: String(p), per_page: '24' });
      if (curQ) params.set('q', curQ);
      if (genreSel.value) params.set('genre', genreSel.value);
      if (fmtSel.value) params.set('format', fmtSel.value);
      if (seasonSel.value) params.set('season', seasonSel.value);
      if (yearSel.value) params.set('year', yearSel.value);
      if (statusSel.value) params.set('status', statusSel.value);
      if (scoreSel.value) params.set('min_score', scoreSel.value);

      try {
        const r = await api(`/api/anilist/discover?${params}`);
        if (mySeq !== reqSeq) return;
        curPage = r.page || p;
        const cards = (r.items || []).map((m) => mediaCard(m, {
          badge: statusLabel(m.status) || null,
          scorePrefix: '♡ ',
          meta: seasonYearLabel(m) || (m.seasonYear ? String(m.seasonYear) : (FORMAT[m.format] || m.format)),
        }));
        if (append) grid.append(...cards);
        else if (cards.length) put(grid, cards);
        else put(grid, h('div', { class: 'empty glass disc-empty', text: r.error ? T('a.anilist_down', { err: r.error }) : T('a.none_filters') }));
        const shown = grid.querySelectorAll('.card').length;
        countEl.textContent = r.total ? `${shown} / ${r.total}` : String(shown);
        put(statusWrap, offlineChip(r));
        moreBtn.hidden = !r.has_next;
      } catch (e) {
        if (mySeq !== reqSeq) return;
        if (!append) put(grid, h('div', { class: 'empty glass disc-empty', text: T('a.error', { err: e.message }) }));
        else toast(e.message, 'bad');
      } finally {
        if (mySeq === reqSeq) {
          moreBtn.disabled = false;
          moreBtn.textContent = T('a.load_more');
        }
      }
    }

    window.AiyoriHub.setDiscoverLiveSearch((nextQ) => {
      if (!side.isConnected) { window.AiyoriHub.setDiscoverLiveSearch(null); return; }
      curQ = (nextQ || '').trim();
      clearTimeout(deb);
      deb = setTimeout(() => run(false), 320);
    });

    [sortSel, genreSel, fmtSel, seasonSel, yearSel, statusSel, scoreSel].forEach((s) => s.addEventListener('change', () => run(false)));
    moreBtn.addEventListener('click', () => run(true));
    clearBtn.addEventListener('click', () => {
      curQ = '';
      if (topSearch) topSearch.value = '';
      if (location.hash.startsWith('#/discover/')) history.replaceState(history.state, '', '#/discover');
      sortSel.value = 'TRENDING_DESC';
      genreSel.value = ''; fmtSel.value = ''; seasonSel.value = '';
      yearSel.value = ''; statusSel.value = ''; scoreSel.value = '';
      run(false);
    });

    await run(false);
  }

  function offlineChip(r) { return r.offline || r.stale ? h('span', { class: 'chip', text: r.offline ? 'offline' : 'cache' }) : null; }

  const LIST_NAMES = { CURRENT: 'Assistindo', PLANNING: 'Planejo assistir', COMPLETED: 'Completos', PAUSED: 'Pausados', DROPPED: 'Abandonados', REPEATING: 'Revendo' };

  async function viewLists(view) {
    setBackdrop(null);
    const [cfg, lib, alSync] = await Promise.all([
      api('/api/config'),
      api('/api/library'),
      api('/api/anilist/list').catch(() => null),
    ]);
    syncLocalMediaMap(lib.entries);
    const syncedConnected = !!(alSync && alSync.status && alSync.status.connected);
    const name = (syncedConnected && alSync.status.user && alSync.status.user.name) || cfg.anilist.username;
    const al = (!syncedConnected && name)
      ? await api(`/api/anilist/user?name=${encodeURIComponent(name)}`).catch((e) => ({ lists: [], error: e.message }))
      : null;

    const sections = [{
      label: T('a.lib_local_n', { n: lib.entries.length }),
      render: () => (lib.entries.length
        ? lib.entries.map((e) => {
          const eps = e.files.filter((f) => f.episode != null).length || e.files.length;
          const watched = e.files.reduce((s, f) => s + (f.duration ? Math.min(1, f.position / f.duration / 0.92) : 0), 0);
          return mediaCard(e.media, { badge: `${eps} local`, progress: e.files.length ? watched / e.files.length : 0,
            unwatched: window.AiyoriUX.unwatchedCount(e.files) });
        })
        : h('div', { class: 'empty glass disc-empty' }, h('p', { text: T('a.no_local') }),
          h('a', { class: 'btn primary', href: '#/settings', text: T('a.config_folders') }))),
    }];

    if (syncedConnected && Array.isArray(alSync.items) && alSync.items.length) {
      const order = ['CURRENT', 'REPEATING', 'PLANNING', 'PAUSED', 'COMPLETED', 'DROPPED'];
      const groups = new Map();
      for (const it of alSync.items) {
        const st = it.status || 'CURRENT';
        if (!groups.has(st)) groups.set(st, []);
        groups.get(st).push(it);
      }
      for (const st of order) {
        const rows = groups.get(st);
        if (!rows || !rows.length) continue;
        sections.push({
          label: `${T(`al.status_${st}`)} (${rows.length})`,
          render: () => rows.map((e) => mediaCard({
            id: e.anilist_id,
            title: { english: e.title, romaji: e.title },
            coverImage: e.cover ? { large: e.cover, medium: e.cover } : null,
            episodes: e.total_episodes,
          }, {
            badge: `${e.progress}${e.total_episodes ? '/' + e.total_episodes : ''}${e.pending ? ' · ' + T('al.pending_badge') : ''}`,
            progress: e.progress && e.total_episodes ? e.progress / e.total_episodes : 0,
            watchedCount: e.progress || 0,
          })),
        });
      }
    } else if (al && al.lists && al.lists.length) {
      for (const l of al.lists) {
        sections.push({
          label: `${LIST_NAMES[l.status] || l.name} (${l.entries.length})`,
          render: () => l.entries.map((e) => mediaCard(e.media, {
            badge: e.progress ? `ep ${e.progress}${e.media.episodes ? '/' + e.media.episodes : ''}` : null,
            progress: e.progress && e.media.episodes ? e.progress / e.media.episodes : 0,
            watchedCount: e.progress || 0,
          })),
        });
      }
    } else {
      sections.push({
        label: name ? `AniList (${name})` : 'AniList',
        render: () => h('div', { class: 'empty glass disc-empty' },
          h('p', { text: name ? (al && al.error ? T('a.anilist_down', { err: al.error }) : T('a.lists_empty')) : T('a.lists_hint') }),
          h('a', { class: 'btn primary', href: '#/settings?tab=library', text: T('a.config_anilist') })),
      });
    }

    let active = 0;
    const tabs = h('div', { class: 'tabs', role: 'tablist' });
    const grid = h('div', { class: 'grid' });
    const render = () => {
      tabs.replaceChildren(...sections.map((s, i) => h('button', { class: `tab ${i === active ? 'on' : ''}`, role: 'tab',
        'aria-selected': String(i === active), onclick: () => { active = i; render(); }, text: s.label })));
      put(grid, sections[active].render());
      animateIn(grid);
    };
    render();
    view.replaceChildren(h('h2', { text: name ? T('a.lib_lists_user', { name }) : T('a.lib_lists') }), tabs, grid);
  }

  function vocabItem(it, onRemoved) {
    let armed = 0;
    const del = h('button', { class: 'btn ghost', type: 'button', text: T('a.remove') });
    del.addEventListener('click', async () => {
      if (!armed) { // segundo clique confirma
        del.textContent = T('a.confirm_remove');
        armed = setTimeout(() => { armed = 0; del.textContent = T('a.remove'); }, 8000);
        return;
      }
      clearTimeout(armed);
      armed = 0;
      del.disabled = true;
      try { await api(`/api/vocab/${encodeURIComponent(it.id)}`, { method: 'DELETE' }); onRemoved(); }
      catch (e) { del.disabled = false; del.textContent = T('a.remove'); toast(e.message, 'bad'); }
    });
    const term = it.termo || it.frase;
    const line = (text, cls) => (text ? h('p', { class: cls, text }) : null);
    return h('article', { class: 'vocab-item glass' },
      h('div', {},
        h('div', { class: 'term', lang: it.idioma_origem || null, text: term }),
        line(it.pronunciacao, 'muted'), line(it.traducao),
        line(it.frase !== term ? it.frase : '', ''), line(it.traducao_frase !== it.traducao ? it.traducao_frase : '', 'muted'),
        line(it.literal ? T('a.literal', { text: it.literal }) : '', 'muted'), line(it.nota),
        line(it.exemplo ? `${T('a.ex')} ${it.exemplo}${it.exemplo_traducao ? ` — ${it.exemplo_traducao}` : ''}` : '', 'muted'),
        line([it.titulo, it.tempo].filter(Boolean).join(' · '), 'muted')),
      h('div', { class: 'vocab-actions' },
        h('button', { class: 'icon', type: 'button', title: T('a.listen'), 'aria-label': T('a.listen'), onclick: () => speak(term, it.idioma_origem) }, speakSvgIcon()),
        del));
  }

  async function viewNotebook(view) {
    setBackdrop(null);
    const [{ items }, st, due] = await Promise.all([api('/api/vocab'), api('/api/status'), window.AiyoriStudy.dueStats()]);
    const count = h('span', { class: 'count', text: items.length });
    const today = h('small', { class: 'muted', id: 'nb-today', text: T('a.reviewed_today', { n: due.today }) });
    const statsBox = h('div', { class: 'nb-stats', id: 'nb-stats' });
    const renderStats = (stData) => {
      const s = stData || { reviewed_today: due.today, streak_days: 0, accuracy_pct: null, mastered: 0, total_cards: items.length };
      const statCard = (label, val) => h('div', { class: 'nb-stat glass' }, h('b', { text: String(val) }), h('span', { class: 'muted', text: label }));
      put(statsBox,
        statCard(T('st.stat_streak'), T('st.stat_days', { n: s.streak_days || 0 })),
        statCard(T('st.stat_acc'), s.accuracy_pct != null ? `${s.accuracy_pct}%` : '—'),
        statCard(T('st.stat_today'), s.reviewed_today ?? due.today),
        statCard(T('st.stat_mastered'), `${s.mastered || 0} / ${s.total_cards ?? items.length}`));
    };
    renderStats(due.stats);
    const review = h('button', { class: 'btn primary', type: 'button', id: 'nb-review', text: T('a.review_n', { n: due.count }),
      onclick: () => window.AiyoriStudy.openReview(async () => {
        const s = await window.AiyoriStudy.dueStats();
        review.textContent = T('a.review_n', { n: s.count });
        today.textContent = T('a.reviewed_today', { n: s.today });
        renderStats(s.stats);
      }) });
    const mdBtn = h('a', { class: 'btn ghost', id: 'nb-export-md', href: '/api/vocab/export?format=markdown', download: 'aiyori-caderno.md',
      title: T('a.export_md_tip'), text: T('a.export_md') });
    const exportBtn = h('a', { class: 'btn ghost', id: 'nb-export', href: '/api/vocab/export?format=anki_tsv', download: 'aiyori-caderno.tsv',
      title: T('a.export_tip'), text: T('a.export_anki') });
    const list = h('div', { class: 'vocab' });
    const empty = () => h('div', { class: 'empty glass' }, h('p', { text: T('a.nb_empty') }));
    const syncSummary = async () => {
      const has = items.length > 0;
      today.hidden = !has;
      review.hidden = !has;
      exportBtn.hidden = !has;
      mdBtn.hidden = !has;
      statsBox.hidden = !has;
      if (!has) return;
      try {
        const s = await window.AiyoriStudy.dueStats();
        review.textContent = T('a.review_n', { n: s.count });
        today.textContent = T('a.reviewed_today', { n: s.today });
        renderStats(s.stats);
      } catch { /* mantém último estado */ }
    };
    // Lista em lotes de NB_BATCH por quadro (Caderno com milhares de termos não trava a entrada) e remoção
    // cirúrgica: apagar um termo tira só o nó dele, em vez de reconstruir a lista inteira.
    const NB_BATCH = 60;
    const nodes = new Map();
    const onRemoved = (it) => {
      const idx = items.indexOf(it);
      if (idx >= 0) items.splice(idx, 1);
      const el = nodes.get(it);
      if (el) { window.AiyoriMotion.removeItem(el); nodes.delete(it); }
      count.textContent = items.length;
      if (!items.length) put(list, empty());
      syncSummary();
    };
    const render = () => {
      count.textContent = items.length;
      nodes.clear();
      const seq = (list._seq = (list._seq || 0) + 1);
      if (!items.length) { put(list, empty()); return; }
      const mk = (it) => { const el = vocabItem(it, () => onRemoved(it)); nodes.set(it, el); return el; };
      put(list, items.slice(0, NB_BATCH).map(mk));
      let i = NB_BATCH;
      const alive = viewScope.signal;              // a tela desta renderização: trocou de rota, o lote para
      const step = () => {
        if (seq !== list._seq || i >= items.length || alive.aborted) return;
        if (!list.isConnected) { requestAnimationFrame(step); return; }
        list.append(...items.slice(i, i + NB_BATCH).map(mk));
        i += NB_BATCH;
        requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    };
    render();
    put(view, h('div', { class: 'row-head' }, h('h2', {}, T('a.notebook'), count),
      h('div', { class: 'inline' }, today, review, exportBtn, mdBtn)),
      statsBox,
      list);
    if (!items.length) syncSummary();
  }

  // ---------- pasta local em destaque ----------
  /** Botão pequeno “+ Adicionar pasta local” (só no computador; some em aparelho pareado). */
  function localAddButton() {
    const b = h('button', { class: 'btn ghost local-add', type: 'button', id: 'local-add', hidden: true, text: T('loc.add'), onclick: openAddFolderDialog });
    api('/api/config').then((c) => { if (c.is_local) b.hidden = false; }).catch(() => {});
    return b;
  }

  function localFolderCta(lib) {
    const add = h('button', { class: 'btn primary lg', type: 'button', id: 'local-cta-add', hidden: true, text: T('loc.add'), onclick: openAddFolderDialog });
    api('/api/config').then((c) => { if (c.is_local) add.hidden = false; }).catch(() => {});
    return h('section', { class: 'empty-slim glass local-cta', id: 'local-cta' },
      h('div', { class: 'empty-slim-txt' },
        h('b', { text: T('loc.cta_title') }),
        h('p', { class: 'muted', text: lib.paths.length ? T('a.empty_folders') : T('a.empty_nofolder') })),
      h('div', { class: 'inline' }, add,
        h('a', { class: 'btn ghost', href: '#/settings', text: T('a.config_folders') }),
        lib.paths.length ? h('button', { class: 'btn ghost', type: 'button', onclick: scan, text: T('a.scan') }) : null));
  }

  function openAddFolderDialog() {
    const input = h('input', { type: 'text', id: 'local-path', placeholder: T('loc.path_ph'), autocomplete: 'off', spellcheck: 'false' });
    const form = h('form', { method: 'dialog', class: 'dlg' },
      h('h3', { text: T('loc.dialog_title') }),
      h('p', { class: 'muted', text: T('loc.cta_desc') }),
      h('div', { class: 'field' }, h('label', { text: T('loc.path_label') }), input),
      h('div', { class: 'dlg-actions' },
        h('button', { class: 'btn ghost', type: 'button', id: 'local-cancel', text: T('loc.cancel') }),
        h('button', { class: 'btn primary', type: 'submit', id: 'local-confirm', text: T('loc.confirm') })));
    const dlg = h('dialog', { class: 'glass', id: 'local-dialog' }, form);
    const close = () => { dlg.close(); dlg.remove(); };
    dlg.addEventListener('cancel', () => dlg.remove());
    form.querySelector('#local-cancel').addEventListener('click', close);
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const path = input.value.trim();
      if (!path) { toast(T('loc.empty_path'), 'bad'); return; }
      try {
        const cfg = await api('/api/config');
        const paths = cfg.library.paths || [];
        if (!paths.includes(path)) await api('/api/config', { method: 'POST', body: { library: { ...cfg.library, paths: [...paths, path] } } });
        toast(T('loc.added'), 'ok');
        close();
        scan();
      } catch (err) { toast(err.message, 'bad'); }
    });
    document.body.append(dlg);
    dlg.showModal();
    input.focus();
  }

  window.AiyoriCatalogViews = {
    viewLibrary, viewContinue, viewDiscover, viewLists, viewNotebook,
    trendingCarouselSection, localAddButton, localFolderCta, openAddFolderDialog,
  };
  Object.assign(window, { viewLibrary, viewContinue, viewDiscover, viewLists, viewNotebook });
})();
