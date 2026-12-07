/* Aiyori Hub — SPA (hash router): Biblioteca, Continuar, Descobrir, Listas, Caderno, Downloads, Provedores,
   Detalhes, Configurações. Downloads/Provedores/“Buscar episódios” ficam em downloads.js. */
'use strict';

const LANGS = { 'pt-BR': 'Português (BR)', en: 'English', es: 'Español', ja: '日本語', fr: 'Français',
  de: 'Deutsch', it: 'Italiano', ko: '한국어', 'zh-CN': '中文 (简体)', ru: 'Русский' };

const T = (key, params) => window.t(key, params);

// ---------- utilitários ----------
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'text') el.textContent = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : String(kid));
  return el;
}

/** replaceChildren que ignora null/false (evita o texto "null" na tela). */
function put(el, ...kids) { el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false)); }

async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: {} };
  if (opts.keepalive) init.keepalive = true;          // sobrevive ao fechar a aba (ex.: salvar posição do vídeo)
  if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers['Content-Type'] = 'application/json'; }
  const r = await fetch(path, init);
  let data = null;
  try { data = await r.json(); } catch { /* corpo vazio */ }
  if (!r.ok) throw new Error((data && data.detail) || `HTTP ${r.status}`);
  return data;
}

function toast(msg, kind = '') {
  const t = h('div', { class: `toast ${kind}`, text: msg });
  document.getElementById('toasts').append(t);
  setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 220); }, 4000);
}

const title = (m) => (m && m.title && (m.title.english || m.title.romaji || m.title.native)) || T('a.untitled');
const cover = (m) => m && m.coverImage && (m.coverImage.extraLarge || m.coverImage.large);
const plain = (s) => (s || '').replace(/<br\s*\/?>/gi, '\n').replace(/<[^>]+>/g, '').replace(/\n{3,}/g, '\n\n').trim();
const fmtTime = (s) => { s = Math.floor(s || 0); const m = Math.floor(s / 60); return `${Math.floor(m / 60) ? Math.floor(m / 60) + ':' : ''}${String(m % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; };
const FORMAT = { TV: 'TV', TV_SHORT: 'TV curta', MOVIE: 'Filme', OVA: 'OVA', ONA: 'ONA', SPECIAL: 'Especial', MUSIC: 'Música' };
const STATUS_KEYS = { RELEASING: 'a.releasing', FINISHED: 'a.finished', NOT_YET_RELEASED: 'a.soon', CANCELLED: 'a.canceled', HIATUS: 'a.hiatus' };
const SEASON_KEYS = { WINTER: 'a.winter', SPRING: 'a.spring', SUMMER: 'a.summer', FALL: 'a.fall' };
const statusLabel = (s) => (STATUS_KEYS[s] ? T(STATUS_KEYS[s]) : '');
const seasonLabel = (s) => (SEASON_KEYS[s] ? T(SEASON_KEYS[s]) : (s || ''));
const TRENDING_GENRES = ['Todos', 'Action', 'Adventure', 'Comedy', 'Drama', 'Ecchi', 'Fantasy', 'Horror',
  'Mecha', 'Music', 'Mystery', 'Psychological', 'Romance', 'Sci-Fi', 'Slice of Life', 'Sports'];
const DISCOVER_GENRES = TRENDING_GENRES.slice(1);
const seasonYearLabel = (m) => [seasonLabel(m && m.season), m && m.seasonYear].filter(Boolean).join(' ');
const LOCAL_MEDIA_MAP = new Map();

function syncLocalMediaMap(entries) {
  LOCAL_MEDIA_MAP.clear();
  for (const e of (entries || [])) {
    if (e.media && e.files && e.files.length) {
      const watched = e.files.filter((f) => f.duration && (f.position / f.duration) >= 0.92).length;
      const epsSet = new Set(e.files.map((f) => f.episode).filter((x) => x != null));
      LOCAL_MEDIA_MAP.set(e.media.id, { file: e.files[0], epsCount: e.files.length, watched, epsSet });
    }
  }
}

function hasLocalEpisode(mediaId, ep) {
  const loc = LOCAL_MEDIA_MAP.get(Number(mediaId));
  return !!(loc && loc.epsSet && loc.epsSet.has(Number(ep)));
}

const FAV_IDS = new Set();
let NOTIFS = [];

/** Converte #RRGGBB da capa do AniList em cor harmônica para a paleta Sapphire nightfall whisper. */
function clampCoverColor(hex) {
  if (!/^#[0-9a-f]{6}$/i.test(hex || '')) return null;
  const r = parseInt(hex.slice(1, 3), 16) / 255;
  const g = parseInt(hex.slice(3, 5), 16) / 255;
  const b = parseInt(hex.slice(5, 7), 16) / 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  let h = 0, s = 0;
  const l = (max + min) / 2;
  if (max !== min) {
    const d = max - min;
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
    if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6;
    else if (max === g) h = ((b - r) / d + 2) / 6;
    else h = ((r - g) / d + 4) / 6;
  }
  const hd = Math.round(h * 360);
  const sc = Math.round(Math.max(38, Math.min(66, s * 100)));
  const lc = Math.round(Math.max(60, Math.min(74, l * 100)));
  return {
    accent: `hsl(${hd} ${sc}% ${lc}%)`,
    glow: `hsla(${hd}, ${sc}%, ${Math.max(36, lc - 24)}%, 0.42)`,
  };
}

async function toggleFavorite(media, btnEl) {
  if (!media || !media.id) return;
  const id = Number(media.id);
  const was = FAV_IDS.has(id);
  try {
    if (was) {
      await api(`/api/favorites/${id}`, { method: 'DELETE' });
      FAV_IDS.delete(id);
    } else {
      await api(`/api/favorites/${id}`, {
        method: 'POST',
        body: { title: title(media), cover: cover(media) || '' },
      });
      FAV_IDS.add(id);
    }
    if (btnEl) {
      const on = FAV_IDS.has(id);
      btnEl.classList.toggle('on', on);
      btnEl.setAttribute('aria-pressed', String(on));
      if (btnEl.classList.contains('card-fav')) btnEl.textContent = on ? '★' : '☆';
      else btnEl.textContent = on ? T('fav.saved') : T('fav.add');
    }
    refreshNotifications().catch(() => {});
  } catch (e) { toast(e.message, 'bad'); }
}

async function refreshFavorites() {
  try {
    const d = await api('/api/favorites');
    FAV_IDS.clear();
    for (const it of (d.items || [])) FAV_IDS.add(Number(it.anilist_id));
  } catch { /* offline */ }
}

function renderNotifPop() {
  const pop = document.getElementById('notif-pop');
  if (!pop) return;
  if (!NOTIFS.length) {
    put(pop, h('div', { class: 'notif-head' }, h('b', { text: T('fav.notif_title') })),
      h('p', { class: 'muted notif-empty', text: T('fav.notif_empty') }));
    return;
  }
  put(pop, h('div', { class: 'notif-head' }, h('b', { text: T('fav.notif_title') })),
    h('div', { class: 'notif-list' }, NOTIFS.map((it) => h('div', { class: 'notif-item' },
      h('a', { class: 'notif-link', href: `#/media/${it.anilist_id}?tab=src`, onclick: () => {
        pop.hidden = true;
        document.getElementById('notif-btn').setAttribute('aria-expanded', 'false');
        api(`/api/favorites/${it.anilist_id}/seen`, { method: 'POST', body: { episode: it.episode } }).then(() => refreshNotifications()).catch(() => {});
      } },
        it.cover ? h('img', { src: it.cover, alt: '' }) : h('span', { class: 'notif-ph', text: '★' }),
        h('span', { class: 'notif-txt' },
          h('b', { text: it.title }),
          h('small', { class: 'muted', text: T('fav.ep_released', { n: it.episode }) }))),
      h('button', { type: 'button', class: 'btn ghost notif-seen', title: T('fav.mark_seen'), text: '✓',
        onclick: async (e) => {
          e.stopPropagation();
          try {
            await api(`/api/favorites/${it.anilist_id}/seen`, { method: 'POST', body: { episode: it.episode } });
            await refreshNotifications();
          } catch (err) { toast(err.message, 'bad'); }
        } })))));
}

async function refreshNotifications() {
  const badge = document.getElementById('notif-badge');
  try {
    const d = await api('/api/favorites/notifications');
    NOTIFS = d.items || [];
    if (badge) {
      badge.hidden = !NOTIFS.length;
      badge.textContent = NOTIFS.length > 9 ? '9+' : String(NOTIFS.length);
    }
    const pop = document.getElementById('notif-pop');
    if (pop && !pop.hidden) renderNotifPop();
  } catch { /* ignora */ }
}

function svgIcon(nodes) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  for (const [tag, attrs] of nodes) {
    const el = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    svg.append(el);
  }
  return svg;
}

const calSvgIcon = () => svgIcon([
  ['rect', { x: '3', y: '4', width: '18', height: '17', rx: '2' }],
  ['path', { d: 'M8 2v4M16 2v4M3 10h18' }],
]);

function setBackdrop(url) {
  const b = document.getElementById('backdrop');
  if (url) { b.style.backgroundImage = `url("${url.replace(/"/g, '')}")`; b.classList.add('on'); }
  else b.classList.remove('on');
}

/** Skeleton com shimmer enquanto a view carrega (o texto fica para leitores de tela). */
function loading(view) {
  view.replaceChildren(h('div', { class: 'loading', role: 'status' },
    h('span', { class: 'sr-only', text: T('a.loading') }),
    h('div', { class: 'sk sk-hero' }),
    h('div', { class: 'sk-grid' }, Array.from({ length: 12 }, () => h('div', { class: 'sk sk-card' })))));
}

/** Barra de progresso (largura via CSSOM: o CSP proíbe style= no HTML). */
function progressBar(pct, cls = 'bar') {
  const bar = h('div', { class: cls }, h('i'));
  bar.firstChild.style.width = `${Math.max(0, Math.min(100, pct))}%`;
  return bar;
}

/** Imagem que só aparece quando termina de carregar (fade sobre o skeleton). */
function fadeImg(attrs) {
  const img = h('img', { ...attrs, loading: attrs.loading || 'lazy' });
  const done = () => img.classList.add('in');
  img.addEventListener('load', done, { once: true });
  img.addEventListener('error', done, { once: true });
  if (img.complete) done();
  return img;
}

// ---------- drag-to-scroll, carrossel e hover preview card (estilo Seanime) ----------
const canHover = () => window.innerWidth >= 768 && window.matchMedia('(hover: hover) and (pointer: fine)').matches;

/** Faixa (px) das bordas do carrossel coberta pela seta ‹ › quando ela está visível. */
const CAR_EDGE = 52;
/** O card está sob a faixa de uma seta visível? Então não abre a obra nem o Hover Preview. */
function underCarouselEdge(el) {
  const wrap = el && el.closest ? el.closest('.carousel-wrap') : null;
  const strip = wrap && wrap.querySelector('.car-edge');
  if (!strip || strip.offsetWidth === 0) return false;   // sem faixa (celular): o toque segue normal
  const w = wrap.getBoundingClientRect();
  const c = el.getBoundingClientRect();
  if (wrap.classList.contains('can-left') && c.left < w.left + CAR_EDGE && c.right > w.left) return true;
  if (wrap.classList.contains('can-right') && c.right > w.right - CAR_EDGE && c.left < w.right) return true;
  return false;
}

const HoverPreview = (() => {
  let box = null;
  let scaleWrap = null;
  let inner = null;
  let openT = 0;
  let closeT = 0;
  let hideEndT = 0;
  let activeCard = null;
  let lastMediaId = null;
  let isOpen = false;
  let warmUntil = 0;

  function ensureBox() {
    if (box) return box;
    inner = h('div', { class: 'hc-inner' });
    scaleWrap = h('div', { class: 'hc-scale glass' }, inner);
    box = h('div', { class: 'hover-card', id: 'hover-card', hidden: true, role: 'dialog', 'aria-label': T('a.preview') }, scaleWrap);
    box.addEventListener('mouseenter', () => { clearTimeout(closeT); clearTimeout(hideEndT); });
    box.addEventListener('mouseleave', () => scheduleHide());
    document.body.append(box);
    return box;
  }

  function hideNow() {
    clearTimeout(openT);
    clearTimeout(closeT);
    clearTimeout(hideEndT);
    activeCard = null;
    lastMediaId = null;
    isOpen = false;
    warmUntil = 0;
    if (box) { box.classList.remove('show'); box.hidden = true; }
  }

  function scheduleHide() {
    clearTimeout(openT);
    clearTimeout(closeT);
    warmUntil = performance.now() + 280;
    closeT = setTimeout(() => {
      activeCard = null;
      isOpen = false;
      if (!box) return;
      box.classList.remove('show');
      hideEndT = setTimeout(() => {
        if (!isOpen && box) { box.hidden = true; lastMediaId = null; }
      }, reducedMotion() ? 0 : 180);
    }, 150);
  }

  function show(cardEl, m, extra) {
    if (!canHover() || !cardEl.isConnected || underCarouselEdge(cardEl)) return;
    const el = ensureBox();
    clearTimeout(closeT);
    clearTimeout(hideEndT);
    const gliding = (isOpen || ( !el.hidden && performance.now() < warmUntil )) && !reducedMotion();
    const switchedMedia = gliding && lastMediaId != null && lastMediaId !== m.id;
    activeCard = cardEl;
    lastMediaId = m.id;
    isOpen = true;

    const loc = LOCAL_MEDIA_MAP.get(m.id);
    const art = m.bannerImage || cover(m);
    const totalEps = m.episodes || '?';
    const watched = loc ? loc.watched : (extra.watchedCount || 0);
    const progText = `${watched}/${totalEps}`;
    const mainTitle = title(m);
    const subTitle = (m.title && ((m.title.romaji && m.title.romaji !== mainTitle && m.title.romaji) || m.title.native)) || '';
    const seasonText = seasonYearLabel(m) || (m.seasonYear ? String(m.seasonYear) : (FORMAT[m.format] || m.format || 'Anime'));
    const scoreStr = m.averageScore ? `♡ ${(m.averageScore / 10).toFixed(1)}` : '♡ —';

    const cta = loc && loc.file
      ? h('button', { class: 'btn primary hc-cta', type: 'button', text: T('a.study'),
        onclick: () => { hideNow(); openPlayer(loc.file.id); } })
      : h('button', { class: 'btn primary hc-cta', type: 'button', text: T('a.open_title'),
        onclick: () => { hideNow(); go(`#/media/${m.id}`); } });

    put(inner,
      h('div', { class: 'hc-banner' },
        art ? h('img', { src: art, alt: '', loading: 'eager' }) : null,
        h('div', { class: 'hc-banner-fade' }),
        h('span', { class: 'hc-prog', text: progText })),
      h('div', { class: 'hc-body' },
        h('b', { class: 'hc-title', text: mainTitle }),
        subTitle ? h('div', { class: 'hc-sub muted', text: subTitle }) : null,
        h('div', { class: 'hc-season' }, calSvgIcon(), h('span', { text: seasonText })),
        cta),
      h('div', { class: 'hc-foot' },
        h('button', { class: 'hc-plus', type: 'button', title: T('a.open_details'), 'aria-label': T('a.open_details_aria'),
          text: '+', onclick: () => { hideNow(); go(`#/media/${m.id}`); } }),
        h('span', { class: 'hc-score', text: scoreStr })));

    if (switchedMedia) {
      inner.classList.remove('hc-fade');
      void inner.offsetWidth;
      inner.classList.add('hc-fade');
    }

    el.hidden = false;
    const w = el.offsetWidth || 296;
    const hgt = el.offsetHeight || 340;
    const r = cardEl.getBoundingClientRect();
    let x = Math.round(Math.max(12, Math.min(window.innerWidth - w - 12, r.left + r.width / 2 - w / 2)));
    let y = Math.round(Math.max(12, Math.min(window.innerHeight - hgt - 12, r.top + r.height / 2 - hgt / 2)));

    if (!gliding) {
      el.classList.add('no-glide');
      el.style.transform = `translate3d(${x}px, ${y}px, 0)`;
      void el.offsetWidth;
      el.classList.remove('no-glide');
      requestAnimationFrame(() => { if (activeCard === cardEl) el.classList.add('show'); });
    } else {
      el.classList.add('show');
      el.style.transform = `translate3d(${x}px, ${y}px, 0)`;
    }
  }

  function attach(cardEl, m, extra) {
    cardEl.addEventListener('mouseenter', () => {
      if (!canHover() || document.querySelector('.grabbing')) return;
      if (underCarouselEdge(cardEl)) { clearTimeout(openT); return; }
      clearTimeout(closeT);
      clearTimeout(hideEndT);
      clearTimeout(openT);
      const delay = (isOpen || performance.now() < warmUntil) ? 80 : 230;
      openT = setTimeout(() => show(cardEl, m, extra), delay);
    });
    cardEl.addEventListener('mouseleave', () => scheduleHide());
    cardEl.addEventListener('mousedown', () => clearTimeout(openT));
  }

  return { attach, hideNow };
})();

