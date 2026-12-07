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

  function applyCustomAccent(hex, light) {
    const root = document.documentElement.style;
    VARS.forEach((name) => root.removeProperty(name));
    const vars = accentVars(hex, light);
    if (vars) Object.entries(vars).forEach(([k, v]) => root.setProperty(k, v));
    return !!vars;
  }

  window.AiyoriAccent = { HEX, VARS, accentVars, applyCustomAccent, valid: (v) => HEX.test(v || '') };

  try {
    const t = localStorage.getItem('aiyori-hub-theme');
    if (t === 'aiyori' || t === 'dark' || t === 'light') {
      document.documentElement.dataset.theme = t;
      const cs = document.querySelector('meta[name="color-scheme"]');
      if (cs) cs.content = t === 'light' ? 'light' : 'dark';
      const tc = document.querySelector('meta[name="theme-color"]');
      if (tc) tc.content = t === 'light' ? '#F5F7FB' : (t === 'dark' ? '#0B0B0E' : '#0E111B');
    }
    const a = localStorage.getItem('aiyori-hub-accent');
    if (HEX.test(a || '')) applyCustomAccent(a, t === 'light');
  } catch { /* ignore storage errors */ }
})();
