/* Aiyori Hub — modal de escolha manual de release (só Animes), com filtros e selos de áudio. */
(() => {
  'use strict';

  const T = (key, params) => window.t(key, params);
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const ICONS = {
    close: ['M6 6l12 12', 'M18 6L6 18'],
    play: ['M7 5l12 7-12 7V5z'],
    download: ['M12 4v10', 'M7 10l5 5 5-5', 'M5 19h14'],
    alert: ['M12 9v4', 'M12 17h.01', 'M10.3 3.9 2.4 18a2 2 0 0 0 1.7 3h15.8a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z'],
  };
  const AUDIO_FILTERS = [
    ['any', 'rp.filter_all'],
    ['ja', 'rp.filter_ja'],
    ['dual', 'rp.filter_dual'],
    ['en', 'rp.filter_en'],
    ['pt-br', 'rp.filter_ptbr'],
  ];

  let active = null;   // { backdrop, onKey, req }

  function icon(name, size = 15) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    for (const d of (ICONS[name] || [])) {
      const p = document.createElementNS(SVG_NS, 'path');
      p.setAttribute('d', d);
      svg.append(p);
    }
    return svg;
  }

  function badgeClass(badge) {
    const b = String(badge || 'JP').toLowerCase();
    if (b.includes('pt')) return 'audio-pt';
    if (b.includes('dual')) return 'audio-dual';
    if (b.includes('en')) return 'audio-en';
    return 'audio-ja';
  }

  function fmtSizeLocal(bytes) {
    if (!bytes) return '';
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    let n = Number(bytes);
    let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${u[i]}`;
  }

  function close() {
    if (!active) return;
    const cur = active;
    active = null;
    cur.req = -1;
    document.removeEventListener('keydown', cur.onKey);
    window.removeEventListener('hashchange', close);
    cur.backdrop.remove();
    if (cur.opener && cur.opener.isConnected && typeof cur.opener.focus === 'function') {
      cur.opener.focus({ preventScroll: true });
    }
  }

  function open(opts) {
    const { media, episode, onPlay, onOpenSources } = opts || {};
    if (!media || episode == null) return;
    close();

    const { h, put, api, toast } = window.AiyoriHub;
    const cfg = (window.AiyoriPrefs && window.AiyoriPrefs.config && window.AiyoriPrefs.config()) || {};
    let audioPref = cfg.audio_preference || 'any';

    const listEl = h('div', { class: 'rp-list' });
    const bannerEl = h('div', { class: 'rp-banner', role: 'status', hidden: true });
    const pillBar = h('div', { class: 'rp-pills', role: 'tablist', 'aria-label': T('dl.audio_pref') });

    const closeBtn = h('button', { type: 'button', class: 'btn ghost icon-btn', 'aria-label': T('common.close'), onclick: close }, icon('close', 16));
    const titleEl = h('h3', { class: 'rp-title', text: T('rp.title', { n: episode }) });
    const head = h('div', { class: 'rp-head' }, titleEl, closeBtn);

    const footer = onOpenSources
      ? h('div', { class: 'rp-foot' },
        h('button', { type: 'button', class: 'btn ghost small', text: T('rp.open_all_sources'),
          onclick: () => { close(); onOpenSources(episode); } }))
      : null;

    const modal = h('div', { class: 'rp-modal glass', role: 'dialog', 'aria-modal': 'true', 'aria-label': T('rp.title', { n: episode }) },
      head, pillBar, bannerEl, listEl, footer);
    const backdrop = h('div', { class: 'rp-backdrop' }, modal);
    backdrop.addEventListener('click', (e) => { if (e.target === backdrop) close(); });

    const onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); close(); } };
    const state = { backdrop, onKey, req: 0, opener: document.activeElement };
    active = state;
    document.addEventListener('keydown', onKey);
    window.addEventListener('hashchange', close);
    document.body.append(backdrop);

    function renderPills() {
      put(pillBar, AUDIO_FILTERS.map(([code, key]) => h('button', {
        type: 'button',
        class: `rp-pill${audioPref === code ? ' on' : ''}`,
        role: 'tab',
        'aria-selected': String(audioPref === code),
        'data-audio': code,
        text: T(key),
        onclick: () => {
          if (audioPref === code) return;
          audioPref = code;
          renderPills();
          load();
        },
      })));
    }

    function audioBadge(badge) {
      const lbl = badge || 'JP';
      return h('span', { class: `tbadge audio ${badgeClass(lbl)}`, text: lbl });
    }

    function resBadge(res) {
      if (!res) return null;
      const cls = res.includes('2160') || res.toLowerCase().includes('4k') ? 'uhd' : (res.includes('1080') ? 'fhd' : 'hd');
      return h('span', { class: `tbadge res ${cls}`, text: res });
    }

    function providerRow(r) {
      const seeds = r.seeders ?? 0;
      const seedCls = seeds >= 20 ? 'hi' : (seeds > 0 ? 'mid' : 'zero');
      const provs = (r.extra && r.extra.providers) || [r.source || r.provider];
      const watchBtn = h('button', {
        type: 'button',
        class: 'btn primary small',
        onclick: () => {
          close();
          window.AiyoriWatch.start(media.id, episode, {
            audio: audioPref,
            release: r,
            onChoose: onOpenSources || (() => {}),
            onPlay: onPlay || (() => {}),
          });
        },
      }, icon('play', 13), h('span', { text: T('rp.watch') }));
      const dlBtn = h('button', {
        type: 'button',
        class: 'btn ghost small',
        onclick: async (e) => {
          const b = e.currentTarget;
          b.disabled = true;
          try {
            await api('/api/downloads', {
              method: 'POST',
              body: { uri: r.uri, provider: r.provider, title: r.title, media_id: media.id, episode, mode: 'auto' },
            });
            if (toast) toast(T('dl.started'), 'ok');
          } catch (err) {
            if (toast) toast(err.message, 'bad');
            b.disabled = false;
          }
        },
      }, icon('download', 13), h('span', { text: T('rp.download') }));

      return h('div', { class: 'rp-item' },
        h('div', { class: 'rp-item-main' },
          h('div', { class: 'rp-item-title' },
            r.group ? h('span', { class: 'src-grp', text: r.group }) : null,
            h('span', { class: 'rp-name', text: r.clean_title || r.title })),
          h('div', { class: 'rp-item-raw muted', text: r.title }),
          h('div', { class: 'rp-badges' },
            audioBadge(r.audio_badge),
            resBadge(r.resolution),
            r.is_batch ? h('span', { class: 'tbadge pack', text: 'Pack' }) : null,
            r.size ? h('span', { class: 'src-stat', text: fmtSizeLocal(r.size) }) : null,
            h('span', { class: `src-seeds ${seedCls}`, text: T('rp.seeds', { n: seeds }) }),
            h('span', { class: 'src-prov-lbl', text: provs.filter(Boolean).join(' · ') }))),
        h('div', { class: 'rp-acts' }, watchBtn, dlBtn));
    }

    function addonRow(s) {
      const watchBtn = h('button', {
        type: 'button',
        class: 'btn primary small',
        onclick: () => {
          close();
          if (window.AiyoriCinema && window.AiyoriCinema.watch) window.AiyoriCinema.watch(s.token);
        },
      }, icon('play', 13), h('span', { text: T('rp.watch') }));
      const dlBtn = h('button', {
        type: 'button',
        class: 'btn ghost small',
        onclick: async (e) => {
          const b = e.currentTarget;
          b.disabled = true;
          try {
            await api('/api/cinema/download', { method: 'POST', body: { token: s.token } });
            if (toast) toast(T('dl.started'), 'ok');
          } catch (err) {
            if (toast) toast(err.message, 'bad');
            b.disabled = false;
          }
        },
      }, icon('download', 13), h('span', { text: T('rp.download') }));
      return h('div', { class: 'rp-item' },
        h('div', { class: 'rp-item-main' },
          h('div', { class: 'rp-item-title' },
            h('span', { class: 'tbadge', text: 'Addon' }),
            h('span', { class: 'rp-name', text: s.name || s.addon })),
          h('div', { class: 'rp-item-raw muted', text: s.filename || s.title }),
          h('div', { class: 'rp-badges' },
            audioBadge(s.audio_badge),
            s.size ? h('span', { class: 'src-stat', text: fmtSizeLocal(s.size) }) : null,
            h('span', { class: 'src-prov-lbl', text: s.addon }))),
        h('div', { class: 'rp-acts' }, watchBtn, dlBtn));
    }

    async function load() {
      const reqId = ++state.req;
      bannerEl.hidden = true;
      put(listEl, h('div', { class: 'loading' }, h('span', { class: 'spin' }), T('rp.loading')));
      try {
        const params = new URLSearchParams({ episode: String(episode), audio: audioPref });
        const data = await api(`/api/media/${encodeURIComponent(media.id)}/sources?${params}`);
        if (active !== state || reqId !== state.req) return;

        if (data.audio_fallback) {
          put(bannerEl, icon('alert', 15), h('span', { text: T('rp.fallback_banner') }));
          bannerEl.hidden = false;
        }
        const results = (data.results || []).slice(0, 40);
        const addonStreams = (data.addons || []).flatMap((g) => g.streams || []).slice(0, 20);
        const nodes = [];
        results.forEach((r) => nodes.push(providerRow(r)));
        if (addonStreams.length) {
          nodes.push(h('div', { class: 'rp-subhead', text: T('rp.addons_heading') }));
          addonStreams.forEach((s) => nodes.push(addonRow(s)));
        }
        if (!nodes.length) {
          put(listEl, h('div', { class: 'rp-empty muted', text: T('rp.empty') }));
        } else {
          put(listEl, nodes);
        }
      } catch (err) {
        if (active !== state || reqId !== state.req) return;
        put(listEl, h('div', { class: 'rp-empty muted', text: err.message }));
      }
    }

    renderPills();
    load();
    closeBtn.focus({ preventScroll: true });
  }

  window.AiyoriReleasePicker = { open, close };
})();