function enableDragScroll(track, opts = {}) {
  let down = false;
  let startX = 0;
  let startLeft = 0;
  let moved = false;
  let suppressClick = false;
  let lastX = 0;
  let lastT = 0;
  let vx = 0;
  let raf = 0;

  const stopInertia = () => { if (raf) { cancelAnimationFrame(raf); raf = 0; } };

  const onMove = (e) => {
    if (!down) return;
    const dx = e.clientX - startX;
    if (Math.abs(dx) > 4 && !track.classList.contains('grabbing')) {
      track.classList.add('grabbing');
      HoverPreview.hideNow();
    }
    if (Math.abs(dx) > 6) moved = true;
    track.scrollLeft = startLeft - dx;
    const now = performance.now();
    const dt = now - lastT;
    if (dt > 0) vx = (lastX - e.clientX) / dt;
    lastX = e.clientX;
    lastT = now;
    if (opts.onScroll) opts.onScroll();
  };

  const onUp = () => {
    if (!down) return;
    down = false;
    window.removeEventListener('mousemove', onMove);
    window.removeEventListener('mouseup', onUp);
    track.classList.remove('grabbing');
    if (moved) {
      suppressClick = true;
      setTimeout(() => { suppressClick = false; }, 80);
    }
    if (!reducedMotion() && Math.abs(vx) > 0.12) {
      let vel = Math.max(-2.6, Math.min(2.6, vx)) * 16;
      const step = () => {
        track.scrollLeft += vel;
        vel *= 0.92;
        if (opts.onScroll) opts.onScroll();
        if (Math.abs(vel) >= 0.45 && track.isConnected) raf = requestAnimationFrame(step);
        else raf = 0;
      };
      raf = requestAnimationFrame(step);
    }
  };

  track.addEventListener('mousedown', (e) => {
    if (e.button !== 0 || e.target.closest('button, a, input, select')) return;
    stopInertia();
    down = true;
    moved = false;
    startX = lastX = e.clientX;
    lastT = performance.now();
    vx = 0;
    startLeft = track.scrollLeft;
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  });
  track.addEventListener('dragstart', (e) => e.preventDefault());
  track.addEventListener('click', (e) => {
    if (suppressClick) { e.preventDefault(); e.stopPropagation(); }
  }, true);
}

function createCarousel(track, opts = {}) {
  const left = h('button', { class: 'car-arrow left', type: 'button', 'aria-label': T('a.scroll_left'), text: '‹' });
  const right = h('button', { class: 'car-arrow right', type: 'button', 'aria-label': T('a.scroll_right'), text: '›' });
  // faixas de borda em altura total, acima dos cards: o que está sob a seta não recebe clique, arrasto nem hover
  const edge = (dir, step) => {
    const el = h('div', { class: `car-edge ${dir}`, 'aria-hidden': 'true' });
    el.style.width = `${CAR_EDGE}px`;
    ['pointerdown', 'mousedown', 'click', 'mouseenter', 'mouseover', 'touchstart'].forEach((t) => {
      el.addEventListener(t, (e) => {
        e.stopPropagation();
        if (t === 'mouseenter') HoverPreview.hideNow();
        if (t === 'click') step();
      });
    });
    return el;
  };
  const wrap = h('div', { class: 'carousel-wrap' }, track, edge('left', () => scrollByPage(-1)),
    edge('right', () => scrollByPage(1)), left, right);
  [left, right].forEach((b) => ['pointerdown', 'mousedown', 'mouseenter'].forEach((t) =>
    b.addEventListener(t, (e) => e.stopPropagation())));

  const sync = () => {
    const canL = track.scrollLeft > 4;
    const canR = track.scrollLeft + track.clientWidth < track.scrollWidth - 4;
    wrap.classList.toggle('can-left', canL);
    wrap.classList.toggle('can-right', canR);
    left.disabled = !canL;
    right.disabled = !canR;
    if (opts.onSync) opts.onSync(track);
  };

  const scrollByPage = (dir) => {
    HoverPreview.hideNow();
    const step = Math.max(240, Math.round(track.clientWidth * 0.8));
    track.scrollBy({ left: dir * step, behavior: reducedMotion() ? 'auto' : 'smooth' });
  };
  left.addEventListener('click', () => scrollByPage(-1));
  right.addEventListener('click', () => scrollByPage(1));
  track.addEventListener('scroll', sync, { passive: true });
  enableDragScroll(track, { onScroll: sync });
  if (typeof ResizeObserver === 'function') {
    const ro = new ResizeObserver(sync);
    ro.observe(track);
  } else {
    window.addEventListener('resize', () => { if (wrap.isConnected) sync(); }, { passive: true });
  }
  return { wrap, sync };
}

/** Abre a obra no Hub; obras que não são anime (mangá/novel) abrem no AniList, em outra aba. */
function openCard(m, extra) {
  if (extra.external) window.open(extra.external, '_blank', 'noopener,noreferrer');
  else go(`#/media/${m.id}`);
}

function mediaCard(m, extra = {}) {
  const img = cover(m);
  const scoreTxt = m.averageScore ? `${extra.scorePrefix || ''}${m.averageScore}%` : null;
  const isFav = !!(m && m.id && FAV_IDS.has(Number(m.id)));
  const favBtn = m && m.id && !extra.external ? h('button', {
    type: 'button',
    class: `card-fav${isFav ? ' on' : ''}`,
    title: T('fav.toggle'),
    'aria-label': T('fav.toggle'),
    'aria-pressed': String(isFav),
    text: isFav ? '★' : '☆',
    onclick: (e) => { e.preventDefault(); e.stopPropagation(); toggleFavorite(m, favBtn); },
  }) : null;
  const cardEl = h('div', { class: 'card', tabindex: '0', role: 'link',
    onclick: (e) => {
      if (underCarouselEdge(e.currentTarget)) { e.preventDefault(); e.stopPropagation(); return; }
      HoverPreview.hideNow(); openCard(m, extra);
    },
    onkeydown: (e) => {
      if (e.key === 'Enter' && !underCarouselEdge(e.currentTarget)) { HoverPreview.hideNow(); openCard(m, extra); }
    } },
  h('div', { class: 'card-art' },
    img ? fadeImg({ class: 'poster', src: img, alt: '' }) : h('div', { class: 'poster placeholder', text: '◫' }),
    extra.badge ? h('span', { class: 'badge', text: extra.badge }) : null,
    scoreTxt ? h('span', { class: 'badge score', text: scoreTxt }) : null,
    favBtn,
    extra.progress > 0 ? progressBar(extra.progress * 100, 'bar card-bar') : null),
  h('div', { class: 'ttl', text: title(m) }),
  h('div', { class: 'meta', text: extra.meta || [FORMAT[m.format] || m.format, m.seasonYear, m.episodes ? `${m.episodes} ep` : null].filter(Boolean).join(' · ') }));
  if (m && m.id && !extra.noHover) HoverPreview.attach(cardEl, m, extra);
  return cardEl;
}

function cwCard(item) {
  const f = item.file; const m = item.media;
  const pct = f.duration ? Math.min(100, (f.position / f.duration) * 100) : 0;
  const img = m && (m.bannerImage || cover(m));
  return h('div', { class: 'cw', tabindex: '0', role: 'button', onclick: () => openPlayer(f.id),
    onkeydown: (e) => { if (e.key === 'Enter') openPlayer(f.id); } },
    h('div', { class: 'cw-media' },
      img ? fadeImg({ src: img, alt: '' }) : h('div', { class: 'cw-ph', text: '▶' }),
      h('span', { class: 'cw-play', 'aria-hidden': 'true', text: '▶' })),
    h('div', { class: 'cw-info' },
      h('b', { class: 'cw-title', text: m ? title(m) : f.title || f.name }),
      h('div', { class: 'muted cw-meta', text: `${f.episode != null ? `${T('p.episode', { n: f.episode })} · ` : ''}${fmtTime(f.position)} / ${fmtTime(f.duration)}` }),
      progressBar(pct)));
}

/** Carrossel Hero full-bleed estilo Seanime com barras no topo esquerdo, pausa no hover e ação rápida. */
function heroCarousel(slides, quickPill) {
  if (!slides.length) return null;
  let idx = 0;
  let paused = false;
  let timer = 0;

  const stage = h('div', { class: 'hero-stage' });
  const bars = slides.length > 1
    ? h('div', { class: 'hero-bars', role: 'tablist', 'aria-label': T('a.highlights') },
      slides.map((s, i) => h('button', { class: 'hero-bar-btn', type: 'button', role: 'tab',
        'aria-label': title(s.media), onclick: () => select(i, true) })))
    : null;
  const quick = quickPill
    ? h('a', { class: 'hero-quick', href: quickPill.href, text: quickPill.text })
    : null;

  const hero = h('section', { class: 'hero hero-carousel' },
    bars,
    stage,
    slides.length > 1 ? h('div', { class: 'hero-arrows' },
      h('button', { class: 'icon hero-arrow', type: 'button', 'aria-label': T('a.prev'), text: '‹', onclick: () => select((idx - 1 + slides.length) % slides.length, true) }),
      h('button', { class: 'icon hero-arrow', type: 'button', 'aria-label': T('a.next'), text: '›', onclick: () => select((idx + 1) % slides.length, true) })) : null,
    quick);

  function draw() {
    const s = slides[idx];
    const m = s.media;
    const f = s.file;
    const art = m.bannerImage || cover(m);
    setBackdrop(art);
    if (bars) {
      bars.querySelectorAll('.hero-bar-btn').forEach((b, i) => {
        b.classList.toggle('active', i === idx);
        b.setAttribute('aria-selected', String(i === idx));
      });
    }
    const pct = f && f.duration ? (f.position / f.duration) * 100 : null;
    const metaParts = [
      m.averageScore ? h('span', { class: 'hero-score', text: `♡ ${m.averageScore}%` }) : null,
      statusLabel(m.status) ? h('span', { text: statusLabel(m.status) }) : null,
      f && f.episode != null ? h('span', { text: `Ep. ${f.episode} · ${fmtTime(f.position)} / ${fmtTime(f.duration)}` })
        : (m.episodes ? h('span', { text: `${m.episodes} eps` }) : null),
      FORMAT[m.format] || m.format ? h('span', { text: [FORMAT[m.format] || m.format, m.seasonYear].filter(Boolean).join(' ') }) : null,
    ].filter(Boolean);
    const genres = (m.genres || []).slice(0, 4);
    const acts = [];
    if (f) {
      acts.push(h('button', { class: 'btn primary lg', id: 'hero-continue', type: 'button',
        onclick: () => openPlayer(f.id), text: T('a.continue_study') }));
      acts.push(h('button', { class: 'btn ghost lg', type: 'button',
        onclick: () => go(`#/media/${m.id}`), text: T('a.open_title2') }));
    } else {
      acts.push(h('button', { class: 'btn primary lg', type: 'button',
        onclick: () => go(`#/media/${m.id}`), text: T('a.study_open') }));
    }

    put(stage,
      art ? fadeImg({ class: `hero-art${m.bannerImage ? '' : ' blur'}`, src: art, alt: '', loading: 'eager' }) : null,
      h('div', { class: 'hero-fade' }),
      h('div', { class: 'hero-body hero-slide-in' },
        cover(m) ? fadeImg({ class: 'hero-poster', src: cover(m), alt: '', loading: 'eager' }) : null,
        h('div', { class: 'hero-text' },
          h('span', { class: 'chip accent', text: s.chip }),
          h('h1', { text: title(m) }),
          genres.length ? h('div', { class: 'hero-genres' }, genres.map((g) => h('span', { class: 'pill pill-soft', text: g }))) : null,
          metaParts.length ? h('div', { class: 'hero-meta' }, metaParts) : null,
          pct != null ? progressBar(pct, 'bar hero-bar') : null,
          m.description ? h('p', { class: 'hero-desc', text: plain(m.description) }) : null,
          h('div', { class: 'hero-actions' }, acts))));
  }

  function resetTimer() {
    clearInterval(timer);
    if (slides.length <= 1 || reducedMotion()) return;
    timer = setInterval(() => {
      if (!hero.isConnected) { clearInterval(timer); return; }
      if (!paused) select((idx + 1) % slides.length, false);
    }, 7000);
  }

  function select(nextIdx, manual) {
    idx = nextIdx;
    draw();
    if (manual) resetTimer();
  }

  hero.addEventListener('mouseenter', () => { paused = true; });
  hero.addEventListener('mouseleave', () => { paused = false; });
  hero.addEventListener('focusin', () => { paused = true; });
  hero.addEventListener('focusout', () => { paused = false; });

  draw();
  resetTimer();
  return hero;
}

function trendingCarouselSection(disc) {
  let activeGenre = 'Todos';
  let seq = 0;
  const track = h('div', { class: 'trend-row' });
  const pagesEl = h('div', { class: 'car-pages', 'aria-label': T('a.carousel_pages') });
  const ind = h('span', { class: 'genre-pill-ind no-anim', 'aria-hidden': 'true' });
  const gTrack = h('div', { class: 'genre-track', role: 'tablist', 'aria-label': T('a.filter_genre') }, ind);
  const gLeft = h('button', { class: 'genre-arrow left', type: 'button', 'aria-label': T('a.genres_prev'), text: '‹' });
  const gRight = h('button', { class: 'genre-arrow right', type: 'button', 'aria-label': T('a.genres_more'), text: '›' });
  const gWrap = h('div', { class: 'genre-bar-wrap' }, gLeft, gTrack, gRight);

  const syncPages = () => {
    const vw = Math.max(1, track.clientWidth);
    const maxS = Math.max(0, track.scrollWidth - vw);
    const count = maxS <= 6 ? 1 : Math.max(2, Math.min(8, Math.ceil(track.scrollWidth / vw)));
    const active = maxS <= 0 ? 0 : Math.min(count - 1, Math.round((track.scrollLeft / maxS) * (count - 1)));
    if (count <= 1) { put(pagesEl); return; }
    put(pagesEl, Array.from({ length: count }, (_, i) => h('button', {
      class: `car-page-bar${i === active ? ' on' : ''}`, type: 'button',
      'aria-label': T('a.page', { n: i + 1 }),
      onclick: () => {
        const target = count <= 1 ? 0 : (i === count - 1 ? maxS : (i / (count - 1)) * maxS);
        track.scrollTo({ left: target, behavior: reducedMotion() ? 'auto' : 'smooth' });
      },
    })));
  };

  const car = createCarousel(track, { onSync: syncPages });

  const syncGenreScroll = () => {
    gWrap.classList.toggle('can-left', gTrack.scrollLeft > 4);
    gWrap.classList.toggle('can-right', gTrack.scrollLeft + gTrack.clientWidth < gTrack.scrollWidth - 4);
  };
  const moveIndicator = (btn, immediate = false) => {
    if (!btn) return;
    if (immediate) ind.classList.add('no-anim');
    else ind.classList.remove('no-anim');
    ind.style.width = `${btn.offsetWidth}px`;
    ind.style.transform = `translateX(${btn.offsetLeft}px)`;
    if (immediate) { void ind.offsetWidth; ind.classList.remove('no-anim'); }
  };

  gLeft.addEventListener('click', () => gTrack.scrollBy({ left: -240, behavior: reducedMotion() ? 'auto' : 'smooth' }));
  gRight.addEventListener('click', () => gTrack.scrollBy({ left: 240, behavior: reducedMotion() ? 'auto' : 'smooth' }));
  gTrack.addEventListener('scroll', syncGenreScroll, { passive: true });
  enableDragScroll(gTrack, { onScroll: syncGenreScroll });
  if (typeof ResizeObserver === 'function') {
    const ro = new ResizeObserver(() => {
      syncGenreScroll();
      moveIndicator(gTrack.querySelector('.gitem.on'), true);
    });
    ro.observe(gTrack);
  }

  const renderCards = (items) => {
    if (!items.length) {
      put(track, h('div', { class: 'empty-slim glass', text: disc.error ? T('a.anilist_down', { err: disc.error }) : T('a.none_genre') }));
      requestAnimationFrame(car.sync);
      return;
    }
    put(track, items.map((m) => mediaCard(m, {
      badge: statusLabel(m.status) || null,
      scorePrefix: '♡ ',
      meta: [FORMAT[m.format] || m.format, seasonYearLabel(m) || m.seasonYear].filter(Boolean).join(' · '),
    })));
    animateIn(track);
    requestAnimationFrame(() => car.sync());
  };

  const selectGenre = async (genre, btnEl) => {
    activeGenre = genre;
    gTrack.querySelectorAll('.gitem').forEach((b) => {
      const on = b.dataset.genre === genre;
      b.classList.toggle('on', on);
      b.setAttribute('aria-selected', String(on));
    });
    moveIndicator(btnEl || gTrack.querySelector('.gitem.on'), false);
    const mySeq = ++seq;
    if (genre === 'Todos') {
      renderCards(disc.trending || []);
      return;
    }
    const localMatches = (disc.trending || []).filter((m) => (m.genres || []).includes(genre));
    try {
      const r = await api(`/api/anilist/discover?genre=${encodeURIComponent(genre)}&sort=TRENDING_DESC&per_page=20`);
      if (mySeq !== seq) return;
      const items = (r.items && r.items.length) ? r.items : localMatches;
      renderCards(items);
    } catch {
      if (mySeq !== seq) return;
      renderCards(localMatches);
    }
  };

  for (const g of TRENDING_GENRES) {
    gTrack.append(h('button', {
      class: `gitem${g === activeGenre ? ' on' : ''}`, type: 'button', role: 'tab',
      'data-genre': g, 'aria-selected': String(g === activeGenre), text: g,
      onclick: (e) => selectGenre(g, e.currentTarget),
    }));
  }
  renderCards(disc.trending || []);
  requestAnimationFrame(() => {
    syncGenreScroll();
    moveIndicator(gTrack.querySelector('.gitem.on'), true);
    car.sync();
  });

  return h('section', { class: 'home-sec' },
    h('div', { class: 'sec-head' },
      h('h2', {}, T('a.trending_now'), offlineChip(disc)),
      pagesEl),
    gWrap,
    car.wrap);
}

