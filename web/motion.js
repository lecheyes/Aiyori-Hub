/* Aiyori Hub — microanimações: saída de menus, pressionar, remover item, capa → detalhes e arrastar sheet.
 * Só transform/scale/opacity, e nada acontece com "reduzir movimento". */
'use strict';

(() => {
  const EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';
  const still = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const onScreen = (r) => r.width > 0 && r.bottom > 0 && r.top < window.innerHeight;

  /** Saída de um menu: anima uma cópia inerte, para o original sumir na hora e a lógica não mudar. */
  function ghostOut(el) {
    if (still() || !el || el.hidden || !el.isConnected) return;
    const ghost = el.cloneNode(true);
    ghost.removeAttribute('id');
    ghost.querySelectorAll('[id]').forEach((n) => n.removeAttribute('id'));
    ghost.classList.add('ghost-out');
    ghost.inert = true;
    ghost.setAttribute('aria-hidden', 'true');
    el.after(ghost);
    ghost.scrollTop = el.scrollTop;
    ghost.animate([{ opacity: 1, scale: '1' }, { opacity: 0, scale: '0.9' }], { duration: 100, easing: 'ease', fill: 'forwards' });
    setTimeout(() => ghost.remove(), 110);
  }

  /** O item sai de lado e os vizinhos deslizam até o novo lugar (FLIP). */
  async function removeItem(el) {
    if (!el || !el.isConnected) return;
    if (still()) { el.remove(); return; }
    el.style.pointerEvents = 'none';
    el.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateX(32px)' }],
      { duration: 160, easing: 'ease', fill: 'forwards' });
    await new Promise((done) => setTimeout(done, 160));
    if (!el.parentElement) return;
    const others = [...el.parentElement.children].filter((n) => n !== el);
    const before = others.map((n) => n.getBoundingClientRect());
    el.remove();
    const after = others.map((n) => n.getBoundingClientRect());   // todas as leituras antes de animar
    others.forEach((n, i) => {
      const dx = before[i].left - after[i].left, dy = before[i].top - after[i].top;
      if ((!dx && !dy) || !(onScreen(before[i]) || onScreen(after[i]))) return;
      n.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }], { duration: 200, easing: EASE });
    });
  }

  window.AiyoriMotion = { ghostOut, removeItem };

  // ---------- resposta ao pressionar (usa `scale`, que soma com o transform de hover) ----------
  const PRESS = '.card, .cw, .cinema-card, .tab, .set-tab, .rm-tab, .plg-tab, button.chip, a.chip, .rm-cat-chip, .rm-cat-pill,'
    + ' .disc-q-chip, .theme-pill, .accent-pill';
  document.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || still() || !(e.target instanceof Element)) return;
    const el = e.target.closest(PRESS);
    const inner = e.target.closest('button, a, input, select');
    if (!el || (inner && inner !== el && el.contains(inner))) return;   // ex.: estrela dentro do card
    const anim = el.animate([{ scale: '1' }, { scale: '0.95' }], { duration: 100, easing: 'ease', fill: 'forwards' });
    const events = ['pointerup', 'pointercancel', 'dragstart'];
    const release = () => {
      events.forEach((n) => window.removeEventListener(n, release, true));
      anim.reverse();
      setTimeout(() => anim.cancel(), 110);
    };
    events.forEach((n) => window.addEventListener(n, release, true));
  }, { capture: true, passive: true });

  // ---------- capa que viaja para a tela da obra ----------
  const SOURCES = '.card, .cinema-card';
  const TARGET = '#view .detail-head img.poster, #view .media-hero .detail img.poster';
  let flight = null;

  function remember(e) {
    const img = e.target instanceof Element && e.target.closest(SOURCES)?.querySelector('img');
    if (!img || still() || e.target.closest('button')) return;
    const r = img.getBoundingClientRect();
    if (r.width && r.height > r.width) {      // só capas em retrato: banner deformaria
      flight = { src: img.currentSrc || img.src, r, at: Date.now(), old: document.querySelector(TARGET) };
    }
  }
  document.addEventListener('click', remember, true);
  document.addEventListener('keydown', (e) => { if (e.key === 'Enter') remember(e); }, true);

  function fly(from, target) {
    Object.assign(target.style, { transition: 'none', transform: 'none', opacity: '1' });
    const view = document.getElementById('view');
    const enter = getComputedStyle(view).transform;   // a tela ainda está subindo: mede o destino final
    const lift = enter === 'none' ? 0 : new DOMMatrix(enter).m42;
    const r = target.getBoundingClientRect();
    // o pôster pode surgir antes de o roteador voltar ao topo (restoreScroll): mede como se já estivesse lá
    const to = { left: r.left, top: r.top + window.scrollY - lift, width: r.width, height: r.height, bottom: r.bottom + window.scrollY };
    if (!onScreen(to)) return;
    const ghost = document.createElement('img');
    ghost.className = 'cover-flight';
    ghost.alt = '';
    ghost.src = from.src;
    Object.assign(ghost.style, { left: `${to.left}px`, top: `${to.top}px`, width: `${to.width}px`, height: `${to.height}px` });
    document.body.append(ghost);
    target.style.visibility = 'hidden';
    const dx = from.r.left - to.left, dy = from.r.top - to.top;
    ghost.animate([{ transform: `translate(${dx}px, ${dy}px) scale(${from.r.width / to.width}, ${from.r.height / to.height})` },
      { transform: 'none' }], { duration: 320, easing: EASE, fill: 'both' });
    setTimeout(() => { target.style.visibility = ''; ghost.remove(); }, 330);
  }

  window.addEventListener('hashchange', () => {
    const from = flight;
    flight = null;
    document.querySelectorAll('.cover-flight').forEach((n) => n.remove());
    if (!from || Date.now() - from.at > 800 || !/^#\/(media|movies\/(movie|tv|series))\//.test(window.location.hash)) return;
    const find = () => {
      const t = document.querySelector(TARGET);
      if (!t || t === from.old) return false;
      fly(from, t);
      return true;
    };
    if (find()) return;
    const observer = new MutationObserver(() => { if (find()) stop(); });
    const timer = setTimeout(() => observer.disconnect(), 1500);   // demorou demais: sem voo atrasado
    const stop = () => { clearTimeout(timer); observer.disconnect(); };
    // route() troca o <main id="view">: observa o body, não o elemento antigo
    observer.observe(document.body, { childList: true, subtree: true });
    window.addEventListener('hashchange', stop, { once: true });
  });

  // ---------- arrastar para fechar (toque; #pl-pop tem o próprio arrasto em player.js) ----------
  const SHEETS = '.more-sheet, .off-sheet, .player .pl-panel, .player .pl-look';
  let drag = null;

  document.addEventListener('touchstart', (e) => {
    drag = null;
    const sheet = window.innerWidth < 768 && e.touches.length === 1 && e.target instanceof Element && e.target.closest(SHEETS);
    if (!sheet || sheet.scrollTop > 0) return;
    const y = e.touches[0].clientY;
    const whole = sheet.matches('.more-sheet');   // nos outros, só a faixa de cima, para não brigar com a rolagem
    if (!whole && (y - sheet.getBoundingClientRect().top > 56 || e.target.closest('button, input, select, a, label'))) return;
    drag = { sheet, y0: y, dy: 0, t0: e.timeStamp, moved: false };
  }, { capture: true, passive: true });

  document.addEventListener('touchmove', (e) => {
    if (!drag) return;
    const dy = e.touches[0].clientY - drag.y0;
    if (!drag.moved && dy < 8) return;
    drag.moved = true;
    drag.dy = Math.max(0, dy);
    if (e.cancelable) e.preventDefault();
    drag.sheet.style.transition = 'none';
    drag.sheet.style.transform = `translateY(${drag.dy}px)`;
  }, { capture: true, passive: false });

  function release(e) {
    if (!drag) return;
    const { sheet, dy, t0, moved } = drag;
    drag = null;
    if (!moved) return;
    if (e.cancelable) e.preventDefault();         // o arrasto não vira clique num link do menu
    const shut = e.type === 'touchend' && (dy > 80 || (dy > 30 && dy / (e.timeStamp - t0) > 0.5));
    const anim = sheet.animate([{ transform: `translateY(${dy}px)` }, { transform: shut ? 'translateY(100%)' : 'none' }],
      { duration: still() ? 0 : 180, easing: EASE, fill: shut ? 'forwards' : 'none' });
    sheet.style.transform = '';
    sheet.style.transition = '';
    if (!shut) return;
    // todos os sheets fecham pelo clique no fundo: reaproveita a lógica de cada tela
    const scrim = sheet.closest('.sheet-scrim, .off-scrim') || document.getElementById('pl-scrim');
    setTimeout(() => {
      scrim.click();
      setTimeout(() => anim.cancel(), 320);
    }, still() ? 0 : 180);
  }
  document.addEventListener('touchend', release, { capture: true, passive: false });
  document.addEventListener('touchcancel', release, { capture: true, passive: false });
})();
