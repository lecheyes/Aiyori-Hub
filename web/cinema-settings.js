'use strict';
/* Aiyori Hub — Configurações do Modo Cinema (#/movies/settings). Os blocos compartilhados (idioma, IA, TTS,
   player externo, LAN, vídeo, dados) são os mesmos componentes de app.js; o resto é só do Cinema. */
(() => {
  const TAB_LS = 'aiyori-hub-cinema-settab';
  const THEMES = ['crimson', 'obsidian', 'midnight'];
  const field = (label, control, help) => h('div', { class: 'field' }, h('label', { text: label }), control, help ? h('small', { text: help }) : null);
  const panel = (title, ...kids) => h('div', { class: 'panel glass' }, h('h3', { text: title }), ...kids);
  const check = (id, checked) => { const el = h('input', { id, type: 'checkbox' }); el.checked = checked; return el; };
  const inline = (input, text) => h('label', { class: 'inline' }, input, h('span', { text }));
  const select = (id, pairs, value) => {
    const el = h('select', { id }, pairs.map(([v, text]) => h('option', { value: v, text })));
    el.value = value;
    return el;
  };
  const output = (id) => h('p', { class: 'test-result', id, 'aria-live': 'polite' });
  const say = (el, text, bad) => { el.className = `test-result ${bad ? 'bad' : ''}`; el.textContent = text; };

  /** Botão que roda uma ação assíncrona e mostra o resultado na linha ao lado. */
  function action(id, label, out, run) {
    const btn = h('button', { class: 'btn', type: 'button', id, text: label });
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      say(out, T('set.testing'));
      try { await run(); } catch (e) { say(out, e.message, true); } finally { btn.disabled = false; }
    });
    return btn;
  }

  /** Tema e destaque do Cinema: aplicam na hora e, no computador, são gravados em `cinema.*`. */
  function lookPanel(cfg) {
    const A = window.AiyoriAccent;
    const look = { theme: cfg.cinema.theme, accent: cfg.cinema.accent_color };
    const apply = async (patch) => {
      Object.assign(look, patch);
      A.setCinemaLook(patch);
      mark();
      if (!cfg.is_local) return;
      const body = { theme: look.theme, accent_color: look.accent };
      try { await api('/api/config', { method: 'POST', body: { cinema: body } }); await window.AiyoriPrefs.load(true); }
      catch (e) { toast(e.message, 'bad'); }
    };
    const themes = THEMES.map((id) => h('button', { type: 'button', class: 'theme-pill', role: 'radio', id: `cin-theme-${id}`,
      onclick: () => apply({ theme: id }) },
    h('span', { class: `theme-swatch cin-${id}`, 'aria-hidden': 'true' }),
    h('span', { class: 'theme-pill-txt' }, h('b', { text: T(`cset.theme_${id}`) }), h('small', { class: 'muted', text: T(`cset.theme_${id}_d`) }))));
    const keys = Object.keys(A.CINEMA_ACCENTS);
    const accents = keys.map((id) => h('button', { type: 'button', class: 'accent-pill', role: 'radio', id: `cin-accent-${id}`,
      onclick: () => apply({ accent: id }) },
    h('span', { class: `accent-swatch cin-${id}`, 'aria-hidden': 'true' }), h('span', { text: T(`cset.accent_${id}`) })));

    const start = A.valid(look.accent) ? look.accent : '#E50914';
    const color = h('input', { type: 'color', id: 'cin-accent-color', value: start.toLowerCase(), 'aria-label': T('accent.custom') });
    const hex = h('input', { type: 'text', id: 'cin-accent-hex', class: 'accent-hex', value: start.toUpperCase(), maxlength: '7',
      spellcheck: 'false', autocomplete: 'off', placeholder: '#RRGGBB', 'aria-label': T('accent.hex') });
    const custom = h('label', { class: 'accent-pill accent-custom', role: 'radio', id: 'cin-accent-custom' },
      color, h('span', { text: T('accent.custom') }), hex);
    color.addEventListener('input', () => { hex.value = color.value.toUpperCase(); A.applyCinemaLook({ accent: hex.value }); });
    color.addEventListener('change', () => apply({ accent: color.value.toUpperCase() }));
    hex.addEventListener('change', () => {
      let v = hex.value.trim();
      if (v && v[0] !== '#') v = `#${v}`;
      if (!A.valid(v)) { toast(T('accent.invalid'), 'bad'); return; }
      hex.value = v.toUpperCase();
      color.value = v.toLowerCase();
      apply({ accent: hex.value });
    });
    function mark() {
      themes.forEach((b, i) => b.setAttribute('aria-checked', String(THEMES[i] === look.theme)));
      accents.forEach((b, i) => b.setAttribute('aria-checked', String(keys[i] === look.accent)));
      custom.setAttribute('aria-checked', String(A.valid(look.accent)));
    }
    mark();

    const hero = check('cin-hero-autoplay', cfg.cinema.hero_autoplay !== false);
    const cover = check('cin-cover-accent', !!cfg.cinema.cover_accent);
    const el = panel(T('cset.appearance'),
      h('div', { class: 'field' }, h('label', { text: T('cset.theme') }),
        h('div', { class: 'theme-pills', role: 'radiogroup', 'aria-label': T('cset.theme') }, themes)),
      h('div', { class: 'field' }, h('label', { text: T('cset.accent') }),
        h('div', { class: 'accent-pills', role: 'radiogroup', 'aria-label': T('cset.accent') }, accents, custom)),
      inline(hero, T('cset.hero_autoplay')), inline(cover, T('cset.cover_accent')),
      h('div', { class: 'inline' }, h('button', { class: 'btn', type: 'button', id: 'cin-shortcuts', text: T('sc.open_btn'),
        onclick: () => { if (window.AiyoriShortcuts) window.AiyoriShortcuts.openModal(); } })));
    return { el, value: () => ({ theme: look.theme, accent_color: look.accent, hero_autoplay: hero.checked, cover_accent: cover.checked }) };
  }

  function foldersEditor(initial) {
    let folders = [...initial];
    const list = h('div', { class: 'cinema-link-list', id: 'cin-folders' });
    const input = h('input', { type: 'text', id: 'cin-folder-new', placeholder: 'D:\\Movies', spellcheck: 'false' });
    const draw = () => put(list, ...(folders.length ? folders.map((f) => h('div', { class: 'cinema-link-row' },
      h('span', { text: f, title: f }),
      h('button', { class: 'btn ghost', type: 'button', text: T('cset.folder_remove'), onclick: () => { folders = folders.filter((x) => x !== f); draw(); } })))
      : [h('p', { class: 'muted', text: T('cset.folders_none') })]));
    const add = () => {
      const v = input.value.trim();
      if (v && !folders.includes(v)) folders.push(v);
      input.value = '';
      draw();
    };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); add(); } });
    draw();
    const el = h('div', {}, list, h('div', { class: 'inline' }, input,
      h('button', { class: 'btn', type: 'button', id: 'cin-folder-add', text: T('cset.folder_add'), onclick: add })));
    // o que ficou digitado sem clicar em Adicionar também vale ao salvar
    return { el, value: () => { if (input.value.trim()) add(); return folders; } };
  }

  async function view(root, queryParams) {
    setBackdrop(null, 'cinema');
    const [cfg, st] = await Promise.all([api('/api/config'), api('/api/status')]);
    const c = cfg.cinema;
    let addons = [];
    if (cfg.is_local) { try { addons = (await api('/api/cinema/addons')).addons; } catch { /* lista indisponível */ } }
    if (!root.isConnected) return;

    const look = lookPanel(cfg);
    const metaLang = select('cin-meta-lang', [['', T('cset.meta_lang_ui')],
      ...window.AiyoriI18n.codes().map((code) => [code, window.AiyoriI18n.names[code]])], c.metadata_lang || '');

    // ---- streaming & player
    const mode = select('cin-mode', [['stream', T('movies.mode_stream')], ['aria2', T('movies.mode_download')]],
      c.playback_mode === 'stream' ? 'stream' : 'aria2');
    const quality = select('cin-quality', [['any', T('cset.any')], ['2160p', '4K / 2160p'], ['1080p', '1080p'], ['720p', '720p']], c.preferred_quality);
    const audio = select('cin-audio', [['any', T('cset.any')], ['pt-BR', T('cset.audio_pt')], ['en', T('cset.audio_en')],
      ['original', T('cset.audio_original')]], c.preferred_audio);
    const subs = check('cin-addon-subs', c.auto_addon_subs !== false);
    const engine = select('cin-engine', [['aria2', T('cset.engine_aria2')], ['torrserver', 'TorrServer']], c.torrserver_url ? 'torrserver' : 'aria2');
    const torr = h('input', { type: 'text', id: 'cin-torr', value: c.torrserver_url || '', placeholder: 'http://127.0.0.1:8090', spellcheck: 'false' });
    const torrRow = field(T('movies.addons_torr'), torr, T('cset.torr_help'));
    const syncEngine = () => { torrRow.hidden = engine.value !== 'torrserver'; };
    engine.addEventListener('change', () => { if (engine.value === 'torrserver' && !torr.value) torr.value = 'http://127.0.0.1:8090'; syncEngine(); });
    syncEngine();
    const torrValue = () => (engine.value === 'torrserver' ? torr.value.trim() : '');
    const engineOut = output('cin-engine-result');
    const engineBtn = action('cin-engine-test', T('cset.engine_test'), engineOut, async () => {
      const r = await api('/api/cinema/engine/test', { method: 'POST', body: { torrserver_url: torrValue() } });
      if (r.engine === 'aria2') say(engineOut, T('cset.engine_aria2_ok'));
      else say(engineOut, r.ok ? T('cset.engine_ok', { version: r.version }) : T('cset.engine_fail', { err: r.error }), !r.ok);
    });
    const prewarm = check('cin-prewarm', (cfg.is_local ? cfg.player : window.AiyoriPrefs.get()).prewarm_next !== false);
    prewarm.addEventListener('change', () => window.AiyoriPrefs.set({ prewarm_next: prewarm.checked }));
    const autoNext = check('cin-autonext', !!c.auto_next_enabled);
    const autoNextLimit = select('cin-autonext-limit',
      [['1500K', '1.5 MB/s'], ['3000K', '3 MB/s'], ['5000K', '5 MB/s'], ['0', T('dl.bw_unlimited')]],
      c.auto_next_stream_limit || '1500K');
    const syncAuto = () => { autoNextLimit.disabled = !autoNext.checked; };
    autoNext.addEventListener('change', syncAuto);
    syncAuto();
    const extPl = extPlayerSettings(cfg);
    const tts = ttsSettings(cfg);

    // ---- addons & catálogo
    const active = addons.filter((a) => a.enabled);
    const cinemeta = active.some((a) => a.official);
    const hasKey = () => !!(cfg.tmdb && cfg.tmdb.has_api_key);
    const key = h('input', { id: 'cin-tmdb-key', name: 'aiyori-tmdb-key', type: 'password', autocomplete: 'new-password',
      'data-lpignore': 'true', 'data-1p-ignore': 'true', spellcheck: 'false' });
    const clearKey = check('cin-tmdb-clear', false);
    const clearRow = inline(clearKey, T('set.clear_key'));
    const syncKey = () => { key.placeholder = T(hasKey() ? 'set.key_saved' : 'set.tmdb_key_ph'); clearRow.hidden = !hasKey(); };
    syncKey();
    const keyOut = output('cin-tmdb-result');
    const keyBtn = action('cin-tmdb-test', T('set.tmdb_test'), keyOut, async () => {
      const r = await api('/api/tmdb/test', { method: 'POST', body: { api_key: key.value.trim() } });
      say(keyOut, r.ok ? `TMDB OK (${r.latency_ms} ms)` : r.error, !r.ok);
    });
    const cacheOut = output('cin-cache-result');
    const cacheBtn = action('cin-cache-clear', T('cset.cache_clear'), cacheOut, async () => {
      const r = await api('/api/cinema/cache/clear', { method: 'POST' });
      say(cacheOut, T('cset.cache_cleared', { n: r.removed }));
    });

    // ---- biblioteca & rede
    const folders = foldersEditor(c.library_folders || []);
    const dlDir = h('input', { id: 'cin-dl-dir', type: 'text', value: c.downloads_dir || '', spellcheck: 'false', placeholder: T('cset.dl_dir_ph') });
    const scanOut = output('cin-scan-result');

    let save;
    const ai = engineSettings(cfg, st, () => save());
    const video = videoSettings(cfg);
    const discord = discordSettings(cfg);

    save = async () => {
      try {
        const next = await api('/api/config', { method: 'POST', body: {
          cinema: { ...look.value(), metadata_lang: metaLang.value, playback_mode: mode.value, preferred_quality: quality.value,
            preferred_audio: audio.value, auto_addon_subs: subs.checked, torrserver_url: torrValue(),
            auto_next_enabled: autoNext.checked, auto_next_stream_limit: autoNextLimit.value,
            library_folders: folders.value(), downloads_dir: dlDir.value.trim() },
          tmdb: { api_key: key.value.trim(), clear_api_key: clearKey.checked },
          tts: tts.value(),
          ...extPl.value(),
          ...video.value(),
          discord_rpc: discord.value(),
          llm: ai.value() } });
        Object.assign(cfg, next);
        key.value = '';
        clearKey.checked = false;
        syncKey();
        ai.sync();
        toast(T('set.saved'), 'ok');
        video.refresh();
        tts.sync();
        discord.sync();
        await window.AiyoriPrefs.load(true);
        ai.showState(await refreshStatus());
        return true;
      } catch (e) { toast(e.message, 'bad'); return false; }
    };

    const scanCinema = async () => {
      say(scanOut, T('cset.scanning'));
      try {
        const r = await api('/api/cinema/library/scan', { method: 'POST' });
        const text = T('cset.scan_done', { n: r.files });
        say(scanOut, text);
        toast(text, 'ok');
      } catch (e) { say(scanOut, e.message, true); toast(e.message, 'bad'); }
    };
    const saveAndScan = async () => { if (await save()) await scanCinema(); };

    ai.el.insertBefore(h('p', { class: 'muted', text: T('cset.ai_shared') }), ai.el.children[1] || null);

    const tabs = settingsTabs([
      ['cinema', 'cset.tab.cinema', [uiLanguagePanel({ helpKey: 'cset.ui_lang_help', noteKey: 'cset.ui_lang_note' }),
        panel(T('cset.catalog_lang'), field(T('cset.meta_lang'), metaLang, T('cset.meta_lang_help'))), look.el]],
      ['streaming', 'cset.tab.streaming', [
        panel(T('cset.sources'), field(T('movies.mode_label'), mode), field(T('cset.quality'), quality),
          field(T('cset.audio'), audio, T('cset.pref_help')), inline(subs, T('cset.addon_subs'))),
        panel(T('cset.local_engine'), field(T('cset.engine'), engine), torrRow,
          cfg.is_local ? h('div', { class: 'inline' }, engineBtn) : null, engineOut),
        extPl.el,
        panel(T('cset.series'),
          inline(prewarm, T('set.prewarm_next')), h('small', { class: 'muted', text: T('set.prewarm_next_d') }),
          inline(autoNext, T('cset.auto_next')), h('small', { class: 'muted', text: T('cset.auto_next_d') }),
          field(T('cset.auto_next_limit'), autoNextLimit, T('dl.auto_next_limit_d'))),
        tts.el]],
      ['library', 'cset.tab.library', [
        panel(T('cset.folders'), h('p', { class: 'muted', text: T('cset.folders_help') }), folders.el,
          cfg.is_local ? h('div', { class: 'inline' }, h('button', { class: 'btn', type: 'button', id: 'cin-scan', text: T('cset.scan'), onclick: saveAndScan })) : null,
          scanOut),
        panel(T('cset.downloads'), field(T('cset.dl_dir'), dlDir, T('cset.dl_dir_help'))),
        panel(T('cset.metadata'), h('p', { class: 'muted', text: T(cinemeta ? 'cset.cinemeta_on' : 'cset.cinemeta_off') }),
          field(T('movies.addons_tmdb'), key, T('set.tmdb_help')), clearRow,
          cfg.is_local ? h('div', { class: 'inline' }, keyBtn, cacheBtn) : null, keyOut, cacheOut),
        panel(T('plg.settings_title'),
          h('p', { class: 'muted', text: T('cset.addons_active', { n: active.length }) }),
          h('div', { class: 'cinema-rel-meta' }, active.map((a) => h('span', { class: 'tbadge', text: a.name }))),
          h('div', { class: 'inline' },
            h('a', { class: 'btn primary', href: '#/movies/plugins', id: 'cin-plugins-manage', text: T('plg.settings_cta') }))),
        mobileSettings(cfg)]],
      ['system', 'cset.tab.system', [ai.el, discord.el, video.el,
        cfg.is_local ? dataPanel(st.version) : null]],
    ], queryParams.get('tab'), TAB_LS);

    const wnBtn = h('button', {
      class: 'btn ghost sm',
      type: 'button',
      id: 'cin-whats-new',
      text: T('wn.open_btn'),
      onclick: () => { if (window.AiyoriWhatsNew) window.AiyoriWhatsNew.open(st.version); },
    });
    put(root, h('h2', { text: T('cset.title') }), tabs,
      h('div', { class: 'inline settings-save' },
        cfg.is_local ? h('button', { class: 'btn primary', type: 'button', id: 'cin-save', text: T('cset.save'), onclick: save }) : null,
        cfg.is_local ? h('button', { class: 'btn ghost', type: 'button', id: 'cin-save-scan', text: T('cset.save_scan'), onclick: saveAndScan }) : null,
        h('span', { class: 'muted', text: cfg.is_local ? `Aiyori Hub v${st.version}` : T('cset.local_only') }),
        wnBtn));
  }

  window.AiyoriCinemaSettings = { view };
})();