async function viewLibrary(view) {
  const [lib, cont, disc, provResp, st] = await Promise.all([
    api('/api/library'),
    api('/api/continue'),
    api('/api/discover').catch((e) => ({ trending: [], offline: true, error: e.message })),
    api('/api/providers').catch(() => ({ providers: [] })),
    api('/api/status').catch(() => null),
  ]);

  syncLocalMediaMap(lib.entries);
  const out = [];
  const slides = [];
  const seen = new Set();
  const localByMedia = new Map();
  for (const e of lib.entries) {
    if (e.media && e.files.length) localByMedia.set(e.media.id, e.files[0]);
  }
  for (const it of cont.items) {
    if (it.media && !seen.has(it.media.id)) {
      seen.add(it.media.id);
      slides.push({ media: it.media, file: it.file, chip: T('a.keep_studying') });
    }
  }
  for (const m of (disc.trending || [])) {
    if (slides.length >= 5) break;
    if (m && !seen.has(m.id)) {
      seen.add(m.id);
      slides.push({ media: m, file: localByMedia.get(m.id) || null, chip: T('a.trending') });
    }
  }

  const hasProv = (provResp.providers || []).some((p) => p.enabled && !p.invalid);
  const engineReady = !!(st && st.engine && st.engine.ready);
  const quickPill = !hasProv
    ? { href: '#/providers', text: T('a.enable_provider') }
    : (!engineReady ? { href: '#/settings', text: T('a.setup_ai') } : null);

  if (slides.length) out.push(heroCarousel(slides, quickPill));
  else setBackdrop(null);

  // Ordem Seanime: Hero -> Em alta agora -> Continuar estudando -> Biblioteca local
  out.push(trendingCarouselSection(disc));

  if (cont.items.length) {
    const cwTrack = h('div', { class: 'row no-scrollbar' }, cont.items.map(cwCard));
    const cwCar = createCarousel(cwTrack);
    out.push(h('h2', {}, T('a.keep_studying'), h('span', { class: 'count', text: cont.items.length })));
    out.push(cwCar.wrap);
    requestAnimationFrame(() => cwCar.sync());
  }
  if (!lib.entries.length) out.push(localFolderCta(lib));

  if (lib.entries.length || lib.unmatched.length) {
    out.push(h('h2', {}, T('a.local_library'), h('span', { class: 'count', text: T('a.n_titles', { n: lib.entries.length }) }), localAddButton()));
    if (lib.entries.length) {
      out.push(h('div', { class: 'grid' }, lib.entries.map((e) => {
        const eps = e.files.filter((f) => f.episode != null).length || e.files.length;
        // progresso da obra = média do quanto cada arquivo local já foi assistido (≥92% conta como visto)
        const watched = e.files.reduce((s, f) => s + (f.duration ? Math.min(1, f.position / f.duration / 0.92) : 0), 0);
        return mediaCard(e.media, { badge: `${eps} local`, progress: e.files.length ? watched / e.files.length : 0,
          meta: e.media.title ? undefined : T('a.no_data_offline') });
      })));
    }
  }

  if (lib.unmatched.length) {
    out.push(h('h2', {}, T('a.unmatched'), h('span', { class: 'count', text: lib.unmatched.length })));
    out.push(h('div', { class: 'unmatched' }, lib.unmatched.map((f) => h('div', { class: 'u glass' },
      h('span', { class: 'f', title: f.name, text: f.name }),
      h('span', { class: 'chip', text: f.title || '?' }),
      h('button', { class: 'btn ghost', onclick: () => openPlayer(f.id), text: '▶' }),
      h('button', { class: 'btn', onclick: () => openMatch([f]), text: T('a.link') })))));
  }
  view.replaceChildren(...out);
}

async function viewContinue(view) {
  setBackdrop(null);
  const cont = await api('/api/continue');
  view.replaceChildren(h('h2', {}, T('a.keep_studying')),
    cont.items.length ? h('div', { class: 'cw-grid' }, cont.items.map((it) => cwCard(it)))
      : h('div', { class: 'empty glass', text: T('a.nothing_going') }));
}

let discoverLiveSearch = null;

const FILTER_ICONS = {
  sort: [['path', { d: 'M3 6h18M6 12h12M10 18h4' }]],
  genre: [['polygon', { points: '12 2 15 8.5 22 9.3 17 14 18.2 21 12 17.7 5.8 21 7 14 2 9.3 9 8.5 12 2' }]],
  format: [['rect', { x: '2', y: '4', width: '20', height: '14', rx: '2' }], ['path', { d: 'M8 21h8M12 18v3' }]],
  season: [['path', { d: 'M11 20A7 7 0 0 1 9.8 6.1C15.5 5 17 4.48 19 2c1 2 2 4.18 2 8 0 5.5-4.78 10-10 10Z' }], ['path', { d: 'M2 21c0-3 1.85-5.36 5.08-6C9.5 14.52 12 13 13 12' }]],
  year: [['rect', { x: '3', y: '4', width: '18', height: '17', rx: '2' }], ['path', { d: 'M8 2v4M16 2v4M3 10h18' }]],
  status: [['circle', { cx: '12', cy: '12', r: '2' }], ['path', { d: 'M16.24 7.76a6 6 0 0 1 0 8.49m-8.48-.01a6 6 0 0 1 0-8.49m11.31-2.82a10 10 0 0 1 0 14.14m-14.14 0a10 10 0 0 1 0-14.14' }]],
  score: [['path', { d: 'm12 3 2.8 5.7 6.2.9-4.5 4.4 1 6.2L12 17.3 6.5 20.2l1-6.2L3 9.6l6.2-.9Z' }]],
  trash: [['path', { d: 'M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2m2 0v14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V6h12Z' }]],
  chev: [['polyline', { points: '6 9 12 15 18 9' }]],
};

async function viewDiscover(view, q) {
  setBackdrop(null);
  let curQ = (q || '').trim();
  const topSearch = document.getElementById('search-input');
  if (topSearch) topSearch.value = curQ;

  const opts = (pairs, placeholder) => [
    placeholder ? h('option', { value: '', text: placeholder }) : null,
    ...pairs.map(([v, t]) => h('option', { value: String(v), text: t })),
  ].filter(Boolean);

  const sortSel = h('select', { id: 'disc-sort', 'aria-label': T('a.sort') }, opts([
    ['TRENDING_DESC', T('a.trending')],
    ['SCORE_DESC', T('a.best_score')],
    ['POPULARITY_DESC', T('a.popular')],
    ['START_DATE_DESC', T('a.newest')],
  ]));
  const genreSel = h('select', { id: 'disc-genre', 'aria-label': T('a.genre') }, opts(DISCOVER_GENRES.map((g) => [g, g]), T('a.all_genres')));
  const fmtSel = h('select', { id: 'disc-format', 'aria-label': T('a.format') }, opts([
    ['TV', 'TV'], ['MOVIE', T('a.movie')], ['OVA', 'OVA'], ['ONA', 'ONA'], ['TV_SHORT', T('a.tv_short')], ['SPECIAL', T('a.special')],
  ], T('a.all_formats')));
  const seasonSel = h('select', { id: 'disc-season', 'aria-label': T('a.season') }, opts([
    ['WINTER', T('a.winter')], ['SPRING', T('a.spring')], ['SUMMER', T('a.summer')], ['FALL', T('a.fall')],
  ], T('a.all_seasons')));
  const curYear = new Date().getFullYear() + 1;
  const years = Array.from({ length: curYear - 1969 }, (_, i) => [curYear - i, String(curYear - i)]);
  const yearSel = h('select', { id: 'disc-year', 'aria-label': T('a.year') }, opts(years, T('a.any_year')));
  const statusSel = h('select', { id: 'disc-status', 'aria-label': T('a.status') }, opts([
    ['RELEASING', T('a.releasing')], ['FINISHED', T('a.finished')], ['NOT_YET_RELEASED', T('a.upcoming')], ['HIATUS', T('a.hiatus')],
  ], T('a.any_status')));
  const scoreSel = h('select', { id: 'disc-score', 'aria-label': T('a.min_score') }, opts([
    ['60', '60%+'], ['70', '70%+'], ['75', '75%+'], ['80', '80%+'], ['85', '85%+'], ['90', '90%+'],
  ], T('a.any_score')));

  const makeCtrl = (iconKey, sel, defVal = '') => {
    const wrap = h('div', { class: 'f-ctrl' },
      h('span', { class: 'f-ico' }, svgIcon(FILTER_ICONS[iconKey])),
      sel,
      h('span', { class: 'f-chev' }, svgIcon(FILTER_ICONS.chev)));
    return { wrap, sel, defVal };
  };

  const ctrls = [
    makeCtrl('sort', sortSel, 'TRENDING_DESC'),
    makeCtrl('genre', genreSel, ''),
    makeCtrl('format', fmtSel, ''),
    makeCtrl('season', seasonSel, ''),
    makeCtrl('year', yearSel, ''),
    makeCtrl('status', statusSel, ''),
    makeCtrl('score', scoreSel, ''),
  ];

  const clearBtn = h('button', { class: 'disc-reset', id: 'disc-clear', type: 'button', disabled: true },
    svgIcon(FILTER_ICONS.trash), h('span', { text: T('a.clear_filters') }));
  const side = h('aside', { class: 'disc-side', id: 'disc-side', 'aria-label': T('a.filters_aria') },
    ctrls.map((c) => c.wrap),
    clearBtn);

  const toggleBtn = h('button', { class: 'btn ghost disc-filter-toggle', type: 'button', 'aria-expanded': 'false', text: T('a.filters') });
  toggleBtn.addEventListener('click', () => {
    const open = side.classList.toggle('open');
    toggleBtn.setAttribute('aria-expanded', String(open));
  });

  const countEl = h('span', { class: 'count', text: '…' });
  const qBadgeWrap = h('span', {});
  const statusWrap = h('span', {});
  const grid = h('div', { class: 'disc-grid' });
  const moreBtn = h('button', { class: 'btn', id: 'disc-more', type: 'button', text: T('a.load_more'), hidden: true });
  const main = h('div', { class: 'disc-main' },
    h('div', { class: 'row-head disc-head' },
      h('h2', {}, T('a.discover'), countEl, qBadgeWrap, statusWrap),
      toggleBtn),
    grid,
    h('div', { class: 'disc-more-wrap' }, moreBtn));

  view.replaceChildren(h('div', { class: 'discover-layout' }, side, main));

  const syncFilterState = () => {
    let anyActive = !!curQ;
    for (const c of ctrls) {
      const act = c.sel.value !== c.defVal;
      c.wrap.classList.toggle('active', act);
      if (act) anyActive = true;
    }
    clearBtn.disabled = !anyActive;
    clearBtn.classList.toggle('active', anyActive);
    put(qBadgeWrap, curQ ? h('button', { class: 'disc-q-chip', type: 'button', title: T('a.remove_search'),
      onclick: () => { curQ = ''; if (topSearch) topSearch.value = ''; if (location.hash.startsWith('#/discover/')) history.replaceState(null, '', '#/discover'); run(false); } },
    h('span', { text: `“${curQ}”` }), h('b', { text: '✕' })) : null);
  };

  let curPage = 1;
  let reqSeq = 0;
  let deb = 0;

  async function run(append) {
    syncFilterState();
    const mySeq = ++reqSeq;
    const p = append ? curPage + 1 : 1;
    if (!append) {
      put(grid, Array.from({ length: 12 }, () => h('div', { class: 'sk sk-card' })));
      moreBtn.hidden = true;
    } else {
      moreBtn.disabled = true;
      moreBtn.textContent = T('a.loading');
    }
    const params = new URLSearchParams({ sort: sortSel.value, page: String(p), per_page: '24' });
    if (curQ) params.set('q', curQ);
    if (genreSel.value) params.set('genre', genreSel.value);
    if (fmtSel.value) params.set('format', fmtSel.value);
    if (seasonSel.value) params.set('season', seasonSel.value);
    if (yearSel.value) params.set('year', yearSel.value);
    if (statusSel.value) params.set('status', statusSel.value);
    if (scoreSel.value) params.set('min_score', scoreSel.value);

    try {
      const r = await api(`/api/anilist/discover?${params}`);
      if (mySeq !== reqSeq) return;
      curPage = r.page || p;
      const cards = (r.items || []).map((m) => mediaCard(m, {
        badge: statusLabel(m.status) || null,
        scorePrefix: '♡ ',
        meta: seasonYearLabel(m) || (m.seasonYear ? String(m.seasonYear) : (FORMAT[m.format] || m.format)),
      }));
      if (append) grid.append(...cards);
      else if (cards.length) put(grid, cards);
      else put(grid, h('div', { class: 'empty glass disc-empty', text: r.error ? T('a.anilist_down', { err: r.error }) : T('a.none_filters') }));
      const shown = grid.querySelectorAll('.card').length;
      countEl.textContent = r.total ? `${shown} / ${r.total}` : String(shown);
      put(statusWrap, offlineChip(r));
      moreBtn.hidden = !r.has_next;
    } catch (e) {
      if (mySeq !== reqSeq) return;
      if (!append) put(grid, h('div', { class: 'empty glass disc-empty', text: T('a.error', { err: e.message }) }));
      else toast(e.message, 'bad');
    } finally {
      if (mySeq === reqSeq) {
        moreBtn.disabled = false;
        moreBtn.textContent = T('a.load_more');
      }
    }
  }

  discoverLiveSearch = (nextQ) => {
    if (!side.isConnected) { discoverLiveSearch = null; return; }
    curQ = (nextQ || '').trim();
    clearTimeout(deb);
    deb = setTimeout(() => run(false), 320);
  };

  [sortSel, genreSel, fmtSel, seasonSel, yearSel, statusSel, scoreSel].forEach((s) => s.addEventListener('change', () => run(false)));
  moreBtn.addEventListener('click', () => run(true));
  clearBtn.addEventListener('click', () => {
    curQ = '';
    if (topSearch) topSearch.value = '';
    if (location.hash.startsWith('#/discover/')) history.replaceState(null, '', '#/discover');
    sortSel.value = 'TRENDING_DESC';
    genreSel.value = ''; fmtSel.value = ''; seasonSel.value = '';
    yearSel.value = ''; statusSel.value = ''; scoreSel.value = '';
    run(false);
  });

  await run(false);
}

function offlineChip(r) { return r.offline || r.stale ? h('span', { class: 'chip', text: r.offline ? 'offline' : 'cache' }) : null; }

const LIST_NAMES = { CURRENT: 'Assistindo', PLANNING: 'Planejo assistir', COMPLETED: 'Completos', PAUSED: 'Pausados', DROPPED: 'Abandonados', REPEATING: 'Revendo' };

