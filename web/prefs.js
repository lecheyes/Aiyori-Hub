/* Aiyori Hub — preferências do app e do player. No computador o servidor é a fonte da verdade;
   em aparelho pareado (sem POST /api/config) ficam num override no localStorage. */
'use strict';

(() => {
  const LS = 'aiyori-hub-prefs';
  const LEGACY = 'aiyori-hub-player';       // formato antigo: {student, invert}
  const ACCENTS = {
    sapphire: ['Safira', null],                              // [nome pt (legado), cores]; o nome exibido vem de accentName()
    violet: ['Violeta', ['#B7A8FF', '#DDD5FF', '#6152DF']],
    emerald: ['Esmeralda', ['#8FE3BF', '#C9F5E0', '#0E8F66']],
    rose: ['Rosa', ['#F7A8C0', '#FBD3DF', '#C23A66']],
    amber: ['Âmbar', ['#F4CB7A', '#FBE5B6', '#B7791F']],
  };
  const THEMES = ['aiyori', 'dark', 'light'];
  const THEME_LS = 'aiyori-hub-theme';
  const ACCENT_LS = 'aiyori-hub-accent';     // só a cor personalizada (#RRGGBB), lida por theme-init.js sem flash
  const THEME_META = { aiyori: ['#0E111B', 'dark'], dark: ['#0B0B0E', 'dark'], light: ['#F5F7FB', 'light'] };
  const DEFAULTS = Object.freeze({ student_mode: true, invert: true, auto_play: true, auto_next: false, prewarm_next: true,
    skip_mode: 'button', speed: 1, visual_profile: 'original', sub_display: 'dual', audio_pref: 'original', sub_gap: 8, sub_blur_aux: false, sub_off: false, hide_episode_spoilers: false,
    video_mode: 'auto', video_quality: 'source', accent: 'sapphire', theme: 'aiyori' });

  let cfg = null;
  let state = { ...DEFAULTS };
  let loading = null;
  let pendingLang = null;
  const listeners = new Set();
  const api = (...a) => window.AiyoriHub.api(...a);
  const isLocal = () => !!(cfg && cfg.is_local);
  const isCustom = (id) => window.AiyoriAccent.valid(id);
  const accentName = (id) => (isCustom(id) ? `${window.t('accent.custom')} ${id.toUpperCase()}` : window.t(`accent.${id}`));
  const hasLangChoice = () => { try { return window.AiyoriI18n.valid(localStorage.getItem('aiyori-hub-lang')); } catch { return false; } };

  const read = (key) => { try { return JSON.parse(localStorage.getItem(key)) || null; } catch { return null; } };
  const write = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* cota cheia */ } };

  function applyTheme(id) {
    const t = THEMES.includes(id) ? id : 'aiyori';
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem(THEME_LS, t); } catch { /* cota cheia */ }
    if (document.documentElement.dataset.appMode === 'cinema') {
      window.AiyoriAccent.applyCinemaLook();
      return;
    }
    const [color, scheme] = THEME_META[t];
    const tc = document.querySelector('meta[name="theme-color"]');
    if (tc) tc.content = color;
    const cs = document.querySelector('meta[name="color-scheme"]');
    if (cs) cs.content = scheme;
    applyAccent(state.accent, t);
  }

  function applyAccent(id, themeOverride) {
    const root = document.documentElement.style;
    const isLight = (themeOverride || document.documentElement.dataset.theme || state.theme) === 'light';
    if (isCustom(id)) {
      try { localStorage.setItem(ACCENT_LS, id.toUpperCase()); } catch { /* cota cheia */ }
      if (document.documentElement.dataset.appMode === 'cinema') {
        window.AiyoriAccent.applyCinemaLook();
        return;
      }
      window.AiyoriAccent.applyCustomAccent(id, isLight);
      return;
    }
    try { localStorage.removeItem(ACCENT_LS); } catch { /* sem storage */ }
    window.AiyoriAccent.clearInline();
    if (document.documentElement.dataset.appMode === 'cinema') { window.AiyoriAccent.applyCinemaLook(); return; }
    const colors = (ACCENTS[id] || ACCENTS.sapphire)[1];
    if (!colors) return;
    if (isLight) {
      root.setProperty('--accent', colors[2]);
      root.setProperty('--accent-hover', colors[2]);
      root.setProperty('--brand', colors[2]);
    } else {
      ['--accent', '--accent-hover', '--brand'].forEach((name, i) => root.setProperty(name, colors[i]));
    }
  }

  const emit = () => { applyTheme(state.theme); for (const fn of listeners) fn(state); };

  function body(patch) {
    const { accent, theme, ...player } = patch;
    const appearance = {};
    if (accent) appearance.accent = accent;
    if (theme) appearance.theme = theme;
    return { ...(Object.keys(player).length ? { player } : {}), ...(Object.keys(appearance).length ? { appearance } : {}) };
  }

  /** Migração única das escolhas antigas do navegador para o config do servidor. */
  async function migrate() {
    const old = read(LEGACY);
    if (!old || !isLocal() || !cfg.onboardingCompleted) return;
    if (cfg.player.migrated) { localStorage.removeItem(LEGACY); return; }   // outro navegador já salvou
    const patch = { student_mode: old.student !== false, invert: old.invert !== false };
    if (!patch.student_mode) patch.sub_display = 'single';   // sem modo estudante a legenda era simples
    try { cfg = await api('/api/config', { method: 'POST', body: { player: patch } }); localStorage.removeItem(LEGACY); }
    catch { /* tenta de novo no próximo carregamento */ }
  }

  /** No computador, reenvia o que ficou só no navegador porque o POST falhou. */
  async function flush() {
    const pending = read(LS);
    if (!pending || !isLocal()) return;
    try { cfg = await api('/api/config', { method: 'POST', body: body(pending) }); localStorage.removeItem(LS); }
    catch { /* continua pendente */ }
  }

  function forget(keys) {
    const pending = read(LS);
    if (!pending) return;
    for (const k of keys) delete pending[k];
    if (Object.keys(pending).length) write(LS, pending); else localStorage.removeItem(LS);
  }

  function load(fresh = false) {
    if (loading && !fresh) return loading;
    loading = (async () => {
      try { cfg = await api('/api/config'); await migrate(); await flush(); } catch { loading = null; }
      // idioma da interface: no computador o servidor manda; em aparelho pareado vale a escolha local (se houver)
      if (!pendingLang && cfg && window.AiyoriI18n.valid(cfg.ui_language) && (isLocal() || !hasLangChoice())) {
        window.AiyoriI18n.set(cfg.ui_language);
      }
      if (cfg && cfg.cinema) {
        let local = null;
        try { local = localStorage.getItem('aiyori-hub-cinema-look'); } catch { /* sem storage */ }
        window.AiyoriAccent.setCinemaLook(isLocal() || !local
          ? { theme: cfg.cinema.theme, accent: cfg.cinema.accent_color, cover: cfg.cinema.cover_accent } : {});
      }
      const old = read(LEGACY);
      state = { ...DEFAULTS,
        ...(old && !isLocal() ? { student_mode: old.student !== false, invert: old.invert !== false } : {}),
        ...((cfg && cfg.player) || {}),
        ...(cfg && cfg.appearance ? { accent: cfg.appearance.accent || 'sapphire', theme: cfg.appearance.theme || 'aiyori' } : {}),
        ...(read(LS) || {}) };                     // LAN: override; computador: pendências não salvas
      emit();
      return cfg;
    })();
    return loading;
  }

  /** Aplica na hora; persiste no servidor ou, se não der, só neste aparelho. */
  async function set(patch) {
    state = { ...state, ...patch };
    emit();
    await load();                                    // sem cfg ainda não se sabe se dá para salvar
    if (Object.keys(patch).some((k) => state[k] !== patch[k])) { state = { ...state, ...patch }; emit(); }
    if (isLocal()) {
      try { cfg = await api('/api/config', { method: 'POST', body: body(patch) }); forget(Object.keys(patch)); return; }
      catch (e) { window.AiyoriHub.toast(window.t('prefs.local_only', { err: e.message }), 'bad'); }
    }
    write(LS, { ...(read(LS) || {}), ...patch });
  }

  /** Troca o idioma da interface na hora; no computador também grava ui_language no servidor. */
  async function setLanguage(code) {
    if (!window.AiyoriI18n.valid(code)) return;
    pendingLang = code;
    window.AiyoriI18n.set(code);
    try {
      await load();
      if (!isLocal() || pendingLang !== code) return; // LAN: só neste aparelho (localStorage)
      cfg = await api('/api/config', { method: 'POST', body: { ui_language: code } });
    } catch (e) { window.AiyoriHub.toast(e.message, 'bad'); }
    finally { if (pendingLang === code) pendingLang = null; }
  }

  // antes de /api/config responder, `state` ainda são os padrões: aplicá-los sobrescreveria o tema salvo
  const reapply = () => { if (cfg) applyTheme(state.theme); };

  window.AiyoriPrefs = { load, set, setLanguage, accentName, isCustomAccent: isCustom, get: () => state, config: () => cfg, isLocal, applyAccent, applyTheme, reapply, ACCENTS, THEMES,
    onChange: (fn) => { listeners.add(fn); } };
  document.addEventListener('DOMContentLoaded', () => { load(); });
})();
