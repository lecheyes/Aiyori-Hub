/* Aiyori Hub — aparência e sincronia das legendas (escala igual à da extensão Aiyori). */
'use strict';

(() => {
  const T = (key, params) => window.t(key, params);
  const $ = (id) => document.getElementById(id);
  const LS = 'aiyori-hub-look';
  const FONTS = {
    google: ['Google Sans', "'AySans', 'Segoe UI', sans-serif"],
    arial: ['Arial', 'Arial, Helvetica, sans-serif'],
    trebuchet: ['Trebuchet MS', "'Trebuchet MS', sans-serif"],
    verdana: ['Verdana', 'Verdana, sans-serif'],
    segoe: ['Segoe UI', "'Segoe UI', sans-serif"],
    roboto: ['Roboto', 'Roboto, sans-serif'],
    georgia: ['Georgia', 'Georgia, serif'],
    comic: ['Comic Sans', "'Comic Sans MS', cursive"],
  };
  const DEFAULTS = Object.freeze({ font: 'google', bold: true, textColor: '#ffffff', outlineColor: '#000000',
    size: 4, outline: 3, bg: 0, bottom: 6, offset: 0, auxOffset: 0 });
  const SLIDERS = {
    size: ['look.size', 2, 10, 0.25, '%'], outline: ['look.outline', 0, 6, 0.5, 'px'], bg: ['look.bg', 0, 90, 5, '%'],
    bottom: ['look.bottom', 0, 85, 1, '%'], offset: ['look.offset', -5, 5, 0.1, 's'],
    auxOffset: ['look.auxOffset', -10, 10, 0.1, 's'],
  };
  const SYNC_KEYS = new Set(['offset', 'auxOffset']);
  // sync da tradução é por arquivo: cada legenda pronta tem o seu atraso
  const LS_AUX = 'aiyori-hub-auxsync';
  let auxFile = null;
  const auxMap = () => { try { return JSON.parse(localStorage.getItem(LS_AUX)) || {}; } catch { return {}; } };
  const CONTROLS_PX = 104; // faixa ocupada pela barra e pelos controles quando o HUD está visível

  const clamp = (k, v) => {
    const [, min, max] = SLIDERS[k];
    const n = Number(v);
    return Number.isFinite(n) ? Math.round(Math.max(min, Math.min(max, n)) * 100) / 100 : DEFAULTS[k];
  };

  function load() {
    let raw = {};
    try { raw = JSON.parse(localStorage.getItem(LS)) || {}; } catch { /* preferências corrompidas */ }
    const s = { ...DEFAULTS };
    if (FONTS[raw.font]) s.font = raw.font;
    if (typeof raw.bold === 'boolean') s.bold = raw.bold;
    for (const k of ['textColor', 'outlineColor']) if (/^#[0-9a-f]{6}$/i.test(raw[k])) s[k] = raw[k];
    for (const k of Object.keys(SLIDERS)) if (raw[k] !== undefined) s[k] = clamp(k, raw[k]);
    return s;
  }

  let S = load();
  let onSync = () => {};
  const inputs = {};

  function save() {
    const { auxOffset, ...rest } = S;
    localStorage.setItem(LS, JSON.stringify(rest));
    if (!auxFile) return;
    const map = auxMap();
    if (auxOffset) map[auxFile] = auxOffset; else delete map[auxFile];
    try { localStorage.setItem(LS_AUX, JSON.stringify(map)); } catch { /* cota cheia */ }
  }

  /** Troca o arquivo atual: carrega o sync da tradução salvo para ele. */
  function bindFile(fid) {
    auxFile = fid || null;
    S.auxOffset = clamp('auxOffset', (auxFile && auxMap()[auxFile]) || 0);
    if (inputs.auxOffset) show();
  }

  /** Retângulo efetivamente desenhado dentro do <video> (object-fit: contain). */
  function videoRect(vid) {
    const W = vid.clientWidth; const H = vid.clientHeight;
    const vw = vid.videoWidth; const vh = vid.videoHeight;
    if (!vw || !vh || !W || !H) return { left: 0, top: 0, width: W, height: H };
    const k = Math.min(W / vw, H / vh);
    return { left: (W - vw * k) / 2, top: (H - vh * k) / 2, width: vw * k, height: vh * k };
  }

  function layout() {
    const vid = $('pl-video'); const player = $('player');
    if (player.hidden) return;
    const r = videoRect(vid);
    if (!r.height) return;
    const stage = $('pl-stage'); const subs = $('pl-subs');
    stage.style.left = `${vid.offsetLeft + r.left}px`;
    stage.style.top = `${vid.offsetTop + r.top}px`;
    stage.style.width = `${r.width}px`;
    stage.style.height = `${r.height}px`;
    const fs = Math.max(12, (S.size / 100) * r.height);
    subs.style.fontSize = `${fs}px`;
    subs.style.textShadow = outlineShadow(fs);
    let bottom = (S.bottom / 100) * r.height;
    // não deixa a legenda sob a barra de reprodução (mede a altura real de #pl-bottom em desktop/landscape)
    const barEl = $('pl-bottom') || document.querySelector('#player .pl-bottom');
    const seekEl = $('pl-bar') || barEl;
    if (!player.classList.contains('idle') && !isOpen() && seekEl && barEl) {
      const pr = player.getBoundingClientRect();
      const sr = seekEl.getBoundingClientRect();
      const br = barEl.getBoundingClientRect();
      const controlsH = br.height > 0 ? Math.ceil(pr.bottom - sr.top) + 20 : CONTROLS_PX;
      const below = vid.clientHeight - (r.top + r.height);
      bottom = Math.max(bottom, controlsH - below);
    } else {
      bottom = Math.max(bottom, 12);
    }
    const maxBottom = Math.max(12, r.height - (subs.offsetHeight || 48) - 8);
    subs.style.bottom = `${Math.min(bottom, maxBottom)}px`;
  }

  function outlineShadow(fontSize) {
    if (!(S.outline > 0)) return 'none';
    const eff = fontSize ? Math.min(S.outline, Math.max(1.1, fontSize * 0.13)) : S.outline;
    const out = [];
    for (let i = 0; i < 16; i++) {
      const a = (i / 16) * Math.PI * 2;
      out.push(`${(Math.cos(a) * eff).toFixed(1)}px ${(Math.sin(a) * eff).toFixed(1)}px 0 ${S.outlineColor}`);
    }
    return out.join(', ');
  }

  function apply() {
    const subs = $('pl-subs');
    subs.style.fontFamily = FONTS[S.font][1];
    subs.style.fontWeight = S.bold ? '700' : '400';
    subs.style.color = S.textColor;
    subs.style.setProperty('--sub-bg', S.bg > 0 ? `rgba(0, 0, 0, ${S.bg / 100})` : 'transparent');
    subs.style.background = 'transparent';
    applyGap();
    layout();
  }

  /** Espaço entre a linha de cima (tradução/original) e a de baixo: preferência do player (config.json + localStorage). */
  const GAP = { min: -8, max: 40, step: 2, def: 8 };
  const gapValue = () => {
    const v = Number((window.AiyoriPrefs.get() || {}).sub_gap);
    return Number.isFinite(v) ? Math.min(GAP.max, Math.max(GAP.min, Math.round(v / GAP.step) * GAP.step)) : GAP.def;
  };
  function applyGap() {
    const g = gapValue();
    $('pl-subs').style.setProperty('--sub-gap', `${g}px`);
    if (inputs.sub_gap) { inputs.sub_gap.value = String(g); inputs.sub_gapOut.textContent = `${g}px`; }
  }

  function show() {
    inputs.font.value = S.font;
    inputs.bold.checked = S.bold;
    inputs.textColor.value = S.textColor;
    inputs.outlineColor.value = S.outlineColor;
    for (const [k, [, , , , unit]] of Object.entries(SLIDERS)) {
      inputs[k].value = String(S[k]);
      const sync = SYNC_KEYS.has(k);
      inputs[`${k}Out`].textContent = `${sync && S[k] > 0 ? '+' : ''}${sync ? S[k].toFixed(1) : S[k]}${unit}`;
    }
  }

  function set(key, value) {
    S[key] = SLIDERS[key] ? clamp(key, value) : value;
    save(); show(); apply();
    if (SYNC_KEYS.has(key)) onSync();
  }

  function build() {
    const { h } = window.AiyoriHub;
    const row = (label, ...kids) => h('label', { class: 'look-row' }, h('span', { text: label }), ...kids);
    inputs.font = h('select', { id: 'look-font', onchange: (e) => set('font', e.target.value) },
      Object.entries(FONTS).map(([k, [name]]) => h('option', { value: k, text: name })));
    inputs.bold = h('input', { id: 'look-bold', type: 'checkbox', onchange: (e) => set('bold', e.target.checked) });
    for (const k of ['textColor', 'outlineColor']) {
      inputs[k] = h('input', { id: `look-${k}`, type: 'color', oninput: (e) => set(k, e.target.value) });
    }
    const slider = (k) => {
      const [labelKey, min, max, step] = SLIDERS[k];
      inputs[k] = h('input', { id: `look-${k}`, type: 'range', min, max, step, oninput: (e) => set(k, e.target.value) });
      inputs[`${k}Out`] = h('output', { id: `look-${k}-out` });
      return row(T(labelKey), inputs[k], inputs[`${k}Out`]);
    };
    const gapSlider = () => {
      inputs.sub_gap = h('input', { id: 'look-sub_gap', type: 'range', min: GAP.min, max: GAP.max, step: GAP.step,
        oninput: (e) => { const v = Number(e.target.value); window.AiyoriPrefs.set({ sub_gap: v }); } });
      inputs.sub_gapOut = h('output', { id: 'look-sub_gap-out' });
      return row(T('look.sub_gap'), inputs.sub_gap, inputs.sub_gapOut);
    };
    const nudge = (id, text, to, key = 'offset') => h('button', { class: 'btn ghost', type: 'button', id, text, onclick: () => set(key, to()) });
    $('pl-lookbox').replaceChildren(
      h('b', { text: T('look.title') }),
      row(T('look.font'), inputs.font), row(T('look.bold'), inputs.bold),
      row(T('look.text_color'), inputs.textColor), row(T('look.outline_color'), inputs.outlineColor),
      slider('size'), slider('outline'), slider('bg'), slider('bottom'), gapSlider(), slider('offset'),
      h('div', { class: 'look-sync' }, nudge('look-minus', '-0.5s', () => S.offset - 0.5), nudge('look-zero', '0s', () => 0),
        nudge('look-plus', '+0.5s', () => S.offset + 0.5)),
      h('small', { class: 'muted', text: T('look.sync_note') }),
      slider('auxOffset'),
      h('div', { class: 'look-sync' }, nudge('look-aux-minus', '-0.5s', () => S.auxOffset - 0.5, 'auxOffset'),
        nudge('look-aux-zero', '0s', () => 0, 'auxOffset'), nudge('look-aux-plus', '+0.5s', () => S.auxOffset + 0.5, 'auxOffset')),
      h('small', { class: 'muted', text: T('look.aux_note') }),
      h('button', { class: 'btn', type: 'button', id: 'look-reset', text: T('look.reset'),
        onclick: () => { S = { ...DEFAULTS }; save(); show(); window.AiyoriPrefs.set({ sub_gap: GAP.def }); apply(); onSync(); } }));
    show(); applyGap();
  }

  const isOpen = () => !$('pl-lookbox').hidden && !$('pl-lookbox').classList.contains('closing');
  function closePanel() {
    if (!isOpen()) return;
    if ($('pl-lookbox').contains(document.activeElement)) document.activeElement.blur();
    window.AiyoriHub.hideAnimated($('pl-lookbox'));      // fechamento animado (sheet no celular)
    layout();
  }
  function togglePanel() {
    if (isOpen()) { closePanel(); return; }
    window.AiyoriHub.showAnimated($('pl-lookbox'));
    layout();
  }

  function init(syncChanged) {
    onSync = syncChanged || onSync;
    build(); apply();
    window.AiyoriI18n.onChange(() => { build(); apply(); });
    window.AiyoriPrefs.onChange(applyGap);
    const vid = $('pl-video');
    const ro = new ResizeObserver(layout);
    ro.observe(vid);
    ro.observe($('player'));
    for (const ev of ['loadedmetadata', 'resize', 'emptied']) vid.addEventListener(ev, layout);
    document.addEventListener('fullscreenchange', () => requestAnimationFrame(layout));
    window.addEventListener('orientationchange', () => setTimeout(layout, 120));
    new MutationObserver(layout).observe($('player'), { attributes: true, attributeFilter: ['class', 'hidden'] });
    document.addEventListener('pointerdown', (e) => {
      const path = e.composedPath();
      if (isOpen() && !path.includes($('pl-lookbox'))) closePanel();
    }, true);
  }

  window.AiyoriLook = { init, layout, isOpen, closePanel, togglePanel, bindFile, set, delay: (k) => S[k],
    offset: () => S.offset, auxOffset: () => S.auxOffset };
})();