async function viewLists(view) {
  setBackdrop(null);
  const [cfg, lib] = await Promise.all([api('/api/config'), api('/api/library')]);
  syncLocalMediaMap(lib.entries);
  const name = cfg.anilist.username;
  const al = name ? await api(`/api/anilist/user?name=${encodeURIComponent(name)}`).catch((e) => ({ lists: [], error: e.message })) : null;

  const sections = [{
    label: T('a.lib_local_n', { n: lib.entries.length }),
    render: () => (lib.entries.length
      ? lib.entries.map((e) => {
        const eps = e.files.filter((f) => f.episode != null).length || e.files.length;
        const watched = e.files.reduce((s, f) => s + (f.duration ? Math.min(1, f.position / f.duration / 0.92) : 0), 0);
        return mediaCard(e.media, { badge: `${eps} local`, progress: e.files.length ? watched / e.files.length : 0 });
      })
      : h('div', { class: 'empty glass disc-empty' }, h('p', { text: T('a.no_local') }),
        h('a', { class: 'btn primary', href: '#/settings', text: T('a.config_folders') }))),
  }];

  if (al && al.lists && al.lists.length) {
    for (const l of al.lists) {
      sections.push({
        label: `${LIST_NAMES[l.status] || l.name} (${l.entries.length})`,
        render: () => l.entries.map((e) => mediaCard(e.media, {
          badge: e.progress ? `ep ${e.progress}${e.media.episodes ? '/' + e.media.episodes : ''}` : null,
          progress: e.progress && e.media.episodes ? e.progress / e.media.episodes : 0,
          watchedCount: e.progress || 0,
        })),
      });
    }
  } else {
    sections.push({
      label: name ? `AniList (${name})` : 'AniList',
      render: () => h('div', { class: 'empty glass disc-empty' },
        h('p', { text: name ? (al && al.error ? T('a.anilist_down', { err: al.error }) : T('a.lists_empty')) : T('a.lists_hint') }),
        h('a', { class: 'btn primary', href: '#/settings', text: T('a.config_anilist') })),
    });
  }

  let active = 0;
  const tabs = h('div', { class: 'tabs', role: 'tablist' });
  const grid = h('div', { class: 'grid' });
  const render = () => {
    tabs.replaceChildren(...sections.map((s, i) => h('button', { class: `tab ${i === active ? 'on' : ''}`, role: 'tab',
      'aria-selected': String(i === active), onclick: () => { active = i; render(); }, text: s.label })));
    put(grid, sections[active].render());
    animateIn(grid);
  };
  render();
  view.replaceChildren(h('h2', { text: name ? T('a.lib_lists_user', { name }) : T('a.lib_lists') }), tabs, grid);
}

// ---------- página da obra: grade rica de episódios, personagens, relacionados e recomendações ----------
const REL_KEYS = { PREQUEL: 'a.rel_prequel', SEQUEL: 'a.rel_sequel', SIDE_STORY: 'a.rel_side', MOVIE: 'a.movie', PARENT: 'a.rel_parent',
  ALTERNATIVE: 'a.rel_alt', SPIN_OFF: 'a.rel_spinoff', SUMMARY: 'a.rel_summary', ADAPTATION: 'a.rel_adapt',
  COMPILATION: 'a.rel_comp', CONTAINS: 'a.rel_contains', OTHER: 'a.rel_other' };
const ROLE_KEYS = { MAIN: 'a.role_main', SUPPORTING: 'a.role_supp', BACKGROUND: 'a.role_bg' };
const relLabel = (t) => T(REL_KEYS[t] || 'a.rel_other');
const roleLabel = (r) => (ROLE_KEYS[r] ? T(ROLE_KEYS[r]) : (r || ''));
const EP_RANGE = 24;

/** Imagem com cascata de fontes (listener JS, sem onerror inline); esgotadas, vira o placeholder — nunca ícone quebrado. */
function cascadeImg(srcs, placeholder) {
  const list = [...new Set((srcs || []).filter(Boolean))];
  if (!list.length) return placeholder();
  let i = 0;
  const img = fadeImg({ src: list[0], alt: '', loading: 'lazy', decoding: 'async', referrerpolicy: 'no-referrer' });
  img.addEventListener('load', () => img.classList.add('in'));
  img.addEventListener('error', () => {
    i += 1;
    if (i < list.length) { img.classList.remove('in'); img.src = list[i]; return; }
    img.replaceWith(placeholder());
  });
  return img;
}
const epImage = (ep) => cascadeImg(ep.images && ep.images.length ? ep.images : [ep.image], () => h('div', { class: 'epc-ph', text: '◫' }));

function closeEpMenus() { document.querySelectorAll('.epc-menu').forEach((x) => x.remove()); }

