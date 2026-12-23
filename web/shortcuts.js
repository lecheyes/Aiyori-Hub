/* Aiyori Hub — Mapa de atalhos visível e editável (player e estudo), salvo em config.json + localStorage. */
'use strict';

(() => {
  const LS = 'aiyori-hub-shortcuts';
  const T = (key, params) => window.t(key, params);
  const ACTIONS = [
    'play', 'play_alt', 'seek_back', 'seek_fwd', 'vol_up', 'vol_down', 'speed_down', 'speed_up',
    'sub_toggle', 'cc', 'student', 'shadowing', 'repeat', 'prev_cue', 'next_cue',
    'save_phrase', 'invert', 'skip_segment', 'next_unwatched', 'next_ep', 'prev_ep',
    'mute', 'fullscreen', 'help',
  ];
  const DEFAULTS = Object.freeze({
    play: 'Space',
    play_alt: 'K',
    seek_back: 'ArrowLeft',
    seek_fwd: 'ArrowRight',
    vol_up: 'ArrowUp',
    vol_down: 'ArrowDown',
    speed_down: '[',
    speed_up: ']',
    sub_toggle: 'V',
    cc: 'Alt+L',
    student: 'Alt+D',
    shadowing: 'Alt+H',
    repeat: 'R',
    prev_cue: 'Alt+ArrowLeft',
    next_cue: 'Alt+ArrowRight',
    save_phrase: 'Alt+S',
    invert: 'Alt+I',
    skip_segment: 'Shift+S',
    next_unwatched: 'Shift+N',
    next_ep: 'N',
    prev_ep: 'B',
    mute: 'M',
    fullscreen: 'F',
    help: '?',
  });

  function readLS() {
    try { return JSON.parse(localStorage.getItem(LS)) || {}; } catch { return {}; }
  }
  function writeLS(map) {
    try { localStorage.setItem(LS, JSON.stringify(map)); } catch { /* cota cheia */ }
  }

  function currentMap() {
    const cfg = window.AiyoriPrefs && window.AiyoriPrefs.config ? window.AiyoriPrefs.config() : null;
    const srv = (cfg && cfg.shortcuts && typeof cfg.shortcuts === 'object') ? cfg.shortcuts : {};
    const ls = readLS();
    const out = { ...DEFAULTS };
    for (const k of ACTIONS) {
      if (srv[k]) out[k] = srv[k];
      if (!Object.keys(srv).length && ls[k]) out[k] = ls[k];
    }
    return out;
  }

  function normalizeKeyName(raw) {
    if (raw === ' ') return 'Space';
    if (raw === 'ArrowLeft' || raw === 'ArrowRight' || raw === 'ArrowUp' || raw === 'ArrowDown') return raw;
    if (raw.length === 1) return /^[a-z]$/i.test(raw) ? raw.toUpperCase() : raw;
    return raw;
  }

  function eventToCombo(e) {
    if (!e || ['Shift', 'Control', 'Alt', 'Meta'].includes(e.key)) return '';
    if (e.key === '?' && !e.altKey && !e.ctrlKey && !e.metaKey) return '?';
    const parts = [];
    if (e.ctrlKey) parts.push('Ctrl');
    if (e.altKey) parts.push('Alt');
    const key = normalizeKeyName(e.key);
    if (e.shiftKey && (parts.length || /^[A-Z]$/.test(key) || key === 'Space' || key.startsWith('Arrow'))) {
      parts.push('Shift');
    }
    parts.push(key);
    return parts.join('+');
  }

  function findAction(e) {
    const combo = eventToCombo(e);
    if (!combo) return null;
    const map = currentMap();
    for (const act of ACTIONS) {
      if (map[act] === combo) return act;
    }
    return null;
  }

  async function persistMap(next) {
    writeLS(next);
    const prefs = window.AiyoriPrefs;
    if (prefs && prefs.isLocal && prefs.isLocal()) {
      try {
        await window.AiyoriHub.api('/api/config', { method: 'POST', body: { shortcuts: next } });
        await prefs.load(true);
      } catch (e) {
        window.AiyoriHub.toast(e.message, 'bad');
      }
    }
  }

  function labelForKey(combo) {
    if (combo === 'Space') return T('help.space');
    return String(combo || '')
      .replace(/\bArrowUp\b/g, '↑')
      .replace(/\bArrowDown\b/g, '↓')
      .replace(/\bArrowLeft\b/g, '←')
      .replace(/\bArrowRight\b/g, '→');
  }

  let activeDlg = null;
  function openModal(container) {
    if (activeDlg) return;
    const { h, put, toast } = window.AiyoriHub;
    let map = currentMap();
    let capturing = null;
    const conflict = h('p', { class: 'sc-conflict', id: 'sc-conflict', role: 'alert', hidden: true });
    const list = h('div', { class: 'sc-list', id: 'sc-list' });

    const render = () => {
      put(list, ACTIONS.map((act) => {
        const isCap = capturing === act;
        const btn = h('button', {
          type: 'button',
          class: `sc-key${isCap ? ' capturing' : ''}`,
          'data-act': act,
          text: isCap ? T('sc.press_key') : labelForKey(map[act]),
          onclick: () => { capturing = isCap ? null : act; conflict.hidden = true; render(); },
        });
        return h('div', { class: 'sc-row' },
          h('span', { class: 'sc-label', text: T(`sc.act_${act}`) }),
          btn);
      }));
    };

    const dlg = h('dialog', { class: 'glass sc-dialog', id: 'sc-dialog', 'aria-labelledby': 'sc-title' },
      h('div', { class: 'dlg' },
        h('div', { class: 'row-head' },
          h('h3', { id: 'sc-title', text: T('pl.help') }),
          h('button', { type: 'button', class: 'icon', 'aria-label': T('common.close'), text: '✕', onclick: () => dlg.close() })),
        h('p', { class: 'muted sc-hint', text: T('sc.hint') }),
        conflict,
        list,
        h('div', { class: 'dlg-actions' },
          h('button', { type: 'button', class: 'btn ghost', id: 'sc-reset', text: T('sc.reset'), onclick: async () => {
            map = { ...DEFAULTS };
            capturing = null;
            conflict.hidden = true;
            await persistMap(map);
            render();
            toast(T('sc.reset_ok'), 'ok');
          } }),
          h('button', { type: 'button', class: 'btn primary', text: T('common.close'), onclick: () => dlg.close() }))));

    dlg.addEventListener('keydown', async (e) => {
      if (!capturing) return;
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); capturing = null; render(); return; }
      const combo = eventToCombo(e);
      if (!combo) return;
      e.preventDefault();
      e.stopPropagation();
      const clash = ACTIONS.find((a) => a !== capturing && map[a] === combo);
      if (clash) {
        conflict.hidden = false;
        conflict.textContent = T('sc.conflict', { key: combo, action: T(`sc.act_${clash}`) });
        return;
      }
      conflict.hidden = true;
      map[capturing] = combo;
      capturing = null;
      await persistMap(map);
      render();
    });

    dlg.addEventListener('cancel', (e) => {
      if (capturing) { e.preventDefault(); capturing = null; render(); }
    });
    dlg.addEventListener('close', () => { activeDlg = null; dlg.remove(); });
    activeDlg = dlg;
    const host = container && !container.hidden ? container : document.body;
    host.append(dlg);
    render();
    dlg.showModal();
  }

  document.addEventListener('keydown', (e) => {
    if (activeDlg) return;
    if (document.querySelector('dialog[open]')) return;
    const t = e.composedPath()[0];
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
    if (findAction(e) === 'help') {
      e.preventDefault();
      const pl = document.getElementById('player');
      openModal(pl && !pl.hidden ? pl : document.body);
    }
  });

  window.AiyoriShortcuts = { ACTIONS, DEFAULTS, getMap: currentMap, findAction, openModal, eventToCombo };
})();
