/* Aiyori Hub — wizard de boas-vindas (5 passos), sobre o mesmo config.json do app e do player. */
'use strict';

(() => {
  const T = (key, params) => window.t(key, params);
  const ABSOLUTE = /^([a-z]:[\\/]|\\\\|\/)/i;
  let dlg = null;
  let draft = null;
  let cfg = null;
  let voiceCatalog = null;
  let extPlayers = null;
  let envDiag = null;
  let aiTestState = null;
  let step = 0;
  let busy = false;

  const hub = () => window.AiyoriHub;
  const h = (...a) => window.AiyoriHub.h(...a);

  function statusSvg(ok) {
    const svg = hub().svgIcon(ok
      ? [['circle', { cx: '12', cy: '12', r: '9' }], ['path', { d: 'm8.5 12.5 2.4 2.4 4.8-5.4' }]]
      : [['circle', { cx: '12', cy: '12', r: '9' }], ['path', { d: 'M12 8v5M12 16.5h.01' }]]);
    svg.setAttribute('class', 'ico-svg ob-diag-ico');
    return svg;
  }

  /** Grupo de cards de escolha única, ligado a draft[key]. */
  function cards(legend, key, options, after) {
    return h('div', { class: 'ob-group', role: 'radiogroup', 'aria-label': legend }, h('span', { class: 'ob-legend', text: legend }),
      h('div', { class: 'ob-cards' }, options.map(([value, name, desc]) =>
        h('button', { type: 'button', class: 'ob-card', role: 'radio', 'aria-checked': String(draft[key] === value),
          'data-pick': `${key}:${value}`,
          onclick: () => { draft[key] = value; if (after) after(value); render(`${key}:${value}`); } },
        h('b', { text: name }), desc ? h('small', { text: desc }) : null))));
  }

  function toggle(key, name, desc) {
    return h('button', { type: 'button', class: 'ob-toggle', role: 'switch', 'aria-checked': String(!!draft[key]), 'data-pick': key,
      onclick: () => { draft[key] = !draft[key]; render(key); } },
    h('span', {}, h('b', { text: name }), h('small', { text: desc })), h('i', { 'aria-hidden': 'true' }));
  }

  function select(key, legend, pairs, after) {
    const el = h('select', { 'data-pick': key, onchange: (e) => { draft[key] = e.target.value; if (after) after(e.target.value); } },
      pairs.map(([k, t]) => h('option', { value: k, text: t })));
    el.value = draft[key];
    return h('label', { class: 'ob-field' }, h('span', { class: 'ob-legend', text: legend }), el);
  }

  function voiceBlock() {
    if (!voiceCatalog) return null;
    const vLang = draft.source && draft.source !== 'auto' ? draft.source : (draft.voice_lang || 'en');
    const entry = voiceCatalog[vLang] || voiceCatalog.en;
    if (!entry) return null;
    const picked = draft.tts_voices[vLang] || entry.voices[0].id;
    const preview = (v, e) => {
      e.stopPropagation();
      if (window.AiyoriTTS) window.AiyoriTTS.previewVoice(vLang, v.id, { engine: draft.tts_engine, sample: v.sample_text });
    };
    const engBtns = [['edge', T('tts.edge_short')], ['kokoro', T('tts.kokoro_short')]].map(([id, lbl]) =>
      h('button', { type: 'button', class: 'ob-seg-btn', role: 'radio', 'aria-checked': String(draft.tts_engine === id),
        'data-pick': `tts_eng:${id}`, text: lbl, onclick: () => { draft.tts_engine = id; render(`tts_eng:${id}`); } }));
    return h('div', { class: 'ob-voice-box' },
      h('div', { class: 'ob-voice-head' },
        h('span', { class: 'ob-legend', text: `${T('ob.voice_title')} · ${entry.label}` }),
        h('div', { class: 'ob-seg', role: 'radiogroup', 'aria-label': T('tts.engine') }, engBtns)),
      h('div', { class: 'ob-voice-list', role: 'radiogroup', 'aria-label': T('ob.voice_title') },
        entry.voices.map((v) => h('div', { class: 'ob-voice-card', role: 'radio', tabindex: '0',
          'aria-checked': String(picked === v.id), 'data-pick': `voice:${v.id}`,
          onclick: () => { draft.tts_voices[vLang] = v.id; render(`voice:${v.id}`); },
          onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); draft.tts_voices[vLang] = v.id; render(`voice:${v.id}`); } } },
        h('span', { class: 'ob-voice-meta' },
          h('b', { text: v.label }),
          h('small', { text: `${v.accent} · ${v.style_tag}` })),
        h('button', { type: 'button', class: 'btn ghost ob-voice-preview', text: T('tts.preview'),
          onclick: (e) => preview(v, e) })))),
      draft.tts_engine === 'kokoro' ? h('small', { class: 'muted', text: T('ob.kokoro_note') }) : null);
  }

  const accentCards = () => Object.keys(window.AiyoriPrefs.ACCENTS).map((k) => [k, window.AiyoriPrefs.accentName(k)]);
  const themeCards = () => [
    ['aiyori', T('theme.aiyori'), T('theme.aiyori_d')],
    ['dark', T('theme.dark'), T('theme.dark_d')],
    ['light', T('theme.light'), T('theme.light_d')],
  ];
  const onOff = () => [['off', T('common.off')], ['button', T('menu.skip_button'), T('ob.skip_btn_d')], ['auto', T('menu.skip_auto'), T('ob.skip_auto_d')]];

  function playbackBlock() {
    const modeCards = cards(T('ob.playback_title'), 'playback_mode', [
      ['web', T('ob.playback_web'), T('ob.playback_web_d')],
      ['external', T('ob.playback_ext'), T('ob.playback_ext_d')],
    ]);
    if (draft.playback_mode !== 'external') return [modeCards];
    const det = extPlayers || {};
    const optLabel = (id, name) => {
      if (id === 'custom') return [id, name, T('ob.ext_custom_d')];
      const info = det[id];
      const desc = !extPlayers ? T('a.detecting') : (info && info.available ? T('ob.ext_detected') : T('ob.ext_not_found'));
      return [id, name, desc];
    };
    const playerPicker = cards(T('ext.player_label'), 'external_player', [
      optLabel('mpv', 'MPV'),
      optLabel('vlc', 'VLC'),
      optLabel('mpchc', 'MPC-HC'),
      optLabel('custom', T('ext.custom')),
    ], (val) => {
      if (val !== 'custom' && det[val] && det[val].available) draft.external_player_path = det[val].path;
      else if (val === 'custom' && det[draft.external_player]) draft.external_player_path = '';
    });
    const selInfo = det[draft.external_player];
    const needPath = draft.external_player === 'custom' || (extPlayers && !(selInfo && selInfo.available));
    const pathField = needPath ? h('label', { class: 'ob-field' },
      h('span', { class: 'ob-legend', text: T('ext.path_label') }),
      h('input', { type: 'text', 'data-pick': 'external_player_path', placeholder: T('ext.path_ph'),
        value: draft.external_player_path, spellcheck: 'false',
        oninput: (e) => { draft.external_player_path = e.target.value; } })) : null;
    return [modeCards, playerPicker, pathField];
  }

  function diagBlock() {
    const media = envDiag && envDiag.media ? envDiag.media : null;
    const aria = envDiag && envDiag.aria2 ? envDiag.aria2 : null;
    const row = (id, title, ok, detail, action = null) => h('div', { class: `ob-diag-row ${ok === null ? 'wait' : (ok ? 'ok' : 'warn')}`, id },
      statusSvg(ok !== false),
      h('span', { class: 'ob-diag-txt' },
        h('b', { text: title }),
        h('small', { text: detail })),
      action);

    const ffDetail = !media ? T('ob.diag_checking')
      : (media.ffmpeg ? (media.encoder_label ? T('ob.diag_ffmpeg_ok', { enc: media.encoder_label }) : T('ob.diag_ffmpeg_ok_plain'))
        : T('ob.diag_ffmpeg_miss'));
    const ariaBusy = aria && (aria.state === 'downloading' || aria.state === 'extracting');
    const ariaDetail = !aria ? T('ob.diag_checking')
      : (aria.available ? T('ob.diag_aria2_ok')
        : (ariaBusy ? T('dl.aria_busy', { pct: Math.round(Number(aria.percent) || 0) })
          : (aria.state === 'error'
            ? (aria.error_code === 'unsupported_platform' ? T('dl.aria_unsupported') : T('dl.aria_err', { err: aria.error || aria.error_code || 'error' }))
            : T('ob.diag_aria2_miss'))));

    let ariaAct = null;
    if (aria && !aria.available && cfg && cfg.is_local && aria.supported !== false) {
      ariaAct = h('button', {
        type: 'button',
        class: 'btn ghost ob-diag-act',
        id: 'ob-aria2-install',
        disabled: !!ariaBusy,
        text: ariaBusy ? T('dl.aria_busy', { pct: Math.round(Number(aria.percent) || 0) }) : T('dl.aria_install'),
        onclick: async () => {
          const poll = async () => {
            if (!dlg || step !== 2) return;
            try {
              const st = await hub().api('/api/tools/aria2/status');
              envDiag = { ...(envDiag || {}), aria2: st };
              render();
              if (st.state === 'downloading' || st.state === 'extracting') setTimeout(poll, 1200);
              else if (st.available) hub().toast(T('dl.aria_installed'), 'ok');
            } catch { /* ignora erro transitório no polling */ }
          };
          try {
            const st = await hub().api('/api/tools/aria2/install', { method: 'POST' });
            envDiag = { ...(envDiag || {}), aria2: st };
            render();
            if (st.state === 'downloading' || st.state === 'extracting') setTimeout(poll, 1200);
          } catch (e) {
            hub().toast(e.message, 'bad');
          }
        },
      });
    }

    const essential = h('div', { class: 'ob-diag-box', id: 'ob-diag-essential' },
      h('span', { class: 'ob-legend', text: T('ob.diag_essential') }),
      row('ob-diag-ffmpeg', T('ob.diag_ffmpeg'), media ? !!media.ffmpeg : null, ffDetail),
      row('ob-diag-aria2', T('ob.diag_aria2'), aria ? !!aria.available : null, ariaDetail, ariaAct));

    const providers = (cfg && cfg.llm && cfg.llm.providers) || [
      { id: 'gemini', label: 'Gemini', has_api_key: false },
      { id: 'groq', label: 'Groq', has_api_key: false },
    ];
    const curProv = providers.find((p) => p.id === draft.llm_provider) || providers[0];
    const keyInput = h('input', {
      type: 'password', id: 'ob-ai-key', autocomplete: 'off', spellcheck: 'false',
      placeholder: curProv && curProv.has_api_key ? T('ob.diag_key_saved') : T('ob.diag_key_ph'),
      value: draft.llm_key,
      oninput: (e) => { draft.llm_key = e.target.value; },
    });
    const testBtn = h('button', {
      type: 'button', class: 'btn ghost', id: 'ob-ai-test',
      text: aiTestState && aiTestState.busy ? T('ob.diag_testing') : T('ob.diag_test'),
      disabled: !!(aiTestState && aiTestState.busy),
      onclick: async () => {
        const key = draft.llm_key.trim();
        if (!key && !(curProv && curProv.has_api_key)) {
          aiTestState = { ok: false, text: T('ob.diag_test_empty') };
          render();
          return;
        }
        aiTestState = { busy: true, text: T('ob.diag_testing') };
        render();
        try {
          const patch = { provider: draft.llm_provider };
          if (key) patch.api_key = key;
          await hub().api('/api/config', { method: 'POST', body: { llm: patch } });
          cfg = await window.AiyoriPrefs.load(true);
          const r = await hub().api('/api/engine/test', { method: 'POST' });
          aiTestState = r.ok
            ? { ok: true, text: T('ob.diag_test_ok', { label: r.label, ms: r.latency_ms }) }
            : { ok: false, text: r.error || T('a.error') };
        } catch (e) {
          aiTestState = { ok: false, text: e.message };
        }
        render();
      },
    });
    const provSel = h('select', { id: 'ob-ai-provider', onchange: (e) => { draft.llm_provider = e.target.value; aiTestState = null; render(); } },
      providers.map((p) => h('option', { value: p.id, text: p.label })));
    provSel.value = draft.llm_provider;

    const aiInner = [
      h('p', { class: 'muted ob-hint', text: T('ob.diag_opt_note') }),
      h('div', { class: 'ob-row' },
        h('label', { class: 'ob-field' }, h('span', { class: 'ob-legend', text: T('ob.diag_provider') }), provSel),
        h('label', { class: 'ob-field' }, h('span', { class: 'ob-legend', text: T('ob.diag_key') }), keyInput)),
      h('div', { class: 'ob-diag-actions' },
        testBtn,
        aiTestState && aiTestState.text
          ? h('small', { id: 'ob-ai-result', class: aiTestState.busy ? 'muted' : (aiTestState.ok ? 'ob-ok' : 'ob-bad'), text: aiTestState.text })
          : null),
    ];

    const optional = draft.student_mode
      ? h('div', { class: 'ob-diag-box ob-diag-opt', id: 'ob-diag-optional' },
          h('span', { class: 'ob-legend', text: T('ob.diag_optional') }), ...aiInner)
      : h('details', { class: 'ob-diag-box ob-diag-opt ob-details', id: 'ob-diag-optional' },
          h('summary', { class: 'ob-summary', text: T('ob.diag_opt_toggle') }),
          h('div', { class: 'ob-details-body' }, ...aiInner));

    return [essential, optional];
  }

  const STEPS = [
    { title: () => T('ob.s1_title'), body: () => [
      cards(T('ob.mode'), 'student_mode', [[false, T('ob.watch'), T('ob.watch_d')], [true, T('ob.study'), T('ob.study_d')]],
        (study) => { draft.sub_display = study ? 'dual' : 'single'; }),
      ...playbackBlock()] },
    { title: () => T('ob.s2_title'), body: () => {
      const langs = Object.entries(hub().LANGS);
      if (!draft.student_mode) {
        return [
          h('p', { class: 'muted ob-hint', text: T('ob.s2_watch_hint') }),
          select('target', T('ob.native'), langs),
          cards(T('ob.audio'), 'audio_pref', [['original', T('ob.audio_orig'), T('ob.audio_orig_d')], ['dub', T('ob.audio_dub'), T('ob.audio_dub_d')]]),
          cards(T('ob.display'), 'sub_display', [['single', T('ob.single'), T('ob.single_d')], ['dual', T('ob.dual'), T('ob.dual_d')]])];
      }
      return [
        h('p', { class: 'muted ob-hint', text: T('ob.s2_hint') }),
        h('div', { class: 'ob-row' }, select('target', T('ob.native'), langs),
          select('source', T('ob.study_lang'), [['auto', T('ob.detect')], ...langs], () => { if (window.AiyoriTTS) window.AiyoriTTS.stop(); render('source'); })),
        voiceBlock(),
        cards(T('ob.audio'), 'audio_pref', [['original', T('ob.audio_orig'), T('ob.audio_orig_d')], ['dub', T('ob.audio_dub'), T('ob.audio_dub_d')]]),
        cards(T('ob.display'), 'sub_display', [['single', T('ob.single'), T('ob.single_d')], ['dual', T('ob.dual'), T('ob.dual_d')]])];
    } },
    { title: () => T('ob.s_env_title'), body: () => diagBlock() },
    { title: () => T('ob.s3_title'), body: () => {
      const input = h('input', { type: 'text', 'data-pick': 'folder', placeholder: 'D:\\Animes', value: draft.folder, spellcheck: 'false',
        oninput: (e) => { draft.folder = e.target.value; } });
      const paths = cfg.library.paths;
      return [
        cards(T('ob.sources'), 'sources', [['local', T('ob.local'), T('ob.local_d')], ['online', T('ob.online'), T('ob.online_d')], ['both', T('ob.both'), T('ob.both_d')]]),
        draft.sources !== 'online' ? h('label', { class: 'ob-field' }, h('span', { class: 'ob-legend', text: T('ob.folder') }), input,
          h('small', { class: 'muted', text: paths.length ? T('ob.in_library', { paths: paths.join(' · ') }) : T('ob.full_path') })) : null,
        draft.sources !== 'local' ? h('p', { class: 'muted', text: T('ob.providers_note') }) : null,
        toggle('auto_play', T('menu.autoplay'), T('ob.autoplay_d')),
        toggle('auto_next', T('menu.autonext'), T('ob.autonext_d')),
        cards(T('ob.skip_title'), 'skip_mode', onOff()),
        cards(T('menu.visual'), 'visual_profile', [['original', T('menu.vp_original')], ['sharp', T('menu.vp_sharp')], ['vivid', T('menu.vp_vivid')], ['soft', T('menu.vp_soft')]])];
    } },
    { title: () => T('ob.s5_title'), body: () => [
      cards(T('theme.label'), 'theme', themeCards(), (id) => window.AiyoriPrefs.applyTheme(id)),
      cards(T('ob.accent'), 'accent', accentCards(), (id) => window.AiyoriPrefs.applyAccent(id)),
      toggle('lan', T('ob.lan'), T('ob.lan_d'))] },
  ];

  /** Seletor segmentado do idioma da INTERFACE (separado do idioma de legendas/tradução): troca na hora e já persiste. */
  function langSwitch() {
    const i18n = window.AiyoriI18n;
    return h('div', { class: 'ob-lang', role: 'radiogroup', 'aria-label': T('ob.app_lang') },
      h('span', { class: 'ob-lang-label' }, h('b', { text: T('ob.app_lang') }), h('small', { class: 'muted', text: T('ob.app_lang_hint') })),
      h('div', { class: 'ob-seg' }, i18n.codes().map((code) => h('button', { type: 'button', class: 'ob-seg-btn', role: 'radio',
        'aria-checked': String(i18n.lang === code), 'data-pick': `ui:${code}`, text: i18n.names[code],
        onclick: () => { window.AiyoriPrefs.setLanguage(code); } }))));
  }

  function render(focus) {
    const last = step === STEPS.length - 1;
    const progress = h('i', {});
    progress.style.width = `${((step + 1) / STEPS.length) * 100}%`;
    dlg.replaceChildren(h('div', { class: 'ob' },
      h('div', { class: 'ob-progress', role: 'progressbar', 'aria-valuemin': '1', 'aria-valuemax': String(STEPS.length),
        'aria-valuenow': String(step + 1), 'aria-label': T('ob.progress') }, progress),
      langSwitch(),
      h('p', { class: 'ob-count muted', text: T('ob.step', { n: step + 1, total: STEPS.length }) }),
      h('h2', { id: 'ob-title', text: STEPS[step].title() }),
      h('div', { class: 'ob-body' }, STEPS[step].body()),
      h('p', { class: 'ob-error', id: 'ob-error', role: 'alert' }),
      h('div', { class: 'ob-actions' },
        h('button', { type: 'button', class: 'btn ghost', id: 'ob-skip', text: T('ob.skip'), onclick: skip }),
        h('span', { class: 'ob-gap' }),
        step > 0 ? h('button', { type: 'button', class: 'btn ghost', id: 'ob-back', text: T('ob.back'), onclick: () => { step--; render(); } }) : null,
        h('button', { type: 'button', class: 'btn primary', id: 'ob-next', text: last ? T('ob.start') : T('ob.next'), onclick: next }))));
    const target = focus ? [...dlg.querySelectorAll('[data-pick]')].find((el) => el.dataset.pick === focus) : dlg.querySelector('#ob-next');
    if (target) target.focus({ preventScroll: true });
  }

  const fail = (text) => { const el = dlg.querySelector('#ob-error'); if (el) el.textContent = text; };
  const badFolder = () => draft.sources !== 'online' && draft.folder.trim() && !ABSOLUTE.test(draft.folder.trim());

  function next() {
    if (step === 3 && badFolder()) { fail(T('ob.bad_folder')); return; }
    if (step < STEPS.length - 1) { step++; render(); } else finish();
  }

  async function save(body) {
    if (busy) return false;
    busy = true;
    try {
      await hub().api('/api/config', { method: 'POST', body });
      await window.AiyoriPrefs.load(true);
      return true;
    } catch (e) { fail(e.message); return false; }
    finally { busy = false; }
  }

  function dismiss() { if (window.AiyoriTTS) window.AiyoriTTS.stop(); dlg.close(); dlg.remove(); dlg = null; }

  /** Pular: só marca como concluído; mantém o idioma escolhido na abertura. */
  async function skip() {
    const ver = (window.AiyoriHub && window.AiyoriHub.getVersion) ? window.AiyoriHub.getVersion() : '';
    if (!(await save({ onboardingCompleted: true, ui_language: window.AiyoriI18n.lang, ...(ver ? { last_seen_version: ver } : {}) }))) return;
    dismiss(); hub().refresh();
  }

  async function finish() {
    const folder = draft.sources !== 'online' ? draft.folder.trim() : '';
    const paths = cfg.library.paths;
    const added = folder && !paths.includes(folder);
    const player = {};
    for (const k of ['student_mode', 'sub_display', 'audio_pref', 'auto_play', 'auto_next', 'skip_mode', 'visual_profile']) player[k] = draft[k];
    const lanChanged = draft.lan !== !!cfg.lan_enabled;
    const llmPatch = draft.llm_key.trim() ? { llm: { provider: draft.llm_provider, api_key: draft.llm_key.trim() } } : {};
    const ver = (window.AiyoriHub && window.AiyoriHub.getVersion) ? window.AiyoriHub.getVersion() : '';
    const ok = await save({ onboardingCompleted: true, ui_language: window.AiyoriI18n.lang, player,
      ...(ver ? { last_seen_version: ver } : {}),
      appearance: { accent: draft.accent, theme: draft.theme },
      playback_mode: draft.playback_mode, external_player: draft.external_player,
      external_player_path: (draft.external_player_path || '').trim(),
      translation: { target: draft.target, source: draft.source }, lan_enabled: draft.lan,
      tts: { engine: draft.tts_engine, voices: draft.tts_voices },
      ...llmPatch,
      ...(added ? { library: { paths: [...paths, folder] } } : {}) });
    if (!ok) return;
    const online = draft.sources !== 'local';
    dismiss();
    if (lanChanged) hub().toast(T('ob.restart_lan'), 'ok');
    if (added) hub().scan();
    if (online) hub().go('#/plugins'); else hub().refresh();
  }

  async function open() {
    if (dlg) return;
    cfg = await window.AiyoriPrefs.load(true);
    if (dlg) return;
    if (!cfg || !cfg.is_local) { hub().toast(T('ob.local_only'), 'bad'); return; }
    const p = window.AiyoriPrefs.get();
    const tts = cfg.tts || {};
    draft = { ...p, theme: (cfg.appearance && cfg.appearance.theme) || p.theme || 'aiyori',
      playback_mode: cfg.playback_mode || 'web', external_player: cfg.external_player || 'mpv',
      external_player_path: cfg.external_player_path || '',
      target: cfg.translation.target, source: cfg.translation.source, lan: !!cfg.lan_enabled, sources: 'local', folder: '',
      tts_engine: tts.engine === 'kokoro' ? 'kokoro' : 'edge', tts_voices: { ...(tts.voices || {}) }, voice_lang: 'en',
      llm_provider: (cfg.llm && cfg.llm.provider) || 'gemini', llm_key: '' };
    envDiag = null;
    aiTestState = null;
    step = 0;
    hub().api('/api/tts/voices').then((d) => { voiceCatalog = d.catalog || null; if (dlg && step === 1) render(); }).catch(() => {});
    hub().api('/api/player/external/detect').then((d) => { extPlayers = d.players || {}; if (dlg && step === 0) render(); }).catch(() => { extPlayers = {}; });
    Promise.all([
      hub().api('/api/status?probe=1').catch(() => null),
      hub().api('/api/downloaders').catch(() => null),
    ]).then(([st, dls]) => {
      const list = (dls && dls.downloaders) || (st && st.downloaders) || [];
      envDiag = {
        media: (st && st.media) || { ffmpeg: false, encoder: '', encoder_label: '' },
        aria2: list.find((x) => x.id === 'aria2') || { available: false },
      };
      if (dlg && step === 2) render();
    });
    dlg = h('dialog', { id: 'onboarding', class: 'ob-dialog', 'aria-labelledby': 'ob-title' });
    const own = dlg;
    own.addEventListener('cancel', (e) => { e.preventDefault(); skip(); });     // Esc = Pular
    own.addEventListener('close', () => { if (dlg === own) { own.remove(); dlg = null; } });
    document.body.append(own);
    render(); dlg.showModal(); render();
  }
  document.addEventListener('DOMContentLoaded', () => window.AiyoriI18n.onChange(() => { if (dlg) render(); }));

  window.AiyoriOnboarding = { open };
  document.addEventListener('DOMContentLoaded', async () => {
    const first = await window.AiyoriPrefs.load();
    if (first && first.is_local && first.onboardingCompleted === false) open();
  });
})();