function openEpInfo(m, ep, file) {
  const dlg = h('dialog', { class: 'glass ep-info-dlg' });
  const rows = [
    ep.air_date ? ['Exibição', ep.air_date] : null,
    ep.duration ? ['Duração', `${ep.duration} min`] : null,
    file ? ['Arquivo local', file.name] : null,
    file && file.resolution ? ['Resolução', file.resolution] : null,
    file && file.group ? ['Grupo', file.group] : null,
    file && file.size && typeof fmtSize === 'function' ? [T('a.size'), fmtSize(file.size)] : null,
  ].filter(Boolean);
  put(dlg, h('div', { class: 'dlg' },
    h('h3', { text: `${T('a.episode', { n: ep.number })}${ep.title ? ` · ${ep.title}` : ''}` }),
    h('div', { class: 'muted', text: title(m) }),
    h('p', { class: 'ep-info-sum', text: ep.summary || T('a.no_summary') }),
    rows.length ? h('dl', { class: 'ep-info-meta' }, rows.flatMap(([k, v]) => [h('dt', { text: k }), h('dd', { text: v })])) : null,
    h('div', { class: 'dlg-actions' }, h('span'), h('button', { class: 'btn', type: 'button', text: T('common.close'), onclick: () => dlg.close() }))));
  dlg.addEventListener('close', () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
}

/** Grade 3 colunas de episódios (miniatura 16:9, duração, título, sinopse, ⓘ e ⋮). Cai na lista simples se não houver metadados. */
async function renderEpisodeGrid(box, m, files, fallbackRows, searchEp) {
  let meta = null;
  let dls = [];
  try { meta = await api(`/api/media/${m.id}/episodes`); } catch { meta = null; }
  try { dls = (await api('/api/downloads')).items || []; } catch { dls = []; }
  if (!box.isConnected) return;
  const items = (meta && meta.items) || [];
  if (!items.length) {
    put(box, files.length ? h('div', { class: 'eps' }, fallbackRows)
      : h('div', { class: 'empty glass' }, h('p', { text: T('a.no_local_files') }),
        h('button', { class: 'btn primary', type: 'button', onclick: () => searchEp(null), text: T('a.search_eps') })));
    return;
  }
  const localBy = new Map();
  files.forEach((f) => { if (f.episode != null && !localBy.has(f.episode)) localBy.set(f.episode, f); });
  const activeBy = new Map(dls.filter((x) => x.anilist_id === m.id && x.episode_number != null && DL_ACTIVE.has(x.status))
    .map((x) => [x.episode_number, x]));
  const nextFile = files.find((f) => !f.duration || f.position / f.duration < 0.92);
  const startEp = nextFile && nextFile.episode ? nextFile.episode : 1;
  let range = Math.floor((Math.min(startEp, items.length) - 1) / EP_RANGE);
  const grid = h('div', { class: 'ep-grid-rich' });
  const ranges = h('div', { class: 'ep-ranges', role: 'tablist' });

  const epState = (ep) => {
    const f = localBy.get(ep.number);
    const act = activeBy.get(ep.number);
    const pct = f && f.duration ? Math.min(100, (f.position / f.duration) * 100) : 0;
    const state = f ? (pct >= 92 ? ['Visto', 'seen'] : ['Pronto', 'ready'])
      : (act ? [act.status === 'downloading' ? `Baixando ${Math.round((act.progress || 0) * 100)}%` : 'Baixando', 'busy'] : ['Buscar', 'find']);
    return { f, act, pct, state };
  };
  const openEp = (ep) => {
    const { f, act } = epState(ep);
    closeEpMenus();
    if (f) openPlayer(f.id);
    else if (act) go('#/downloads');
    else searchEp(ep.number);
  };
  const spotCard = (ep) => {
    const { pct, state } = epState(ep);
    return h('div', { class: 'ep-spot-card', tabindex: '0', role: 'button', 'aria-label': `${T('a.episode', { n: ep.number })}${ep.title ? `: ${ep.title}` : ''}`,
      onclick: () => openEp(ep), onkeydown: (e) => { if (e.key === 'Enter') openEp(ep); } },
    epImage(ep),
    h('span', { class: `epc-state ${state[1]}`, text: state[0] }),
    h('div', { class: 'ep-spot-txt' },
      h('div', { class: 'ep-spot-num' }, T('a.episode_of', { n: ep.number, total: items.length }), ep.duration ? h('span', { class: 'epc-dur', text: `${ep.duration}m` }) : null),
      h('div', { class: 'ep-spot-title', text: ep.title || T('a.episode', { n: ep.number }) })),
    pct > 0 ? progressBar(pct, 'bar epc-bar') : null);
  };
  const spotTrack = h('div', { class: 'ep-spot-track no-scrollbar' });
  const spotBars = h('div', { class: 'ep-spot-bars', role: 'group', 'aria-label': T('a.spot_pages') });
  const spot = h('div', { class: 'ep-spot' }, spotBars, spotTrack);
  const syncSpot = () => {
    const w = spotTrack.clientWidth;
    if (!w) return;
    const pages = Math.max(1, Math.round(spotTrack.scrollWidth / w));
    const cur = Math.min(pages - 1, Math.round(spotTrack.scrollLeft / w));
    if (spotBars.children.length !== pages) {
      put(spotBars, Array.from({ length: pages }, (_, i) => h('button', { class: 'ep-spot-bar', type: 'button', 'aria-label': T('a.page', { n: i + 1 }),
        onclick: () => spotTrack.scrollTo({ left: i * spotTrack.clientWidth, behavior: reducedMotion() ? 'auto' : 'smooth' }) })));
    }
    [...spotBars.children].forEach((b, i) => b.classList.toggle('on', i === cur));
  };
  {
    const from = Math.max(0, Math.min(startEp - 1, items.length - 12));
    put(spotTrack, items.slice(from, from + 12).map(spotCard));
    spotTrack.addEventListener('scroll', () => requestAnimationFrame(syncSpot), { passive: true });
    if (typeof ResizeObserver === 'function') new ResizeObserver(syncSpot).observe(spotTrack);
  }

  const card = (ep) => {
    const f = localBy.get(ep.number);
    const act = activeBy.get(ep.number);
    const pct = f && f.duration ? Math.min(100, (f.position / f.duration) * 100) : 0;
    const seen = pct >= 92;
    const state = f ? (seen ? ['Visto', 'seen'] : ['Pronto', 'ready'])
      : (act ? [act.status === 'downloading' ? `Baixando ${Math.round((act.progress || 0) * 100)}%` : 'Baixando', 'busy'] : ['Buscar', 'find']);
    const go1 = () => openEp(ep);
    const mkBtn = (txt, label, fn, cls = '') => h('button', { class: `epc-btn ${cls}`, type: 'button', title: label, 'aria-label': label,
      onclick: (e) => { e.stopPropagation(); fn(e); }, text: txt });
    const acts = h('div', { class: 'epc-acts' });
    acts.append(mkBtn('ⓘ', 'Sinopse e detalhes', () => openEpInfo(m, ep, f)));
    if (f && isLocalCfg()) acts.append(mkBtn('↗', T('ext.open_in_external'), () => launchExternal(f.id)));
    acts.append(
      mkBtn('⋮', 'Mais ações', (e) => {
        const had = acts.querySelector('.epc-menu');
        closeEpMenus();
        if (had) return;
        const item = (txt, fn) => h('button', { class: 'epc-mi', type: 'button', role: 'menuitem', text: txt,
          onclick: (ev) => { ev.stopPropagation(); closeEpMenus(); fn(); } });
        const menu = h('div', { class: 'epc-menu', role: 'menu' },
          f ? item('▶ Estudar agora', () => openPlayer(f.id)) : null,
          f && isLocalCfg() ? item(T('ext.open_in_external'), () => launchExternal(f.id)) : null,
          item(`🔎 Buscar release do Ep. ${ep.number}`, () => searchEp(ep.number)),
          f ? item(T('a.retranslate_item'), () => { openPlayer(f.id); toast(T('a.retranslate_toast'), 'ok'); }) : null);
        acts.append(menu);
        e.currentTarget.blur();
      }));
    const thumb = h('div', { class: 'epc-thumb' },
      epImage(ep),
      h('span', { class: `epc-state ${state[1]}`, text: state[0] }),
      pct > 0 ? progressBar(pct, 'bar epc-bar') : null);
    return h('div', { class: `epc${seen ? ' seen' : ''}`, tabindex: '0', role: 'button', 'data-ep': String(ep.number),
      'aria-label': `${T('a.episode', { n: ep.number })}${ep.title ? `: ${ep.title}` : ''}`,
      onclick: go1, onkeydown: (e) => { if (e.key === 'Enter' && e.target === e.currentTarget) go1(); } },
    thumb,
    h('div', { class: 'epc-main' },
      h('div', { class: 'epc-top' }, h('span', { class: 'epc-num', text: T('a.episode', { n: ep.number }) }),
        ep.duration ? h('span', { class: 'epc-dur', text: `${ep.duration}m` }) : null),
      h('div', { class: 'epc-title', text: ep.title || T('a.episode', { n: ep.number }) }),
      ep.summary ? h('p', { class: 'epc-sum', text: ep.summary }) : null),
    acts);
  };

  const render = () => {
    const pages = Math.ceil(items.length / EP_RANGE);
    put(ranges, pages > 1 ? Array.from({ length: pages }, (_, i) => {
      const a = i * EP_RANGE + 1;
      const b = Math.min(items.length, (i + 1) * EP_RANGE);
      return h('button', { class: `ep-range${i === range ? ' on' : ''}`, type: 'button', text: `${a}–${b}`,
        onclick: () => { range = i; render(); } });
    }) : null);
    put(grid, items.slice(range * EP_RANGE, (range + 1) * EP_RANGE).map(card));
    animateIn(grid);
  };
  render();
  const loose = files.filter((f) => f.episode == null);
  put(box, spot, ranges, grid, loose.length ? [h('h3', { class: 'sec', text: T('a.other_files') }),
    h('div', { class: 'eps' }, fallbackRows.slice(files.length - loose.length))] : null);
}

function mediaExtraSections(m, view) {
  const rel = ((m.relations && m.relations.edges) || []).filter((e) => e.node && e.node.id);
  const recs = ((m.recommendations && m.recommendations.nodes) || []).map((n) => n.mediaRecommendation).filter(Boolean);
  const chars = ((m.characters && m.characters.edges) || []).filter((e) => e.node && e.node.name && e.node.name.full);
  const sec = (label, count, body) => h('section', { class: 'media-sec' }, h('h2', {}, label, h('span', { class: 'count', text: String(count) })), body);
  const out = [];
  if (chars.length) {
    out.push(sec(T('a.characters'), chars.length, h('div', { class: 'char-grid' }, chars.map((e) => {
      const c = e.node;
      const img = c.image && (c.image.url || c.image.large || c.image.medium);
      const add = h('button', { class: 'char-add', type: 'button', title: T('a.add_gloss_title', { name: c.name.full }),
        onclick: async (ev) => {
          const btn = ev.currentTarget;
          btn.disabled = true;
          try {
            await api(`/api/anime/${m.id}/glossary`, { method: 'POST',
              body: { source_term: c.name.full, target_term: c.name.full, note: 'Personagem' } });
            toast(T('a.added_gloss', { name: c.name.full }), 'ok');
            btn.textContent = T('a.in_gloss');
          } catch (err) { toast(err.message, 'bad'); btn.disabled = false; }
        }, text: T('a.plus_gloss') });
      return h('div', { class: 'char' },
        h('div', { class: 'char-img' }, img ? fadeImg({ src: img, alt: '', loading: 'lazy', decoding: 'async' }) : h('div', { class: 'epc-ph', text: '◫' })),
        h('div', { class: 'char-txt' },
          h('div', { class: 'char-name' }, c.id ? h('a', { href: `https://anilist.co/character/${c.id}`, target: '_blank',
            rel: 'noopener noreferrer', title: T('a.open_anilist'), text: c.name.full }) : c.name.full),
          c.age ? h('div', { class: 'char-age', text: T('a.age_yrs', { n: c.age }) }) : null,
          h('div', { class: `char-role ${String(e.role || '').toLowerCase()}`, text: roleLabel(e.role) }),
          add));
    }))));
  }
  if (rel.length) {
    const relBadge = (e) => (e.node.type === 'ANIME' ? relLabel(e.relationType)
      : (e.node.format === 'NOVEL' ? 'Novel' : e.node.format === 'ONE_SHOT' ? 'One-shot' : 'Mangá'));
    out.push(sec(T('a.related'), rel.length, h('div', { class: 'grid media-rel' }, rel.map((e) => mediaCard(
      { ...e.node, averageScore: null },
      { badge: relBadge(e), noHover: e.node.type !== 'ANIME',
        external: e.node.type === 'ANIME' ? null : `https://anilist.co/manga/${e.node.id}`,
        meta: seasonYearLabel(e.node) || FORMAT[e.node.format] || '' })))));
  }
  if (recs.length) {
    out.push(sec(T('a.recs'), recs.length, h('div', { class: 'grid media-recs' }, recs.map((r) => mediaCard(
      r, { meta: seasonYearLabel(r) || FORMAT[r.format] || '' })))));
  }
  return out;
}

/** Ações rápidas à esquerda da barra: baixar o próximo episódio + contagem do próximo lançamento (se no ar). */
function mediaQuickActions(m, files, searchEp) {
  const na = m.nextAiringEpisode;
  const released = na ? na.episode - 1 : (m.episodes || 0);
  const have = new Set(files.map((f) => f.episode).filter((x) => x != null));
  let want = 0;
  for (let n = 1; n <= released; n++) if (!have.has(n)) { want = n; break; }
  const out = [];
  if (want) {
    out.push(h('button', { class: 'btn primary', type: 'button', id: 'media-next-dl',
      title: T('a.next_dl_tip', { n: want }), onclick: () => searchEp(want), text: T('a.next_dl', { n: want }) }));
  }
  if (na && na.airingAt) {
    const when = new Date(na.airingAt * 1000);
    const left = na.airingAt * 1000 - Date.now();
    const days = Math.floor(left / 86400000);
    const hrs = Math.floor((left % 86400000) / 3600000);
    const eta = left > 0 ? (days ? `${days}d ${hrs}h` : `${hrs}h`) : T('a.soon_short');
    out.push(h('span', { class: 'air-chip', title: when.toLocaleString(window.AiyoriI18n.lang || 'pt-BR'),
      text: T('a.ep_in', { n: na.episode, t: eta }) }));
  }
  return h('div', { class: 'media-quick' }, out);
}

async function viewMedia(view, id, queryTab = 'eps') {
  const [d] = await Promise.all([api(`/api/media/${id}`), refreshFavorites()]);
  const m = d.media;
  setBackdrop(m.bannerImage || cover(m));
  const cfg = window.AiyoriPrefs && window.AiyoriPrefs.config ? window.AiyoriPrefs.config() : null;
  const dynOn = !cfg || !cfg.appearance || cfg.appearance.dynamic_cover_accent !== false;
  const coverTint = dynOn ? clampCoverColor(m.coverImage && m.coverImage.color) : null;
  if (coverTint) {
    view.style.setProperty('--media-accent', coverTint.accent);
    view.style.setProperty('--media-glow', coverTint.glow);
    view.classList.add('has-media-accent');
  }
  const t = m.title || {};
  const next = d.files.find((f) => !f.duration || f.position / f.duration < 0.92);
  const eps = d.files.map((f) => {
    const pct = f.duration ? Math.min(100, (f.position / f.duration) * 100) : 0;
    const seen = pct >= 92;
    return h('div', { class: `ep${seen ? ' seen' : ''}` },
      h('div', { class: 'num', text: f.episode ?? '–' }),
      h('div', { class: 'ep-main' },
        h('div', { class: 'ep-title' }, `${f.season ? `T${f.season} · ` : ''}${T('p.episode', { n: f.episode ?? '?' })}${f.resolution ? ' · ' + f.resolution : ''}`,
          h('span', { class: `pill ${seen ? 'pill-seen' : 'pill-ok'}`, text: seen ? T('a.seen') : T('a.ready') })),
        h('div', { class: 'name', text: f.name }), pct ? progressBar(pct) : null),
      h('button', { class: 'btn ghost icon-btn', title: T('a.fix_match'), 'aria-label': T('a.fix_match'), onclick: () => openMatch([f]), text: '⇄' }),
      isLocalCfg() ? h('button', { class: 'btn ghost icon-btn', title: T('ext.open_in_external'), 'aria-label': T('ext.open_in_external'),
        onclick: () => launchExternal(f.id), text: '↗' }) : null,
      h('button', { class: 'btn primary', onclick: () => openPlayer(f.id), text: pct > 2 && !seen ? T('a.resume') : T('a.study_ep') }));
  });
  const art = m.bannerImage || cover(m);
  const pill = (x, cls = '') => h('span', { class: `pill ${cls}`, text: x });
  const epBox = h('div', { class: 'ep-rich' }, h('div', { class: 'loading' }, h('span', { class: 'spin' }), T('a.loading_eps')));
  const searchEp = (n) => {
    show('src');
    if (n != null) document.dispatchEvent(new CustomEvent('aiyori:search-ep', { detail: { episode: n } }));
  };

  const panels = {
    eps: h('div', { class: 'tab-panel', role: 'tabpanel' }, epBox),
    src: h('div', { class: 'tab-panel', role: 'tabpanel' }, mediaSources(m, d.files)),
  };
  const tabInd = h('span', { class: 'tab-ind', 'aria-hidden': 'true' });
  const tabBtn = (id, label) => h('button', { class: 'tab', type: 'button', role: 'tab', 'data-tab': id,
    onclick: () => (id === 'gloss' ? window.AiyoriStudy.openGlossary(m.id, title(m)) : show(id)) }, label);
  const tabs = h('div', { class: 'tabs media-tabs has-ind', role: 'tablist' },
    tabInd,
    tabBtn('eps', [T('a.tab_eps'), ' ', h('span', { class: 'count', text: d.files.length })]), tabBtn('src', T('a.tab_src')), tabBtn('gloss', T('a.tab_gloss')));
  function syncMediaTabInd() {
    const onBtn = tabs.querySelector('.tab.on');
    if (onBtn && onBtn.offsetWidth > 0) {
      tabInd.style.width = `${Math.max(20, onBtn.offsetWidth - 16)}px`;
      tabInd.style.transform = `translate3d(${onBtn.offsetLeft + 8}px, 0, 0)`;
    }
  }
  function show(id) {
    const key = panels[id] ? id : 'eps';
    for (const [k, p] of Object.entries(panels)) p.hidden = k !== key;
    tabs.querySelectorAll('.tab').forEach((b) => { const on = b.dataset.tab === key; b.classList.toggle('on', on); b.setAttribute('aria-selected', String(on)); });
    animateIn(panels[key]);
    syncMediaTabInd();
    requestAnimationFrame(syncMediaTabInd);
  }
  const isFav = FAV_IDS.has(Number(m.id));
  const favBtn = h('button', { class: `btn ghost${isFav ? ' on' : ''}`, type: 'button', id: 'media-fav',
    'aria-pressed': String(isFav), text: isFav ? T('fav.saved') : T('fav.add'),
    onclick: () => toggleFavorite(m, favBtn) });

  put(view,
    h('div', { class: 'media-hero' },
      art ? fadeImg({ class: `media-hero-art${m.bannerImage ? '' : ' blur'}`, src: art, alt: '', loading: 'eager' }) : null,
      h('div', { class: 'media-hero-fade' })),
    h('div', { class: 'detail-head' },
      cover(m) ? fadeImg({ class: 'poster', src: cover(m), alt: '', loading: 'eager' }) : h('div', { class: 'poster placeholder', text: '◫' }),
      h('div', { class: 'detail-info' },
        h('h1', { text: title(m) }),
        t.native ? h('div', { class: 'muted', text: [t.romaji, t.native].filter(Boolean).join(' · ') }) : null,
        h('div', { class: 'pills' },
          [FORMAT[m.format] || m.format, m.season && m.seasonYear ? `${m.season} ${m.seasonYear}` : m.seasonYear,
            m.episodes ? T('a.episodes_count', { n: m.episodes }) : null,
            m.studios && m.studios.nodes && m.studios.nodes[0] ? m.studios.nodes[0].name : null]
            .filter(Boolean).map((x) => pill(x)),
          m.averageScore ? pill(`★ ${m.averageScore}%`, 'pill-score') : null),
        h('div', { class: 'pills' }, (m.genres || []).map((g) => pill(g, 'pill-soft'))),
        h('div', { class: 'hero-actions' },
          next ? h('button', { class: 'btn primary lg', onclick: () => openPlayer(next.id),
            text: next.position > 5 ? T('a.continue_ep', { n: next.episode ?? '' }) : T('a.study_next_ep', { n: next.episode ?? '' }) }) : null,
          favBtn,
          h('button', { class: 'btn ghost', type: 'button', id: 'media-glossary', title: T('a.glossary_tip'),
            onclick: () => window.AiyoriStudy.openGlossary(m.id, title(m)), text: T('a.glossary_btn') }),
          h('a', { class: 'btn ghost', href: `https://anilist.co/anime/${m.id}`, target: '_blank', rel: 'noopener noreferrer', text: 'AniList ↗' })),
        h('p', { class: 'desc', text: plain(m.description) }))),
    h('div', { class: 'media-bar' }, mediaQuickActions(m, d.files, searchEp), tabs),
    panels.eps, panels.src, mediaExtraSections(m));
  show(queryTab === 'src' ? 'src' : 'eps');
  renderEpisodeGrid(epBox, m, d.files, eps, searchEp).catch(() => {
    put(epBox, d.files.length ? h('div', { class: 'eps' }, eps) : h('div', { class: 'empty glass', text: T('a.ep_load_fail') }));
  });
}

// ---------- caderno ----------
function speak(text, lang) {
  if (window.AiyoriTTS) return window.AiyoriTTS.speakText(text, lang);
  if (!window.speechSynthesis) { toast(T('a.no_speech'), 'bad'); return; }
  const u = new SpeechSynthesisUtterance(text);
  if (lang) u.lang = lang;
  speechSynthesis.cancel();
  speechSynthesis.speak(u);
}

function vocabItem(it, onRemoved) {
  let armed = 0;
  const del = h('button', { class: 'btn ghost', type: 'button', text: T('a.remove') });
  del.addEventListener('click', async () => {
    if (!armed) { // segundo clique confirma
      del.textContent = T('a.confirm_remove');
      armed = setTimeout(() => { armed = 0; del.textContent = T('a.remove'); }, 3500);
      return;
    }
    clearTimeout(armed);
    try { await api(`/api/vocab/${encodeURIComponent(it.id)}`, { method: 'DELETE' }); onRemoved(); }
    catch (e) { toast(e.message, 'bad'); }
  });
  const term = it.termo || it.frase;
  const line = (text, cls) => (text ? h('p', { class: cls, text }) : null);
  return h('article', { class: 'vocab-item glass' },
    h('div', {},
      h('div', { class: 'term', lang: it.idioma_origem || null, text: term }),
      line(it.pronunciacao, 'muted'), line(it.traducao),
      line(it.frase !== term ? it.frase : '', ''), line(it.traducao_frase !== it.traducao ? it.traducao_frase : '', 'muted'),
      line(it.literal ? T('a.literal', { text: it.literal }) : '', 'muted'), line(it.nota),
      line(it.exemplo ? `${T('a.ex')} ${it.exemplo}${it.exemplo_traducao ? ` — ${it.exemplo_traducao}` : ''}` : '', 'muted'),
      line([it.titulo, it.tempo].filter(Boolean).join(' · '), 'muted')),
    h('div', { class: 'vocab-actions' },
      h('button', { class: 'icon', type: 'button', title: T('a.listen'), text: '🔊', onclick: () => speak(term, it.idioma_origem) }),
      del));
}

async function viewNotebook(view) {
  setBackdrop(null);
  const [{ items }, st, due] = await Promise.all([api('/api/vocab'), api('/api/status'), window.AiyoriStudy.dueStats()]);
  const count = h('span', { class: 'count', text: items.length });
  const today = h('small', { class: 'muted', id: 'nb-today', text: T('a.reviewed_today', { n: due.today }) });
  const statsBox = h('div', { class: 'nb-stats', id: 'nb-stats' });
  const renderStats = (stData) => {
    const s = stData || { reviewed_today: due.today, streak_days: 0, accuracy_pct: null, mastered: 0, total_cards: items.length };
    const statCard = (label, val) => h('div', { class: 'nb-stat glass' }, h('b', { text: String(val) }), h('span', { class: 'muted', text: label }));
    put(statsBox,
      statCard(T('st.stat_streak'), T('st.stat_days', { n: s.streak_days || 0 })),
      statCard(T('st.stat_acc'), s.accuracy_pct != null ? `${s.accuracy_pct}%` : '—'),
      statCard(T('st.stat_today'), s.reviewed_today ?? due.today),
      statCard(T('st.stat_mastered'), `${s.mastered || 0} / ${s.total_cards ?? items.length}`));
  };
  renderStats(due.stats);
  const review = h('button', { class: 'btn primary', type: 'button', id: 'nb-review', text: T('a.review_n', { n: due.count }),
    onclick: () => window.AiyoriStudy.openReview(async () => {
      const s = await window.AiyoriStudy.dueStats();
      review.textContent = T('a.review_n', { n: s.count });
      today.textContent = T('a.reviewed_today', { n: s.today });
      renderStats(s.stats);
    }) });
  const mdBtn = h('a', { class: 'btn ghost', id: 'nb-export-md', href: '/api/vocab/export?format=markdown', download: 'aiyori-caderno.md',
    title: T('a.export_md_tip'), text: T('a.export_md') });
  const exportBtn = h('a', { class: 'btn ghost', id: 'nb-export', href: '/api/vocab/export?format=anki_tsv', download: 'aiyori-caderno.tsv',
    title: T('a.export_tip'), text: T('a.export_anki') });
  const list = h('div', { class: 'vocab' });
  const empty = () => h('div', { class: 'empty glass' }, h('p', { text: T('a.nb_empty') }));
  const render = () => {
    count.textContent = items.length;
    put(list, items.length ? items.map((it) => vocabItem(it, () => { items.splice(items.indexOf(it), 1); render(); })) : empty());
  };
  render();
  put(view, h('div', { class: 'row-head' }, h('h2', {}, T('a.notebook'), count),
    h('div', { class: 'inline' }, items.length ? today : null, items.length ? review : null, items.length ? exportBtn : null,
      items.length ? mdBtn : null)),
    items.length ? statsBox : null,
    list);
}

// ---------- configurações ----------
async function viewSettings(view) {
  setBackdrop(null);
  const [cfg, st] = await Promise.all([api('/api/config'), api('/api/status')]);
  const paths = h('textarea', { rows: '4', placeholder: 'D:\\Animes\nE:\\Séries' });
  paths.value = cfg.library.paths.join('\n');
  const user = h('input', { type: 'text', value: cfg.anilist.username || '', placeholder: T('set.anilist_user_ph') });
  const options = (pairs) => pairs.map(([k, v]) => h('option', { value: k, text: v }));
  const target = h('select', { id: 'cfg-target' }, options(Object.entries(LANGS)));
  target.value = cfg.translation.target;
  const provider = h('select', { id: 'cfg-provider' }, options(cfg.llm.providers.map((p) => [p.id, p.label])));
  provider.value = cfg.llm.provider;
  const key = h('input', { id: 'cfg-key', name: 'aiyori-llm-key', type: 'password', autocomplete: 'new-password',
    'data-lpignore': 'true', 'data-1p-ignore': 'true', spellcheck: 'false' });
  const model = h('input', { id: 'cfg-model', type: 'text', spellcheck: 'false' });
  const clearKey = h('input', { id: 'cfg-clear', type: 'checkbox' });
  const clearRow = h('label', { class: 'inline' }, clearKey, h('span', { text: T('set.clear_key') }));
  const syncProvider = () => {
    const p = cfg.llm.providers.find((x) => x.id === provider.value);
    key.value = ''; clearKey.checked = false;
    key.placeholder = p.has_api_key ? T('set.key_saved') : T('set.key_paste');
    model.value = p.model; model.placeholder = T('set.model_default', { name: p.default_model });
    clearRow.hidden = !p.has_api_key;
  };
  provider.addEventListener('change', syncProvider);
  syncProvider();
  const dl = downloadsSettings(cfg, st);
  const video = videoSettings(cfg);
  const subs = subtitleSettings(cfg);
  const tts = ttsSettings(cfg);
  const extPl = extPlayerSettings(cfg);
  const dynCover = h('input', { id: 'cfg-dyn-cover', type: 'checkbox' });
  dynCover.checked = !cfg.appearance || cfg.appearance.dynamic_cover_accent !== false;
  let selectedTheme = (cfg.appearance && cfg.appearance.theme) || 'aiyori';
  let selectedAccent = (cfg.appearance && cfg.appearance.accent) || 'sapphire';
  const themeBtns = [
    ['aiyori', 'theme.aiyori', 'theme.aiyori_d'],
    ['dark', 'theme.dark', 'theme.dark_d'],
    ['light', 'theme.light', 'theme.light_d'],
  ].map(([id, keyName, descKey]) =>
    h('button', { type: 'button', class: 'theme-pill', role: 'radio', id: `cfg-theme-${id}`,
      'aria-checked': String(selectedTheme === id),
      onclick: async () => {
        selectedTheme = id;
        themeBtns.forEach((btn, i) => btn.setAttribute('aria-checked', String(['aiyori', 'dark', 'light'][i] === id)));
        if (window.AiyoriPrefs) await window.AiyoriPrefs.set({ theme: id });
      } },
    h('span', { class: `theme-swatch ${id}`, 'aria-hidden': 'true' }),
    h('span', { class: 'theme-pill-txt' },
      h('b', { text: T(keyName) }),
      h('small', { class: 'muted', text: T(descKey) }))));
  const accentKeys = window.AiyoriPrefs ? Object.keys(window.AiyoriPrefs.ACCENTS) : ['sapphire', 'violet', 'emerald', 'rose', 'amber'];
  const custom = accentCustomPicker(selectedAccent, (hex) => pickAccent(hex));
  const markAccent = (id) => {
    accentBtns.forEach((btn, i) => btn.setAttribute('aria-checked', String(accentKeys[i] === id)));
    custom.setChecked(isHexColor(id));
  };
  async function pickAccent(id) {
    selectedAccent = id;
    markAccent(id);
    if (window.AiyoriPrefs) await window.AiyoriPrefs.set({ accent: id });
  }
  const accentBtns = accentKeys.map((id) =>
    h('button', { type: 'button', class: 'accent-pill', role: 'radio', id: `cfg-accent-${id}`,
      'aria-checked': String(selectedAccent === id), onclick: () => pickAccent(id) },
    h('span', { class: `accent-swatch ${id}`, 'aria-hidden': 'true' }),
    h('span', { text: T(`accent.${id}`) })));

  const state = h('span', {});
  const stateRow = h('div', { class: 'status' }, h('span', { class: 'dot' }), state);
  const showState = (s) => {
    const v = engineView(s);
    stateRow.className = `status ${v.ok ? 'ok' : 'off'}`;
    state.textContent = `${v.label} — ${v.hint}`;
  };
  showState(st);

  const save = async () => {
    try {
      const next = await api('/api/config', { method: 'POST', body: {
        library: { paths: paths.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean) },
        anilist: { username: user.value.trim() },
        translation: { target: target.value },
        downloads: dl.value(),
        ...video.value(),
        subtitles: subs.value(),
        tts: tts.value(),
        ...extPl.value(),
        appearance: { accent: selectedAccent, theme: selectedTheme, dynamic_cover_accent: dynCover.checked },
        llm: { provider: provider.value, api_key: key.value.trim(), model: model.value.trim(), clear_api_key: clearKey.checked } } });
      Object.assign(cfg, next);
      syncProvider();
      toast(T('set.saved'), 'ok');
      video.refresh();
      subs.sync();
      tts.sync();
      if (window.AiyoriPrefs) await window.AiyoriPrefs.load(true);
      showState(await refreshStatus());
      return true;
    } catch (e) { toast(e.message, 'bad'); return false; }
  };

  const result = h('p', { class: 'test-result', id: 'cfg-test-result', 'aria-live': 'polite' });
  const testBtn = h('button', { class: 'btn', type: 'button', id: 'cfg-test', text: T('set.test') });
  testBtn.addEventListener('click', async (e) => {
    e.preventDefault();
    testBtn.disabled = true;
    result.className = 'test-result'; result.textContent = T('set.testing');
    try {
      if (!(await save())) { result.textContent = ''; return; }
      const r = await api('/api/engine/test', { method: 'POST' });
      const meta = [r.model || '', r.latency_ms != null ? `${r.latency_ms} ms` : ''].filter(Boolean).join(' · ');
      result.className = `test-result ${r.ok ? '' : 'bad'}`;
      result.textContent = r.ok
        ? `✓ ${r.label}${meta ? ` (${meta})` : ''}: “${r.sample}” → “${r.translation}”`
        : `✗ ${r.label}${r.model ? ` (${r.model})` : ''}: ${r.error}`;
    } catch (err) { result.className = 'test-result bad'; result.textContent = err.message; }
    finally { testBtn.disabled = false; }
  });

  const appearancePanel = h('div', { class: 'panel glass', id: 'appearance-panel' }, h('h3', { text: T('set.appearance_keys') }),
    h('div', { class: 'field' }, h('label', { text: T('theme.label') }),
      h('div', { class: 'theme-pills', role: 'radiogroup', 'aria-label': T('theme.label') }, themeBtns)),
    h('div', { class: 'field' }, h('label', { text: T('ob.accent') }),
      h('div', { class: 'accent-pills', role: 'radiogroup', 'aria-label': T('ob.accent') }, accentBtns, custom.el)),
    h('label', { class: 'inline' }, dynCover, h('span', { text: T('set.dyn_cover') })),
    h('div', { class: 'inline' },
      h('button', { class: 'btn', type: 'button', id: 'cfg-shortcuts', text: T('sc.open_btn'),
        onclick: () => { if (window.AiyoriShortcuts) window.AiyoriShortcuts.openModal(); } })));

  const field = (label, control, help) => h('div', { class: 'field' }, h('label', { text: label }), control, help ? h('small', { text: help }) : null);
  const panel = (title, ...kids) => h('div', { class: 'panel glass' }, h('h3', { text: title }), ...kids);
  const tabs = settingsTabs([
    ['appearance', 'set.tab.appearance', [uiLanguagePanel(), appearancePanel,
      cfg.is_local ? panel(T('set.welcome'), h('p', { class: 'muted', text: T('set.welcome_d') }),
        h('button', { class: 'btn', type: 'button', id: 'cfg-onboarding', text: T('set.redo'), onclick: () => window.AiyoriOnboarding.open() })) : null]],
    ['player', 'set.tab.player', [extPl.el, tts.el,
      panel(T('set.study'), field(T('set.translate_to'), target, T('set.translate_to_help'))), subs.el]],
    ['engine', 'set.tab.engine', [panel(T('set.engine'),
      field(T('set.provider'), provider, T('set.provider_help')),
      field(T('set.api_key'), key, T('set.api_key_help')),
      clearRow,
      field(T('set.model'), model),
      stateRow,
      h('div', { class: 'inline' }, testBtn),
      result)]],
    ['library', 'set.tab.library', [panel(T('set.library'), field(T('set.paths'), paths, T('set.paths_help'))),
      panel('AniList', field(T('set.anilist_user'), user)), dl.el, mobileSettings(cfg)]],
    ['data', 'set.tab.data', [video.el, cfg.is_local ? dataPanel(st.version) : null]],
  ]);
  put(view,
    h('h2', { text: T('set.title') }),
    tabs,
    h('div', { class: 'inline settings-save' }, h('button', { class: 'btn primary', type: 'button', onclick: save, text: T('set.save') }),
      h('button', { class: 'btn ghost', type: 'button', onclick: async () => { if (await save()) scan(); }, text: T('set.save_scan') }),
      h('span', { class: 'muted', text: `Aiyori Hub v${st.version}` })));
}

