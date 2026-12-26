'use strict';
/* Aiyori Hub — Espaço Filmes & Séries (TMDB + matcher universal + Player/Modo Estudante). */
(() => {
  const H = () => window.AiyoriHub;
  const h = (...a) => H().h(...a);
  const put = (...a) => H().put(...a);
  const api = (...a) => H().api(...a);
  const toast = (...a) => H().toast(...a);
  const go = (...a) => H().go(...a);
  const T = (k, p) => window.t(k, p);

  const svg = (paths, vb = '0 0 24 24') => {
    const el = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    el.setAttribute('class', 'ico-svg');
    el.setAttribute('viewBox', vb);
    el.setAttribute('aria-hidden', 'true');
    for (const [tag, attrs] of paths) {
      const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      el.appendChild(node);
    }
    return el;
  };

  const ICO_FILM = () => svg([
    ['rect', { x: '2', y: '4', width: '20', height: '16', rx: '2' }],
    ['path', { d: 'M7 4v16M17 4v16M2 12h20' }],
  ]);
  const ICO_SEARCH = () => svg([
    ['circle', { cx: '11', cy: '11', r: '7' }],
    ['path', { d: 'm20 20-3.5-3.5' }],
  ]);
  const ICO_PLAY = () => svg([['polygon', { points: '6 4 20 12 6 20 6 4' }]]);

  const ICO_DOWNLOAD = () => svg([['path', { d: 'M12 4v11m-5-5 5 5 5-5M5 20h14' }]]);

  function fmtBytes(b) {
    if (!b) return '';
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    const i = Math.min(u.length - 1, Math.floor(Math.log(b) / Math.log(1024)));
    return `${(b / (1024 ** i)).toFixed(i >= 2 ? 1 : 0)} ${u[i]}`;
  }

  function notConfiguredBox() {
    return h('div', { class: 'cinema-empty glass' },
      h('div', { class: 'cinema-empty-ico' }, ICO_FILM()),
      h('h2', { text: T('movies.nokey_title') }),
      h('p', { text: T('movies.nokey_desc') }),
      h('div', { class: 'inline' },
        h('a', { class: 'btn primary', href: '#/movies/settings?tab=library', text: T('movies.nokey_cta') }),
        h('a', { class: 'btn ghost', href: '#/movies/library', text: T('movies.nav_library') })));
  }

  function mediaTypeLabel(t) {
    return t !== 'movie' ? T('movies.type_tv') : T('movies.type_movie');
  }

  function posterCard(item) {
    let art;
    if (item.poster) {
      art = H().fadeImg({ src: item.poster, alt: item.title, loading: 'lazy' });
      const swap = () => { if (art.isConnected) art.replaceWith(h('div', { class: 'cinema-card-ph', text: item.title })); };
      art.addEventListener('error', swap, { once: true });
      if (art.complete && art.naturalWidth === 0) queueMicrotask(swap);
    } else {
      art = h('div', { class: 'cinema-card-ph', text: item.title });
    }
    const ratingVal = Number(item.vote_average || item.rating || 0);
    const score = ratingVal > 0 ? h('span', { class: 'cinema-card-score', text: `★ ${ratingVal.toFixed(1)}` }) : null;
    return h('a', { class: 'cinema-card', href: `#/movies/${item.media_type === 'tv' ? 'series' : item.media_type}/${item.id}` },
      h('div', { class: 'cinema-card-art' },
        art,
        h('span', { class: 'cinema-card-badge', text: mediaTypeLabel(item.media_type) }),
        score),
      h('div', { class: 'cinema-card-title', text: item.title, title: item.title }),
      h('div', { class: 'cinema-card-sub' },
        h('span', { text: item.year ? String(item.year) : '—' }),
        h('span', { text: mediaTypeLabel(item.media_type) })));
  }

  function openLinkModal(media, opts = {}, onLinked = null) {
    const dlg = document.createElement('dialog');
    dlg.className = 'glass';
    const qIn = h('input', { type: 'search', placeholder: T('movies.link_search_ph') });
    const list = h('div', { class: 'cinema-link-list' }, h('p', { class: 'muted', text: T('a.loading') }));
    const closeBtn = h('button', { class: 'btn ghost', type: 'button', text: T('common.cancel'), onclick: () => { dlg.close(); dlg.remove(); } });
    const actRow = h('div', { class: 'inline' }, closeBtn);
    actRow.style.marginTop = '12px';
    actRow.style.justifyContent = 'flex-end';
    const box = h('div', { class: 'dlg' },
      h('h3', { text: opts.episode ? `${T('movies.link_file')} · S${String(opts.season || 1).padStart(2, '0')}E${String(opts.episode).padStart(2, '0')}` : T('movies.link_file') }),
      h('p', { class: 'muted', text: T('movies.link_help') }),
      qIn,
      list,
      actRow);
    dlg.appendChild(box);
    document.body.appendChild(dlg);
    dlg.addEventListener('close', () => dlg.remove());
    dlg.showModal();

    let allFiles = [];
    const draw = () => {
      const term = qIn.value.trim().toLowerCase();
      const filtered = allFiles.filter((f) => !term || (f.name || '').toLowerCase().includes(term) || (f.title || '').toLowerCase().includes(term));
      if (!filtered.length) {
        list.replaceChildren(h('p', { class: 'muted', text: T('movies.no_local_files') }));
        return;
      }
      list.replaceChildren(...filtered.slice(0, 60).map((f) => h('div', { class: 'cinema-link-row' },
        h('span', { text: f.name, title: f.name }),
        h('button', {
          class: 'btn primary',
          type: 'button',
          text: T('movies.link_choose'),
          onclick: async () => {
            try {
              const res = await api('/api/tmdb/link', {
                method: 'POST',
                body: {
                  file_id: f.id,
                  media_type: media.media_type,
                  tmdb_id: media.id,
                  title: media.title,
                  year: media.year,
                  poster: media.poster,
                  season: opts.season ?? null,
                  episode: opts.episode ?? null,
                },
              });
              toast(T('movies.link_ok'), 'ok');
              dlg.close();
              if (onLinked) onLinked(res.files || []);
            } catch (e) { toast(e.message, 'bad'); }
          },
        }))));
    };

    let drawRaf = 0;   // digitação rápida: no máximo um redesenho da lista por quadro
    qIn.addEventListener('input', () => { if (!drawRaf) drawRaf = requestAnimationFrame(() => { drawRaf = 0; draw(); }); });
    api('/api/tmdb/library').then((r) => {
      allFiles = r.unlinked_files || [];
      draw();
    }).catch((e) => {
      list.replaceChildren(h('p', { class: 'muted', text: e.message }));
    });
  }

  function renderReleaseList(container, releases, media, opts = {}) {
    if (!releases.length) {
      container.replaceChildren(h('div', { class: 'empty glass' }, h('p', { text: T('movies.no_releases') })));
      return;
    }

    const qualities = [...new Set(releases.map((r) => (r.extra && r.extra.quality) || r.resolution).filter(Boolean))];
    const provs = [...new Set(releases.flatMap((r) => (r.extra && r.extra.providers) || [r.provider]).filter(Boolean))];

    const fQual = h('select', {}, h('option', { value: '', text: T('movies.filter_quality_all') }),
      ...qualities.map((q) => h('option', { value: q, text: q === '2160p' ? '4K (2160p)' : q })));
    const fProv = h('select', {}, h('option', { value: '', text: T('movies.filter_provider_all') }),
      ...provs.map((p) => h('option', { value: p, text: p })));
    const fLang = h('select', {},
      h('option', { value: '', text: T('movies.filter_lang_all') }),
      h('option', { value: 'Dual Audio', text: T('movies.filter_lang_dual') }),
      h('option', { value: 'PT-BR', text: T('movies.filter_lang_ptbr') }),
      h('option', { value: 'Multi-Subs', text: T('movies.filter_lang_multi') }));
    const fSeeds = h('input', { type: 'checkbox' });
    const listBox = h('div', { class: 'src-list' });

    const queueItem = async (rel, btn) => {
      btn.disabled = true;
      try {
        await api('/api/downloads', {
          method: 'POST',
          body: {
            uri: rel.uri,
            provider: rel.provider,
            title: rel.title,
            tmdb_key: media.tmdb_key,
            season: opts.season ?? (rel.extra && rel.extra.season) ?? null,
            episode: opts.episode ?? rel.episode ?? null,
          },
        });
        toast(T('dl.queued'), 'ok');
        btn.textContent = T('movies.queued_btn');
      } catch (e) {
        toast(e.message, 'bad');
        btn.disabled = false;
      }
    };

    let selectedItems = [];
    const batchBtn = opts.allowBatch ? h('button', {
      class: 'btn primary',
      type: 'button',
      text: T('movies.batch_download'),
      onclick: async () => {
        const chosen = selectedItems.slice(0, 50);
        if (!chosen.length) return;
        batchBtn.disabled = true;
        try {
          const res = await api('/api/downloads/batch', {
            method: 'POST',
            body: {
              tmdb_key: media.tmdb_key,
              season: opts.season ?? null,
              items: chosen.map((r) => ({
                uri: r.uri,
                provider: r.provider,
                title: r.title,
                season: opts.season ?? (r.extra && r.extra.season) ?? null,
                episode: r.episode ?? null,
              })),
            },
          });
          toast(T('movies.batch_done', { added: res.added || 0 }), 'ok');
        } catch (e) { toast(e.message, 'bad'); }
        finally { batchBtn.disabled = false; }
      },
    }) : null;

    const draw = () => {
      const qVal = fQual.value;
      const pVal = fProv.value;
      const lVal = fLang.value;
      const onlySeeds = fSeeds.checked;

      const filtered = releases.filter((r) => {
        const ex = r.extra || {};
        const rq = ex.quality || r.resolution || '';
        const rps = ex.providers || [r.provider];
        const rTags = ex.audio_tags || [];
        if (qVal && rq !== qVal) return false;
        if (pVal && !rps.includes(pVal)) return false;
        if (lVal && !rTags.includes(lVal)) return false;
        if (onlySeeds && !(r.seeders > 0)) return false;
        return true;
      });
      selectedItems = filtered;
      if (batchBtn) batchBtn.hidden = !filtered.length;

      if (!filtered.length) {
        listBox.replaceChildren(h('div', { class: 'empty glass' }, h('p', { text: T('movies.no_filter_match') })));
        return;
      }

      listBox.replaceChildren(...filtered.map((r) => {
        const ex = r.extra || {};
        const tags = [];
        if (ex.quality) tags.push(h('span', { class: `tbadge res ${ex.quality === '1080p' || ex.quality === '2160p' ? 'fhd' : ''}`, text: ex.quality === '2160p' ? '4K' : ex.quality }));
        if (ex.source) tags.push(h('span', { class: 'tbadge', text: ex.source }));
        if (ex.codec) tags.push(h('span', { class: 'tbadge', text: ex.codec }));
        if (ex.is_pack) tags.push(h('span', { class: 'tbadge ep', text: ex.is_complete_series ? T('movies.complete_series') : T('movies.season_pack') }));
        else if (ex.season != null && ex.episode != null) tags.push(h('span', { class: 'tbadge ep', text: `S${String(ex.season).padStart(2, '0')}E${String(ex.episode).padStart(2, '0')}` }));
        for (const a of (ex.audio_tags || [])) tags.push(h('span', { class: 'tbadge audio', text: a }));
        if (r.size) tags.push(h('span', { class: 'tbadge', text: fmtBytes(r.size) }));
        if (r.seeders != null) tags.push(h('span', { class: 'tbadge', text: `${r.seeders} seeds` }));
        const provLabel = (ex.providers || [r.provider]).filter(Boolean).join(', ');
        if (provLabel) tags.push(h('span', { class: 'tbadge', text: provLabel }));

        const dlBtn = h('button', { class: 'btn primary', type: 'button', text: T('movies.download') });
        dlBtn.addEventListener('click', () => queueItem(r, dlBtn));

        return h('div', { class: 'cinema-rel glass' },
          h('div', {},
            h('div', { class: 'cinema-rel-title', text: r.title }),
            h('div', { class: 'cinema-rel-meta' }, ...tags)),
          h('div', { class: 'cinema-rel-acts' }, dlBtn));
      }));
    };

    [fQual, fProv, fLang, fSeeds].forEach((el) => el.addEventListener('change', draw));

    const filterBar = h('div', { class: 'cinema-filters glass' },
      fQual, fProv, fLang,
      h('label', { class: 'src-pill-chk' }, fSeeds, h('span', { text: T('movies.only_seeds') })),
      batchBtn);
    container.replaceChildren(filterBar, listBox);
    draw();
  }

  async function viewCinemaDetail(view, mediaType, tmdbId) {
    const { signal } = H().viewScope;
    const det = await api(`/api/tmdb/${encodeURIComponent(mediaType)}/${encodeURIComponent(tmdbId)}`, { signal });
    if (!view.isConnected || signal.aborted) return;
    if (!det.item) {
      put(view, notConfiguredBox());
      return;
    }
    const m = det.item;
    let linkedFiles = det.files || [];
    H().setBackdrop(m.backdrop || m.poster, 'cinema');

    const localBox = h('div', { class: 'inline' });
    const renderLocalActions = () => {
      localBox.replaceChildren();
      if (m.media_type === 'movie' && linkedFiles.length) {
        const primary = linkedFiles[0];
        localBox.appendChild(h('button', {
          class: 'btn primary',
          type: 'button',
          onclick: () => H().openPlayer(primary.id),
        }, ICO_PLAY(), h('span', { text: T('movies.watch_now') })));
        localBox.appendChild(h('button', {
          class: 'btn ghost',
          type: 'button',
          text: T('movies.unlink_file'),
          onclick: async () => {
            await api(`/api/tmdb/link/${primary.id}`, { method: 'DELETE' });
            linkedFiles = linkedFiles.filter((x) => x.id !== primary.id);
            renderLocalActions();
            toast(T('movies.unlinked'), 'ok');
          },
        }));
      }
      localBox.appendChild(h('button', {
        class: 'btn ghost',
        type: 'button',
        text: T('movies.link_file'),
        onclick: () => openLinkModal(m, {}, (nextFiles) => {
          linkedFiles = nextFiles;
          renderLocalActions();
        }),
      }));
    };
    renderLocalActions();

    const metaPills = h('div', { class: 'pills' },
      h('span', { class: 'pill', text: mediaTypeLabel(m.media_type) }),
      m.year ? h('span', { class: 'pill pill-soft', text: String(m.year) }) : null,
      m.runtime ? h('span', { class: 'pill pill-soft', text: `${m.runtime} min` }) : null,
      m.vote_average ? h('span', { class: 'pill pill-score', text: `TMDB ★ ${m.vote_average.toFixed(1)}` }) : null,
      ...(m.genres || []).slice(0, 4).map((g) => h('span', { class: 'pill pill-soft', text: g })));

    const hero = h('section', { class: 'media-hero' },
      (m.backdrop || m.poster) ? H().fadeImg({ class: 'media-hero-art', src: m.backdrop || m.poster, alt: m.title }) : null,
      h('div', { class: 'media-hero-fade' }),
      h('div', { class: 'detail' },
        m.poster ? H().fadeImg({ class: 'poster', src: m.poster, alt: m.title }) : h('div', { class: 'poster cinema-card-ph', text: m.title }),
        h('div', { class: 'detail-info' },
          h('h1', { text: m.title }),
          m.original_title && m.original_title !== m.title ? h('p', { class: 'muted', text: m.original_title }) : null,
          metaPills,
          m.overview ? h('p', { class: 'overview', text: m.overview }) : null,
          localBox)));

    const bodySlot = h('div', {});

    if (m.media_type === 'movie') {
      const srcOut = h('div', {});
      const searchBtn = h('button', {
        class: 'btn primary',
        type: 'button',
        text: T('movies.search_sources'),
        onclick: async () => {
          searchBtn.disabled = true;
          srcOut.replaceChildren(h('p', { class: 'muted', text: T('a.loading') }));
          try {
            const res = await api(`/api/tmdb/movie/${m.id}/sources`);
            renderReleaseList(srcOut, res.results || [], m, { allowBatch: false });
          } catch (e) {
            srcOut.replaceChildren(h('div', { class: 'empty glass' }, h('p', { text: e.message })));
          } finally { searchBtn.disabled = false; }
        },
      });
      bodySlot.appendChild(h('h2', { text: T('movies.sources_title') }, searchBtn));
      bodySlot.appendChild(srcOut);
      // Busca inicial automática dos provedores cadastrados
      searchBtn.click();
    } else {
      const seasons = (m.seasons || []).filter((s) => s.season_number >= 0);
      const defaultSeason = (seasons.find((s) => s.season_number >= 1) || seasons[0] || { season_number: 1 }).season_number;
      let curSeason = defaultSeason;
      let selectedEp = null;

      const seasonBtns = h('div', { class: 'cinema-seasons' });
      const epGrid = h('div', { class: 'cinema-eps' });
      const srcOut = h('div', {});
      const allowPackChk = h('input', { type: 'checkbox', checked: true });

      const loadSources = async (epNum) => {
        selectedEp = epNum;
        epGrid.querySelectorAll('.cinema-ep').forEach((el) => {
          el.classList.toggle('sel', Number(el.dataset.ep) === epNum);
        });
        srcOut.replaceChildren(h('p', { class: 'muted', text: T('a.loading') }));
        try {
          const qs = new URLSearchParams({ season: String(curSeason), allow_pack: allowPackChk.checked ? '1' : '0' });
          if (epNum != null) qs.set('episode', String(epNum));
          const res = await api(`/api/tmdb/tv/${m.id}/sources?${qs.toString()}`);
          renderReleaseList(srcOut, res.results || [], m, {
            season: curSeason,
            episode: epNum,
            allowBatch: epNum == null,
          });
        } catch (e) {
          srcOut.replaceChildren(h('div', { class: 'empty glass' }, h('p', { text: e.message })));
        }
      };

      const loadSeason = async (snum) => {
        curSeason = snum;
        selectedEp = null;
        seasonBtns.querySelectorAll('.cinema-pill').forEach((b) => {
          b.classList.toggle('active', Number(b.dataset.season) === snum);
        });
        epGrid.replaceChildren(h('p', { class: 'muted', text: T('a.loading') }));
        try {
          const sres = await api(`/api/tmdb/tv/${m.id}/season/${snum}`);
          const sdata = sres.season || { episodes: [] };
          const sfiles = sres.files || [];
          const fileByEp = new Map(sfiles.filter((f) => f.episode != null).map((f) => [f.episode, f]));

          epGrid.replaceChildren(...(sdata.episodes || []).map((ep) => {
            const lf = fileByEp.get(ep.episode_number);
            const card = h('div', { class: `cinema-ep ${lf ? 'have' : ''}`, 'data-ep': String(ep.episode_number) },
              h('div', { class: 'cinema-ep-top' },
                h('div', { class: 'cinema-ep-thumb' },
                  ep.still ? H().fadeImg({ src: ep.still, alt: ep.name, loading: 'lazy' }) : h('span', { text: `E${String(ep.episode_number).padStart(2, '0')}` })),
                h('div', { class: 'cinema-ep-info' },
                  h('div', { class: 'cinema-ep-num', text: `S${String(snum).padStart(2, '0')}E${String(ep.episode_number).padStart(2, '0')}` }),
                  h('div', { class: 'cinema-ep-name', text: ep.name, title: ep.name }),
                  ep.overview ? h('div', { class: 'cinema-ep-ov', text: ep.overview }) : null)),
              h('div', { class: 'cinema-ep-acts' },
                lf ? h('button', { class: 'btn primary', type: 'button', text: T('movies.watch_now'), onclick: () => H().openPlayer(lf.id) }) : null,
                h('button', { class: 'btn ghost', type: 'button', text: T('movies.find_ep'), onclick: () => loadSources(ep.episode_number) }),
                h('button', { class: 'btn ghost', type: 'button', text: T('movies.link_short'), onclick: () => openLinkModal(m, { season: snum, episode: ep.episode_number }, () => loadSeason(snum)) })));
            return card;
          }));
        } catch (e) {
          epGrid.replaceChildren(h('div', { class: 'empty glass' }, h('p', { text: e.message })));
        }
      };

      seasons.forEach((s) => {
        seasonBtns.appendChild(h('button', {
          class: `cinema-pill ${s.season_number === curSeason ? 'active' : ''}`,
          type: 'button',
          'data-season': String(s.season_number),
          text: s.name || `T${s.season_number}`,
          onclick: () => loadSeason(s.season_number),
        }));
      });

      const packBtn = h('button', {
        class: 'btn primary',
        type: 'button',
        text: T('movies.search_season_pack'),
        onclick: () => loadSources(null),
      });

      bodySlot.appendChild(h('h2', { text: T('movies.episodes_title') }));
      bodySlot.appendChild(seasonBtns);
      bodySlot.appendChild(epGrid);
      bodySlot.appendChild(h('h2', { text: T('movies.sources_title') },
        h('label', { class: 'src-pill-chk' }, allowPackChk, h('span', { text: T('movies.allow_pack') })),
        packBtn));
      bodySlot.appendChild(srcOut);

      await loadSeason(curSeason);
    }

    put(view, hero, bodySlot);
  }

  async function viewCinemaLibrary(view) {
    const { signal } = H().viewScope;
    H().setBackdrop(null, 'cinema');
    const data = await api('/api/tmdb/library', { signal });
    if (!view.isConnected || signal.aborted) return;
    const entries = data.entries || [];
    const unlinked = data.unlinked_files || [];

    const grid = entries.length
      ? h('div', { class: 'cinema-grid' }, ...entries.map((e) => posterCard(e.media)))
      : h('div', { class: 'empty glass' },
        h('p', { text: T('movies.library_empty') }),
        h('a', { class: 'btn primary', href: '#/movies', text: T('movies.nav_explore') }));

    let unlinkedSection = null;
    if (unlinked.length) {
      unlinkedSection = h('div', { class: 'panel glass' },
        h('h3', { text: T('movies.unlinked_files_title') }),
        h('p', { class: 'muted', text: T('movies.unlinked_files_desc') }),
        h('div', { class: 'cinema-link-list' }, ...unlinked.slice(0, 40).map((f) => h('div', { class: 'cinema-link-row' },
          h('span', { text: f.name, title: f.name }),
          h('button', { class: 'btn ghost', type: 'button', text: T('movies.watch_now'), onclick: () => H().openPlayer(f.id) })))));
      unlinkedSection.style.marginTop = '24px';
    }

    put(view, h('h2', { text: T('movies.library_title') }), grid, unlinkedSection);
  }

  async function viewMovies(view, arg1, arg2, queryParams) {
    if (arg1 === 'library') return viewCinemaLibrary(view);
    if (arg1 === 'addons') {
      const qs = queryParams && queryParams.toString() ? `?${queryParams.toString()}` : '';
      try { history.replaceState(history.state, '', `#/movies/plugins${qs}`); } catch { location.hash = `#/movies/plugins${qs}`; }
      if (window.AiyoriPlugins) return window.AiyoriPlugins.view(view, { mode: 'cinema', queryParams });
    }
    if (arg1 === 'plugins' && window.AiyoriPlugins) return window.AiyoriPlugins.view(view, { mode: 'cinema', queryParams });
    if (arg1 === 'discover') return window.AiyoriCinema.discover(view, queryParams);
    const id = decodeURIComponent(arg2 || '');
    // id numérico = título antigo do TMDB; os demais (tt…) vêm dos addons
    if ((arg1 === 'movie' || arg1 === 'tv') && /^\d+$/.test(id)) return viewCinemaDetail(view, arg1, id);
    if (['movie', 'tv', 'series'].includes(arg1) && id) {
      return window.AiyoriCinema.detail(view, arg1 === 'movie' ? 'movie' : 'series', id);
    }
    return window.AiyoriCinema.home(view, queryParams || new URLSearchParams());
  }

  window.AiyoriMovies = {
    viewMovies,
    viewDetail: viewCinemaDetail,
    ui: { posterCard, openLinkModal, renderReleaseList, fmtBytes, iconPlay: ICO_PLAY, iconDownload: ICO_DOWNLOAD, iconSearch: ICO_SEARCH },
  };
})();
