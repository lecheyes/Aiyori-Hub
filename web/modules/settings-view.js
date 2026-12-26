/* Aiyori Hub — Configurações, painéis compartilhados (Animes/Cinema), backup, espaço em disco e diagnóstico. */
'use strict';

(() => {
  const T = (key, params) => window.t(key, params);
  const SET_TAB_LS = 'aiyori-hub-settab';
  const isHexColor = (v) => /^#[0-9a-fA-F]{6}$/.test(v || '');

  const MANUAL_RELEASES_URL = 'https://github.com/lecheyes/Aiyori-Hub/releases/latest';
  const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '[::1]', '::1', 'tauri.localhost']);

  function isLoopbackHost(loc) {
    if (!loc) return false;
    if (loc.protocol === 'tauri:') return true;
    return LOOPBACK_HOSTS.has(String(loc.hostname || '').toLowerCase());
  }

  function getTauriInvoke(win = window) {
    if (!win) return null;
    if (win.__TAURI__ && win.__TAURI__.core && typeof win.__TAURI__.core.invoke === 'function') {
      return win.__TAURI__.core.invoke;
    }
    if (win.__TAURI_INTERNALS__ && typeof win.__TAURI_INTERNALS__.invoke === 'function') {
      return win.__TAURI_INTERNALS__.invoke;
    }
    return null;
  }

  function isTauriDesktop(win = window) {
    return Boolean(getTauriInvoke(win) && isLoopbackHost(win && win.location));
  }

  async function listenTauriEvent(eventName, handler, win = window) {
    if (win && win.__TAURI__ && win.__TAURI__.event && typeof win.__TAURI__.event.listen === 'function') {
      return win.__TAURI__.event.listen(eventName, handler);
    }
    const internals = win && win.__TAURI_INTERNALS__;
    if (!internals || typeof internals.invoke !== 'function' || typeof internals.transformCallback !== 'function') {
      return () => {};
    }
    const cbId = internals.transformCallback(handler);
    const eventId = await internals.invoke('plugin:event|listen', {
      event: eventName,
      target: { kind: 'Any' },
      handler: cbId,
    });
    return async () => {
      try {
        await internals.invoke('plugin:event|unlisten', { event: eventName, eventId });
      } finally {
        if (typeof internals.unregisterCallback === 'function') internals.unregisterCallback(cbId);
      }
    };
  }

  async function mountUpdateControl(updSlot, { fetchApi = api, win = window, linkFn = extLink } = {}) {
    const tauriMode = isTauriDesktop(win);
    const invoke = tauriMode ? getTauriInvoke(win) : null;
    const [ghInfo, tauriInfo] = await Promise.all([
      fetchApi('/api/update/check').catch(() => null),
      invoke ? invoke('check_app_update').catch(() => null) : Promise.resolve(null),
    ]);

    if (tauriMode && tauriInfo && tauriInfo.available && tauriInfo.version) {
      const ver = String(tauriInfo.version).replace(/^v/, '');
      const manualUrl = (ghInfo && ghInfo.url) || tauriInfo.url || MANUAL_RELEASES_URL;
      const btn = h('button', {
        type: 'button',
        class: 'upd-badge upd-btn',
        id: 'upd-auto-btn',
        text: T('upd.action', { v: ver }),
      });
      const barFill = h('div', { class: 'upd-progress-fill' });
      const bar = h('div', { class: 'upd-progress', id: 'upd-progress', hidden: true }, barFill);
      const errRow = h('div', { class: 'upd-err-row', id: 'upd-err-row', role: 'alert', hidden: true });
      let busy = false;

      btn.addEventListener('click', async () => {
        if (busy) return;
        busy = true;
        btn.disabled = true;
        btn.setAttribute('aria-busy', 'true');
        btn.textContent = T('upd.downloading_init');
        bar.hidden = false;
        barFill.style.width = '0%';
        errRow.hidden = true;
        put(errRow);

        let unlisten = () => {};
        try {
          unlisten = await listenTauriEvent('aiyori-update-progress', (ev) => {
            const payload = (ev && ev.payload) ? ev.payload : ev;
            if (!payload || typeof payload !== 'object') return;
            if (payload.stage === 'downloading') {
              if (typeof payload.percent === 'number' && Number.isFinite(payload.percent)) {
                const p = Math.max(0, Math.min(100, Math.round(payload.percent)));
                btn.textContent = T('upd.downloading', { p });
                barFill.style.width = `${p}%`;
              } else {
                btn.textContent = T('upd.downloading_init');
              }
            } else if (payload.stage === 'verifying') {
              btn.textContent = T('upd.verifying');
              barFill.style.width = '100%';
            } else if (payload.stage === 'installing') {
              btn.textContent = T('upd.installing');
              barFill.style.width = '100%';
            }
          }, win).catch(() => () => {});

          await invoke('install_app_update');
        } catch (err) {
          busy = false;
          btn.disabled = false;
          btn.removeAttribute('aria-busy');
          btn.textContent = T('upd.action', { v: ver });
          bar.hidden = true;
          barFill.style.width = '0%';
          const msg = (err && typeof err === 'object' && err.message) ? err.message : String(err || '');
          const manualNode = typeof linkFn === 'function'
            ? linkFn(manualUrl, T('upd.manual_link'), 'upd-manual-link')
            : h('a', { href: manualUrl, target: '_blank', rel: 'noopener noreferrer', class: 'upd-manual-link', text: T('upd.manual_link') });
          put(errRow, h('span', { text: T('upd.error', { msg }) }), manualNode);
          errRow.hidden = false;
        } finally {
          try { await unlisten(); } catch { /* ignora falha ao remover listener */ }
        }
      });

      put(updSlot, btn, bar, errRow);
      return;
    }

    if (ghInfo && ghInfo.available && typeof linkFn === 'function') {
      put(updSlot, linkFn(ghInfo.url, `${T('upd.available', { v: ghInfo.latest })} · ${T('upd.get')}`, 'upd-badge'));
    }
  }

  const diagSvgIcon = () => {
    const s = svgIcon([
      ['path', { d: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z' }],
      ['polyline', { points: '14 2 14 8 20 8' }],
      ['path', { d: 'M12 11v6m0 0-3-3m3 3 3-3' }],
    ]);
    s.setAttribute('class', 'ico-svg');
    return s;
  };

  async function viewSettings(view, queryParams = new URLSearchParams()) {
    setBackdrop(null);
    const [cfg, st] = await Promise.all([api('/api/config'), api('/api/status')]);
    const paths = h('textarea', { rows: '4', placeholder: 'D:\\Animes\nE:\\Séries' });
    paths.value = cfg.library.paths.join('\n');
    const user = h('input', { type: 'text', value: cfg.anilist.username || '', placeholder: T('set.anilist_user_ph') });
    const tmdbKey = h('input', { id: 'cfg-tmdb-key', name: 'aiyori-tmdb-key', type: 'password', autocomplete: 'new-password',
      'data-lpignore': 'true', 'data-1p-ignore': 'true', spellcheck: 'false',
      placeholder: (cfg.tmdb && cfg.tmdb.has_api_key) ? T('set.key_saved') : T('set.tmdb_key_ph') });
    const tmdbClear = h('input', { id: 'cfg-tmdb-clear', type: 'checkbox' });
    const tmdbClearRow = h('label', { class: 'inline' }, tmdbClear, h('span', { text: T('set.clear_key') }));
    tmdbClearRow.hidden = !(cfg.tmdb && cfg.tmdb.has_api_key);
    const tmdbTestOut = h('p', { class: 'test-result', id: 'cfg-tmdb-result', 'aria-live': 'polite' });
    const tmdbTestBtn = h('button', { class: 'btn', type: 'button', id: 'cfg-tmdb-test', text: T('set.tmdb_test') });
    tmdbTestBtn.addEventListener('click', async () => {
      tmdbTestBtn.disabled = true;
      tmdbTestOut.className = 'test-result';
      tmdbTestOut.textContent = T('set.testing');
      try {
        const r = await api('/api/tmdb/test', { method: 'POST', body: { api_key: tmdbKey.value.trim() } });
        tmdbTestOut.className = `test-result ${r.ok ? '' : 'bad'}`;
        tmdbTestOut.textContent = r.ok ? `✓ TMDB OK (${r.latency_ms} ms)` : `✗ ${r.error}`;
      } catch (err) {
        tmdbTestOut.className = 'test-result bad';
        tmdbTestOut.textContent = err.message;
      } finally { tmdbTestBtn.disabled = false; }
    });
    const options = (pairs) => pairs.map(([k, v]) => h('option', { value: k, text: v }));
    const target = h('select', { id: 'cfg-target' }, options(Object.entries(LANGS)));
    target.value = cfg.translation.target;
    const ai = engineSettings(cfg, st, () => save());
    const dl = downloadsSettings(cfg, st);
    const video = videoSettings(cfg);
    const subs = subtitleSettings(cfg);
    const tts = ttsSettings(cfg);
    const extPl = extPlayerSettings(cfg);
    const discord = discordSettings(cfg);
    const dynCover = h('input', { id: 'cfg-dyn-cover', type: 'checkbox' });
    dynCover.checked = !cfg.appearance || cfg.appearance.dynamic_cover_accent !== false;
    let selectedTheme = (cfg.appearance && cfg.appearance.theme) || 'aiyori';
    let selectedAccent = (cfg.appearance && cfg.appearance.accent) || 'sapphire';
    const themeBtns = [
      ['aiyori', 'theme.aiyori', 'theme.aiyori_d'],
      ['dark', 'theme.dark', 'theme.dark_d'],
      ['light', 'theme.light', 'theme.light_d'],
    ].map(([id, keyName, descKey]) =>
      h('button', { type: 'button', class: 'theme-pill', role: 'radio', id: `cfg-theme-${id}`,
        'aria-checked': String(selectedTheme === id),
        onclick: async () => {
          selectedTheme = id;
          themeBtns.forEach((btn, i) => btn.setAttribute('aria-checked', String(['aiyori', 'dark', 'light'][i] === id)));
          if (window.AiyoriPrefs) await window.AiyoriPrefs.set({ theme: id });
        } },
      h('span', { class: `theme-swatch ${id}`, 'aria-hidden': 'true' }),
      h('span', { class: 'theme-pill-txt' },
        h('b', { text: T(keyName) }),
        h('small', { class: 'muted', text: T(descKey) }))));
    const accentKeys = window.AiyoriPrefs ? Object.keys(window.AiyoriPrefs.ACCENTS) : ['sapphire', 'violet', 'emerald', 'rose', 'amber'];
    const custom = accentCustomPicker(selectedAccent, (hex) => pickAccent(hex));
    const markAccent = (id) => {
      accentBtns.forEach((btn, i) => btn.setAttribute('aria-checked', String(accentKeys[i] === id)));
      custom.setChecked(isHexColor(id));
    };
    async function pickAccent(id) {
      selectedAccent = id;
      markAccent(id);
      if (window.AiyoriPrefs) await window.AiyoriPrefs.set({ accent: id });
    }
    const accentBtns = accentKeys.map((id) =>
      h('button', { type: 'button', class: 'accent-pill', role: 'radio', id: `cfg-accent-${id}`,
        'aria-checked': String(selectedAccent === id), onclick: () => pickAccent(id) },
      h('span', { class: `accent-swatch ${id}`, 'aria-hidden': 'true' }),
      h('span', { text: T(`accent.${id}`) })));

    const save = async () => {
      try {
        const next = await api('/api/config', { method: 'POST', body: {
          library: { paths: paths.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean) },
          anilist: { username: user.value.trim() },
          translation: { target: target.value },
          audio_preference: dl.audioPref(),
          downloads: dl.value(),
          ...video.value(),
          subtitles: subs.value(),
          tts: tts.value(),
          ...extPl.value(),
          discord_rpc: discord.value(),
          appearance: { accent: selectedAccent, theme: selectedTheme, dynamic_cover_accent: dynCover.checked },
          tmdb: { api_key: tmdbKey.value.trim(), clear_api_key: tmdbClear.checked },
          llm: ai.value() } });
        Object.assign(cfg, next);
        tmdbKey.value = '';
        tmdbClear.checked = false;
        tmdbKey.placeholder = (next.tmdb && next.tmdb.has_api_key) ? T('set.key_saved') : T('set.tmdb_key_ph');
        tmdbClearRow.hidden = !(next.tmdb && next.tmdb.has_api_key);
        ai.sync();
        toast(T('set.saved'), 'ok');
        video.refresh();
        subs.sync();
        tts.sync();
        discord.sync();
        if (window.AiyoriPrefs) await window.AiyoriPrefs.load(true);
        ai.showState(await window.refreshStatus());
        return true;
      } catch (e) { toast(e.message, 'bad'); return false; }
    };

    const appearancePanel = h('div', { class: 'panel glass', id: 'appearance-panel' }, h('h3', { text: T('set.appearance_keys') }),
      h('div', { class: 'field' }, h('label', { text: T('theme.label') }),
        h('div', { class: 'theme-pills', role: 'radiogroup', 'aria-label': T('theme.label') }, themeBtns)),
      h('div', { class: 'field' }, h('label', { text: T('ob.accent') }),
        h('div', { class: 'accent-pills', role: 'radiogroup', 'aria-label': T('ob.accent') }, accentBtns, custom.el)),
      h('label', { class: 'inline' }, dynCover, h('span', { text: T('set.dyn_cover') })),
      h('div', { class: 'inline' },
        h('button', { class: 'btn', type: 'button', id: 'cfg-shortcuts', text: T('sc.open_btn'),
          onclick: () => { if (window.AiyoriShortcuts) window.AiyoriShortcuts.openModal(); } })));

    const field = (label, control, help) => h('div', { class: 'field' }, h('label', { text: label }), control, help ? h('small', { text: help }) : null);
    const panel = (title, ...kids) => h('div', { class: 'panel glass' }, h('h3', { text: title }), ...kids);
    const prewarm = h('input', { id: 'cfg-prewarm-next', type: 'checkbox' });
    prewarm.checked = (cfg.is_local ? cfg.player : window.AiyoriPrefs.get()).prewarm_next !== false;
    prewarm.addEventListener('change', () => window.AiyoriPrefs.set({ prewarm_next: prewarm.checked }));
    const autoSkip = h('input', { id: 'cfg-auto-skip', type: 'checkbox' });
    autoSkip.checked = (cfg.is_local ? cfg.player : window.AiyoriPrefs.get()).skip_mode === 'auto';
    autoSkip.addEventListener('change', () => window.AiyoriPrefs.set({ skip_mode: autoSkip.checked ? 'auto' : 'button' }));
    const spoilers = h('input', { id: 'cfg-hide-spoilers', type: 'checkbox' });
    spoilers.checked = !!(cfg.is_local ? cfg.player : window.AiyoriPrefs.get()).hide_episode_spoilers;
    spoilers.addEventListener('change', () => window.AiyoriPrefs.set({ hide_episode_spoilers: spoilers.checked }));
    const tabs = settingsTabs([
      ['appearance', 'set.tab.appearance', [uiLanguagePanel(), appearancePanel,
        cfg.is_local ? panel(T('set.welcome'), h('p', { class: 'muted', text: T('set.welcome_d') }),
          h('button', { class: 'btn', type: 'button', id: 'cfg-onboarding', text: T('set.redo'), onclick: () => window.AiyoriOnboarding.open() })) : null]],
      ['player', 'set.tab.player', [
        panel(T('set.playback'), h('label', { class: 'inline' }, prewarm, h('span', { text: T('set.prewarm_next') })),
          h('small', { class: 'muted', text: T('set.prewarm_next_d') }),
          h('label', { class: 'inline' }, autoSkip, h('span', { text: T('set.auto_skip') })),
          h('small', { class: 'muted', text: T('set.auto_skip_d') }),
          h('label', { class: 'inline' }, spoilers, h('span', { text: T('set.hide_spoilers') })),
          h('small', { class: 'muted', text: T('set.hide_spoilers_d') })), extPl.el, tts.el,
        panel(T('set.study'), field(T('set.translate_to'), target, T('set.translate_to_help'))), subs.el]],
      ['engine', 'set.tab.engine', [ai.el]],
      ['library', 'set.tab.library', [panel(T('set.library'), field(T('set.paths'), paths, T('set.paths_help'))),
        anilistSyncPanel(user, cfg.is_local),
        panel(T('set.tmdb_title'), field(T('set.tmdb_key'), tmdbKey, T('set.tmdb_help')), tmdbClearRow,
          h('div', { class: 'inline' }, tmdbTestBtn), tmdbTestOut),
        h('div', { class: 'panel glass', id: 'set-plugins-panel' },
          h('h3', { text: T('plg.settings_title') }),
          h('p', { class: 'muted', text: T('plg.settings_desc') }),
          h('div', { class: 'inline' },
            h('a', { class: 'btn primary', id: 'set-open-plugins', href: '#/plugins', text: T('plg.settings_cta') }))),
        dl.el, mobileSettings(cfg)]],
      ['data', 'set.tab.data', [discord.el, video.el, cfg.is_local ? dataPanel(st.version) : null]],
    ], queryParams.get('tab'));
    const wnBtn = h('button', {
      class: 'btn ghost sm',
      type: 'button',
      id: 'set-whats-new',
      text: T('wn.open_btn'),
      onclick: () => { if (window.AiyoriWhatsNew) window.AiyoriWhatsNew.open(st.version); },
    });
    put(view,
      h('h2', { text: T('set.title') }),
      tabs,
      h('div', { class: 'inline settings-save' },
        cfg.is_local ? h('button', { class: 'btn primary', type: 'button', onclick: save, text: T('set.save') }) : null,
        cfg.is_local ? h('button', { class: 'btn ghost', type: 'button', onclick: async () => { if (await save()) scan(); }, text: T('set.save_scan') }) : null,
        h('span', { class: 'muted', text: cfg.is_local ? `Aiyori Hub v${st.version}` : T('cset.local_only') }),
        wnBtn));
  }

  /** Painel opcional de sincronização bidirecional AniList (OAuth Implicit/PIN, sem client_secret). */
  function anilistSyncPanel(publicUserInput, isLocal) {
    const root = h('div', { class: 'panel glass anilist-sync-box', id: 'anilist-sync-panel' });
    const body = h('div', { class: 'anilist-sync-body' });
    const feedback = h('p', { class: 'test-result', id: 'al-feedback', 'aria-live': 'polite' });
    const fallbackBox = h('details', { class: 'anilist-fallback' },
      h('summary', { class: 'muted', text: T('al.public_fallback') }),
      h('div', { class: 'field' }, h('label', { text: T('set.anilist_user') }), publicUserInput));
    put(root, h('h3', { text: T('al.title') }), h('p', { class: 'muted', text: T('al.desc') }), body, feedback, fallbackBox);

    const openAuth = (cid) => {
      const clean = String(cid || '').trim();
      const url = /^\d{1,12}$/.test(clean)
        ? `https://anilist.co/api/v2/oauth/authorize?client_id=${encodeURIComponent(clean)}&response_type=token`
        : 'https://anilist.co/settings/developer';
      if (window.AiyoriHub && window.AiyoriHub.openExternalUrl) window.AiyoriHub.openExternalUrl(url);
      else window.open(url, '_blank', 'noopener,noreferrer');
    };

    const setMsg = (msg, isBad = false) => {
      feedback.className = `test-result${isBad ? ' bad' : ''}`;
      feedback.textContent = msg || '';
    };

    const renderState = (st) => {
      if (!isLocal) {
        put(body, h('p', { class: 'muted', text: T('al.local_only') }));
        return;
      }
      if (!st || !st.connected) {
        const cid = h('input', { id: 'al-client-id', type: 'text', inputmode: 'numeric',
          value: (st && st.client_id) || '', placeholder: T('al.client_id_ph') });
        const authBtn = h('button', { class: 'btn', type: 'button', id: 'al-open-auth',
          text: cid.value.trim() ? T('al.open_auth') : T('al.open_dev') });
        cid.addEventListener('input', () => {
          authBtn.textContent = /^\d{1,12}$/.test(cid.value.trim()) ? T('al.open_auth') : T('al.open_dev');
        });
        authBtn.addEventListener('click', () => openAuth(cid.value));

        const tok = h('input', { id: 'al-token', name: 'aiyori-anilist-token', type: 'password',
          autocomplete: 'new-password', 'data-lpignore': 'true', 'data-1p-ignore': 'true',
          spellcheck: 'false', placeholder: T('al.token_ph') });
        const connectBtn = h('button', { class: 'btn primary', type: 'button', id: 'al-connect', text: T('al.connect') });
        connectBtn.addEventListener('click', async () => {
          const val = tok.value.trim();
          if (!val) { setMsg(T('al.token_ph'), true); return; }
          connectBtn.disabled = true;
          connectBtn.textContent = T('al.connecting');
          setMsg('');
          try {
            const next = await api('/api/anilist/connect', { method: 'POST', body: { token: val, client_id: cid.value.trim() } });
            tok.value = '';
            renderState(next);
            setMsg(T('al.connected_as', { name: (next.user && next.user.name) || '' }), false);
          } catch (err) {
            setMsg(err.message, true);
          } finally {
            connectBtn.disabled = false;
            connectBtn.textContent = T('al.connect');
          }
        });

        put(body,
          h('div', { class: 'field' }, h('label', { text: T('al.client_id') }),
            h('div', { class: 'al-input-row' }, cid, authBtn)),
          h('div', { class: 'field' }, h('label', { text: T('al.token_label') }),
            h('div', { class: 'al-input-row' }, tok, connectBtn)));
        return;
      }

      const user = st.user || {};
      const avatar = user.avatar_url
        ? h('img', { class: 'anilist-avatar', src: user.avatar_url, alt: '', loading: 'lazy', referrerpolicy: 'no-referrer' })
        : h('div', { class: 'anilist-avatar anilist-avatar-ph', text: (user.name || 'A').slice(0, 1).toUpperCase() });
      const meta = h('div', { class: 'anilist-meta' },
        h('span', { class: 'pill pill-soft', text: T('al.list_count', { n: st.list_count || 0 }) }),
        st.pending_count > 0
          ? h('span', { class: 'pill anilist-pending', id: 'al-pending-badge', text: T('al.pending_count', { n: st.pending_count }) })
          : null);
      const userRow = h('div', { class: 'anilist-user-row' },
        avatar,
        h('div', { class: 'anilist-user-txt' },
          h('b', { text: T('al.connected_as', { name: user.name || '' }) }),
          meta));

      const warnBox = st.token_expired
        ? (() => {
          const retok = h('input', { id: 'al-retoken', type: 'password', autocomplete: 'new-password',
            'data-lpignore': 'true', 'data-1p-ignore': 'true', spellcheck: 'false', placeholder: T('al.token_ph') });
          const rebtn = h('button', { class: 'btn primary', type: 'button', text: T('al.connect') });
          rebtn.addEventListener('click', async () => {
            if (!retok.value.trim()) return;
            rebtn.disabled = true;
            try {
              const next = await api('/api/anilist/connect', { method: 'POST', body: { token: retok.value.trim(), client_id: st.client_id || '' } });
              renderState(next);
              setMsg(T('al.connected_as', { name: (next.user && next.user.name) || '' }), false);
            } catch (err) { setMsg(err.message, true); }
            finally { rebtn.disabled = false; }
          });
          return h('div', { class: 'anilist-warn', id: 'al-expired-warn' },
            h('p', { text: T('al.token_expired') }),
            h('div', { class: 'inline' }, retok, rebtn));
        })()
        : null;

      const autoCb = h('input', { id: 'al-auto-sync', type: 'checkbox' });
      autoCb.checked = st.auto_sync !== false;
      autoCb.addEventListener('change', async () => {
        try {
          const next = await api('/api/anilist/settings', { method: 'POST', body: { auto_sync: autoCb.checked } });
          st.auto_sync = next.auto_sync;
        } catch (err) { autoCb.checked = !autoCb.checked; setMsg(err.message, true); }
      });

      const downCb = h('input', { id: 'al-allow-downgrade', type: 'checkbox' });
      downCb.checked = !!st.allow_downgrade;
      downCb.addEventListener('change', async () => {
        try {
          const next = await api('/api/anilist/settings', { method: 'POST', body: { allow_downgrade: downCb.checked } });
          st.allow_downgrade = next.allow_downgrade;
        } catch (err) { downCb.checked = !downCb.checked; setMsg(err.message, true); }
      });

      const syncBtn = h('button', { class: 'btn primary', type: 'button', id: 'al-sync-now', text: T('al.sync_now') });
      syncBtn.addEventListener('click', async () => {
        syncBtn.disabled = true;
        syncBtn.textContent = T('al.syncing');
        setMsg('');
        try {
          const r = await api('/api/anilist/sync', { method: 'POST' });
          renderState(r.status);
          setMsg(r.error ? r.error : T('al.sync_done', { pulled: r.pulled || 0, flushed: r.flushed || 0 }), !!r.error);
        } catch (err) {
          setMsg(err.message, true);
        } finally {
          syncBtn.disabled = false;
          syncBtn.textContent = T('al.sync_now');
        }
      });

      let disArmed = 0;
      const disBtn = h('button', { class: 'btn ghost', type: 'button', id: 'al-disconnect', text: T('al.disconnect') });
      disBtn.addEventListener('click', async () => {
        if (!disArmed) {
          disBtn.textContent = T('al.disconnect_confirm');
          disArmed = setTimeout(() => { disArmed = 0; disBtn.textContent = T('al.disconnect'); }, 6000);
          return;
        }
        clearTimeout(disArmed);
        disArmed = 0;
        disBtn.disabled = true;
        try {
          const next = await api('/api/anilist/disconnect', { method: 'POST', body: { clear_cache: false } });
          renderState(next);
          setMsg('');
        } catch (err) {
          disBtn.disabled = false;
          disBtn.textContent = T('al.disconnect');
          setMsg(err.message, true);
        }
      });

      put(body,
        userRow,
        warnBox,
        h('label', { class: 'inline' }, autoCb, h('span', { text: T('al.auto_sync') })),
        h('label', { class: 'inline' }, downCb, h('span', { text: T('al.allow_downgrade') })),
        h('div', { class: 'inline' }, syncBtn, disBtn));
    };

    renderState({ connected: false, client_id: '' });
    if (isLocal) {
      api('/api/anilist/status').then((st) => renderState(st)).catch(() => {});
    }
    return root;
  }

  /** Motor de IA (compartilhado por Animes e Cinema): campos, estado e teste. `save` grava antes de testar. */
  function engineSettings(cfg, st, save) {
    const provider = h('select', { id: 'cfg-provider' }, cfg.llm.providers.map((p) => h('option', {
      value: p.id,
      text: p.id === 'local' ? T('set.provider_local') : p.label,
    })));
    provider.value = cfg.llm.provider;
    const localUrl = h('input', { id: 'cfg-local-url', type: 'url', spellcheck: 'false', autocomplete: 'off',
      placeholder: T('set.local_url_ph') });
    const localUrlField = h('div', { class: 'field', id: 'cfg-local-url-field' },
      h('label', { for: 'cfg-local-url', text: T('set.local_url') }),
      localUrl,
      h('small', { text: T('set.local_url_help') }));
    const key = h('input', { id: 'cfg-key', name: 'aiyori-llm-key', type: 'password', autocomplete: 'new-password',
      'data-lpignore': 'true', 'data-1p-ignore': 'true', spellcheck: 'false' });
    const keyLabel = h('label', { for: 'cfg-key', text: T('set.api_key') });
    const keyHelp = h('small', { text: T('set.api_key_help') });
    const model = h('input', { id: 'cfg-model', type: 'text', spellcheck: 'false' });
    const modelLabel = h('label', { for: 'cfg-model', text: T('set.model') });
    const modelHelp = h('small', { text: T('set.local_model_help'), hidden: true });
    const modelList = h('datalist', { id: 'cfg-local-models-list' });
    const modelPick = h('select', { id: 'cfg-local-model-pick', hidden: true, 'aria-label': T('set.local_pick_model') });
    modelPick.addEventListener('change', () => {
      if (modelPick.value) model.value = modelPick.value;
    });
    const detectBtn = h('button', { class: 'btn ghost', type: 'button', id: 'cfg-local-detect', text: T('set.local_detect') });
    const detectOut = h('p', { class: 'test-result', id: 'cfg-local-detect-result', 'aria-live': 'polite' });
    const clearKey = h('input', { id: 'cfg-clear', type: 'checkbox' });
    const clearRow = h('label', { class: 'inline' }, clearKey, h('span', { text: T('set.clear_key') }));
    const sync = () => {
      const p = cfg.llm.providers.find((x) => x.id === provider.value) || cfg.llm.providers[0];
      const isLocal = provider.value === 'local';
      key.value = ''; clearKey.checked = false;
      localUrlField.hidden = !isLocal;
      detectBtn.hidden = !isLocal;
      if (isLocal) {
        localUrl.value = (cfg.llm && cfg.llm.local_ai_url) || (p && p.base_url) || 'http://127.0.0.1:11434/v1';
        keyLabel.textContent = T('set.local_api_key');
        key.placeholder = p.has_api_key ? T('set.key_saved') : T('set.local_key_opt');
        keyHelp.textContent = T('set.local_api_key_help');
        modelLabel.textContent = T('set.local_model');
        model.value = (cfg.llm && cfg.llm.local_ai_model) || p.model || '';
        model.placeholder = T('set.local_model_ph');
        modelHelp.hidden = false;
        model.setAttribute('list', 'cfg-local-models-list');
      } else {
        modelPick.hidden = true;
        detectOut.textContent = '';
        keyLabel.textContent = T('set.api_key');
        key.placeholder = p.has_api_key ? T('set.key_saved') : T('set.key_paste');
        keyHelp.textContent = T('set.api_key_help');
        modelLabel.textContent = T('set.model');
        model.value = p.model;
        model.placeholder = T('set.model_default', { name: p.default_model });
        modelHelp.hidden = true;
        model.removeAttribute('list');
      }
      clearRow.hidden = !p.has_api_key;
    };
    provider.addEventListener('change', sync);
    sync();

    detectBtn.addEventListener('click', async (e) => {
      e.preventDefault();
      detectBtn.disabled = true;
      detectOut.className = 'test-result';
      detectOut.textContent = T('set.local_detecting');
      try {
        const r = await api('/api/ai/local/models', {
          method: 'POST',
          body: { url: localUrl.value.trim(), api_key: key.value.trim(), clear_api_key: clearKey.checked },
        });
        const models = Array.isArray(r.models) ? r.models : [];
        put(modelList, models.map((m) => h('option', { value: m })));
        if (r.ok && models.length) {
          put(modelPick,
            h('option', { value: '', text: T('set.local_pick_model') }),
            models.map((m) => h('option', { value: m, text: m })));
          modelPick.hidden = false;
          if (!model.value.trim()) model.value = models[0];
          modelPick.value = models.includes(model.value.trim()) ? model.value.trim() : '';
          detectOut.className = 'test-result';
          detectOut.textContent = T('set.local_detect_ok', { n: models.length, ms: r.latency_ms != null ? r.latency_ms : 0 });
        } else {
          modelPick.hidden = true;
          detectOut.className = 'test-result bad';
          detectOut.textContent = r.ok ? T('set.local_detect_empty') : (r.error || T('set.local_detect_empty'));
        }
      } catch (err) {
        modelPick.hidden = true;
        detectOut.className = 'test-result bad';
        detectOut.textContent = err.message;
      } finally {
        detectBtn.disabled = false;
      }
    });

    const state = h('span', {});
    const stateRow = h('div', { class: 'status' }, h('span', { class: 'dot' }), state);
    const showState = (s) => {
      const v = engineView(s);
      stateRow.className = `status ${v.ok ? 'ok' : 'off'}`;
      state.textContent = `${v.label} — ${v.hint}`;
    };
    showState(st);

    const result = h('p', { class: 'test-result', id: 'cfg-test-result', 'aria-live': 'polite' });
    const testBtn = h('button', { class: 'btn', type: 'button', id: 'cfg-test', text: T('set.test') });
    testBtn.addEventListener('click', async (e) => {
      e.preventDefault();
      testBtn.disabled = true;
      result.className = 'test-result'; result.textContent = T('set.testing');
      try {
        if (!(await save())) { result.textContent = ''; return; }
        const r = await api('/api/engine/test', { method: 'POST' });
        const meta = [r.model || '', r.latency_ms != null ? `${r.latency_ms} ms` : ''].filter(Boolean).join(' · ');
        result.className = `test-result ${r.ok ? '' : 'bad'}`;
        result.textContent = r.ok
          ? `✓ ${r.label}${meta ? ` (${meta})` : ''}: “${r.sample}” → “${r.translation}”`
          : `✗ ${r.label}${r.model ? ` (${r.model})` : ''}: ${r.error}`;
      } catch (err) { result.className = 'test-result bad'; result.textContent = err.message; }
      finally { testBtn.disabled = false; }
    });

    const el = h('div', { class: 'panel glass' }, h('h3', { text: T('set.engine') }),
      h('div', { class: 'field' }, h('label', { for: 'cfg-provider', text: T('set.provider') }), provider, h('small', { text: T('set.provider_help') })),
      localUrlField,
      h('div', { class: 'field' }, keyLabel, key, keyHelp),
      clearRow,
      h('div', { class: 'field' }, modelLabel, h('div', { class: 'local-model-row' }, model, detectBtn), modelList, modelPick, modelHelp),
      detectOut,
      stateRow,
      h('div', { class: 'inline' }, testBtn),
      result);
    return {
      el,
      sync,
      showState,
      value: () => {
        if (provider.value === 'local') {
          return {
            provider: 'local',
            local_ai_url: localUrl.value.trim(),
            local_ai_model: model.value.trim(),
            local_ai_api_key: key.value.trim(),
            model: model.value.trim(),
            api_key: key.value.trim(),
            clear_api_key: clearKey.checked,
          };
        }
        return { provider: provider.value, api_key: key.value.trim(), model: model.value.trim(), clear_api_key: clearKey.checked };
      },
    };
  }

  /** Abas de Configurações (role=tablist, setas ←/→, aba ativa lembrada na sessão). Os painéis só mudam de lugar. */
  function settingsTabs(defs, initialTab = '', storeKey = SET_TAB_LS) {
    let saved = '';
    try { saved = sessionStorage.getItem(storeKey) || ''; } catch { /* sem storage */ }
    const ids = defs.map((d) => d[0]);
    let active = ids.includes(initialTab) ? initialTab : (ids.includes(saved) ? saved : ids[0]);
    const btns = []; const panes = [];
    const select = (id, focus) => {
      active = id;
      try { sessionStorage.setItem(storeKey, id); } catch { /* sem storage */ }
      btns.forEach((b, i) => {
        const on = ids[i] === id;
        b.setAttribute('aria-selected', String(on)); b.tabIndex = on ? 0 : -1;
        if (on) { if (focus) b.focus(); b.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }
      });
      panes.forEach((p, i) => { p.hidden = ids[i] !== id; });
    };
    defs.forEach(([id, key, kids]) => {
      btns.push(h('button', { type: 'button', class: 'set-tab', role: 'tab', id: `set-tab-${id}`, 'aria-controls': `set-pane-${id}`,
        text: T(key), onclick: () => select(id) }));
      panes.push(h('div', { class: 'set-pane', role: 'tabpanel', id: `set-pane-${id}`, 'aria-labelledby': `set-tab-${id}` }, kids.filter(Boolean)));
    });
    const bar = h('div', { class: 'set-tabs', role: 'tablist', 'aria-label': T('set.tabs_aria') }, btns);
    bar.addEventListener('keydown', (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (e.key === 'Home' || e.key === 'End') { e.preventDefault(); select(ids[e.key === 'Home' ? 0 : ids.length - 1], true); return; }
      if (!step) return;
      e.preventDefault();
      select(ids[(ids.indexOf(active) + step + ids.length) % ids.length], true);
    });
    select(active, false);
    return h('div', { class: 'set-tabs-wrap' }, bar, panes);
  }

  /** Chip “Personalizada”: seletor nativo + campo #RRGGBB, sincronizados; só aplica valores válidos. */
  function accentCustomPicker(current, onPick) {
    const start = isHexColor(current) ? current.toUpperCase() : '#0474C4';
    const swatch = h('span', { class: 'accent-swatch custom', 'aria-hidden': 'true' });
    const color = h('input', { type: 'color', id: 'cfg-accent-color', value: start.toLowerCase(), 'aria-label': T('accent.custom') });
    const hex = h('input', { type: 'text', id: 'cfg-accent-hex', class: 'accent-hex', value: start, maxlength: '7', spellcheck: 'false',
      autocomplete: 'off', placeholder: '#RRGGBB', 'aria-label': T('accent.hex'), title: T('accent.hex') });
    const pill = h('label', { class: 'accent-pill accent-custom', role: 'radio', id: 'cfg-accent-custom', 'aria-checked': String(isHexColor(current)) },
      swatch, color, h('span', { text: T('accent.custom') }), hex);
    pill.addEventListener('click', (e) => {
      if (e.target !== hex && pill.getAttribute('aria-checked') !== 'true' && isHexColor(hex.value)) onPick(hex.value.toUpperCase());
    });
    const paint = (v) => { swatch.style.background = v; };
    paint(start);
    const preview = (v) => { if (window.AiyoriPrefs) window.AiyoriPrefs.applyAccent(v); paint(v); };
    color.addEventListener('input', () => { const v = color.value.toUpperCase(); hex.value = v; hex.removeAttribute('aria-invalid'); preview(v); });
    color.addEventListener('change', () => onPick(color.value.toUpperCase()));
    hex.addEventListener('input', () => {
      let v = hex.value.trim();
      if (v && v[0] !== '#') v = `#${v}`;
      const ok = isHexColor(v);
      hex.setAttribute('aria-invalid', String(!ok && v.length >= 7));
      if (ok) { color.value = v.toLowerCase(); preview(v.toUpperCase()); }
    });
    hex.addEventListener('change', () => {
      let v = hex.value.trim();
      if (v && v[0] !== '#') v = `#${v}`;
      if (isHexColor(v)) { hex.value = v.toUpperCase(); onPick(v.toUpperCase()); }
      else toast(T('accent.invalid'), 'bad');
    });
    return { el: pill, setChecked: (on) => pill.setAttribute('aria-checked', String(on)) };
  }

  /** Idioma da INTERFACE (separado do idioma das legendas/tradução): troca ao vivo e persiste em ui_language. */
  function uiLanguagePanel(opts = {}) {
    const i18n = window.AiyoriI18n;
    const sel = h('select', { id: 'cfg-ui-lang' }, i18n.codes().map((c) => h('option', { value: c, text: i18n.names[c] })));
    sel.value = i18n.lang;
    sel.addEventListener('change', () => window.AiyoriPrefs.setLanguage(sel.value));
    const helpKey = opts.helpKey || 'set.ui_lang_help';
    const noteKey = opts.noteKey || '';
    return h('div', { class: 'panel glass', id: 'ui-lang-panel' }, h('h3', { text: T('set.ui_lang') }),
      h('div', { class: 'field' }, h('label', { text: T('set.ui_lang_field') }), sel, h('small', { text: T(helpKey) })),
      noteKey ? h('small', { class: 'muted', text: T(noteKey) }) : null);
  }

  /** Painel “Acesso no Celular (Wi-Fi)”: opt-in, QR Code SVG, URL copiável, PIN e regenerar. */
  function mobileSettings(cfg) {
    const sw = h('input', { id: 'cfg-lan', type: 'checkbox', role: 'switch' });
    sw.checked = !!cfg.lan_enabled;
    const body = h('div', { class: 'lan-body' });
    const el = h('div', { class: 'panel glass', id: 'lan-panel' }, h('h3', { text: T('lan.title') }),
      h('label', { class: 'switch-row' }, sw, h('span', { class: 'switch', 'aria-hidden': 'true' }),
        h('span', { text: T('lan.allow') })),
      body);
    const copy = async (text, input) => {
      try { await navigator.clipboard.writeText(text); toast(T('lan.copied'), 'ok'); }
      catch { input.select(); toast(T('lan.copy_manual')); }
    };
    const remoteShortcutBlock = (remoteSt) => {
      const ico = svgIcon([
        ['rect', { x: '7', y: '2', width: '10', height: '20', rx: '2' }],
        ['circle', { cx: '12', cy: '17', r: '1' }],
        ['path', { d: 'M10 6h4' }],
      ]);
      ico.setAttribute('class', 'ico-svg');
      const live = !!(remoteSt && remoteSt.producer_connected);
      const badge = live
        ? h('span', { class: 'rm-live-badge', id: 'lan-remote-live' },
          h('span', { class: 'rm-live-dot', 'aria-hidden': 'true' }),
          h('span', { text: remoteSt.title ? T('rem.session_active_title', { title: remoteSt.title }) : T('rem.session_active') }))
        : h('span', { class: 'muted', text: T('rem.session_idle') });
      return h('div', { class: 'rm-settings-remote' },
        h('a', { class: 'btn ghost rm-settings-link', id: 'lan-open-remote', href: '#/remote' }, ico, h('span', { text: T('rem.open_remote') })),
        badge);
    };
    const render = async () => {
      let info;
      let remoteSt = null;
      try {
        [info, remoteSt] = await Promise.all([
          api('/api/network/info'),
          api('/api/remote/status').catch(() => null),
        ]);
      } catch (e) { put(body, h('p', { class: 'muted', text: e.message })); return; }
      const remBlock = remoteShortcutBlock(remoteSt);
      if (!info.local) {
        put(body, remBlock, h('p', { class: 'muted', text: T('lan.on_phone') }));
        sw.disabled = true;
        return;
      }
      const notes = [
        h('span', { class: `lan-bind-badge ${info.listening_lan ? 'ok' : 'warn'}`, id: 'lan-bind-badge',
          text: info.listening_lan
            ? T('lan.bind_active', { host: info.listening_host || info.bind_host, port: info.port })
            : T('lan.bind_local', { host: info.listening_host || info.bind_host, port: info.port }) }),
      ];
      if (info.restart_required) {
        notes.push(h('p', { class: 'lan-warn', id: 'lan-restart', text: info.lan_enabled
          ? T('lan.restart_on')
          : T('lan.restart_off') }));
      }
      const https = httpsPairBlock(info, render);
      if (!info.lan_enabled) { put(body, remBlock, notes, h('p', { class: 'muted', text: T('lan.off') }), https.box); return; }
      if (!info.ips.length) { put(body, remBlock, notes, h('p', { class: 'lan-warn', text: T('lan.no_net') }), https.box); return; }
      const urlIn = h('input', { type: 'text', id: 'lan-url', readonly: true, value: info.pair_url, spellcheck: 'false' });
      const qr = h('img', { class: 'lan-qr', id: 'lan-qr', alt: T('lan.qr_alt'), src: `/api/network/qr?v=${Date.now()}` });
      const rotate = h('button', { class: 'btn', type: 'button', id: 'lan-rotate', text: T('lan.rotate') });
      rotate.addEventListener('click', async () => {
        rotate.disabled = true;
        try { await api('/api/network/rotate-token', { method: 'POST' }); toast(T('lan.rotated'), 'ok'); await render(); }
        catch (e) { toast(e.message, 'bad'); rotate.disabled = false; }
      });
      const extraUrls = (info.lan_urls || []).slice(1).map((u) => {
        const altIn = h('input', { type: 'text', readonly: true, value: u, spellcheck: 'false' });
        return h('div', { class: 'inline lan-copy' }, altIn, h('button', { class: 'btn ghost', type: 'button', text: T('lan.copy'), onclick: () => copy(u, altIn) }));
      });
      const fwIn = info.firewall_cmd ? h('input', { type: 'text', id: 'lan-fw-cmd', readonly: true, value: info.firewall_cmd, spellcheck: 'false' }) : null;
      const qrModes = info.https_pair_url ? h('div', { class: 'seg lan-qr-modes', role: 'group', 'aria-label': T('lan.qr_mode') },
        [['lan', T('lan.qr_lan'), info.pair_url], ['https', T('lan.qr_https'), info.https_pair_url]].map(([mode, text, url]) => {
          const b = h('button', { type: 'button', class: `seg-btn${mode === 'lan' ? ' on' : ''}`, 'aria-pressed': String(mode === 'lan'), text });
          b.addEventListener('click', () => {
            qr.src = `/api/network/qr?mode=${mode}&v=${Date.now()}`;
            urlIn.value = url;
            b.parentNode.querySelectorAll('.seg-btn').forEach((x) => { x.classList.toggle('on', x === b); x.setAttribute('aria-pressed', String(x === b)); });
          });
          return b;
        })) : null;
      put(body, remBlock, notes, https.box, qrModes, h('div', { class: 'lan-grid' }, h('div', { class: 'lan-qr-wrap' }, qr),
        h('div', { class: 'lan-info' },
          h('p', { text: T('lan.howto') }),
          h('div', { class: 'inline lan-copy' }, urlIn, h('button', { class: 'btn ghost', type: 'button', text: T('lan.copy'), onclick: () => copy(info.pair_url, urlIn) })),
          extraUrls.length ? h('div', { class: 'lan-alt-urls' }, h('small', { class: 'muted', text: T('lan.alt_ips') }), extraUrls) : null,
          h('p', {}, T('lan.pin'), h('b', { class: 'lan-pin', id: 'lan-pin', text: info.pin })),
          h('div', { class: 'inline' }, rotate),
          h('div', { class: 'lan-fw-box' },
            h('small', { class: 'muted', text: T('lan.fw_hint', { port: info.port }) }),
            fwIn ? h('div', { class: 'lan-fw-cmd' }, fwIn,
              h('button', { class: 'btn ghost', type: 'button', text: T('lan.copy_fw'), onclick: () => copy(info.firewall_cmd, fwIn) })) : null))));
    };
    sw.addEventListener('change', async () => {
      sw.disabled = true;
      try { const next = await api('/api/config', { method: 'POST', body: { lan_enabled: sw.checked } }); cfg.lan_enabled = next.lan_enabled; await render(); }
      catch (e) { sw.checked = !sw.checked; toast(e.message, 'bad'); }
      sw.disabled = false;
    });
    render();
    return el;
  }

  /** Endereço HTTPS opcional (ex.: Tailscale Serve): habilita o QR Code do PWA offline, mesmo com a LAN desligada. */
  function httpsPairBlock(info, rerender) {
    const input = h('input', { type: 'url', id: 'lan-https', placeholder: 'https://pc.tailnet.ts.net', value: info.https_url || '',
      spellcheck: 'false', autocomplete: 'off', 'aria-label': T('lan.https_label') });
    const save = h('button', { class: 'btn ghost', type: 'button', id: 'lan-https-save', text: T('lan.https_save') });
    save.addEventListener('click', async () => {
      save.disabled = true;
      try { await api('/api/config', { method: 'POST', body: { lan_https_url: input.value.trim() } }); toast(T('lan.https_saved'), 'ok'); await rerender(); }
      catch (e) { toast(e.message, 'bad'); save.disabled = false; }
    });
    const showQr = !info.lan_enabled && info.https_pair_url;
    return { box: h('div', { class: 'lan-https' },
      h('label', { for: 'lan-https', text: T('lan.https_label') }),
      h('div', { class: 'inline lan-copy' }, input, save),
      h('small', { class: 'muted', text: T('lan.https_hint') }),
      showQr ? h('img', { class: 'lan-qr', alt: T('lan.qr_alt'), src: `/api/network/qr?mode=https&v=${Date.now()}` }) : null) };
  }

  /** Painel “Legendas prontas”: faixa dupla antes da IA + chaves gratuitas (nunca voltam do servidor). */
  function subtitleSettings(cfg) {
    const prefer = h('input', { id: 'cfg-subs-prefer', type: 'checkbox' });
    const keys = cfg.subtitles.providers.map((p) => ({ p, input: h('input', { id: `cfg-subs-${p.id}`, name: `aiyori-subs-${p.id}`,
      type: 'password', autocomplete: 'new-password', 'data-lpignore': 'true', 'data-1p-ignore': 'true', spellcheck: 'false' }) }));
    const clear = h('input', { id: 'cfg-subs-clear', type: 'checkbox' });
    const sync = () => {
      prefer.checked = cfg.subtitles.prefer_embedded !== false;
      clear.checked = false;
      for (const k of keys) {
        const p = cfg.subtitles.providers.find((x) => x.id === k.p.id) || k.p;
        k.input.value = '';
        k.input.placeholder = p.has_key ? T('set.key_saved') : T('subs.key_opt');
      }
    };
    sync();
    const el = h('div', { class: 'panel glass' }, h('h3', { text: T('subs.title') }),
      h('label', { class: 'inline' }, prefer, h('span', { text: T('subs.prefer') })),
      h('p', { class: 'muted', text: T('subs.help') }),
      keys.map(({ p, input }) => {
        const lblKey = `subs.prov_${p.id}`;
        const provLabel = T(lblKey) !== lblKey ? T(lblKey) : p.label;
        return h('div', { class: 'field' }, h('label', { text: T('subs.key', { label: provLabel }) }), input);
      }),
      h('label', { class: 'inline' }, clear, h('span', { text: T('subs.clear') })));
    const value = () => {
      const out = { prefer_embedded: prefer.checked, clear_keys: clear.checked };
      for (const { p, input } of keys) if (input.value.trim()) out[`${p.id}_key`] = input.value.trim();
      return out;
    };
    return { el, value, sync };
  }

  function ttsSettings(cfg) {
    const ttsCfg = cfg.tts || {};
    const voicesMap = { ...(ttsCfg.voices || {}) };
    const engine = h('select', { id: 'cfg-tts-engine' },
      h('option', { value: 'edge', text: T('tts.eng_edge') }),
      h('option', { value: 'kokoro', text: T('tts.eng_kokoro') }),
      h('option', { value: 'browser', text: T('tts.eng_browser') }));
    engine.value = ttsCfg.engine || 'edge';
    const langSel = h('select', { id: 'cfg-tts-lang' }, Object.entries(LANGS).map(([k, lbl]) => h('option', { value: k, text: lbl })));
    langSel.value = (cfg.translation && cfg.translation.source && cfg.translation.source !== 'auto') ? cfg.translation.source : 'en';
    const voiceSel = h('select', { id: 'cfg-tts-voice' });
    const speedIn = h('input', { id: 'cfg-tts-speed', type: 'range', min: '0.7', max: '1.35', step: '0.05', value: String(ttsCfg.speed || 1.0) });
    const speedVal = h('span', { class: 'muted', text: `${Number(speedIn.value).toFixed(2)}x` });
    speedIn.addEventListener('input', () => { speedVal.textContent = `${Number(speedIn.value).toFixed(2)}x`; });
    const fallbackSw = h('input', { id: 'cfg-tts-fallback', type: 'checkbox' });
    fallbackSw.checked = ttsCfg.fallback !== false;
    const kokoroStatus = h('p', { class: 'muted', id: 'cfg-kokoro-status', text: T('a.loading') });
    const cacheInfo = h('p', { class: 'muted', id: 'cfg-tts-cache' });
    const installBtn = h('button', { type: 'button', class: 'btn', id: 'cfg-kokoro-install', text: T('tts.kokoro_install') });
    const removeBtn = h('button', { type: 'button', class: 'btn ghost', id: 'cfg-kokoro-remove', text: T('tts.kokoro_remove'), hidden: true });
    const clearCacheBtn = h('button', { type: 'button', class: 'btn ghost', id: 'cfg-tts-cache-clear', text: T('tts.cache_clear') });
    const previewBtn = h('button', { type: 'button', class: 'btn ghost', id: 'cfg-tts-preview', text: T('tts.preview') });

    let catalog = {};
    let pollTimer = 0;
    let previewTimer = 0;

    const populateVoices = () => {
      const entry = catalog[langSel.value] || catalog.en;
      if (!entry) { put(voiceSel, h('option', { value: '', text: '—' })); return; }
      const styleLabel = (tag) => {
        const norm = String(tag || '').trim().toLowerCase()
          .normalize('NFD').replace(/[\u0300-\u036f]/g, '');
        const k = `tts.style_${norm}`;
        const tr = T(k);
        return tr && tr !== k ? tr : tag;
      };
      put(voiceSel, entry.voices.map((v) => h('option', { value: v.id, text: `${v.label} (${v.accent} · ${styleLabel(v.style_tag)})` })));
      voiceSel.value = voicesMap[langSel.value] || entry.voices[0].id;
    };
    langSel.addEventListener('change', () => {
      clearTimeout(previewTimer);
      if (window.AiyoriTTS) window.AiyoriTTS.stop();
      populateVoices();
    });
    voiceSel.addEventListener('change', () => {
      clearTimeout(previewTimer);
      if (window.AiyoriTTS) window.AiyoriTTS.stop();
      if (voiceSel.value) voicesMap[langSel.value] = voiceSel.value;
    });
    previewBtn.addEventListener('click', () => {
      clearTimeout(previewTimer);
      previewTimer = setTimeout(() => {
        const entry = catalog[langSel.value] || catalog.en;
        const vObj = entry && entry.voices.find((x) => x.id === voiceSel.value);
        if (window.AiyoriTTS) window.AiyoriTTS.previewVoice(langSel.value, voiceSel.value, { engine: engine.value, speed: Number(speedIn.value), sample: vObj && vObj.sample_text });
      }, 120);
    });

    const renderStatus = (k, cache) => {
      if (cache) cacheInfo.textContent = T('tts.cache_info', { n: cache.files || 0, size: fmtSize(cache.bytes || 0) });
      if (!k) return;
      if (k.state === 'downloading' || k.state === 'installing') {
        kokoroStatus.textContent = T('tts.kokoro_busy', { pct: k.percent || 0 });
        installBtn.disabled = true; removeBtn.hidden = true;
        clearTimeout(pollTimer);
        pollTimer = setTimeout(() => { if (el.isConnected) refresh(); }, 1500);
      } else if (k.ready) {
        kokoroStatus.textContent = T('tts.kokoro_ready', { size: fmtSize(k.bytes || 0) });
        installBtn.hidden = true; removeBtn.hidden = false; installBtn.disabled = false;
      } else if (k.state === 'error') {
        kokoroStatus.textContent = T('tts.kokoro_err', { err: k.error || 'erro' });
        installBtn.hidden = false; installBtn.disabled = false; removeBtn.hidden = true;
      } else {
        kokoroStatus.textContent = T('tts.kokoro_missing');
        installBtn.hidden = false; installBtn.disabled = false; removeBtn.hidden = true;
      }
    };

    const refresh = async () => {
      try {
        const d = await api('/api/tts/voices');
        catalog = d.catalog || {};
        populateVoices();
        renderStatus(d.kokoro, d.cache);
      } catch (e) { kokoroStatus.textContent = e.message; }
    };

    installBtn.addEventListener('click', async () => {
      installBtn.disabled = true;
      try { renderStatus(await api('/api/tts/kokoro/install', { method: 'POST' }), null); }
      catch (e) { toast(e.message, 'bad'); installBtn.disabled = false; }
    });
    removeBtn.addEventListener('click', async () => {
      removeBtn.disabled = true;
      try { renderStatus(await api('/api/tts/kokoro', { method: 'DELETE' }), null); toast(T('tts.kokoro_removed'), 'ok'); }
      catch (e) { toast(e.message, 'bad'); }
      removeBtn.disabled = false;
    });
    clearCacheBtn.addEventListener('click', async () => {
      clearCacheBtn.disabled = true;
      try { const r = await api('/api/tts/cache', { method: 'DELETE' }); renderStatus(null, r.cache); toast(T('tts.cache_cleared'), 'ok'); }
      catch (e) { toast(e.message, 'bad'); }
      clearCacheBtn.disabled = false;
    });

    const el = h('div', { class: 'panel glass', id: 'tts-panel' }, h('h3', { text: T('tts.title') }),
      h('div', { class: 'field' }, h('label', { text: T('tts.engine') }), engine),
      h('div', { class: 'tts-grid' },
        h('div', { class: 'field' }, h('label', { text: T('tts.lang') }), langSel),
        h('div', { class: 'field' }, h('label', { text: T('tts.voice') }), h('div', { class: 'inline' }, voiceSel, previewBtn))),
      h('div', { class: 'field' }, h('label', { text: T('tts.speed') }), h('div', { class: 'inline' }, speedIn, speedVal)),
      h('label', { class: 'inline' }, fallbackSw, h('span', { text: T('tts.fallback') })),
      h('hr', { class: 'tts-sep' }),
      h('strong', { text: T('tts.kokoro_title') }),
      kokoroStatus,
      cfg.is_local ? h('div', { class: 'inline' }, installBtn, removeBtn) : null,
      cacheInfo,
      cfg.is_local ? h('div', { class: 'inline' }, clearCacheBtn) : null);

    refresh();
    return {
      el,
      sync: () => refresh(),
      value: () => ({ engine: engine.value, voices: voicesMap, speed: Number(speedIn.value), fallback: fallbackSw.checked }),
    };
  }

  /** Painel "Player (Integrado / Externo)": MPV / VLC / MPC-HC / Customizado no computador local. */
  function extPlayerSettings(cfg) {
    const mode = h('select', { id: 'cfg-playback-mode' },
      h('option', { value: 'web', text: T('ext.mode_web') }),
      h('option', { value: 'external', text: T('ext.mode_ext') }));
    mode.value = cfg.playback_mode || 'web';
    const playerSel = h('select', { id: 'cfg-ext-player' },
      h('option', { value: 'mpv', text: 'MPV' }),
      h('option', { value: 'vlc', text: 'VLC' }),
      h('option', { value: 'mpchc', text: 'MPC-HC' }),
      h('option', { value: 'custom', text: T('ext.custom') }));
    playerSel.value = cfg.external_player || 'mpv';
    const pathIn = h('input', { id: 'cfg-ext-path', type: 'text', value: cfg.external_player_path || '',
      placeholder: T('ext.path_ph'), spellcheck: 'false' });
    const argsIn = h('input', { id: 'cfg-ext-args', type: 'text', value: cfg.external_player_args || '',
      placeholder: T('ext.args_ph'), spellcheck: 'false' });
    const detList = h('div', { class: 'inline', id: 'cfg-ext-detected' });
    const detBtn = h('button', { type: 'button', class: 'btn', id: 'cfg-ext-detect', text: T('ext.detect') });
    detBtn.addEventListener('click', async () => {
      detBtn.disabled = true;
      try {
        const r = await api('/api/player/external/detect');
        const found = Object.entries(r.players || {}).filter(([, v]) => v && v.available);
        if (!found.length) {
          put(detList, h('small', { class: 'muted', text: T('ext.none_found') }));
        } else {
          put(detList, found.map(([k, v]) => h('button', {
            type: 'button', class: 'btn ghost', text: `✓ ${k.toUpperCase()}`,
            title: v.path,
            onclick: () => { playerSel.value = k; pathIn.value = v.path; },
          })));
        }
      } catch (e) { toast(e.message, 'bad'); }
      detBtn.disabled = false;
    });

    const el = h('div', { class: 'panel glass', id: 'ext-player-panel' }, h('h3', { text: T('ext.title') }),
      !cfg.is_local ? h('p', { class: 'muted', text: T('ext.local_only') }) : null,
      h('div', { class: 'tts-grid' },
        h('div', { class: 'field' }, h('label', { text: T('ext.mode_label') }), mode),
        h('div', { class: 'field' }, h('label', { text: T('ext.player_label') }), playerSel)),
      h('div', { class: 'field' }, h('label', { text: T('ext.path_label') }), pathIn),
      h('div', { class: 'field' }, h('label', { text: T('ext.args_label') }), argsIn),
      cfg.is_local ? h('div', { class: 'inline' }, detBtn, detList) : null,
      h('small', { class: 'muted', text: T('ext.note') }));

    return {
      el,
      value: () => ({
        playback_mode: mode.value,
        external_player: playerSel.value,
        external_player_path: pathIn.value.trim(),
        external_player_args: argsIn.value.trim(),
      }),
    };
  }

  /** Painel “Discord Rich Presence” (compartilhado entre Animes e Modo Cinema). */
  function discordSettings(cfg) {
    const rpc = (cfg && cfg.discord_rpc) || {};
    const enabled = h('input', { id: 'cfg-discord-enabled', type: 'checkbox' });
    enabled.checked = Boolean(rpc.enabled);
    const showPoster = h('input', { id: 'cfg-discord-poster', type: 'checkbox' });
    showPoster.checked = rpc.show_poster !== false;
    const showTimestamps = h('input', { id: 'cfg-discord-timestamps', type: 'checkbox' });
    showTimestamps.checked = rpc.show_timestamps !== false;
    const showCinema = h('input', { id: 'cfg-discord-cinema', type: 'checkbox' });
    showCinema.checked = rpc.show_cinema !== false;
    const hidePaused = h('input', { id: 'cfg-discord-hide-paused', type: 'checkbox' });
    hidePaused.checked = Boolean(rpc.hide_when_paused);
    const clientId = h('input', {
      id: 'cfg-discord-client-id', type: 'text', inputmode: 'numeric', spellcheck: 'false',
      value: rpc.client_id || '', placeholder: T('discord.client_id_ph'),
    });

    const badge = h('span', { class: 'discord-badge off', id: 'cfg-discord-status', 'aria-live': 'polite', text: T('discord.st_disabled') });
    const icon = h('span', { class: 'discord-ico', 'aria-hidden': 'true' }, svgIcon([
      ['rect', { x: 2.5, y: 6.5, width: 19, height: 11, rx: 4 }],
      ['path', { d: 'M7 12h4M9 10v4' }],
      ['circle', { cx: 15.5, cy: 11, r: 0.9 }],
      ['circle', { cx: 17.5, cy: 13, r: 0.9 }],
    ]));

    const optsWrap = h('div', { class: 'discord-opts' },
      h('label', { class: 'inline' }, showPoster, h('span', { text: T('discord.show_poster') })),
      h('label', { class: 'inline' }, showTimestamps, h('span', { text: T('discord.show_timestamps') })),
      h('label', { class: 'inline' }, showCinema, h('span', { text: T('discord.show_cinema') })),
      h('label', { class: 'inline' }, hidePaused, h('span', { text: T('discord.hide_when_paused') })),
      h('div', { class: 'field' },
        h('label', { for: 'cfg-discord-client-id', text: T('discord.client_id') }),
        clientId,
        h('small', { text: T('discord.client_id_help') })));

    const syncDisabled = () => {
      const off = !enabled.checked;
      for (const ctrl of [showPoster, showTimestamps, showCinema, hidePaused]) ctrl.disabled = off;
      optsWrap.classList.toggle('is-off', off);
    };
    enabled.addEventListener('change', syncDisabled);
    syncDisabled();

    const applyStatus = (st) => {
      const state = (st && st.state) || (enabled.checked ? 'disconnected' : 'disabled');
      if (state === 'connected') {
        badge.className = 'discord-badge ok';
        badge.textContent = T('discord.st_connected');
      } else if (state === 'missing_client_id') {
        badge.className = 'discord-badge warn';
        badge.textContent = T('discord.st_no_id');
      } else if (state === 'disconnected') {
        badge.className = 'discord-badge warn';
        badge.textContent = T('discord.st_not_detected');
      } else {
        badge.className = 'discord-badge off';
        badge.textContent = T('discord.st_disabled');
      }
    };

    const refreshStatus = () => {
      api('/api/discord/status').then(applyStatus).catch(() => applyStatus(null));
    };
    refreshStatus();

    const el = h('div', { class: 'panel glass', id: 'discord-rpc-panel' },
      h('div', { class: 'discord-head' },
        h('h3', { class: 'discord-title' }, icon, h('span', { text: T('discord.title') })),
        badge),
      h('p', { class: 'muted', text: T('discord.desc') }),
      !cfg.is_local ? h('p', { class: 'muted', text: T('discord.local_only') }) : null,
      h('label', { class: 'inline' }, enabled, h('span', { text: T('discord.enable') })),
      optsWrap);

    return {
      el,
      value: () => ({
        enabled: enabled.checked,
        client_id: clientId.value.trim(),
        show_poster: showPoster.checked,
        show_timestamps: showTimestamps.checked,
        show_cinema: showCinema.checked,
        hide_when_paused: hidePaused.checked,
      }),
      sync: () => {
        syncDisabled();
        refreshStatus();
      },
    };
  }

  /** Painel unificado “Streaming, Vídeo e Cache”: FFmpeg, encoder, qualidade LAN, limite e limpeza. */
  function videoSettings(cfg) {
    const encoder = h('select', { id: 'cfg-encoder' }, h('option', { value: 'auto', text: T('a.encoder_auto') }), h('option', { value: 'cpu', text: T('a.encoder_cpu') }));
    encoder.value = cfg.video_encoder;
    const lanQuality = h('select', { id: 'cfg-ms-lan-quality' },
      h('option', { value: 'source', text: T('menu.vq_source') }),
      h('option', { value: '1080p', text: '1080p' }),
      h('option', { value: '720p', text: '720p' }),
      h('option', { value: '480p', text: '480p' }));
    lanQuality.value = cfg.mediastream_lan_quality || '720p';
    const limit = h('input', { id: 'cfg-cache-gb', type: 'number', min: '0', step: 'any' });
    limit.value = String(cfg.media_cache_max_gb);
    const auto = h('input', { id: 'cfg-auto-transcode', type: 'checkbox' });
    auto.checked = !!cfg.auto_transcode_after_download;
    const statusLine = h('p', { class: 'muted', id: 'cfg-ms-status', text: T('a.detecting') });
    const usage = h('p', { class: 'muted', id: 'cfg-cache-usage' });
    const size = (b) => (b ? fmtSize(b) : '0 B');
    const showCache = (s, ms) => {
      if (ms) {
        const ff = ms.ffmpeg_available ? T('ms.ok') : T('ms.missing');
        const fp = ms.ffprobe_available ? T('ms.ok') : T('ms.missing');
        statusLine.textContent = T('ms.status_line', {
          ffmpeg: ff,
          ffprobe: fp,
          enc: ms.encoder_active || (s && s.detected) || 'CPU',
          pref: ms.encoder_preference || 'auto',
        });
      } else if (s) {
        const inUse = s.encoder !== s.detected ? T('set.enc_in_use', { enc: s.encoder }) : '';
        statusLine.textContent = T('set.enc_found', { enc: s.detected, extra: inUse });
      }
      if (s) {
        const streamPart = ms && ms.cache_bytes ? ` · ${T('ms.stream_cache_short', { size: size(ms.cache_bytes) })}` : '';
        usage.textContent = `${T('set.cache_usage', { n: s.files, size: size(s.bytes), limit: s.limit_bytes ? size(s.limit_bytes) : T('set.unlimited') })}${streamPart}`;
      }
    };
    const refresh = async () => {
      try {
        const [s, ms] = await Promise.all([
          api('/api/cache/stats').catch(() => null),
          api('/api/mediastream/status').catch(() => null),
        ]);
        showCache(s, ms);
      } catch (e) { statusLine.textContent = e.message; }
    };
    const clear = h('button', { class: 'btn', type: 'button', id: 'cfg-cache-clear', text: T('a.clear_cache') });
    clear.addEventListener('click', async () => {
      clear.disabled = true;
      try {
        const r = await api('/api/cache/clear', { method: 'POST' });
        await refresh();
        toast(T('set.cache_cleared', { n: r.removed, kept: r.kept ? T('set.cache_kept', { k: r.kept }) : '' }), 'ok');
      } catch (e) { toast(e.message, 'bad'); }
      clear.disabled = false;
    });
    const clearStream = h('button', { class: 'btn ghost', type: 'button', id: 'cfg-ms-cleanup', text: T('ms.clear_btn') });
    clearStream.addEventListener('click', async () => {
      clearStream.disabled = true;
      try {
        const r = await api('/api/mediastream/cleanup', { method: 'POST' });
        toast(T('ms.cleared', { size: r.freed_bytes ? fmtSize(r.freed_bytes) : '0 B' }), 'ok');
        await refresh();
      } catch (e) { toast(e.message, 'bad'); }
      clearStream.disabled = false;
    });
    const field = (label, control, help) => h('div', { class: 'field' }, h('label', { text: label }), control, h('small', { text: help }));
    const el = h('div', { class: 'panel glass', id: 'mediastream-panel' }, h('h3', { text: T('ms.title') }), statusLine,
      field(T('set.video_conv'), encoder, T('set.video_conv_d')),
      field(T('ms.lan_quality'), lanQuality, T('ms.lan_quality_d')),
      field(T('set.cache_limit'), limit, T('set.cache_limit_d')),
      h('label', { class: 'inline' }, auto, h('span', { text: T('a.pre_convert') })),
      usage,
      cfg.is_local ? h('div', { class: 'inline' }, clear, clearStream) : h('small', { class: 'muted', text: T('ms.local_only') }),
      h('small', { class: 'muted', text: T('a.cache_note') }));
    refresh();
    return {
      el,
      refresh,
      value: () => ({
        video_encoder: encoder.value,
        mediastream_lan_quality: lanQuality.value,
        auto_transcode_after_download: auto.checked,
        media_cache_max_gb: Math.max(0, Number(limit.value) || 0),
      }),
    };
  }

  // ---------- Dados e backup · espaço em disco · logs · diagnóstico · atualização (só no computador) ----------
  function dataPanel(version) {
    const bytes = (b) => (b ? fmtSize(b) : '0 B');
    const keys = h('input', { type: 'checkbox', id: 'bk-keys' });
    const exp = h('a', { class: 'btn', id: 'bk-export', href: '/api/backup/export', download: '', text: T('bk.export') });
    keys.addEventListener('change', () => exp.setAttribute('href', `/api/backup/export${keys.checked ? '?include_keys=1' : ''}`));
    let exportBusy = false;
    exp.addEventListener('click', async (e) => {
      e.preventDefault();
      if (exportBusy) return;
      exportBusy = true;
      exp.classList.add('is-busy');
      exp.setAttribute('aria-busy', 'true');
      exp.textContent = T('bk.exporting');
      try {
        const href = exp.getAttribute('href') || '/api/backup/export';
        const r = await fetch(href, { method: 'GET', cache: 'no-store' });
        if (!r.ok) {
          const d = await r.json().catch(() => null);
          throw new Error((d && d.detail) || `HTTP ${r.status}`);
        }
        const disp = r.headers.get('Content-Disposition') || '';
        const m = /filename="?([^";\r\n]+)"?/i.exec(disp);
        const filename = (m && m[1]) || 'aiyori-hub-backup.zip';
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        const dlLink = h('a', { href: url, download: filename, hidden: true });
        document.body.append(dlLink);
        dlLink.click();
        dlLink.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        toast(T('bk.exported'), 'ok');
      } catch (err) {
        toast(err.message, 'bad');
      } finally {
        exportBusy = false;
        exp.classList.remove('is-busy');
        exp.removeAttribute('aria-busy');
        exp.textContent = T('bk.export');
      }
    });
    const file = h('input', { type: 'file', id: 'bk-file', class: 'bk-file', accept: '.zip,application/zip' });
    const restore = h('button', { class: 'btn', type: 'button', id: 'bk-restore', text: T('bk.restore'), onclick: () => file.click() });
    file.addEventListener('change', async () => {
      const f = file.files[0];
      file.value = '';
      if (!f || !window.confirm(T('bk.restore_confirm'))) return;
      restore.disabled = true;
      restore.setAttribute('aria-busy', 'true');
      try {
        const r = await fetch('/api/backup/restore', { method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: f });
        const d = await r.json().catch(() => null);
        if (!r.ok) throw new Error((d && d.detail) || `HTTP ${r.status}`);
        toast(T('bk.restored', { name: d.safety_backup }), 'ok');
        setTimeout(() => location.reload(), 1600);
      } catch (e) {
        toast(e.message, 'bad');
        restore.disabled = false;
        restore.removeAttribute('aria-busy');
      }
    });
    const rows = h('div', { class: 'st-rows', id: 'st-rows' });
    const watchedSummary = h('div', { class: 'st-row', id: 'st-watched-row' });
    const clearWatched = h('button', { class: 'btn', type: 'button', id: 'st-clear-watched', text: T('st.watched_btn'), disabled: true });
    let watchedInfo = { count: 0, bytes: 0 };
    const refresh = async () => {
      try {
        const [s, w] = await Promise.all([
          api('/api/storage/stats'),
          api('/api/storage/watched/preview').catch(() => ({ count: 0, bytes: 0 })),
        ]);
        put(rows, [['video_cache', 'st.video'], ['tts_cache', 'st.tts'], ['kokoro_models', 'st.kokoro'], ['logs', 'st.logs']]
          .map(([k, label]) => h('div', { class: 'st-row' }, h('span', { text: T(label) }), h('b', { text: bytes(s[k]) }))));
        watchedInfo = w || { count: 0, bytes: 0 };
        put(watchedSummary,
          h('span', { text: T('st.watched_title') }),
          h('b', { id: 'st-watched-meta', text: watchedInfo.count
            ? T('st.watched_summary', { n: watchedInfo.count, size: bytes(watchedInfo.bytes) })
            : T('st.watched_none') }));
        clearWatched.disabled = !watchedInfo.count;
      } catch (e) { put(rows, h('small', { class: 'muted', text: e.message })); }
    };
    const clear = h('button', { class: 'btn', type: 'button', id: 'st-clear', text: T('st.clear') });
    clear.addEventListener('click', async () => {
      clear.disabled = true;
      try { await api('/api/storage/clear-cache', { method: 'POST', body: {} }); toast(T('st.cleared'), 'ok'); await refresh(); }
      catch (e) { toast(e.message, 'bad'); }
      clear.disabled = false;
    });
    clearWatched.addEventListener('click', async () => {
      if (!watchedInfo.count) return;
      if (!window.confirm(T('st.watched_confirm', { n: watchedInfo.count, size: bytes(watchedInfo.bytes) }))) return;
      clearWatched.disabled = true;
      try {
        const r = await api('/api/storage/watched/clear', { method: 'POST', body: {} });
        toast(r.removed ? T('st.watched_cleared', { n: r.removed, size: bytes(r.freed_bytes) }) : T('st.watched_nothing'), r.removed ? 'ok' : '');
        await refresh();
      } catch (e) { toast(e.message, 'bad'); }
      clearWatched.disabled = !watchedInfo.count;
    });
    const logs = h('button', { class: 'btn ghost', type: 'button', id: 'st-open-logs', text: T('st.open_logs') });
    logs.addEventListener('click', async () => { try { await api('/api/system/open-logs', { method: 'POST' }); } catch (e) { toast(e.message, 'bad'); } });

    const diagLabel = h('span', { text: T('diag.btn') });
    const diagBtn = h('button', { class: 'btn st-diag-btn', type: 'button', id: 'st-diagnostics-btn' }, diagSvgIcon(), diagLabel);
    diagBtn.addEventListener('click', async () => {
      diagBtn.disabled = true;
      diagBtn.setAttribute('aria-busy', 'true');
      diagLabel.textContent = T('diag.generating');
      try {
        const r = await fetch('/api/maintenance/diagnostics', { method: 'GET', cache: 'no-store' });
        if (!r.ok) {
          const d = await r.json().catch(() => null);
          throw new Error((d && d.detail) || `HTTP ${r.status}`);
        }
        const disp = r.headers.get('Content-Disposition') || '';
        const m = /filename="?([^";\r\n]+)"?/i.exec(disp);
        const filename = (m && m[1]) || 'aiyori-diagnostics.zip';
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        const a = h('a', { href: url, download: filename, hidden: true });
        document.body.append(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        toast(T('diag.downloaded'), 'ok');
      } catch (e) {
        toast(e.message, 'bad');
      } finally {
        diagBtn.disabled = false;
        diagBtn.removeAttribute('aria-busy');
        diagLabel.textContent = T('diag.btn');
      }
    });

    const upd = h('div', { class: 'upd-slot', id: 'upd-slot' });
    mountUpdateControl(upd);
    refresh();
    return h('div', { class: 'panel glass', id: 'data-panel' }, h('h3', { text: T('bk.title') }),
      h('p', { class: 'muted', text: T('bk.desc') }),
      h('div', { class: 'inline' }, exp, restore, file),
      h('label', { class: 'inline' }, keys, h('span', { text: T('bk.include_keys') })),
      h('h4', { text: T('st.title') }), rows,
      h('div', { class: 'inline' }, clear, logs),
      h('small', { class: 'muted', text: T('st.note') }),
      h('div', { class: 'st-watched-box', id: 'st-watched-box' },
        watchedSummary,
        h('div', { class: 'inline' }, clearWatched),
        h('small', { class: 'muted', text: T('st.watched_note') })),
      h('div', { class: 'st-diag-box', id: 'st-diag-box' },
        h('div', { class: 'st-row' }, h('span', { text: T('diag.title') })),
        h('div', { class: 'inline' }, diagBtn),
        h('small', { class: 'muted', text: T('diag.note') })),
      upd);
  }

  window.AiyoriSettings = {
    view: viewSettings, dataPanel, engineSettings, settingsTabs, accentCustomPicker, isHexColor,
    uiLanguagePanel, mobileSettings, subtitleSettings, ttsSettings, extPlayerSettings, discordSettings, videoSettings,
    isTauriDesktop, mountUpdateControl,
  };
  Object.assign(window, {
    viewSettings, dataPanel, engineSettings, settingsTabs, accentCustomPicker, isHexColor,
    uiLanguagePanel, mobileSettings, subtitleSettings, ttsSettings, extPlayerSettings, discordSettings, videoSettings,
  });
})();