const SET_TAB_LS = 'aiyori-hub-settab';
/** Abas de Configurações (role=tablist, setas ←/→, aba ativa lembrada na sessão). Os painéis só mudam de lugar. */
function settingsTabs(defs) {
  let saved = '';
  try { saved = sessionStorage.getItem(SET_TAB_LS) || ''; } catch { /* sem storage */ }
  const ids = defs.map((d) => d[0]);
  let active = ids.includes(saved) ? saved : ids[0];
  const btns = []; const panes = [];
  const select = (id, focus) => {
    active = id;
    try { sessionStorage.setItem(SET_TAB_LS, id); } catch { /* sem storage */ }
    btns.forEach((b, i) => {
      const on = ids[i] === id;
      b.setAttribute('aria-selected', String(on)); b.tabIndex = on ? 0 : -1;
      if (on) { if (focus) b.focus(); b.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }
    });
    panes.forEach((p, i) => { p.hidden = ids[i] !== id; });
  };
  defs.forEach(([id, key, kids]) => {
    btns.push(h('button', { type: 'button', class: 'set-tab', role: 'tab', id: `set-tab-${id}`, 'aria-controls': `set-pane-${id}`,
      text: T(key), onclick: () => select(id) }));
    panes.push(h('div', { class: 'set-pane', role: 'tabpanel', id: `set-pane-${id}`, 'aria-labelledby': `set-tab-${id}` }, kids.filter(Boolean)));
  });
  const bar = h('div', { class: 'set-tabs', role: 'tablist', 'aria-label': T('set.tabs_aria') }, btns);
  bar.addEventListener('keydown', (e) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (e.key === 'Home' || e.key === 'End') { e.preventDefault(); select(ids[e.key === 'Home' ? 0 : ids.length - 1], true); return; }
    if (!step) return;
    e.preventDefault();
    select(ids[(ids.indexOf(active) + step + ids.length) % ids.length], true);
  });
  select(active, false);
  return h('div', { class: 'set-tabs-wrap' }, bar, panes);
}

const isHexColor = (v) => /^#[0-9a-fA-F]{6}$/.test(v || '');
/** Chip “Personalizada”: seletor nativo + campo #RRGGBB, sincronizados; só aplica valores válidos. */
function accentCustomPicker(current, onPick) {
  const start = isHexColor(current) ? current.toUpperCase() : '#0474C4';
  const swatch = h('span', { class: 'accent-swatch custom', 'aria-hidden': 'true' });
  const color = h('input', { type: 'color', id: 'cfg-accent-color', value: start.toLowerCase(), 'aria-label': T('accent.custom') });
  const hex = h('input', { type: 'text', id: 'cfg-accent-hex', class: 'accent-hex', value: start, maxlength: '7', spellcheck: 'false',
    autocomplete: 'off', placeholder: '#RRGGBB', 'aria-label': T('accent.hex'), title: T('accent.hex') });
  const pill = h('label', { class: 'accent-pill accent-custom', role: 'radio', id: 'cfg-accent-custom', 'aria-checked': String(isHexColor(current)) },
    swatch, color, h('span', { text: T('accent.custom') }), hex);
  pill.addEventListener('click', (e) => {
    if (e.target !== hex && pill.getAttribute('aria-checked') !== 'true' && isHexColor(hex.value)) onPick(hex.value.toUpperCase());
  });
  const paint = (v) => { swatch.style.background = v; };
  paint(start);
  const preview = (v) => { if (window.AiyoriPrefs) window.AiyoriPrefs.applyAccent(v); paint(v); };
  color.addEventListener('input', () => { const v = color.value.toUpperCase(); hex.value = v; hex.removeAttribute('aria-invalid'); preview(v); });
  color.addEventListener('change', () => onPick(color.value.toUpperCase()));
  hex.addEventListener('input', () => {
    let v = hex.value.trim();
    if (v && v[0] !== '#') v = `#${v}`;
    const ok = isHexColor(v);
    hex.setAttribute('aria-invalid', String(!ok && v.length >= 7));
    if (ok) { color.value = v.toLowerCase(); preview(v.toUpperCase()); }
  });
  hex.addEventListener('change', () => {
    let v = hex.value.trim();
    if (v && v[0] !== '#') v = `#${v}`;
    if (isHexColor(v)) { hex.value = v.toUpperCase(); onPick(v.toUpperCase()); }
    else toast(T('accent.invalid'), 'bad');
  });
  return { el: pill, setChecked: (on) => pill.setAttribute('aria-checked', String(on)) };
}

/** Idioma da INTERFACE (separado do idioma das legendas/tradução): troca ao vivo e persiste em ui_language. */
function uiLanguagePanel() {
  const i18n = window.AiyoriI18n;
  const sel = h('select', { id: 'cfg-ui-lang' }, i18n.codes().map((c) => h('option', { value: c, text: i18n.names[c] })));
  sel.value = i18n.lang;
  sel.addEventListener('change', () => window.AiyoriPrefs.setLanguage(sel.value));
  return h('div', { class: 'panel glass', id: 'ui-lang-panel' }, h('h3', { text: T('set.ui_lang') }),
    h('div', { class: 'field' }, h('label', { text: T('set.ui_lang_field') }), sel, h('small', { text: T('set.ui_lang_help') })));
}

/** Painel “Acesso no Celular (Wi-Fi)”: opt-in, QR Code SVG, URL copiável, PIN e regenerar. */
function mobileSettings(cfg) {
  const sw = h('input', { id: 'cfg-lan', type: 'checkbox', role: 'switch' });
  sw.checked = !!cfg.lan_enabled;
  const body = h('div', { class: 'lan-body' });
  const el = h('div', { class: 'panel glass', id: 'lan-panel' }, h('h3', { text: T('lan.title') }),
    h('label', { class: 'switch-row' }, sw, h('span', { class: 'switch', 'aria-hidden': 'true' }),
      h('span', { text: T('lan.allow') })),
    body);
  const copy = async (text, input) => {
    try { await navigator.clipboard.writeText(text); toast(T('lan.copied'), 'ok'); }
    catch { input.select(); toast(T('lan.copy_manual')); }
  };
  const render = async () => {
    let info;
    try { info = await api('/api/network/info'); } catch (e) { put(body, h('p', { class: 'muted', text: e.message })); return; }
    if (!info.local) {
      put(body, h('p', { class: 'muted', text: T('lan.on_phone') }));
      sw.disabled = true;
      return;
    }
    const notes = [
      h('span', { class: `lan-bind-badge ${info.listening_lan ? 'ok' : 'warn'}`, id: 'lan-bind-badge',
        text: info.listening_lan
          ? T('lan.bind_active', { host: info.listening_host || info.bind_host, port: info.port })
          : T('lan.bind_local', { host: info.listening_host || info.bind_host, port: info.port }) }),
    ];
    if (info.restart_required) {
      notes.push(h('p', { class: 'lan-warn', id: 'lan-restart', text: info.lan_enabled
        ? T('lan.restart_on')
        : T('lan.restart_off') }));
    }
    if (!info.lan_enabled) { put(body, notes, h('p', { class: 'muted', text: T('lan.off') })); return; }
    if (!info.ips.length) { put(body, notes, h('p', { class: 'lan-warn', text: T('lan.no_net') })); return; }
    const urlIn = h('input', { type: 'text', id: 'lan-url', readonly: true, value: info.pair_url, spellcheck: 'false' });
    const qr = h('img', { class: 'lan-qr', id: 'lan-qr', alt: T('lan.qr_alt'), src: `/api/network/qr?v=${Date.now()}` });
    const rotate = h('button', { class: 'btn', type: 'button', id: 'lan-rotate', text: T('lan.rotate') });
    rotate.addEventListener('click', async () => {
      rotate.disabled = true;
      try { await api('/api/network/rotate-token', { method: 'POST' }); toast(T('lan.rotated'), 'ok'); await render(); }
      catch (e) { toast(e.message, 'bad'); rotate.disabled = false; }
    });
    const extraUrls = (info.lan_urls || []).slice(1).map((u) => {
      const altIn = h('input', { type: 'text', readonly: true, value: u, spellcheck: 'false' });
      return h('div', { class: 'inline lan-copy' }, altIn, h('button', { class: 'btn ghost', type: 'button', text: T('lan.copy'), onclick: () => copy(u, altIn) }));
    });
    const fwIn = info.firewall_cmd ? h('input', { type: 'text', id: 'lan-fw-cmd', readonly: true, value: info.firewall_cmd, spellcheck: 'false' }) : null;
    put(body, notes, h('div', { class: 'lan-grid' }, h('div', { class: 'lan-qr-wrap' }, qr),
      h('div', { class: 'lan-info' },
        h('p', { text: T('lan.howto') }),
        h('div', { class: 'inline lan-copy' }, urlIn, h('button', { class: 'btn ghost', type: 'button', text: T('lan.copy'), onclick: () => copy(info.pair_url, urlIn) })),
        extraUrls.length ? h('div', { class: 'lan-alt-urls' }, h('small', { class: 'muted', text: T('lan.alt_ips') }), extraUrls) : null,
        h('p', {}, T('lan.pin'), h('b', { class: 'lan-pin', id: 'lan-pin', text: info.pin })),
        h('div', { class: 'inline' }, rotate),
        h('div', { class: 'lan-fw-box' },
          h('small', { class: 'muted', text: T('lan.fw_hint', { port: info.port }) }),
          fwIn ? h('div', { class: 'lan-fw-cmd' }, fwIn,
            h('button', { class: 'btn ghost', type: 'button', text: T('lan.copy_fw'), onclick: () => copy(info.firewall_cmd, fwIn) })) : null))));
  };
  sw.addEventListener('change', async () => {
    sw.disabled = true;
    try { const next = await api('/api/config', { method: 'POST', body: { lan_enabled: sw.checked } }); cfg.lan_enabled = next.lan_enabled; await render(); }
    catch (e) { sw.checked = !sw.checked; toast(e.message, 'bad'); }
    sw.disabled = false;
  });
  render();
  return el;
}

