/* Aiyori Hub — idioma da INTERFACE (não confundir com idioma de legendas/tradução).
   Dicionários em /lang/<código>.js chamam AiyoriI18n.register(código, {chave: texto}).
   Novo idioma: criar /lang/xx.js, incluir em index.html e acrescentar o código em UI_LANGUAGES (hub/server.py). */
'use strict';

(() => {
  const STORE = 'aiyori-hub-lang';
  const FALLBACK = 'pt-BR';
  const NAMES = { 'pt-BR': 'Português (BR)', en: 'English', es: 'Español', ja: '日本語' };      // sempre no próprio idioma
  const dicts = {};
  const listeners = new Set();

  const valid = (code) => typeof code === 'string' && Object.prototype.hasOwnProperty.call(NAMES, code);
  const stored = () => { try { return localStorage.getItem(STORE); } catch { return null; } };
  const guess = () => {
    const saved = stored();
    if (valid(saved)) return saved;
    const nav = navigator.language || '';
    if (/^en\b/i.test(nav)) return 'en';
    if (/^es\b/i.test(nav)) return 'es';
    if (/^ja\b/i.test(nav)) return 'ja';
    return FALLBACK;
  };

  let lang = guess();
  document.documentElement.lang = lang;

  /** t('chave', {n: 3}) → texto no idioma atual; cai no pt-BR e, por último, na própria chave. `chave_one` vale para n === 1. */
  function t(key, params) {
    const d = dicts[lang] || {};
    const base = dicts[FALLBACK] || {};
    const pick = (k) => (d[k] != null ? d[k] : base[k]);
    let text = params && params.n === 1 && pick(`${key}_one`) != null ? pick(`${key}_one`) : pick(key);
    if (text == null) text = key;
    return params ? text.replace(/\{(\w+)\}/g, (m, k) => (params[k] != null ? String(params[k]) : m)) : text;
  }

  const ATTRS = [['data-i18n-placeholder', 'placeholder'], ['data-i18n-title', 'title'], ['data-i18n-aria', 'aria-label'], ['data-i18n-tip', 'data-tip']];

  /** Atualiza o DOM estático: data-i18n (texto), -placeholder, -title, -aria, -tip. */
  function apply(root = document) {
    for (const el of root.querySelectorAll('[data-i18n]')) el.textContent = t(el.dataset.i18n);
    for (const [attr, target] of ATTRS) {
      for (const el of root.querySelectorAll(`[${attr}]`)) el.setAttribute(target, t(el.getAttribute(attr)));
    }
    const title = root === document ? document.querySelector('title[data-i18n]') : null;
    if (title) document.title = t(title.dataset.i18n);
  }

  /** Troca o idioma na hora (sem recarregar). Quem persiste no servidor é AiyoriPrefs.setLanguage. */
  function set(code) {
    if (!valid(code)) return false;
    const same = code === lang;
    lang = code;
    try { localStorage.setItem(STORE, code); } catch { /* cota cheia */ }
    document.documentElement.lang = code;
    if (same) return true;
    apply();
    for (const fn of listeners) fn(code);
    return true;
  }

  function register(code, strings) { dicts[code] = { ...(dicts[code] || {}), ...strings }; }

  window.t = t;
  /** Erros de addon chegam como `addon:<código>[:detalhe]`; qualquer outro texto passa direto. */
  window.tErr = (msg) => {
    const m = /^addon:([a-z_]+)(?::(.*))?$/.exec(String(msg || ''));
    return m ? t(`addon_err.${m[1]}`, { n: m[2] || '' }) : String(msg || '');
  };
  window.AiyoriI18n = { t, apply, set, register, valid, get lang() { return lang; }, names: NAMES, codes: () => Object.keys(NAMES),
    onChange: (fn) => { listeners.add(fn); return () => listeners.delete(fn); },
    keys: (code) => Object.keys(dicts[code] || {}) };
  document.addEventListener('DOMContentLoaded', () => apply());
})();
