'use strict';
/* Roda antes do CSS pintar: tema e cor de destaque personalizada do localStorage (sem flash). */
(() => {
  const HEX = /^#[0-9a-fA-F]{6}$/;
  const VARS = ['--accent', '--accent-hover', '--brand', '--brand-600', '--brand-400', '--brand-200',
    '--brand-rgb', '--accent-rgb', '--accent-soft', '--on-accent', '--on-brand'];
  const rgbOf = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const toHex = (rgb) => `#${rgb.map((v) => Math.round(Math.min(255, Math.max(0, v))).toString(16).padStart(2, '0')).join('')}`;
  const mix = (rgb, to, t) => rgb.map((v) => v + (to - v) * t);
  /** Luminância relativa WCAG 2.x (0 = preto, 1 = branco). */
  const lum = (rgb) => {
    const [r, g, b] = rgb.map((v) => { const c = v / 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  /** Texto legível sobre a cor: escuro em cores claras (amarelo, ciano), branco nas escuras. */
  const onColor = (rgb) => ((lum(rgb) + 0.05) / 0.05 >= 1.05 / (lum(rgb) + 0.05) ? '#0B0F19' : '#FFFFFF');

  /** Variáveis CSS derivadas de um #RRGGBB; null se o valor não for hex válido. */
  function accentVars(hex, light) {
    if (!HEX.test(hex || '')) return null;
    const base = rgbOf(hex);
    const accent = light ? (lum(base) > 0.3 ? mix(base, 0, 0.45) : base) : mix(base, 255, 0.35);
    return {
      '--brand': toHex(base), '--brand-600': toHex(mix(base, 0, 0.25)),
      '--brand-400': toHex(accent), '--brand-200': toHex(light ? mix(accent, 0, 0.2) : mix(base, 255, 0.7)),
      '--accent': toHex(accent), '--accent-hover': toHex(light ? mix(accent, 0, 0.2) : mix(base, 255, 0.6)),
      '--brand-rgb': base.join(','), '--accent-rgb': accent.map(Math.round).join(','),
      '--accent-soft': `rgba(${accent.map(Math.round).join(',')}, .16)`,
      '--on-accent': onColor(accent), '--on-brand': onColor(base),
    };
  }

  function clearInline() {
    const root = document.documentElement.style;
    [...VARS, ...CINEMA_VARS].forEach((name) => root.removeProperty(name));
  }

  // Aparência própria do Cinema: só vale com data-app-mode="cinema" e nunca toca nas chaves dos Animes
  const CINEMA_VARS = ['--brand-500', '--subtle-hi', '--on-image-accent'];
  const CINEMA_LS = 'aiyori-hub-cinema-look';
  const CINEMA_BG = { crimson: '#070709', obsidian: '#121316', midnight: '#050914' };
  const CINEMA_ACCENTS = { crimson: '#E50914', ruby: '#C2185B', amber_gold: '#D4A017', platinum: '#C3C7D1' };

  function savedCinemaLook() {
    try { return JSON.parse(localStorage.getItem(CINEMA_LS)) || {}; } catch { return {}; }
  }

  /** Aplica o tema/destaque salvos (ou uma prévia, sem gravar). Fora do Cinema não faz nada. */
  function applyCinemaLook(preview) {
    const html = document.documentElement;
    if (html.dataset.appMode !== 'cinema') return;
    const look = { ...savedCinemaLook(), ...(preview || {}) };
    clearInline();
    const theme = CINEMA_BG[look.theme] ? look.theme : 'crimson';
    html.dataset.cinemaTheme = theme;
    html.toggleAttribute('data-cinema-cover', !!look.cover);
    const tc = document.querySelector('meta[name="theme-color"]');
    if (tc) tc.content = CINEMA_BG[theme];
    const hex = HEX.test(look.accent || '') ? look.accent : CINEMA_ACCENTS[look.accent];
    if (!hex || hex === CINEMA_ACCENTS.crimson) return;        // carmesim = o CSS padrão
    const vars = accentVars(hex, false);
    const extra = { '--brand-500': vars['--brand'], '--subtle-hi': `rgba(${vars['--brand-rgb']}, .16)`, '--on-image-accent': vars['--accent'] };
    Object.entries({ ...vars, ...extra }).forEach(([k, v]) => html.style.setProperty(k, v));
  }

  function setCinemaLook(patch) {
    try { localStorage.setItem(CINEMA_LS, JSON.stringify({ ...savedCinemaLook(), ...patch })); } catch { /* cota cheia */ }
    applyCinemaLook(patch);
  }

  function applyCustomAccent(hex, light) {
    clearInline();
    const vars = accentVars(hex, light);
    if (vars) {
      const root = document.documentElement.style;
      Object.entries(vars).forEach(([k, v]) => root.setProperty(k, v));
    }
    return !!vars;
  }

  function setAppMode(mode) {
    const html = document.documentElement;
    const cs = document.querySelector('meta[name="color-scheme"]');
    const tc = document.querySelector('meta[name="theme-color"]');
    if (mode === 'cinema') {
      html.dataset.appMode = 'cinema';
      if (cs) cs.content = 'dark';
      applyCinemaLook();
    } else {
      delete html.dataset.appMode;
      delete html.dataset.cinemaTheme;
      html.removeAttribute('data-cinema-cover');
      restoreSaved();
    }
  }

  /** Tema e destaque salvos, direto do DOM/localStorage: não depende de /api/config ter respondido. */
  function restoreSaved() {
    clearInline();
    let t = null; let a = null;
    try { t = localStorage.getItem('aiyori-hub-theme'); a = localStorage.getItem('aiyori-hub-accent'); } catch { /* sem storage */ }
    if (!['aiyori', 'dark', 'light'].includes(t)) t = document.documentElement.dataset.theme || 'aiyori';
    document.documentElement.dataset.theme = t;
    const cs = document.querySelector('meta[name="color-scheme"]');
    if (cs) cs.content = t === 'light' ? 'light' : 'dark';
    const tc = document.querySelector('meta[name="theme-color"]');
    if (tc) tc.content = t === 'light' ? '#F5F7FB' : (t === 'dark' ? '#0B0B0E' : '#0E111B');
    if (HEX.test(a || '')) applyCustomAccent(a, t === 'light');
  }

  window.AiyoriAccent = { HEX, VARS, accentVars, applyCustomAccent, clearInline, setAppMode, applyCinemaLook, setCinemaLook, CINEMA_ACCENTS, valid: (v) => HEX.test(v || '') };

  try {
    const t = localStorage.getItem('aiyori-hub-theme');
    if (t === 'aiyori' || t === 'dark' || t === 'light') {
      document.documentElement.dataset.theme = t;
    }
    const isCinema = (location.hash || '').startsWith('#/movies');
    if (isCinema) {
      setAppMode('cinema');
    } else {
      if (t === 'aiyori' || t === 'dark' || t === 'light') {
        const cs = document.querySelector('meta[name="color-scheme"]');
        if (cs) cs.content = t === 'light' ? 'light' : 'dark';
        const tc = document.querySelector('meta[name="theme-color"]');
        if (tc) tc.content = t === 'light' ? '#F5F7FB' : (t === 'dark' ? '#0B0B0E' : '#0E111B');
      }
      const a = localStorage.getItem('aiyori-hub-accent');
      if (HEX.test(a || '')) applyCustomAccent(a, t === 'light');
    }
  } catch { /* ignore storage errors */ }
})();