/** Painel “Legendas prontas”: faixa dupla antes da IA + chaves gratuitas (nunca voltam do servidor). */
function subtitleSettings(cfg) {
  const prefer = h('input', { id: 'cfg-subs-prefer', type: 'checkbox' });
  const keys = cfg.subtitles.providers.map((p) => ({ p, input: h('input', { id: `cfg-subs-${p.id}`, name: `aiyori-subs-${p.id}`,
    type: 'password', autocomplete: 'new-password', 'data-lpignore': 'true', 'data-1p-ignore': 'true', spellcheck: 'false' }) }));
  const clear = h('input', { id: 'cfg-subs-clear', type: 'checkbox' });
  const sync = () => {
    prefer.checked = cfg.subtitles.prefer_embedded !== false;
    clear.checked = false;
    for (const k of keys) {
      const p = cfg.subtitles.providers.find((x) => x.id === k.p.id) || k.p;
      k.input.value = '';
      k.input.placeholder = p.has_key ? T('set.key_saved') : T('subs.key_opt');
    }
  };
  sync();
  const el = h('div', { class: 'panel glass' }, h('h3', { text: T('subs.title') }),
    h('label', { class: 'inline' }, prefer, h('span', { text: T('subs.prefer') })),
    h('p', { class: 'muted', text: T('subs.help') }),
    keys.map(({ p, input }) => h('div', { class: 'field' }, h('label', { text: T('subs.key', { label: p.label }) }), input)),
    h('label', { class: 'inline' }, clear, h('span', { text: T('subs.clear') })));
  const value = () => {
    const out = { prefer_embedded: prefer.checked, clear_keys: clear.checked };
    for (const { p, input } of keys) if (input.value.trim()) out[`${p.id}_key`] = input.value.trim();
    return out;
  };
  return { el, value, sync };
}

function ttsSettings(cfg) {
  const ttsCfg = cfg.tts || {};
  const voicesMap = { ...(ttsCfg.voices || {}) };
  const engine = h('select', { id: 'cfg-tts-engine' },
    h('option', { value: 'edge', text: T('tts.eng_edge') }),
    h('option', { value: 'kokoro', text: T('tts.eng_kokoro') }),
    h('option', { value: 'browser', text: T('tts.eng_browser') }));
  engine.value = ttsCfg.engine || 'edge';
  const langSel = h('select', { id: 'cfg-tts-lang' }, Object.entries(LANGS).map(([k, lbl]) => h('option', { value: k, text: lbl })));
  langSel.value = (cfg.translation && cfg.translation.source && cfg.translation.source !== 'auto') ? cfg.translation.source : 'en';
  const voiceSel = h('select', { id: 'cfg-tts-voice' });
  const speedIn = h('input', { id: 'cfg-tts-speed', type: 'range', min: '0.7', max: '1.35', step: '0.05', value: String(ttsCfg.speed || 1.0) });
  const speedVal = h('span', { class: 'muted', text: `${Number(speedIn.value).toFixed(2)}x` });
  speedIn.addEventListener('input', () => { speedVal.textContent = `${Number(speedIn.value).toFixed(2)}x`; });
  const fallbackSw = h('input', { id: 'cfg-tts-fallback', type: 'checkbox' });
  fallbackSw.checked = ttsCfg.fallback !== false;
  const kokoroStatus = h('p', { class: 'muted', id: 'cfg-kokoro-status', text: T('a.loading') });
  const cacheInfo = h('p', { class: 'muted', id: 'cfg-tts-cache' });
  const installBtn = h('button', { type: 'button', class: 'btn', id: 'cfg-kokoro-install', text: T('tts.kokoro_install') });
  const removeBtn = h('button', { type: 'button', class: 'btn ghost', id: 'cfg-kokoro-remove', text: T('tts.kokoro_remove'), hidden: true });
  const clearCacheBtn = h('button', { type: 'button', class: 'btn ghost', id: 'cfg-tts-cache-clear', text: T('tts.cache_clear') });
  const previewBtn = h('button', { type: 'button', class: 'btn ghost', id: 'cfg-tts-preview', text: T('tts.preview') });

  let catalog = {};
  let pollTimer = 0;
  let previewTimer = 0;

  const populateVoices = () => {
    const entry = catalog[langSel.value] || catalog.en;
    if (!entry) { put(voiceSel, h('option', { value: '', text: '—' })); return; }
    put(voiceSel, entry.voices.map((v) => h('option', { value: v.id, text: `${v.label} (${v.accent} · ${v.style_tag})` })));
    voiceSel.value = voicesMap[langSel.value] || entry.voices[0].id;
  };
  langSel.addEventListener('change', () => {
    clearTimeout(previewTimer);
    if (window.AiyoriTTS) window.AiyoriTTS.stop();
    populateVoices();
  });
  voiceSel.addEventListener('change', () => {
    clearTimeout(previewTimer);
    if (window.AiyoriTTS) window.AiyoriTTS.stop();
    if (voiceSel.value) voicesMap[langSel.value] = voiceSel.value;
  });
  previewBtn.addEventListener('click', () => {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(() => {
      const entry = catalog[langSel.value] || catalog.en;
      const vObj = entry && entry.voices.find((x) => x.id === voiceSel.value);
      if (window.AiyoriTTS) window.AiyoriTTS.previewVoice(langSel.value, voiceSel.value, { engine: engine.value, speed: Number(speedIn.value), sample: vObj && vObj.sample_text });
    }, 120);
  });

  const renderStatus = (k, cache) => {
    if (cache) cacheInfo.textContent = T('tts.cache_info', { n: cache.files || 0, size: fmtSize(cache.bytes || 0) });
    if (!k) return;
    if (k.state === 'downloading' || k.state === 'installing') {
      kokoroStatus.textContent = T('tts.kokoro_busy', { pct: k.percent || 0 });
      installBtn.disabled = true; removeBtn.hidden = true;
      clearTimeout(pollTimer);
      pollTimer = setTimeout(() => { if (el.isConnected) refresh(); }, 1500);
    } else if (k.ready) {
      kokoroStatus.textContent = T('tts.kokoro_ready', { size: fmtSize(k.bytes || 0) });
      installBtn.hidden = true; removeBtn.hidden = false; installBtn.disabled = false;
    } else if (k.state === 'error') {
      kokoroStatus.textContent = T('tts.kokoro_err', { err: k.error || 'erro' });
      installBtn.hidden = false; installBtn.disabled = false; removeBtn.hidden = true;
    } else {
      kokoroStatus.textContent = T('tts.kokoro_missing');
      installBtn.hidden = false; installBtn.disabled = false; removeBtn.hidden = true;
    }
  };

  const refresh = async () => {
    try {
      const d = await api('/api/tts/voices');
      catalog = d.catalog || {};
      populateVoices();
      renderStatus(d.kokoro, d.cache);
    } catch (e) { kokoroStatus.textContent = e.message; }
  };

  installBtn.addEventListener('click', async () => {
    installBtn.disabled = true;
    try { renderStatus(await api('/api/tts/kokoro/install', { method: 'POST' }), null); }
    catch (e) { toast(e.message, 'bad'); installBtn.disabled = false; }
  });
  removeBtn.addEventListener('click', async () => {
    removeBtn.disabled = true;
    try { renderStatus(await api('/api/tts/kokoro', { method: 'DELETE' }), null); toast(T('tts.kokoro_removed'), 'ok'); }
    catch (e) { toast(e.message, 'bad'); }
    removeBtn.disabled = false;
  });
  clearCacheBtn.addEventListener('click', async () => {
    clearCacheBtn.disabled = true;
    try { const r = await api('/api/tts/cache', { method: 'DELETE' }); renderStatus(null, r.cache); toast(T('tts.cache_cleared'), 'ok'); }
    catch (e) { toast(e.message, 'bad'); }
    clearCacheBtn.disabled = false;
  });

  const el = h('div', { class: 'panel glass', id: 'tts-panel' }, h('h3', { text: T('tts.title') }),
    h('div', { class: 'field' }, h('label', { text: T('tts.engine') }), engine),
    h('div', { class: 'tts-grid' },
      h('div', { class: 'field' }, h('label', { text: T('tts.lang') }), langSel),
      h('div', { class: 'field' }, h('label', { text: T('tts.voice') }), h('div', { class: 'inline' }, voiceSel, previewBtn))),
    h('div', { class: 'field' }, h('label', { text: T('tts.speed') }), h('div', { class: 'inline' }, speedIn, speedVal)),
    h('label', { class: 'inline' }, fallbackSw, h('span', { text: T('tts.fallback') })),
    h('hr', { class: 'tts-sep' }),
    h('strong', { text: T('tts.kokoro_title') }),
    kokoroStatus,
    cfg.is_local ? h('div', { class: 'inline' }, installBtn, removeBtn) : null,
    cacheInfo,
    cfg.is_local ? h('div', { class: 'inline' }, clearCacheBtn) : null);

  refresh();
  return {
    el,
    sync: () => refresh(),
    value: () => ({ engine: engine.value, voices: voicesMap, speed: Number(speedIn.value), fallback: fallbackSw.checked }),
  };
}

/** Painel "Player (Integrado / Externo)": MPV / VLC / MPC-HC / Customizado no computador local. */
function extPlayerSettings(cfg) {
  const mode = h('select', { id: 'cfg-playback-mode' },
    h('option', { value: 'web', text: T('ext.mode_web') }),
    h('option', { value: 'external', text: T('ext.mode_ext') }));
  mode.value = cfg.playback_mode || 'web';
  const playerSel = h('select', { id: 'cfg-ext-player' },
    h('option', { value: 'mpv', text: 'MPV' }),
    h('option', { value: 'vlc', text: 'VLC' }),
    h('option', { value: 'mpchc', text: 'MPC-HC' }),
    h('option', { value: 'custom', text: T('ext.custom') }));
  playerSel.value = cfg.external_player || 'mpv';
  const pathIn = h('input', { id: 'cfg-ext-path', type: 'text', value: cfg.external_player_path || '',
    placeholder: T('ext.path_ph'), spellcheck: 'false' });
  const argsIn = h('input', { id: 'cfg-ext-args', type: 'text', value: cfg.external_player_args || '',
    placeholder: T('ext.args_ph'), spellcheck: 'false' });
  const detList = h('div', { class: 'inline', id: 'cfg-ext-detected' });
  const detBtn = h('button', { type: 'button', class: 'btn', id: 'cfg-ext-detect', text: T('ext.detect') });
  detBtn.addEventListener('click', async () => {
    detBtn.disabled = true;
    try {
      const r = await api('/api/player/external/detect');
      const found = Object.entries(r.players || {}).filter(([, v]) => v && v.available);
      if (!found.length) {
        put(detList, h('small', { class: 'muted', text: T('ext.none_found') }));
      } else {
        put(detList, found.map(([k, v]) => h('button', {
          type: 'button', class: 'btn ghost', text: `✓ ${k.toUpperCase()}`,
          title: v.path,
          onclick: () => { playerSel.value = k; pathIn.value = v.path; },
        })));
      }
    } catch (e) { toast(e.message, 'bad'); }
    detBtn.disabled = false;
  });

  const el = h('div', { class: 'panel glass', id: 'ext-player-panel' }, h('h3', { text: T('ext.title') }),
    !cfg.is_local ? h('p', { class: 'muted', text: T('ext.local_only') }) : null,
    h('div', { class: 'tts-grid' },
      h('div', { class: 'field' }, h('label', { text: T('ext.mode_label') }), mode),
      h('div', { class: 'field' }, h('label', { text: T('ext.player_label') }), playerSel)),
    h('div', { class: 'field' }, h('label', { text: T('ext.path_label') }), pathIn),
    h('div', { class: 'field' }, h('label', { text: T('ext.args_label') }), argsIn),
    cfg.is_local ? h('div', { class: 'inline' }, detBtn, detList) : null,
    h('small', { class: 'muted', text: T('ext.note') }));

  return {
    el,
    value: () => ({
      playback_mode: mode.value,
      external_player: playerSel.value,
      external_player_path: pathIn.value.trim(),
      external_player_args: argsIn.value.trim(),
    }),
  };
}

/** Painel “Vídeo e cache”: encoder, limite, pré-conversão e limpeza dos MP4 preparados. */
function videoSettings(cfg) {
  const encoder = h('select', { id: 'cfg-encoder' }, h('option', { value: 'auto', text: T('a.encoder_auto') }), h('option', { value: 'cpu', text: T('a.encoder_cpu') }));
  encoder.value = cfg.video_encoder;
  const limit = h('input', { id: 'cfg-cache-gb', type: 'number', min: '0', step: 'any' });
  limit.value = String(cfg.media_cache_max_gb);
  const auto = h('input', { id: 'cfg-auto-transcode', type: 'checkbox' });
  auto.checked = !!cfg.auto_transcode_after_download;
  const preprep = h('input', { id: 'cfg-preprepare-next', type: 'checkbox' });
  preprep.checked = cfg.preprepare_next_episode !== false;
  const found = h('p', { class: 'muted', id: 'cfg-encoder-found', text: T('a.detecting') });
  const usage = h('p', { class: 'muted', id: 'cfg-cache-usage' });
  const size = (b) => (b ? fmtSize(b) : '0 B');
  const show = (s) => {
    const inUse = s.encoder !== s.detected ? T('set.enc_in_use', { enc: s.encoder }) : '';
    found.textContent = T('set.enc_found', { enc: s.detected, extra: inUse });
    usage.textContent = T('set.cache_usage', { n: s.files, size: size(s.bytes), limit: s.limit_bytes ? size(s.limit_bytes) : T('set.unlimited') });
  };
  const refresh = async () => { try { show(await api('/api/cache/stats')); } catch (e) { found.textContent = e.message; } };
  const clear = h('button', { class: 'btn', type: 'button', id: 'cfg-cache-clear', text: T('a.clear_cache') });
  clear.addEventListener('click', async () => {
    clear.disabled = true;
    try {
      const r = await api('/api/cache/clear', { method: 'POST' });
      show(r);
      toast(T('set.cache_cleared', { n: r.removed, kept: r.kept ? T('set.cache_kept', { k: r.kept }) : '' }), 'ok');
    } catch (e) { toast(e.message, 'bad'); }
    clear.disabled = false;
  });
  const field = (label, control, help) => h('div', { class: 'field' }, h('label', { text: label }), control, h('small', { text: help }));
  const el = h('div', { class: 'panel glass' }, h('h3', { text: T('a.video_cache') }), found,
    field(T('set.video_conv'), encoder, T('set.video_conv_d')),
    field(T('set.cache_limit'), limit, T('set.cache_limit_d')),
    h('label', { class: 'inline' }, auto, h('span', { text: T('a.pre_convert') })),
    h('label', { class: 'inline' }, preprep, h('span', { text: T('set.preprepare_next') })),
    usage, h('div', { class: 'inline' }, clear),
    h('small', { class: 'muted', text: T('a.cache_note') }));
  refresh();
  return { el, refresh, value: () => ({ video_encoder: encoder.value, auto_transcode_after_download: auto.checked,
    preprepare_next_episode: preprep.checked, media_cache_max_gb: Math.max(0, Number(limit.value) || 0) }) };
}

// ---------- match manual ----------
let matchFiles = [];
function openMatch(files) {
  matchFiles = files;
  const dlg = document.getElementById('match-dialog');
  document.getElementById('match-files').textContent = files.map((f) => f.name).join(' · ');
  const q = document.getElementById('match-q');
  q.value = files[0].title || '';
  document.getElementById('match-results').replaceChildren();
  dlg.showModal();
  q.focus();
  runMatchSearch();
}
let matchTimer = 0;
async function runMatchSearch() {
  const q = document.getElementById('match-q').value.trim();
  const box = document.getElementById('match-results');
  if (!q) return box.replaceChildren();
  try {
    const r = await api(`/api/search?q=${encodeURIComponent(q)}`);
    box.replaceChildren(...r.results.map((m) => h('div', { class: 'mr', onclick: () => applyMatch(m.id) },
      cover(m) ? h('img', { src: m.coverImage.large || cover(m), alt: '' }) : null,
      h('div', {}, h('b', { text: title(m) }), h('div', { class: 'muted', text: [FORMAT[m.format] || m.format, m.seasonYear, m.title.romaji].filter(Boolean).join(' · ') })))));
    if (!r.results.length) box.replaceChildren(h('div', { class: 'muted', text: r.error ? T('a.anilist_down', { err: r.error }) : T('a.none_results') }));
  } catch (e) { box.replaceChildren(h('div', { class: 'muted', text: e.message })); }
}
async function applyMatch(mediaId) {
  try {
    await api('/api/library/match', { method: 'POST', body: { file_ids: matchFiles.map((f) => f.id), media_id: mediaId } });
    document.getElementById('match-dialog').close();
    toast(mediaId ? T('a.assoc_saved') : T('a.assoc_removed'), 'ok');
    route();
  } catch (e) { toast(e.message, 'bad'); }
}

function isLocalCfg() {
  const c = window.AiyoriPrefs && window.AiyoriPrefs.config ? window.AiyoriPrefs.config() : null;
  return !!(c && c.is_local);
}

async function launchExternal(fileId) {
  try {
    const r = await api(`/api/player/external/launch/${encodeURIComponent(fileId)}`, { method: 'POST', body: {} });
    toast(T('ext.launched', { player: String(r.player || '').toUpperCase() }), 'ok');
  } catch (e) { toast(e.message, 'bad'); }
}

function openPlayer(fileId) {
  const c = window.AiyoriPrefs && window.AiyoriPrefs.config ? window.AiyoriPrefs.config() : null;
  if (c && c.is_local && c.playback_mode === 'external') {
    launchExternal(fileId);
    return;
  }
  if (window.AiyoriPlayer) window.AiyoriPlayer.open(fileId);
}
window.addEventListener('aiyori:player-closed', () => route());

