/* Aiyori Hub — lógica de UX sem DOM próprio (testada em Node): rolagem por rota, paleta, não vistos, Media Session. */
'use strict';

(() => {
  const SEEN_RATIO = 0.9;
  const VISITED = 'aiyoriVisited';
  const MEDIA_ACTIONS = ['play', 'pause', 'seekbackward', 'seekforward', 'previoustrack', 'nexttrack'];

  function createScrollMemory(limit = 60) {
    const map = new Map();
    return {
      save(key, y) {
        map.delete(key);
        map.set(key, y);
        if (map.size > limit) map.delete(map.keys().next().value);
      },
      recall: (key) => map.get(key) || 0,
    };
  }

  /** `true` quando a entrada atual já foi vista (voltar/avançar); senão marca e devolve `false` (ir para frente).
   *  popstate sozinho não serve: ele também dispara ao clicar num link de hash. */
  function visitHistory(history) {
    const state = history.state;
    if (state && state[VISITED]) return true;
    history.replaceState({ ...(state || {}), [VISITED]: true }, '');
    return false;
  }

  const isEditable = (el) => !!el && (['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) || el.isContentEditable === true);

  function isPaletteShortcut(e, editable) {
    if (e.altKey) return false;                       // AltGr = Ctrl+Alt
    const key = String(e.key || '').toLowerCase();
    if (e.ctrlKey || e.metaKey) return key === 'k' && !e.shiftKey;
    return key === '/' && !editable;
  }

  const action = (id, labelKey, href) => ({ id, labelKey, href });
  const PALETTE = {
    anime: [action('home', 'nav.home', '#/library'), action('discover', 'nav.discover', '#/discover'),
      action('cinema', 'mode.cinema_short', '#/movies'), action('calendar', 'nav.calendar', '#/calendar'),
      action('plugins', 'nav.plugins', '#/plugins'), action('downloads', 'nav.downloads', '#/downloads'),
      action('remote', 'nav.remote', '#/remote'), action('settings', 'nav.settings', '#/settings')],
    cinema: [action('home', 'nav.home', '#/movies'), action('discover', 'movies.nav_discover', '#/movies/discover'),
      action('anime', 'mode.anime', '#/library'), action('plugins', 'nav.plugins', '#/movies/plugins'),
      action('downloads', 'nav.downloads', '#/movies/downloads'), action('remote', 'nav.remote', '#/remote'),
      action('settings', 'nav.settings', '#/movies/settings')],
  };
  const paletteActions = (mode) => PALETTE[mode === 'cinema' ? 'cinema' : 'anime'];

  const fold = (s) => String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
  const filterActions = (actions, query, label) => actions.filter((a) => fold(label(a.labelKey)).includes(fold(query)));

  const isSeen = (f) => !!f && f.duration > 0 && f.position / f.duration >= SEEN_RATIO;

  /** Episódios locais ainda não vistos; várias versões do mesmo episódio contam uma vez. */
  function unwatchedCount(files) {
    const seen = new Map();
    for (const f of files || []) {
      const key = f.episode == null ? `id:${f.id}` : `ep:${f.season ?? ''}:${f.episode}`;
      seen.set(key, seen.get(key) || isSeen(f));
    }
    return [...seen.values()].filter((done) => !done).length;
  }

  /** Teclas de mídia do sistema. Sem suporte no navegador, vira um objeto inerte. */
  function createMediaSession(session, Metadata) {
    const usable = !!(session && Metadata && session.setActionHandler);
    const bind = (name, fn) => { try { session.setActionHandler(name, fn || null); } catch { /* ação não suportada */ } };
    return {
      set(meta, handlers) {
        if (!usable) return;
        const art = meta.artwork ? [{ src: meta.artwork }] : [];
        try { session.metadata = new Metadata({ title: meta.title || '', artist: meta.artist || '', album: meta.album || '', artwork: art }); }
        catch { session.metadata = null; }
        for (const name of MEDIA_ACTIONS) bind(name, handlers[name]);
      },
      state(value) { if (usable) session.playbackState = value; },
      clear() {
        if (!usable) return;
        session.metadata = null;
        session.playbackState = 'none';
        for (const name of MEDIA_ACTIONS) bind(name, null);
      },
    };
  }

  window.AiyoriUX = { createScrollMemory, visitHistory, isEditable, isPaletteShortcut, paletteActions, filterActions,
    isSeen, unwatchedCount, createMediaSession };
})();
