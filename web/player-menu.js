/* Aiyori Hub — menu Settings do player: painel com submenus e valor ativo à direita. */
'use strict';

(() => {
  const T = (key, params) => window.t(key, params);
  const $ = (id) => document.getElementById(id);
  const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];
  // listas montadas na hora (o idioma da interface pode mudar com o menu aberto)
  const ONOFF = () => [[true, T('common.on')], [false, T('common.off')]];
  const SKIP = () => [['off', T('common.off')], ['button', T('menu.skip_button')], ['auto', T('menu.skip_auto')]];
  const VISUAL = () => [['original', T('menu.vp_original')], ['sharp', T('menu.vp_sharp')], ['vivid', T('menu.vp_vivid')], ['soft', T('menu.vp_soft')]];
  const DISPLAY = () => [['single', T('menu.single')], ['dual', T('menu.dual')]];
  const AUDIO_PREF = () => [['original', T('menu.audio_original')], ['dub', T('menu.audio_dub')]];
  const ENCODER = () => [['auto', T('menu.enc_auto')], ['cpu', T('menu.enc_cpu')]];
  const VIDEO_MODE = () => [['auto', T('menu.vm_auto')], ['direct', T('menu.vm_direct')], ['hls', T('menu.vm_hls')]];
  const VIDEO_QUALITY = () => [['source', T('menu.vq_source')], ['1080p', '1080p'], ['720p', '720p'], ['480p', '480p']];

  let ctx = null;
  let stack = [];             // submenus abertos

  const P = () => window.AiyoriPrefs.get();
  const label = (pairs, v) => ((typeof pairs === 'function' ? pairs() : pairs).find(([k]) => k === v) || [null, '—'])[1];
  const speedText = (v) => (v === 1 ? T('menu.normal') : `${String(v).replace('.', ',')}x`);
  const delayText = (v) => `${v > 0 ? '+' : ''}${v.toFixed(1)}s`;

  const choice = (title, pairs, get, set) => ({ get title() { return typeof title === 'function' ? title() : title; }, value: () => label(pairs, get()),
    items: () => (typeof pairs === 'function' ? pairs() : pairs).map(([k, text]) => ({ type: 'radio', text, on: get() === k, run: () => set(k) })) });
  const pref = (title, key, pairs) => choice(title, pairs, () => P()[key], (v) => window.AiyoriPrefs.set({ [key]: v }));
  const toggle = (text, key) => ({ type: 'switch', text, on: !!P()[key], run: () => window.AiyoriPrefs.set({ [key]: !P()[key] }) });
  const action = (text, run) => ({ type: 'action', text, run: () => { close(); run(); } });
  const link = (page) => ({ type: 'page', page, get text() { return page.title; } });

  /** Ligar o Modo Estudante tira a legenda do modo "Simples" (que escondia a tradução): efeito imediato e visível. */
  const studentToggle = () => ({ type: 'switch', text: T('menu.student'), on: !!P().student_mode,
    run: () => window.AiyoriPrefs.set(P().student_mode ? { student_mode: false } : { student_mode: true, sub_display: 'dual' }) });

  const delayRows = (key, name) => [
    { type: 'head', text: `${name()}: ${delayText(ctx.delay(key))}` },
    { type: 'steps', steps: [-0.5, -0.1, 0, 0.1, 0.5].map((d) => ({ text: d ? delayText(d) : T('menu.reset'),
      run: () => ctx.setDelay(key, d ? ctx.delay(key) + d : 0) })) },
  ];

  const pages = {
    speed: choice(() => T('menu.speed'), SPEEDS.map((v) => [v, speedText(v)]), () => P().speed, (v) => window.AiyoriPrefs.set({ speed: v })),
    autoplay: pref(() => T('menu.autoplay'), 'auto_play', ONOFF),
    autonext: pref(() => T('menu.autonext'), 'auto_next', ONOFF),
    skip: pref(() => T('menu.skip'), 'skip_mode', SKIP),
    visual: pref(() => T('menu.visual'), 'visual_profile', VISUAL),
    delay: { get title() { return T('menu.delay'); }, value: () => delayText(ctx.delay('offset')),
      items: () => [...delayRows('offset', () => T('menu.sub_label')), ...delayRows('auxOffset', () => T('menu.only_tr')),
        { type: 'note', text: T('menu.delay_note') }] },
    track: { get title() { return T('menu.track'); }, value: () => (P().sub_off ? T('menu.none_track') : (ctx.tracks().find((t) => t[0] === ctx.track()) || [null, T('menu.none_track')])[1]),
      items: () => [['', T('menu.none_track'), false], ...ctx.tracks()].map(([k, text, disabled]) =>
        ({ type: 'radio', text, disabled, on: (P().sub_off ? '' : ctx.track()) === k, run: () => ctx.setTrack(k) })) },
    display: pref(() => T('menu.display'), 'sub_display', DISPLAY),
    subs: { get title() { return T('menu.style'); }, value: () => (P().student_mode ? T('menu.student') : label(DISPLAY, P().sub_display)),
      items: () => [link(pages.display), studentToggle(), toggle(T('menu.invert'), 'invert'), toggle(T('menu.blur_aux'), 'sub_blur_aux'),
        { type: 'range', text: T('look.bottom'), min: 0, max: 85, step: 1, fmt: (v) => `${v}%`,
          value: () => window.AiyoriLook.delay('bottom'), run: (v) => window.AiyoriLook.set('bottom', v) },
        { type: 'range', text: T('look.sub_gap'), min: -8, max: 40, step: 2, fmt: (v) => `${v}px`,
          value: () => Number(P().sub_gap ?? 8), run: (v) => window.AiyoriPrefs.set({ sub_gap: v }) },
        action(T('menu.font'), ctx.openLook)] },
    appearance: { get title() { return T('menu.appearance'); }, value: () => window.AiyoriPrefs.accentName(P().accent),
      items: () => [...Object.keys(window.AiyoriPrefs.ACCENTS).map((k) =>
        ({ type: 'radio', text: window.AiyoriPrefs.accentName(k), on: P().accent === k, run: () => window.AiyoriPrefs.set({ accent: k }) })),
        ...(window.AiyoriPrefs.isCustomAccent(P().accent) ? [{ type: 'radio', text: window.AiyoriPrefs.accentName(P().accent), on: true, run: () => {} }] : [])] },
    audio: { get title() { return T('menu.audio'); }, value: () => (ctx.audios().find((a) => a[0] === ctx.audio()) || [null, '—'])[1],
      items: () => ctx.audios().map(([k, text]) => ({ type: 'radio', text, on: ctx.audio() === k, run: () => ctx.setAudio(k) })) },
    audiopref: pref(() => T('menu.audiopref'), 'audio_pref', AUDIO_PREF),
    videoMode: choice(() => T('menu.video_mode'), VIDEO_MODE, () => (ctx.videoMode ? ctx.videoMode() : 'auto'), (v) => ctx.setVideoMode && ctx.setVideoMode(v)),
    videoQuality: choice(() => T('menu.video_quality'), VIDEO_QUALITY, () => (ctx.videoQuality ? ctx.videoQuality() : 'source'), (v) => ctx.setVideoQuality && ctx.setVideoQuality(v)),
    encoder: choice(() => T('menu.encoder'), ENCODER, () => (window.AiyoriPrefs.config() || {}).video_encoder || 'auto', ctx_setEncoder),
    prefs: { get title() { return T('menu.prefs'); }, value: () => '',
      items: () => [link(pages.audio), link(pages.audiopref), window.AiyoriPrefs.isLocal() ? link(pages.encoder) : null,
        action(T('menu.shortcuts'), ctx.openHelp),
        window.AiyoriPrefs.isLocal() ? action(T('menu.redo_ob'), ctx.redoOnboarding) : null].filter(Boolean) },
  };

  async function ctx_setEncoder(v) {
    try {
      await window.AiyoriHub.api('/api/config', { method: 'POST', body: { video_encoder: v } });
      await window.AiyoriPrefs.load(true);
      render();
    } catch (e) { window.AiyoriHub.toast(e.message, 'bad'); }
  }

  function root() {
    const skippable = ctx.chapters().some((c) => c.kind !== 'episode');
    const audioCount = ctx.audios().length;
    const base = [pages.speed];
    if (audioCount > 1) base.push(link(pages.audio));
    else if (audioCount === 1) base.push({ type: 'page', page: pages.audio, text: pages.audio.title, disabled: true, value: pages.audio.value() });
    if (ctx.hasMediastream && ctx.hasMediastream()) base.push(link(pages.videoMode), link(pages.videoQuality));
    base.push(pages.autoplay, pages.autonext, pages.skip, pages.visual, pages.appearance, pages.prefs);
    return base
      .map((page) => (page && page.type ? page : (page === pages.skip && !skippable
        ? { type: 'page', page, text: page.title, disabled: true, value: T('menu.no_chapters') }
        : link(page)))).concat(ctx.downloadPhone ? [action(T('off.btn'), ctx.downloadPhone)] : [], [action(T('menu.collapse'), ctx.closePlayer)]);
  }

  function row(item, nav = settingsNav) {
    const { h } = window.AiyoriHub;
    if (item.type === 'head') return h('div', { class: 'pm-head', text: item.text });
    if (item.type === 'note') return h('small', { class: 'pm-note muted', text: item.text });
    if (item.type === 'range') {
      const out = h('output', { class: 'pm-range-out', text: item.fmt(item.value()) });
      const input = h('input', { type: 'range', min: item.min, max: item.max, step: item.step, value: String(item.value()),
        'aria-label': item.text, oninput: (e) => { const v = Number(e.target.value); item.run(v); out.textContent = item.fmt(v); } });
      return h('div', { class: 'pm-range' }, h('span', { class: 'pm-range-head' }, h('span', { text: item.text }), out), input);
    }
    if (item.type === 'steps') {
      return h('div', { class: 'pm-steps' }, item.steps.map((s) =>
        h('button', { type: 'button', class: 'pm-step', text: s.text, onclick: () => { s.run(); nav.render(); } })));
    }
    const attrs = { type: 'button', class: `pm-row ${item.type === 'switch' ? 'pm-switch' : item.type}`, disabled: item.disabled };
    if (item.type === 'radio') { attrs.role = 'menuitemradio'; attrs['aria-checked'] = String(item.on); }
    else if (item.type === 'switch') { attrs.role = 'menuitemcheckbox'; attrs['aria-checked'] = String(item.on); }
    else attrs.role = 'menuitem';
    if (item.type === 'page') attrs['aria-haspopup'] = 'menu';
    attrs.onclick = () => {
      if (item.type === 'page') return nav.push(item.page);
      item.run();
      if (item.type === 'action') return;
      if (item.type === 'radio') nav.pop(); else nav.render();
    };
    const value = item.type === 'page' ? (item.value != null ? item.value : item.page.value()) : null;
    return h('button', attrs, h('span', { class: 'pm-label', text: item.text }),
      value ? h('span', { class: 'pm-value', text: value }) : null,
      item.type === 'page' ? h('span', { class: 'pm-chev', 'aria-hidden': 'true', text: '›' }) : null);
  }

  const settingsNav = { push: (page) => { stack.push(page); render(true); }, pop: () => { stack.pop(); render(true); }, render: () => render(true) };

  function render(focus = false) {
    if (!isOpen()) return;
    const ae = document.activeElement;
    if (!focus && ae && ae.type === 'range' && $('pl-menu').contains(ae)) return;   // não recria o slider enquanto arrasta
    const { h } = window.AiyoriHub;
    const page = stack[stack.length - 1];
    const menu = $('pl-menu');
    menu.replaceChildren(
      page ? h('button', { type: 'button', class: 'pm-back', role: 'menuitem', onclick: back },
        h('span', { 'aria-hidden': 'true', text: '‹' }), h('b', { text: page.title }))
        : h('b', { class: 'pm-title', text: T('menu.title') }),
      ...(page ? page.items() : root()).map((it) => row(it)));
    if (focus) { const first = menu.querySelector('[aria-checked="true"], button:not(:disabled)'); if (first) first.focus({ preventScroll: true }); }
  }

  const isOpen = () => !$('pl-menu').hidden && !$('pl-menu').classList.contains('closing');
  function back() { stack.pop(); render(true); }
  function open() {
    stack = [];
    window.AiyoriHub.showAnimated($('pl-menu'));
    $('pl-gear').classList.add('on'); $('pl-gear').setAttribute('aria-expanded', 'true');
    render();
  }
  function close() {
    if (!isOpen()) return;
    if ($('pl-menu').contains(document.activeElement)) document.activeElement.blur();
    window.AiyoriHub.hideAnimated($('pl-menu'));
    $('pl-gear').classList.remove('on'); $('pl-gear').setAttribute('aria-expanded', 'false');
  }
  /** Esc: volta um nível; na raiz fecha. */
  const escape = () => (stack.length ? back() : close());

  function init(context) {
    ctx = context;
    $('pl-gear').addEventListener('click', () => (isOpen() ? close() : open()));
    window.AiyoriPrefs.onChange(() => render());
    window.AiyoriI18n.onChange(() => render());
  }

  /** Páginas e linhas reaproveitadas pelo menu Legendas (CC): todo item de legenda mora lá. */
  const subtitlePages = () => [pages.track, pages.subs, pages.delay];
  window.AiyoriMenu = { init, open, close, isOpen, escape, refresh: () => render(), pages, subtitlePages, row };
})();