// ---------- ações globais ----------
async function scan() {
  const btn = document.getElementById('scan-btn');
  const sbtn = document.getElementById('side-scan-btn');
  if (btn) { btn.disabled = true; btn.textContent = T('a.scanning'); }
  if (sbtn) sbtn.disabled = true;
  try {
    const r = await api('/api/library/scan', { method: 'POST' });
    toast(`${T('a.scan_done', { files: r.files, matched: r.matched_now, unmatched: r.unmatched })}${r.offline ? T('a.anilist_offline') : ''}`, r.offline ? '' : 'ok');
    route();
  } catch (e) { toast(e.message, 'bad'); }
  if (btn) { btn.disabled = false; btn.textContent = T('a.scan'); }
  if (sbtn) sbtn.disabled = false;
}

/** Texto do motor ativo (barra lateral e Configurações). */
function engineView(st) {
  const e = st.engine;
  return e.ready
    ? { ok: true, label: T('eng.hub'), hint: e.label }
    : { ok: false, label: T('eng.nokey'), hint: T('eng.nokey_hint') };
}

async function refreshStatus() {
  const el = document.getElementById('aiyori-status');
  const side = document.getElementById('side-status');
  try {
    const st = await api('/api/status');
    const v = engineView(st);
    if (el) {
      el.className = `status ${v.ok ? 'ok' : 'off'}`;
      el.querySelector('.label').textContent = v.label;
      el.title = v.hint;
    }
    if (side) {
      side.className = `side-status ${v.ok ? 'ok' : 'off'}`;
      side.dataset.tip = `${v.label} — ${v.hint}`;
      const txt = side.querySelector('.side-status-txt');
      if (txt) txt.textContent = v.label;
    }
    return st;
  } catch (e) {
    if (el) el.className = 'status off';
    if (side) side.className = 'side-status off';
    throw e;
  }
}

// ---------- roteador ----------
function go(hash) { if (location.hash === hash) route(); else location.hash = hash; }

const MORE_PAGES = new Set(['calendar', 'discover', 'lists', 'providers', 'settings']);
const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

/** Entrada escalonada (só transform/opacity) dos cards de um contêiner. */
function animateIn(root) {
  if (!root || reducedMotion()) return;
  root.classList.remove('view-enter');
  void root.offsetWidth;                       // reinicia a animação
  root.classList.add('view-enter');
  root.querySelectorAll('.card, .cw, .ep, .vocab-item, .dl, .panel, .cat').forEach((c, i) => c.style.setProperty('--i', String(Math.min(i, 14))));
}

/** Fecha com animação (classe .closing) e só então aplica hidden; reabrir no meio cancela. */
function hideAnimated(el, after) {
  if (!el || el.hidden) return;
  const done = () => { el.classList.remove('closing'); el.hidden = true; if (after) after(); };
  if (reducedMotion()) { done(); return; }
  el.classList.add('closing');
  setTimeout(() => { if (el.classList.contains('closing')) done(); }, 190);
}
function showAnimated(el) { el.classList.remove('closing'); el.hidden = false; }

function setTopLoading(on) {
  const bar = document.getElementById('top-loader');
  if (!bar) return;
  if (on) { bar.hidden = false; bar.classList.remove('done'); }
  else {
    bar.classList.add('done');
    setTimeout(() => { if (bar.classList.contains('done')) bar.hidden = true; }, 220);
  }
}

let routeSeq = 0;
async function route() {
  HoverPreview.hideNow();
  // cada navegação ganha um <main> novo: uma tela lenta de rota anterior (ex.: AniList) termina no nó antigo, já
  // descartado, em vez de sobrescrever a tela atual (corrida entre rotas, também ao trocar o idioma da interface)
  const stale = document.getElementById('view');
  const view = stale.cloneNode(false);
  view.removeAttribute('style');
  view.classList.remove('has-media-accent');
  stale.replaceWith(view);
  const seq = ++routeSeq;
  const rawHash = (location.hash || '#/library').slice(2);
  const [hashPath, hashQuery] = rawHash.split('?');
  const [, page = 'library', arg = ''] = `/${hashPath}`.split('/');
  const queryParams = new URLSearchParams(hashQuery || '');
  if (page !== 'discover') discoverLiveSearch = null;
  document.querySelectorAll('nav a[data-nav], .bottom-nav [data-nav]').forEach((a) => {
    const on = a.dataset.nav === page || (a.dataset.nav === 'more' && MORE_PAGES.has(page));
    a.classList.toggle('active', on);
    if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  closeMore();
  document.body.dataset.page = page;
  setTopLoading(true);
  loading(view);
  try {
    if (page === 'library' || page === 'home') await viewLibrary(view);
    else if (page === 'calendar' && window.AiyoriCalendar) await window.AiyoriCalendar.viewCalendar(view);
    else if (page === 'continue') await viewContinue(view);
    else if (page === 'discover') await viewDiscover(view, decodeURIComponent(arg));
    else if (page === 'lists') await viewLists(view);
    else if (page === 'notebook') await viewNotebook(view);
    else if (page === 'downloads') await viewDownloads(view);
    else if (page === 'providers') await viewProviders(view);
    else if (page === 'media' && /^\d+$/.test(arg)) await viewMedia(view, arg, queryParams.get('tab') || 'eps');
    else if (page === 'settings') await viewSettings(view);
    else go('#/library');
  } catch (e) {
    view.replaceChildren(h('div', { class: 'empty glass' }, h('p', { text: T('a.error', { err: e.message }) }),
      h('button', { class: 'btn', onclick: route, text: T('a.retry') })));
  } finally {
    if (seq === routeSeq) setTopLoading(false);
  }
  if (seq !== routeSeq) return;
  animateIn(view);
  view.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

// ---------- navegação: trilho compacto nativo (desktop) e folha “Mais” (celular) ----------
const SIDE_KEY = 'aiyori-hub-rail-expanded';
function setExpanded(expanded) {
  document.body.classList.toggle('side-expanded', expanded);
  const b = document.getElementById('side-toggle');
  if (b) {
    b.setAttribute('aria-expanded', String(expanded));
    b.dataset.tip = expanded ? T('nav.collapse_menu') : T('nav.expand');
    b.dataset.i18nTip = expanded ? 'nav.collapse_menu' : 'nav.expand';
    const lbl = b.querySelector('span');
    if (lbl) { lbl.textContent = expanded ? T('nav.collapse') : T('nav.expand_short'); lbl.dataset.i18n = expanded ? 'nav.collapse' : 'nav.expand_short'; }
  }
  localStorage.setItem(SIDE_KEY, expanded ? '1' : '0');
}
function openMore() {
  const s = document.getElementById('more-sheet');
  s.hidden = false;
  requestAnimationFrame(() => s.classList.add('open'));
  document.getElementById('more-btn').setAttribute('aria-expanded', 'true');
}
function closeMore() {
  const s = document.getElementById('more-sheet');
  if (!s || s.hidden) return;
  s.classList.remove('open');
  document.getElementById('more-btn').setAttribute('aria-expanded', 'false');
  setTimeout(() => { if (!s.classList.contains('open')) s.hidden = true; }, reducedMotion() ? 0 : 260);
}

document.addEventListener('DOMContentLoaded', () => {
  // troca de idioma da interface: re-renderiza a tela atual e o status do motor
  window.AiyoriI18n.onChange(() => { refreshStatus().catch(() => {}); route(); });
  const searchIn = document.getElementById('search-input');
  document.getElementById('search-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const q = searchIn.value.trim();
    if (discoverLiveSearch) discoverLiveSearch(q);
    else if (q) go(`#/discover/${encodeURIComponent(q)}`);
    else go('#/discover');
  });
  searchIn.addEventListener('input', () => {
    if (discoverLiveSearch) discoverLiveSearch(searchIn.value);
  });
  document.getElementById('scan-btn').addEventListener('click', scan);
  const sideScan = document.getElementById('side-scan-btn');
  if (sideScan) sideScan.addEventListener('click', scan);
  document.getElementById('match-q').addEventListener('input', () => { clearTimeout(matchTimer); matchTimer = setTimeout(runMatchSearch, 350); });
  document.getElementById('match-unlink').addEventListener('click', () => applyMatch(null));
  setExpanded(localStorage.getItem(SIDE_KEY) === '1');
  document.getElementById('side-toggle').addEventListener('click', () => setExpanded(!document.body.classList.contains('side-expanded')));
  document.getElementById('more-btn').addEventListener('click', () => (document.getElementById('more-sheet').hidden ? openMore() : closeMore()));
  document.getElementById('more-sheet').addEventListener('click', (e) => { if (e.target.id === 'more-sheet' || e.target.closest('a')) closeMore(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { closeMore(); closeEpMenus(); HoverPreview.hideNow(); const np = document.getElementById('notif-pop'); if (np) np.hidden = true; } });
  const notifBtn = document.getElementById('notif-btn');
  const notifPop = document.getElementById('notif-pop');
  if (notifBtn && notifPop) {
    notifBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const willOpen = notifPop.hidden;
      notifPop.hidden = !willOpen;
      notifBtn.setAttribute('aria-expanded', String(willOpen));
      if (willOpen) { renderNotifPop(); refreshNotifications().catch(() => {}); }
    });
    document.addEventListener('click', (e) => {
      if (!notifPop.hidden && !notifPop.contains(e.target) && !notifBtn.contains(e.target)) {
        notifPop.hidden = true;
        notifBtn.setAttribute('aria-expanded', 'false');
      }
    });
  }
  refreshFavorites().then(() => refreshNotifications()).catch(() => {});
  setInterval(() => refreshNotifications().catch(() => {}), 60000);
  document.addEventListener('click', closeEpMenus);
  window.addEventListener('scroll', () => {
    HoverPreview.hideNow();
    document.body.classList.toggle('is-scrolled', window.scrollY > 12);
  }, { passive: true });
  // Pré-carrega mapa da biblioteca local uma vez para ícones ✓ no Calendário/Hover
  api('/api/library').then((lib) => { if (!LOCAL_MEDIA_MAP.size) syncLocalMediaMap(lib.entries); }).catch(() => {});
  window.addEventListener('hashchange', route);
  route();
  const poll = () => refreshStatus().catch(() => {});
  poll();
  setInterval(poll, 30000);
});

window.AiyoriHub = { LANGS, scan, refresh: route, api, h, put, toast, title, cover, go, setBackdrop, fadeImg, animateIn, fmtTime, speak, hideAnimated, showAnimated, reducedMotion, hasLocalEpisode };


// ---------- pasta local em destaque ----------
/** Botão pequeno “+ Adicionar pasta local” (só no computador; some em aparelho pareado). */
function localAddButton() {
  const b = h('button', { class: 'btn ghost local-add', type: 'button', id: 'local-add', hidden: true, text: T('loc.add'), onclick: openAddFolderDialog });
  api('/api/config').then((c) => { if (c.is_local) b.hidden = false; }).catch(() => {});
  return b;
}

function localFolderCta(lib) {
  const add = h('button', { class: 'btn primary lg', type: 'button', id: 'local-cta-add', hidden: true, text: T('loc.add'), onclick: openAddFolderDialog });
  api('/api/config').then((c) => { if (c.is_local) add.hidden = false; }).catch(() => {});
  return h('section', { class: 'empty-slim glass local-cta', id: 'local-cta' },
    h('div', { class: 'empty-slim-txt' },
      h('b', { text: T('loc.cta_title') }),
      h('p', { class: 'muted', text: lib.paths.length ? T('a.empty_folders') : T('a.empty_nofolder') })),
    h('div', { class: 'inline' }, add,
      h('a', { class: 'btn ghost', href: '#/settings', text: T('a.config_folders') }),
      lib.paths.length ? h('button', { class: 'btn ghost', type: 'button', onclick: scan, text: T('a.scan') }) : null));
}

function openAddFolderDialog() {
  const input = h('input', { type: 'text', id: 'local-path', placeholder: T('loc.path_ph'), autocomplete: 'off', spellcheck: 'false' });
  const form = h('form', { method: 'dialog', class: 'dlg' },
    h('h3', { text: T('loc.dialog_title') }),
    h('p', { class: 'muted', text: T('loc.cta_desc') }),
    h('div', { class: 'field' }, h('label', { text: T('loc.path_label') }), input),
    h('div', { class: 'dlg-actions' },
      h('button', { class: 'btn ghost', type: 'button', id: 'local-cancel', text: T('loc.cancel') }),
      h('button', { class: 'btn primary', type: 'submit', id: 'local-confirm', text: T('loc.confirm') })));
  const dlg = h('dialog', { class: 'glass', id: 'local-dialog' }, form);
  const close = () => { dlg.close(); dlg.remove(); };
  dlg.addEventListener('cancel', () => dlg.remove());
  form.querySelector('#local-cancel').addEventListener('click', close);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const path = input.value.trim();
    if (!path) { toast(T('loc.empty_path'), 'bad'); return; }
    try {
      const cfg = await api('/api/config');
      const paths = cfg.library.paths || [];
      if (!paths.includes(path)) await api('/api/config', { method: 'POST', body: { library: { ...cfg.library, paths: [...paths, path] } } });
      toast(T('loc.added'), 'ok');
      close();
      scan();
    } catch (err) { toast(err.message, 'bad'); }
  });
  document.body.append(dlg);
  dlg.showModal();
  input.focus();
}

// ---------- Dados e backup · espaço em disco · logs · atualização (só no computador) ----------
function dataPanel(version) {
  const bytes = (b) => (b ? fmtSize(b) : '0 B');
  const keys = h('input', { type: 'checkbox', id: 'bk-keys' });
  const exp = h('a', { class: 'btn', id: 'bk-export', href: '/api/backup/export', download: '', text: T('bk.export') });
  keys.addEventListener('change', () => exp.setAttribute('href', `/api/backup/export${keys.checked ? '?include_keys=1' : ''}`));
  const file = h('input', { type: 'file', id: 'bk-file', class: 'bk-file', accept: '.zip,application/zip' });
  const restore = h('button', { class: 'btn', type: 'button', id: 'bk-restore', text: T('bk.restore'), onclick: () => file.click() });
  file.addEventListener('change', async () => {
    const f = file.files[0];
    file.value = '';
    if (!f || !window.confirm(T('bk.restore_confirm'))) return;
    try {
      const r = await fetch('/api/backup/restore', { method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: f });
      const d = await r.json().catch(() => null);
      if (!r.ok) throw new Error((d && d.detail) || `HTTP ${r.status}`);
      toast(T('bk.restored', { name: d.safety_backup }), 'ok');
      setTimeout(() => location.reload(), 1600);
    } catch (e) { toast(e.message, 'bad'); }
  });
  const rows = h('div', { class: 'st-rows', id: 'st-rows' });
  const refresh = async () => {
    try {
      const s = await api('/api/storage/stats');
      put(rows, [['video_cache', 'st.video'], ['tts_cache', 'st.tts'], ['kokoro_models', 'st.kokoro'], ['logs', 'st.logs']]
        .map(([k, label]) => h('div', { class: 'st-row' }, h('span', { text: T(label) }), h('b', { text: bytes(s[k]) }))));
    } catch (e) { put(rows, h('small', { class: 'muted', text: e.message })); }
  };
  const clear = h('button', { class: 'btn', type: 'button', id: 'st-clear', text: T('st.clear') });
  clear.addEventListener('click', async () => {
    clear.disabled = true;
    try { await api('/api/storage/clear-cache', { method: 'POST', body: {} }); toast(T('st.cleared'), 'ok'); await refresh(); }
    catch (e) { toast(e.message, 'bad'); }
    clear.disabled = false;
  });
  const logs = h('button', { class: 'btn ghost', type: 'button', id: 'st-open-logs', text: T('st.open_logs') });
  logs.addEventListener('click', async () => { try { await api('/api/system/open-logs', { method: 'POST' }); } catch (e) { toast(e.message, 'bad'); } });
  const upd = h('div', { class: 'upd-slot', id: 'upd-slot' });
  api('/api/update/check').then((u) => {
    if (u && u.available && typeof extLink === 'function') put(upd, extLink(u.url, `${T('upd.available', { v: u.latest })} · ${T('upd.get')}`, 'upd-badge'));
  }).catch(() => {});
  refresh();
  return h('div', { class: 'panel glass', id: 'data-panel' }, h('h3', { text: T('bk.title') }),
    h('p', { class: 'muted', text: T('bk.desc') }),
    h('div', { class: 'inline' }, exp, restore, file),
    h('label', { class: 'inline' }, keys, h('span', { text: T('bk.include_keys') })),
    h('h4', { text: T('st.title') }), rows,
    h('div', { class: 'inline' }, clear, logs),
    h('small', { class: 'muted', text: T('st.note') }),
    upd, h('small', { class: 'muted', text: `v${version}` }));
}
