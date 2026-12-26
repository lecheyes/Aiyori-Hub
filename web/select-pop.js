/* Aiyori Hub — popover para todos os <select>.
 * O <select> continua no DOM como botão e fonte do valor: aqui só se troca a lista nativa.
 * Um listener delegado cobre selects criados depois; value, selectedIndex e os eventos input/change
 * funcionam como antes. Para manter a lista nativa em algum: atributo data-native. */
'use strict';

(() => {
  if (!HTMLElement.prototype.showPopover) return;   // navegador antigo: fica a lista nativa

  const GAP = 4, EDGE = 8, MAX_H = 320, CLOSE_MS = 100;
  const HOSTS = 'dialog, .off-sheet, .rp-modal, .pl-panel, .pl-look, #player';
  const WRAPS = '.f-ctrl, .cinema-select-wrap';
  const CONTROLS = 'a[href], button, input, select, textarea, summary, [tabindex="0"], [contenteditable]';
  const popups = new WeakMap();   // select -> { el, timer } (inclui o que ainda está fechando)
  let cur = null;                 // { select, el, observer }
  let touch = null;
  let typed = '', typedAt = 0;

  const usable = (el) => el instanceof HTMLSelectElement && !el.multiple && el.size <= 1
    && !el.disabled && !el.hasAttribute('data-native');
  const options = () => [...cur.el.querySelectorAll('.selpop-opt:not(:disabled)')];
  const focus = (el) => { if (el) el.focus({ preventScroll: true }); };

  function labelOf(select) {
    const lab = select.labels && select.labels[0];
    return select.getAttribute('aria-label') || select.title || (lab && lab.firstChild && lab.firstChild.textContent.trim()) || '';
  }

  function fill(el, select) {
    const nodes = [];
    let group = null;
    for (const opt of select.options) {
      if (opt.hidden) continue;
      const parent = opt.parentElement;
      if (parent.tagName === 'OPTGROUP' && parent !== group) {
        group = parent;
        const head = document.createElement('div');
        head.className = 'selpop-group';
        head.textContent = parent.label;
        nodes.push(head);
      }
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'selpop-opt';
      b.tabIndex = -1;
      b.setAttribute('role', 'option');
      b.setAttribute('aria-selected', String(opt.selected));
      b.dataset.index = String(opt.index);
      b.disabled = opt.disabled || (parent.tagName === 'OPTGROUP' && parent.disabled);
      b.textContent = opt.label;
      nodes.push(b);
    }
    el.replaceChildren(...nodes);
  }

  /** Coordenadas de viewport (o popover vive na top layer). offsetWidth/Height ignoram o scale. */
  function place() {
    const { select, el } = cur;
    const r = (select.closest(WRAPS) || select).getBoundingClientRect();
    const vw = document.documentElement.clientWidth, vh = window.innerHeight;
    const scroll = el.scrollTop;
    el.style.maxHeight = `${MAX_H}px`;
    el.style.maxWidth = `${vw - EDGE * 2}px`;
    el.style.minWidth = `${Math.min(Math.max(r.width, 160), vw - EDGE * 2)}px`;
    const below = vh - r.bottom - GAP - EDGE, above = r.top - GAP - EDGE;
    const up = el.offsetHeight > below && above > below;
    el.style.maxHeight = `${Math.max(80, Math.min(MAX_H, up ? above : below))}px`;
    const w = el.offsetWidth, h = el.offsetHeight;
    const right = r.left + w > vw - EDGE;
    el.style.left = `${Math.round(Math.max(EDGE, Math.min(right ? r.right - w : r.left, vw - EDGE - w)))}px`;
    el.style.top = `${Math.round(Math.max(EDGE, up ? r.top - GAP - h : r.bottom + GAP))}px`;
    el.style.transformOrigin = `${up ? 'bottom' : 'top'} ${right ? 'right' : 'left'}`;
    el.scrollTop = scroll;
  }

  function open(select) {
    if (cur) close(false);
    let p = popups.get(select);
    if (p) clearTimeout(p.timer);   // reabriu durante o fechamento: a transição só inverte
    else {
      const el = document.createElement('div');
      el.className = 'selpop';
      el.setAttribute('popover', 'manual');
      el.setAttribute('role', 'listbox');
      p = { el, timer: 0 };
      popups.set(select, p);
    }
    const { el } = p;
    el.setAttribute('aria-label', labelOf(select));
    fill(el, select);
    if (!el.isConnected) (select.closest(HOSTS) || document.body).append(el);
    if (!el.matches(':popover-open')) el.showPopover();

    cur = { select, el, observer: new MutationObserver(sync) };
    place();
    const sel = el.querySelector('[aria-selected="true"]:not(:disabled)') || options()[0];
    if (sel) el.scrollTop = sel.offsetTop - (el.clientHeight - sel.offsetHeight) / 2;
    void el.offsetWidth;            // fixa o estado inicial antes da transição
    el.dataset.open = 'true';
    select.setAttribute('aria-haspopup', 'listbox');
    select.setAttribute('aria-expanded', 'true');
    focus(sel);
    cur.observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['hidden', 'disabled', 'class', 'open'] });
  }

  function close(refocus) {
    if (!cur) return;
    const { select, el, observer } = cur;
    cur = null;
    observer.disconnect();
    el.dataset.open = 'false';
    select.setAttribute('aria-expanded', 'false');
    if (refocus && select.isConnected) focus(select);
    const p = popups.get(select);
    const wait = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : CLOSE_MS + 20;
    p.timer = setTimeout(() => { el.remove(); popups.delete(select); }, wait);
  }

  /** A tela mudou com o menu aberto: fecha se o select sumiu; atualiza se as opções mudaram. */
  function sync(records) {
    if (!cur) return;
    const { select } = cur;
    if (!select.isConnected || select.disabled || !select.getClientRects().length
      || select.closest('.closing') || !cur.el.isConnected) return close(false);
    if (records.some((r) => r.type === 'childList' && (r.target === select || r.target.parentElement === select))) {
      fill(cur.el, select);
      place();
      focus(cur.el.querySelector('[aria-selected="true"]') || options()[0]);
    }
  }

  function pick(button) {
    const { select } = cur;
    const index = Number(button.dataset.index);
    const changed = index !== select.selectedIndex;
    close(true);                    // antes do change: quem abrir um diálogo não perde o foco
    if (!changed) return;
    select.selectedIndex = index;
    select.dispatchEvent(new Event('input', { bubbles: true }));
    select.dispatchEvent(new Event('change', { bubbles: true }));
    if (!select.isConnected) refocusTwin(select);
  }

  /** O change redesenhou a tela e trocou o select: o foco vai para o equivalente novo. */
  function refocusTwin(old) {
    const key = ['id', 'data-pick', 'data-filter', 'aria-label'].find((a) => old.getAttribute(a));
    if (!key) return;
    const q = `select[${key}="${CSS.escape(old.getAttribute(key))}"]`;
    // a tela pode ser refeita depois de um await (e focar o <main>): tenta algumas vezes
    for (const ms of [0, 150, 500]) {
      setTimeout(() => { if (!cur && !document.activeElement?.matches(CONTROLS)) focus(document.querySelector(q)); }, ms);
    }
  }

  function toggle(select) {
    focus(select);
    if (cur && cur.select === select) close(true);
    else open(select);
  }

  document.addEventListener('mousedown', (e) => {
    if (e.button !== 0 || !usable(e.target)) return;
    e.preventDefault();             // impede a lista nativa
    toggle(e.target);
  }, true);

  // iOS abre o seletor no toque: cancela no touchend (um arrasto para rolar não abre nada)
  document.addEventListener('touchstart', (e) => {
    const t = e.changedTouches[0];
    touch = usable(e.target) ? { x: t.clientX, y: t.clientY } : null;
  }, { capture: true, passive: true });
  document.addEventListener('touchend', (e) => {
    if (!touch || !usable(e.target) || !e.cancelable) return;
    const t = e.changedTouches[0];
    if (Math.hypot(t.clientX - touch.x, t.clientY - touch.y) > 10) return;
    e.preventDefault();
    toggle(e.target);
  }, { capture: true, passive: false });

  // clique fora: window/captura, antes dos "clique fora" das telas, sem consumir o evento
  window.addEventListener('pointerdown', (e) => {
    if (!cur || e.target === cur.select || cur.el.contains(e.target)) return;
    const { select } = cur;
    close(false);
    // devolve o foco só se o clique não foi parar em outro controle
    setTimeout(() => { if (select.isConnected && !document.activeElement?.matches(CONTROLS)) focus(select); }, 0);
  }, true);

  document.addEventListener('click', (e) => {
    const el = e.target instanceof Element && e.target.closest('.selpop');
    if (!el) return;
    e.stopPropagation();            // o clique na opção não vale para a tela atrás
    const b = e.target.closest('.selpop-opt');
    if (b && cur && cur.el === el) pick(b);
  }, true);

  window.addEventListener('keydown', (e) => {
    if (!cur) {
      if (!usable(e.target) || e.ctrlKey || e.metaKey) return;
      if (!['Enter', ' ', 'ArrowDown', 'ArrowUp', 'Home', 'End', 'F4'].includes(e.key)) return;
      if (e.altKey && !e.key.startsWith('Arrow')) return;
      e.preventDefault();
      e.stopPropagation();
      open(e.target);
      return;
    }
    if (e.ctrlKey || e.metaKey) return;
    e.stopPropagation();            // atalhos do player e Esc das telas não reagem com o menu aberto
    if (e.key === 'Tab') { close(true); return; }   // o Tab segue a partir do select
    if (e.key === 'Escape' || (e.altKey && e.key === 'ArrowUp')) { e.preventDefault(); close(true); return; }
    const list = options();
    const i = list.indexOf(document.activeElement);
    const to = { ArrowDown: i + 1, ArrowUp: i < 0 ? list.length - 1 : i - 1, Home: 0, End: list.length - 1, PageDown: i + 8, PageUp: i - 8 }[e.key];
    if (to !== undefined) {
      e.preventDefault();
      const n = e.key.startsWith('Arrow') ? (to + list.length) % list.length : Math.max(0, Math.min(list.length - 1, to));
      if (list[n]) list[n].focus();
      return;
    }
    if (e.key === 'Enter' || (e.key === ' ' && e.timeStamp - typedAt > 600)) {
      e.preventDefault();
      if (i >= 0) pick(list[i]);
      return;
    }
    if (e.key.length === 1 && !e.altKey) {   // digitar para pular, como na lista nativa
      e.preventDefault();
      typed = e.timeStamp - typedAt > 600 ? e.key.toLowerCase() : typed + e.key.toLowerCase();
      typedAt = e.timeStamp;
      const from = typed.length === 1 ? i + 1 : Math.max(i, 0);
      const hit = list.map((_, k) => list[(from + k) % list.length]).find((b) => b.textContent.toLowerCase().startsWith(typed));
      focus(hit);
      if (hit) hit.scrollIntoView({ block: 'nearest' });
    }
  }, true);

  const follow = (e) => {
    if (!cur || (e && e.target instanceof Node && cur.el.contains(e.target))) return;
    const r = cur.select.getBoundingClientRect();
    if (r.bottom < 0 || r.top > window.innerHeight) close(false);
    else place();
  };
  window.addEventListener('resize', follow);
  document.addEventListener('scroll', follow, { capture: true, passive: true });
  window.addEventListener('hashchange', () => close(false));
})();
