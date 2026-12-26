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
  if (opts.signal) init.signal = opts.signal;
  if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers['Content-Type'] = 'application/json'; }
  let r;
  try { r = await fetch(path, init); }
  catch (err) {
    if ((opts.signal && opts.signal.aborted) || (err && err.name === 'AbortError')) {
      const ab = new Error('aborted');
      ab.name = 'AbortError';
      throw ab;
    }
    throw new Error(T('a.offline'));   // sem resposta: Hub fechado/reiniciando
  }
  let data = null;
  try { data = await r.json(); } catch { /* corpo vazio */ }
  if (r.status === 401 && data && typeof data.detail === 'string' && /pareado/i.test(data.detail)) {
    location.assign('/pair');
  }
  if (!r.ok) throw new Error(window.tErr(data && data.detail) || `HTTP ${r.status}`);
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
// Formatos AniList: siglas universais fixas; o resto traduzido na hora (segue o idioma da interface)
const FORMAT_KEYS = { TV_SHORT: 'a.tv_short', MOVIE: 'a.movie', SPECIAL: 'a.special', MUSIC: 'a.music' };
const FORMAT = new Proxy({ TV: 'TV', OVA: 'OVA', ONA: 'ONA', TV_SHORT: '', MOVIE: '', SPECIAL: '', MUSIC: '' },
  { get: (o, k) => (FORMAT_KEYS[k] ? T(FORMAT_KEYS[k]) : o[k]) });
const STATUS_KEYS = { RELEASING: 'a.releasing', FINISHED: 'a.finished', NOT_YET_RELEASED: 'a.soon', CANCELLED: 'a.canceled', HIATUS: 'a.hiatus' };
const SEASON_KEYS = { WINTER: 'a.winter', SPRING: 'a.spring', SUMMER: 'a.summer', FALL: 'a.fall' };
const statusLabel = (s) => (STATUS_KEYS[s] ? T(STATUS_KEYS[s]) : '');
const seasonLabel = (s) => (SEASON_KEYS[s] ? T(SEASON_KEYS[s]) : (s || ''));
const TRENDING_GENRES = ['Todos', 'Action', 'Adventure', 'Comedy', 'Drama', 'Ecchi', 'Fantasy', 'Horror',
  'Mecha', 'Music', 'Mystery', 'Psychological', 'Romance', 'Sci-Fi', 'Slice of Life', 'Sports'];
const DISCOVER_GENRES = TRENDING_GENRES.slice(1);
const NARROW = window.matchMedia('(max-width: 767px)');
/** Em tela estreita o placeholder longo é cortado; o atributo mantém a troca de idioma coerente. */
function setSearchPlaceholder(input, isCinema) {
  const key = NARROW.matches ? 'top.search_short' : isCinema ? 'top.search_cinema' : 'top.search';
  input.dataset.i18nPlaceholder = key;
  input.placeholder = T(key);
}
NARROW.addEventListener('change', () => {
  const input = document.getElementById('search-input');
  if (input) setSearchPlaceholder(input, document.documentElement.dataset.appMode === 'cinema');
});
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

const speakSvgIcon = () => {
  const s = svgIcon([
    ['path', { d: 'M4 9v6h4l5 4V5L8 9z' }],
    ['path', { d: 'M16 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12' }],
  ]);
  s.setAttribute('class', 'ico-svg');
  return s;
};

/** `mode` é o modo de quem pede: uma tela lenta do outro modo (já abandonada) não pinta o fundo da atual. */
function setBackdrop(url, mode = 'anime') {
  const b = document.getElementById('backdrop');
  if (!b) return;
  if ((mode === 'cinema') !== (document.documentElement.dataset.appMode === 'cinema')) return;
  if (url) { b.style.backgroundImage = `url("${url.replace(/"/g, '')}")`; b.classList.add('on'); }
  else { b.classList.remove('on'); b.style.backgroundImage = ''; }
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
  const img = h('img', { ...attrs, loading: attrs.loading || 'lazy', decoding: attrs.decoding || 'async' });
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
    // Só toca no DOM se estiver visível: chamado a cada evento de scroll, uma escrita
    // redundante invalidava o estilo e forçava recálculo síncrono por quadro.
    if (box && !box.hidden) { box.classList.remove('show'); box.hidden = true; }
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
    window.removeEventListener('blur', onUp);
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
    window.addEventListener('blur', onUp);
  });
  viewScope.onAbort(() => {
    stopInertia();
    window.removeEventListener('mousemove', onMove);
    window.removeEventListener('mouseup', onUp);
    window.removeEventListener('blur', onUp);
    down = false;
    track.classList.remove('grabbing');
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
  if (typeof ResizeObserver === 'function') viewScope.observe(new ResizeObserver(sync)).observe(track);
  else viewScope.on(window, 'resize', () => { if (wrap.isConnected) sync(); }, { passive: true });
  return { wrap, sync };
}

function isTauriDesktop(win = window) {
  if (!win || !win.location) return false;
  const proto = String(win.location.protocol || '');
  const host = String(win.location.hostname || '').toLowerCase();
  const isLocal = proto === 'tauri:' || host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '[::1]' || host === 'tauri.localhost';
  if (!isLocal) return false;
  return Boolean(
    (win.__TAURI__ && win.__TAURI__.core && typeof win.__TAURI__.core.invoke === 'function')
    || (win.__TAURI_INTERNALS__ && typeof win.__TAURI_INTERNALS__.invoke === 'function')
  );
}

function getTauriInvoke(win = window) {
  if (!win) return null;
  if (win.__TAURI__ && win.__TAURI__.core && typeof win.__TAURI__.core.invoke === 'function') {
    return win.__TAURI__.core.invoke;
  }
  if (win.__TAURI_INTERNALS__ && typeof win.__TAURI_INTERNALS__.invoke === 'function') {
    return win.__TAURI_INTERNALS__.invoke;
  }
  return null;
}

function isExternalHttpUrl(raw, win = window) {
  if (!raw || !win || !win.location) return null;
  try {
    const parsed = new URL(raw, win.location.href);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    if (parsed.origin === win.location.origin) return null;
    const host = String(parsed.hostname || '').toLowerCase();
    if (host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '[::1]' || host === 'tauri.localhost') {
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

function openExternalUrl(raw, win = window) {
  const parsed = isExternalHttpUrl(raw, win);
  if (!parsed) return false;
  if (isTauriDesktop(win)) {
    const invoke = getTauriInvoke(win);
    if (invoke) {
      Promise.resolve(invoke('open_external_url', { url: parsed.href })).catch(() => {});
    }
  } else {
    win.open(parsed.href, '_blank', 'noopener,noreferrer');
  }
  return true;
}

function isEditableContextTarget(el) {
  if (!el || typeof el.closest !== 'function') return false;
  if (el.closest('a[href]')) return false;
  if (el.closest('textarea')) return true;
  const input = el.closest('input');
  if (input) {
    const type = String(input.getAttribute('type') || 'text').toLowerCase();
    const nonText = new Set(['button', 'checkbox', 'radio', 'range', 'file', 'submit', 'reset', 'color', 'image', 'hidden']);
    return !nonText.has(type);
  }
  return Boolean(el.closest('[contenteditable=""], [contenteditable="true"]'));
}

function initDesktopShell() {
  if (!isTauriDesktop(window)) return;
  const handleExternalClick = (e) => {
    const target = e.target;
    if (!target || typeof target.closest !== 'function') return;
    const link = target.closest('a[href]');
    if (!link) return;
    const href = link.getAttribute('href');
    if (!isExternalHttpUrl(href)) return;
    e.preventDefault();
    e.stopPropagation();
    openExternalUrl(href);
  };
  document.addEventListener('click', (e) => {
    if (e.button === 0) handleExternalClick(e);
  }, true);
  document.addEventListener('auxclick', (e) => {
    if (e.button === 1) handleExternalClick(e);
  }, true);
  document.addEventListener('contextmenu', (e) => {
    if (!isEditableContextTarget(e.target)) e.preventDefault();
  });
  window.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey) {
      const k = String(e.key || '').toLowerCase();
      if (k === 's' || k === 'p' || k === 'u' || k === 'j' || k === 'h') {
        e.preventDefault();
        e.stopPropagation();
      }
    }
  }, true);
  const blockDrop = (e) => {
    const target = e.target;
    if (target && typeof target.closest === 'function' && target.closest('input[type="file"], [data-allow-drop]')) return;
    e.preventDefault();
  };
  window.addEventListener('dragover', blockDrop);
  window.addEventListener('drop', blockDrop);
}

/** Abre a obra no Hub; obras que não são anime (mangá/novel) abrem no AniList, em outra aba. */
function openCard(m, extra) {
  if (extra.external) openExternalUrl(extra.external);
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
    extra.unwatched > 0 ? unwatchedBadge(extra.unwatched) : null,
    extra.progress > 0 ? progressBar(extra.progress * 100, 'bar card-bar') : null),
  h('div', { class: 'ttl', text: title(m) }),
  h('div', { class: 'meta', text: extra.meta || [FORMAT[m.format] || m.format, m.seasonYear, m.episodes ? `${m.episodes} ep` : null].filter(Boolean).join(' · ') }));
  if (m && m.id && !extra.noHover) HoverPreview.attach(cardEl, m, extra);
  return cardEl;
}

function unwatchedBadge(n) {
  const label = T('a.unwatched_n', { n });
  return h('span', { class: 'unwatched-badge', title: label },
    h('span', { 'aria-hidden': 'true', text: String(n) }), h('span', { class: 'sr-only', text: label }));
}

function cwCard(item) {
  const f = item.file; const m = item.media;
  const pct = f.duration ? Math.min(100, (f.position / f.duration) * 100) : 0;
  const img = m && (m.bannerImage || cover(m));
  const open = () => (item.stream ? go(`#/media/${m.id}?tab=src`) : openPlayer(f.id));   // streaming: escolher a fonte de novo
  return h('div', { class: 'cw', tabindex: '0', role: 'button', onclick: open,
    onkeydown: (e) => { if (e.key === 'Enter') open(); } },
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
    timer = viewScope.interval(() => {
      if (!hero.isConnected) { clearInterval(timer); return; }
      if (!paused && !document.hidden) select((idx + 1) % slides.length, false);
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

function closeEpMenus() {
  document.querySelectorAll('.epc-menu:not(.ghost-out)').forEach((x) => { window.AiyoriMotion?.ghostOut(x); x.remove(); });
}

function openEpInfo(m, ep, file) {
  const dlg = h('dialog', { class: 'glass ep-info-dlg' });
  const rows = [
    ep.air_date ? [T('epinfo.aired'), ep.air_date] : null,
    ep.duration ? [T('epinfo.duration'), `${ep.duration} min`] : null,
    file ? [T('epinfo.file'), file.name] : null,
    file && file.resolution ? [T('epinfo.resolution'), file.resolution] : null,
    file && file.group ? [T('epinfo.group'), file.group] : null,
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
/** Total conhecido pelo AniList: `episodes` ou, em exibição, o último já lançado (`nextAiringEpisode - 1`). */
function knownEpisodeTotal(m, files = []) {
  const aired = m.nextAiringEpisode && m.nextAiringEpisode.episode ? m.nextAiringEpisode.episode - 1 : 0;
  const local = files.reduce((mx, f) => (f.episode != null && f.episode > mx ? f.episode : mx), 0);
  return Math.min(500, Math.max(m.episodes || aired, local));
}

/** Lista mínima a partir dos metadados do AniList quando /episodes falha (rede, AniList fora, AniZip sem a obra). */
function fallbackEpisodes(m, files) {
  const art = [m.bannerImage, cover(m)].filter(Boolean);
  return Array.from({ length: knownEpisodeTotal(m, files) }, (_, i) => ({
    number: i + 1, title: '', summary: '', image: art[0] || null, images: art, duration: m.duration || null, source: 'fallback',
  }));
}

async function renderEpisodeGrid(box, m, files, fallbackRows, searchEp, watched = [], countEl = null, pickVersion = null) {
  let meta = null;
  let dls = [];
  try { meta = await api(`/api/media/${m.id}/episodes`); } catch { meta = null; }
  try { dls = (await api('/api/downloads')).items || []; } catch { dls = []; }
  if (!box.isConnected) return;
  let items = (meta && meta.items) || [];
  if (!items.length) items = fallbackEpisodes(m, files);
  if (countEl && items.length) countEl.textContent = String(items.length);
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

  const watchedSet = new Set(watched || []);
  let epFlags = {};
  const epFlagBadges = (epNum) => {
    const fl = epFlags[String(epNum)];
    if (!fl) return [];
    const out = [];
    if (fl.filler) out.push(h('span', { class: 'ep-flag ep-flag-filler', text: T('ep.flag_filler') }));
    if (fl.recap) out.push(h('span', { class: 'ep-flag ep-flag-recap', text: T('ep.flag_recap') }));
    return out;
  };
  const epState = (ep) => {
    const f = localBy.get(ep.number);
    const act = activeBy.get(ep.number);
    const wasSeen = watchedSet.has(ep.number);
    const pct = f && f.duration ? Math.min(100, (f.position / f.duration) * 100) : (wasSeen ? 100 : 0);
    const state = f ? (pct >= 90 ? [T('a.seen'), 'seen'] : [T('a.ready'), 'ready'])
      : (act ? [act.status === 'downloading' ? T('w.downloading', { n: Math.round((act.progress || 0) * 100) }) : T('dl.st_downloading'), 'busy']
        : (wasSeen ? [T('a.seen'), 'seen'] : [T('w.watch'), 'find']));
    return { f, act, pct, state };
  };
  const hideSpoilers = !!(window.AiyoriPrefs && window.AiyoriPrefs.get().hide_episode_spoilers);
  const isSpoiler = (ep) => hideSpoilers && !watchedSet.has(ep.number) && !window.AiyoriUX.isSeen(localBy.get(ep.number));
  const epLabel = (ep) => `${T('a.episode', { n: ep.number })}${ep.title && !isSpoiler(ep) ? `: ${ep.title}` : ''}`;
  /** Botão "revelar" (toque e teclado): alterna sem abrir o episódio. */
  const revealBtn = () => h('button', { class: 'epc-btn ep-reveal', type: 'button', title: T('ep.reveal'), 'aria-label': T('ep.reveal'), 'aria-pressed': 'false',
    onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') e.stopPropagation(); },
    onclick: (e) => {
      e.stopPropagation();
      const on = e.currentTarget.closest('.spoiler').classList.toggle('revealed');
      e.currentTarget.setAttribute('aria-pressed', String(on));
    } }, svgIcon([['path', { d: 'M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z' }], ['circle', { cx: '12', cy: '12', r: '3' }]]));
  const openEp = (ep) => {
    const { f, act } = epState(ep);
    closeEpMenus();
    if (f) openPlayer(f.id);
    else if (act) go('#/downloads');
    else AiyoriWatch.start(m.id, ep.number, { onChoose: searchEp, onPlay: openPlayer });
  };
  const spotCard = (ep) => {
    const { pct, state } = epState(ep);
    const spoiler = isSpoiler(ep);
    return h('div', { class: `ep-spot-card${spoiler ? ' spoiler' : ''}`, tabindex: '0', role: 'button', 'data-ep': String(ep.number), 'aria-label': epLabel(ep),
      onclick: () => openEp(ep), onkeydown: (e) => { if (e.key === 'Enter') openEp(ep); } },
    epImage(ep),
    h('span', { class: `epc-state ${state[1]}`, text: state[0] }),
    h('div', { class: 'ep-spot-txt' },
      h('div', { class: 'ep-spot-num' }, T('a.episode_of', { n: ep.number, total: items.length }), ep.duration ? h('span', { class: 'epc-dur', text: `${ep.duration}m` }) : null, ...epFlagBadges(ep.number)),
      h('div', { class: 'ep-spot-title', text: ep.title || T('a.episode', { n: ep.number }) })),
    pct > 0 ? progressBar(pct, 'bar epc-bar') : null,
    spoiler ? revealBtn() : null);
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
    let spotRaf = 0;   // no máximo 1 sincronia por quadro (antes: 1 rAF por evento de scroll)
    spotTrack.addEventListener('scroll', () => { if (!spotRaf) spotRaf = requestAnimationFrame(() => { spotRaf = 0; syncSpot(); }); }, { passive: true });
    if (typeof ResizeObserver === 'function') viewScope.observe(new ResizeObserver(syncSpot)).observe(spotTrack);
  }

  const card = (ep) => {
    const f = localBy.get(ep.number);
    const act = activeBy.get(ep.number);
    const pct = f && f.duration ? Math.min(100, (f.position / f.duration) * 100) : 0;
    const seen = pct >= 92;
    const state = f ? (seen ? [T('a.seen'), 'seen'] : [T('a.ready'), 'ready'])
      : (act ? [act.status === 'downloading' ? T('w.downloading', { n: Math.round((act.progress || 0) * 100) }) : T('dl.st_downloading'), 'busy'] : [T('w.watch'), 'find']);
    const go1 = () => openEp(ep);
    const mkBtn = (content, label, fn, cls = '') => h('button', { class: `epc-btn ${cls}`.trim(), type: 'button', title: label, 'aria-label': label,
      onclick: (e) => { e.stopPropagation(); fn(e); } }, content);
    const srcIcon = () => svgIcon([
      ['path', { d: 'M4 6h16' }], ['path', { d: 'M4 12h10' }], ['path', { d: 'M4 18h7' }],
      ['circle', { cx: '17.5', cy: '15.5', r: '3' }], ['path', { d: 'm20 18 1.5 1.5' }],
    ]);
    const acts = h('div', { class: 'epc-acts' });
    acts.append(mkBtn('ⓘ', T('epinfo.details'), () => openEpInfo(m, ep, f)));
    acts.append(mkBtn(srcIcon(), T('rp.choose_version'), () => (pickVersion ? pickVersion(ep.number) : searchEp(ep.number)), 'epc-src-btn'));
    if (f && isLocalCfg()) acts.append(mkBtn('↗', T('ext.open_in_external'), () => launchExternal(f.id)));
    if (f && window.AiyoriOffline) acts.append(mkBtn(window.AiyoriOffline.phoneIcon(), T('off.btn'),
      () => window.AiyoriOffline.openSheet(f.id, `${title(m)} · ${T('a.episode', { n: ep.number })}`), 'epc-phone-btn'));
    acts.append(
      mkBtn('⋮', T('epinfo.more_actions'), (e) => {
        const had = acts.querySelector('.epc-menu:not(.ghost-out)');
        closeEpMenus();
        if (had) return;
        const item = (txt, fn) => h('button', { class: 'epc-mi', type: 'button', role: 'menuitem', text: txt,
          onclick: (ev) => { ev.stopPropagation(); closeEpMenus(); fn(); } });
        const menu = h('div', { class: 'epc-menu', role: 'menu' },
          f ? item(T('a.study_ep'), () => openPlayer(f.id)) : null,
          f && isLocalCfg() ? item(T('ext.open_in_external'), () => launchExternal(f.id)) : null,
          item(`${T('rp.choose_version')} · Ep. ${ep.number}`, () => (pickVersion ? pickVersion(ep.number) : searchEp(ep.number))),
          item(`${T('a.choose_source')} · Ep. ${ep.number}`, () => searchEp(ep.number)),
          f ? item(T('a.retranslate_item'), () => { openPlayer(f.id); toast(T('a.retranslate_toast'), 'ok'); }) : null);
        acts.append(menu);
        e.currentTarget.blur();
      }));
    const spoiler = isSpoiler(ep);
    if (spoiler) acts.prepend(revealBtn());
    const hasThumb = Boolean((ep.images && ep.images.some(Boolean)) || ep.image);
    const thumb = hasThumb ? h('div', { class: 'epc-thumb' },
      epImage(ep),
      h('span', { class: `epc-state ${state[1]}`, text: state[0] }),
      pct > 0 ? progressBar(pct, 'bar epc-bar') : null) : null;
    return h('div', { class: `epc${seen ? ' seen' : ''}${hasThumb ? '' : ' no-thumb'}${spoiler ? ' spoiler' : ''}`, tabindex: '0', role: 'button', 'data-ep': String(ep.number),
      'aria-label': epLabel(ep),
      onclick: go1, onkeydown: (e) => { if (e.key === 'Enter' && e.target === e.currentTarget) go1(); } },
    thumb,
    h('div', { class: 'epc-main' },
      h('div', { class: 'epc-top' }, h('span', { class: 'epc-num', text: T('a.episode', { n: ep.number }) }),
        !hasThumb ? h('span', { class: `epc-state ${state[1]}`, text: state[0] }) : null,
        ep.duration ? h('span', { class: 'epc-dur', text: `${ep.duration}m` }) : null,
        ...epFlagBadges(ep.number)),
      h('div', { class: 'epc-title', text: ep.title || T('a.episode', { n: ep.number }) }),
      ep.summary ? h('p', { class: 'epc-sum', text: ep.summary }) : null,
      !hasThumb && pct > 0 ? progressBar(pct, 'bar epc-bar') : null),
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
  put(box, ranges, grid, loose.length ? [h('h3', { class: 'sec', text: T('a.other_files') }),
    h('div', { class: 'eps' }, fallbackRows.slice(files.length - loose.length))] : null);
  // Carregamento assíncrono e isolado (somente modo Animes) de selos Filler/Recap via Jikan v4.
  if (m && m.id && document.documentElement.dataset.appMode !== 'cinema') {
    api(`/api/anime/${m.id}/episode-flags`, { signal: viewScope.signal }).then((r) => {
      if (!box.isConnected || document.documentElement.dataset.appMode === 'cinema') return;
      const flags = (r && r.flags) || {};
      if (!Object.keys(flags).length) return;
      epFlags = flags;
      box.querySelectorAll('.epc[data-ep]').forEach((el) => {
        const top = el.querySelector('.epc-top');
        if (!top) return;
        top.querySelectorAll('.ep-flag').forEach((n) => n.remove());
        epFlagBadges(el.dataset.ep).forEach((b) => top.append(b));
      });
      box.querySelectorAll('.ep-spot-card[data-ep]').forEach((el) => {
        const num = el.querySelector('.ep-spot-num');
        if (!num) return;
        num.querySelectorAll('.ep-flag').forEach((n) => n.remove());
        epFlagBadges(el.dataset.ep).forEach((b) => num.append(b));
      });
    }).catch(() => {});
  }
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
      : (e.node.format === 'NOVEL' ? 'Novel' : e.node.format === 'ONE_SHOT' ? 'One-shot' : T('a.manga')));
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
function mediaQuickActions(m, files, searchEp, pickVersion = null) {
  const na = m.nextAiringEpisode;
  const released = na ? na.episode - 1 : (m.episodes || 0);
  const have = new Set(files.map((f) => f.episode).filter((x) => x != null));
  let want = 0;
  for (let n = 1; n <= released; n++) if (!have.has(n)) { want = n; break; }
  const out = [];
  if (want) {
    out.push(h('button', { class: 'btn primary', type: 'button', id: 'media-next-dl',
      title: T('a.next_dl_tip', { n: want }),
      onclick: () => (window.AiyoriWatch ? AiyoriWatch.start(m.id, want, { onChoose: searchEp, onPlay: openPlayer }) : searchEp(want)),
      text: `${T('w.watch')} · Ep. ${want}` }));
    out.push(h('button', { class: 'btn ghost small', type: 'button', id: 'media-choose-ver',
      title: T('rp.choose_version'),
      onclick: () => (pickVersion ? pickVersion(want) : searchEp(want)) },
      svgIcon([['path', { d: 'M4 6h16' }], ['path', { d: 'M4 12h10' }], ['path', { d: 'M4 18h7' }]]),
      h('span', { text: T('rp.choose_version') })));
  }
  if (files.length >= 2 && window.AiyoriOffline && window.AiyoriOffline.openBatchSheet) {
    out.push(h('button', { class: 'btn ghost small', type: 'button', id: 'media-batch-mobile',
      title: T('off.batch_btn'),
      onclick: () => window.AiyoriOffline.openBatchSheet(title(m), files) },
      window.AiyoriOffline.phoneIcon(), h('span', { text: T('off.batch_btn') })));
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
      h('button', { class: 'btn ghost icon-btn ep-src-btn', type: 'button', title: T('a.choose_source'), 'aria-label': T('a.choose_source'),
        onclick: () => searchEp(f.episode) }, svgIcon([
        ['path', { d: 'M4 6h16' }], ['path', { d: 'M4 12h10' }], ['path', { d: 'M4 18h7' }],
        ['circle', { cx: '17.5', cy: '15.5', r: '3' }], ['path', { d: 'm20 18 1.5 1.5' }],
      ])),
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
  const pickVersion = (n) => {
    if (window.AiyoriReleasePicker) {
      window.AiyoriReleasePicker.open({ media: m, episode: n, onPlay: openPlayer, onOpenSources: searchEp });
    } else {
      searchEp(n);
    }
  };

  const panels = {
    eps: h('div', { class: 'tab-panel', role: 'tabpanel' }, epBox),
    src: h('div', { class: 'tab-panel', role: 'tabpanel' }, mediaSources(m, d.files)),
  };
  const epCount = h('span', { class: 'count', text: knownEpisodeTotal(m, d.files) || d.files.length });
  const tabInd = h('span', { class: 'tab-ind', 'aria-hidden': 'true' });
  const tabBtn = (id, label) => h('button', { class: 'tab', type: 'button', role: 'tab', 'data-tab': id,
    onclick: () => (id === 'gloss' ? window.AiyoriStudy.openGlossary(m.id, title(m)) : show(id)) }, label);
  const tabs = h('div', { class: 'tabs media-tabs has-ind', role: 'tablist' },
    tabInd,
    tabBtn('eps', [T('a.tab_eps'), ' ', epCount]), tabBtn('src', T('a.tab_src')), tabBtn('gloss', T('a.tab_gloss')));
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
          [FORMAT[m.format] || m.format, seasonYearLabel(m),
            m.episodes ? T('a.episodes_count', { n: m.episodes }) : null,
            m.studios && m.studios.nodes && m.studios.nodes[0] ? m.studios.nodes[0].name : null]
            .filter(Boolean).map((x) => pill(x)),
          m.averageScore ? pill(`★ ${m.averageScore}%`, 'pill-score') : null),
        h('div', { class: 'pills' }, (m.genres || []).map((g) => pill(g, 'pill-soft'))),
        h('div', { class: 'hero-actions' },
          next ? h('button', { class: 'btn primary lg', onclick: () => openPlayer(next.id),
            text: next.position > 5 ? T('a.continue_ep', { n: next.episode ?? '' }) : T('a.study_next_ep', { n: next.episode ?? '' }) }) : null,
          favBtn,
          h('a', { class: 'btn ghost', href: `https://anilist.co/anime/${m.id}`, target: '_blank', rel: 'noopener noreferrer', text: 'AniList ↗' })),
        document.documentElement.dataset.appMode !== 'cinema' ? h('div', { class: 'anilist-bar', id: 'media-anilist-bar', hidden: true }) : null,
        h('p', { class: 'desc', text: plain(m.description) }))),
    h('div', { class: 'media-bar' }, mediaQuickActions(m, d.files, searchEp, pickVersion), tabs),
    panels.eps, panels.src, mediaExtraSections(m));
  if (document.documentElement.dataset.appMode !== 'cinema') {
    const alBar = view.querySelector('#media-anilist-bar');
    if (alBar) loadAnilistBar(alBar, m);
  }
  show(queryTab === 'src' ? 'src' : 'eps');
  renderEpisodeGrid(epBox, m, d.files, eps, searchEp, d.watched_episodes, epCount, pickVersion).catch((err) => {
    console.error('renderEpisodeGrid', err);
    put(epBox, d.files.length ? h('div', { class: 'eps' }, eps) : h('div', { class: 'empty glass', text: T('a.ep_load_fail') }));
  });
}

// ---------- barra AniList no detalhe de anime ----------
async function loadAnilistBar(box, m) {
  if (document.documentElement.dataset.appMode === 'cinema') return;
  let d;
  try { d = await api(`/api/anilist/entry/${m.id}`); } catch { return; }
  if (!box.isConnected || document.documentElement.dataset.appMode === 'cinema' || !d || !d.connected) return;
  const statuses = ['CURRENT', 'COMPLETED', 'PLANNING', 'PAUSED', 'DROPPED', 'REPEATING'];
  const entry = d.entry || { status: 'PLANNING', progress: 0, total_episodes: m.episodes || null };
  const total = entry.total_episodes ?? m.episodes ?? null;
  let curProg = Number(entry.progress || 0);

  const sel = h('select', { class: 'anilist-status', 'aria-label': T('al.bar_label') },
    statuses.map((s) => h('option', { value: s, text: T(`al.status_${s}`) })));
  sel.value = statuses.includes(entry.status) ? entry.status : 'CURRENT';
  const progTxt = h('span', { class: 'anilist-prog-txt', text: `${curProg}${total ? ` / ${total}` : ''}` });
  const dec = h('button', { class: 'btn ghost sm', type: 'button', text: '-', 'aria-label': '-1' });
  const inc = h('button', { class: 'btn ghost sm', type: 'button', text: '+', 'aria-label': '+1' });
  const saveBtn = h('button', { class: 'btn sm', type: 'button', text: T('al.save') });
  const pendBadge = h('span', { class: 'pill anilist-pending', text: T('al.pending_badge'), hidden: !d.pending });

  const refreshProg = () => {
    progTxt.textContent = `${curProg}${total ? ` / ${total}` : ''}`;
    dec.disabled = curProg <= 0;
    inc.disabled = total != null && total > 0 && curProg >= total;
  };
  dec.addEventListener('click', () => { if (curProg > 0) { curProg -= 1; refreshProg(); } });
  inc.addEventListener('click', () => { if (total == null || total <= 0 || curProg < total) { curProg += 1; refreshProg(); } });
  saveBtn.addEventListener('click', async () => {
    saveBtn.disabled = true;
    try {
      const r = await api(`/api/anilist/entry/${m.id}`, {
        method: 'POST',
        body: { status: sel.value, progress: curProg },
      });
      pendBadge.hidden = !r.pending;
      if (r.token_expired) toast(T('al.toast_expired', { ep: curProg }), 'bad');
      else if (r.queued) toast(T('al.toast_queued', { ep: curProg }), '');
      else toast(T('al.saved'), 'ok');
    } catch (err) { toast(err.message, 'bad'); }
    finally { saveBtn.disabled = false; }
  });
  refreshProg();
  put(box, h('span', { class: 'pill pill-soft', text: 'AniList' }), sel, dec, progTxt, inc, saveBtn, pendBadge);
  box.hidden = false;
}

// ---------- caderno ----------
function speak(text, lang) {
  if (window.AiyoriOffline && window.AiyoriOffline.isOffline()) {   // Edge-TTS precisa do Hub: voz do aparelho, se houver
    if (!window.speechSynthesis) { toast(T('off.no_tts'), 'bad'); return; }
    const u = new SpeechSynthesisUtterance(text);
    if (lang) u.lang = lang;
    speechSynthesis.cancel();
    speechSynthesis.speak(u);
    return;
  }
  if (window.AiyoriTTS) return window.AiyoriTTS.speakText(text, lang);
  if (!window.speechSynthesis) { toast(T('a.no_speech'), 'bad'); return; }
  const u = new SpeechSynthesisUtterance(text);
  if (lang) u.lang = lang;
  speechSynthesis.cancel();
  speechSynthesis.speak(u);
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

function setRemoteActive(on) {
  const active = Boolean(on);
  document.querySelectorAll('[data-remote-dot]').forEach((el) => { el.hidden = !active; });
  const moreBtn = document.getElementById('more-btn');
  if (moreBtn) moreBtn.classList.toggle('has-remote-live', active);
}

let currentHubVersion = '';

async function refreshStatus() {
  const el = document.getElementById('aiyori-status');
  const side = document.getElementById('side-status');
  api('/api/remote/status').then((r) => setRemoteActive(Boolean(r && r.producer_connected))).catch(() => setRemoteActive(false));
  try {
    const st = await api('/api/status');
    if (st && st.version) currentHubVersion = String(st.version);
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

// ---------- ciclo de vida por tela ----------
/** Tudo o que uma tela registra aqui (listeners, intervalos, timeouts, observers, fetch com `signal`) é
 *  desfeito de uma vez quando `route()` troca de tela: um AbortController por view, sem limpeza manual. */
let viewCtl = new AbortController();
const viewScope = {
  get signal() { return viewCtl.signal; },
  onAbort(fn) { viewCtl.signal.addEventListener('abort', fn, { once: true }); },
  on(target, type, fn, opts = {}) { target.addEventListener(type, fn, { ...opts, signal: viewCtl.signal }); },
  interval(fn, ms) { const id = setInterval(fn, ms); viewScope.onAbort(() => clearInterval(id)); return id; },
  timeout(fn, ms) { const id = setTimeout(fn, ms); viewScope.onAbort(() => clearTimeout(id)); return id; },
  observe(obs) { viewScope.onAbort(() => obs.disconnect()); return obs; },
};
function resetViewScope() { viewCtl.abort(); viewCtl = new AbortController(); }

/** Intervalo global que não roda com a aba/janela oculta e recupera o atraso ao voltar. */
function visibleInterval(fn, ms) {
  let last = Date.now();
  const tick = () => { if (!document.hidden) { last = Date.now(); fn(); } };
  setInterval(tick, ms);
  document.addEventListener('visibilitychange', () => { if (!document.hidden && Date.now() - last >= ms) tick(); });
}

// ---------- paleta de comandos (Ctrl+K ou /) ----------
let palette = null;

function paletteThumb(src, placeholder) {
  const el = cascadeImg([src], placeholder);
  if (el.tagName === 'IMG') el.classList.add('search-ac-thumb');
  return el;
}

function buildPalette() {
  const st = { rows: [], found: [], idx: 0, busy: false, ctl: null, timer: 0 };
  const input = h('input', { class: 'palette-input', type: 'text', role: 'combobox', 'aria-controls': 'palette-list',
    'aria-expanded': 'true', 'aria-autocomplete': 'list', autocomplete: 'off', spellcheck: 'false', enterkeyhint: 'go' });
  const list = h('div', { class: 'palette-list', id: 'palette-list', role: 'listbox' });
  const status = h('div', { class: 'search-ac-status', role: 'status' });
  const dlg = h('dialog', { class: 'palette', id: 'palette' }, input, list, status);

  const run = (item) => { if (!item) return; dlg.close(); go(item.href); };
  const mark = (idx) => {
    st.idx = st.rows.length ? (idx + st.rows.length) % st.rows.length : 0;
    [...list.children].forEach((row, i) => {
      row.classList.toggle('active', i === st.idx);
      row.setAttribute('aria-selected', String(i === st.idx));
      if (i === st.idx) { input.setAttribute('aria-activedescendant', row.id); row.scrollIntoView({ block: 'nearest' }); }
    });
    if (!st.rows.length) input.removeAttribute('aria-activedescendant');
  };
  const draw = () => {
    const actions = window.AiyoriUX.filterActions(window.AiyoriUX.paletteActions(currentSearchMode()), input.value, T)
      .map((a) => ({ href: a.href, title: T(a.labelKey) }));
    st.rows = [...actions, ...st.found];
    put(list, st.rows.map((it, i) => {
      const ph = () => h('span', { class: 'search-ac-ph', 'aria-hidden': 'true', text: String(it.title || '?').slice(0, 1).toUpperCase() });
      return h('button', { class: 'search-ac-item', type: 'button', role: 'option', id: `palette-opt-${i}`, tabindex: '-1', onclick: () => run(it) },
        it.thumb ? paletteThumb(it.thumb, ph) : null,
        h('span', { class: 'search-ac-info' }, h('span', { class: 'search-ac-title', text: it.title }),
          it.meta ? h('span', { class: 'search-ac-meta', text: it.meta }) : null));
    }));
    status.textContent = st.busy ? T('pal.searching') : (st.rows.length ? '' : T('pal.empty'));
    status.hidden = !status.textContent;
    mark(0);
  };
  const cancel = () => { clearTimeout(st.timer); if (st.ctl) st.ctl.abort(); st.ctl = null; st.busy = false; };
  const search = () => {
    cancel();
    st.found = [];
    const q = input.value.trim();
    st.busy = q.length >= 2;
    draw();
    if (!st.busy) return;
    const mode = currentSearchMode();   // Cinema só consulta as fontes do Cinema
    st.timer = setTimeout(async () => {
      const ctl = st.ctl = new AbortController();
      let items = [];
      try { items = await fetchSearchSuggestions(q, mode, ctl.signal); }
      catch (e) { if (e && e.name === 'AbortError') return; }
      if (ctl !== st.ctl || mode !== currentSearchMode()) return;
      st.found = items;
      st.busy = false;
      draw();
    }, 250);
  };

  input.addEventListener('input', search);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); mark(st.idx + (e.key === 'ArrowDown' ? 1 : -1)); }
    else if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); run(st.rows[st.idx]); }
  });
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });   // clique no fundo
  dlg.addEventListener('close', cancel);
  document.body.append(dlg);
  return {
    open() {
      input.value = '';
      input.placeholder = T('pal.placeholder');
      input.setAttribute('aria-label', T('pal.title'));
      dlg.setAttribute('aria-label', T('pal.title'));
      dlg.showModal();
      search();
      input.focus();
    },
  };
}

/** `false` quando não deve abrir (player aberto ou outro diálogo na frente): a tecla segue o caminho normal. */
function openPalette() {
  if (!document.getElementById('player').hidden || document.querySelector('dialog[open]')) return false;
  closeSearchAc(); closeMore(); closeEpMenus(); HoverPreview.hideNow();
  if (!palette) palette = buildPalette();
  palette.open();
  return true;
}

// ---------- roteador ----------
function go(hash) { if (location.hash === hash) route(); else location.hash = hash; }

const MORE_PAGES = new Set(['calendar', 'discover', 'lists', 'plugins', 'providers', 'settings', 'offline', 'remote']);
const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

/** Entrada escalonada (só transform/opacity) dos cards de um contêiner.
 *  Só os cards dentro da viewport animam: os de fora (carrosséis, fim da grade) ganham `.no-enter` e não
 *  disparam animação nenhuma — antes eram centenas de animações com atraso por rota (≈200 recálculos de
 *  estilo por troca de tela). Leitura de todos os retângulos primeiro e escrita depois (um layout só). */
const ENTER_SEL = '.card, .cw, .ep, .vocab-item, .dl, .panel, .cat, .cinema-card, .cinema-ep, .cinema-rel';
function animateIn(root) {
  if (!root || reducedMotion()) return;
  root.classList.remove('view-enter');
  const items = root.querySelectorAll(ENTER_SEL);
  const vw = window.innerWidth, vh = window.innerHeight;
  const inView = Array.from(items, (c) => {
    const r = c.getBoundingClientRect();
    return r.width > 0 && r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw;
  });
  let n = 0;
  items.forEach((c, i) => {
    if (inView[i]) { c.classList.remove('no-enter'); c.style.setProperty('--i', String(Math.min(n++, 14))); }
    else c.classList.add('no-enter');
  });
  void root.offsetWidth;                       // reinicia a animação
  root.classList.add('view-enter');
}

/** Fecha com animação (classe .closing) e só então aplica hidden; reabrir no meio cancela. */
function hideAnimated(el, after) {
  if (!el || el.hidden) return;
  const done = () => { el.classList.remove('closing'); el.hidden = true; if (after) after(); };
  if (reducedMotion()) { done(); return; }
  el.classList.add('closing');
  // a duração vem do CSS (sheet 220 ms, pop 180 ms): um valor fixo cortava o fim do sheet
  const ms = parseFloat(getComputedStyle(el).animationDuration) * 1000 || 180;
  clearTimeout(el.hideTimer);
  el.hideTimer = setTimeout(() => { if (el.classList.contains('closing')) done(); }, ms + 20);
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

/** Único ponto que liga/desliga o Modo Cinema: só existe em `#/movies*`. */
function syncAppMode() {
  // Downloads/Configurações abertos a partir do Cinema ficam no Cinema (rota espelho, preserva ?tab=…)
  if (document.documentElement.dataset.appMode === 'cinema' && /^#\/(downloads|settings|plugins)($|\?)/.test(location.hash)) {
    history.replaceState(history.state, '', `#/movies/${location.hash.slice(2)}`);
  }
  const isCinema = /^#\/movies($|[/?])/.test(location.hash);
  const was = document.documentElement.dataset.appMode === 'cinema';
  window.AiyoriAccent.setAppMode(isCinema ? 'cinema' : 'anime');
  if (!isCinema && window.AiyoriPrefs) window.AiyoriPrefs.reapply();
  if (was !== isCinema) {
    const b = document.getElementById('backdrop');
    if (b) { b.classList.remove('on'); b.style.backgroundImage = ''; }
  }
  return isCinema;
}

// ---------- autocomplete da barra de busca superior ----------
let acTimer = 0;
let acSeq = 0;
let acAbort = null;
let acItems = [];
let acIdx = -1;
let acSelectedAt = 0;
const AC_TTL = 60000;
const AC_MAX_CACHE = 40;
const acCache = new Map();
const currentSearchMode = () => (document.documentElement.dataset.appMode === 'cinema' ? 'cinema' : 'anime');

function closeSearchAc() {
  clearTimeout(acTimer);
  acTimer = 0;
  if (acAbort) { acAbort.abort(); acAbort = null; }
  acSeq += 1;
  acItems = [];
  acIdx = -1;
  const box = document.getElementById('search-ac');
  const input = document.getElementById('search-input');
  if (box) { window.AiyoriMotion?.ghostOut(box); box.hidden = true; box.replaceChildren(); }
  if (input) {
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
  }
}

function setSearchAcActive(nextIdx) {
  const box = document.getElementById('search-ac');
  const input = document.getElementById('search-input');
  if (!box || !acItems.length) return;
  acIdx = nextIdx;
  const rows = box.querySelectorAll('.search-ac-item');
  rows.forEach((row, i) => {
    const on = i === acIdx;
    row.classList.toggle('active', on);
    row.setAttribute('aria-selected', String(on));
    if (on) {
      if (input) input.setAttribute('aria-activedescendant', row.id);
      row.scrollIntoView({ block: 'nearest' });
    }
  });
  if (acIdx < 0 && input) input.removeAttribute('aria-activedescendant');
}

function selectSearchAcItem(item) {
  if (!item || !item.href) return;
  acSelectedAt = performance.now();
  closeSearchAc();
  go(item.href);
}

function renderSearchAc(items, opts = {}) {
  const box = document.getElementById('search-ac');
  const input = document.getElementById('search-input');
  if (!box || !input) return;
  document.querySelectorAll('.search-ac.ghost-out').forEach((x) => x.remove());
  acIdx = -1;
  input.removeAttribute('aria-activedescendant');
  if (opts.loading) {
    acItems = [];
    put(box, h('div', { class: 'search-ac-status', role: 'status', text: T('search.loading') }));
    box.hidden = false;
    input.setAttribute('aria-expanded', 'true');
    return;
  }
  acItems = items.slice(0, 7);
  if (!acItems.length) {
    put(box, h('div', { class: 'search-ac-status', text: T('search.no_suggestions') }));
    box.hidden = false;
    input.setAttribute('aria-expanded', 'true');
    return;
  }
  put(box, acItems.map((it, i) => {
    const phText = String(it.title || '?').trim().slice(0, 1).toUpperCase() || '?';
    let thumb;
    if (it.thumb) {
      const img = fadeImg({ class: 'search-ac-thumb', src: it.thumb, alt: '', loading: 'lazy' });
      const swap = () => { if (img.isConnected) img.replaceWith(h('span', { class: 'search-ac-ph', 'aria-hidden': 'true', text: phText })); };
      img.addEventListener('error', swap, { once: true });
      if (img.complete && img.naturalWidth === 0) queueMicrotask(swap);
      thumb = img;
    } else {
      thumb = h('span', { class: 'search-ac-ph', 'aria-hidden': 'true', text: phText });
    }
    return h('button', {
      type: 'button',
      class: 'search-ac-item',
      id: `search-ac-opt-${i}`,
      role: 'option',
      'aria-selected': 'false',
      onmousedown: (e) => { e.preventDefault(); selectSearchAcItem(it); },
      onmouseenter: () => setSearchAcActive(i),
    },
    thumb,
    h('span', { class: 'search-ac-info' },
      h('span', { class: 'search-ac-title', text: it.title }),
      it.meta ? h('span', { class: 'search-ac-meta', text: it.meta }) : null));
  }));
  box.hidden = false;
  input.setAttribute('aria-expanded', 'true');
}

async function fetchSearchSuggestions(q, mode, signal) {
  if (mode === 'cinema') {
    let tmdbRes = null;
    try {
      tmdbRes = await api(`/api/tmdb/search?q=${encodeURIComponent(q)}&media_type=multi&page=1`, { signal });
    } catch (e) {
      if (e && e.name === 'AbortError') throw e;
    }
    if (tmdbRes && tmdbRes.configured && Array.isArray(tmdbRes.items) && tmdbRes.items.length) {
      return tmdbRes.items.slice(0, 7).map((it) => {
        const isTv = it.media_type === 'tv';
        const rating = Number(it.vote_average || 0);
        return {
          id: it.id,
          title: it.title || '',
          thumb: it.poster || '',
          meta: [T(isTv ? 'movies.type_tv' : 'movies.type_movie'), it.year, rating > 0 ? `★ ${rating.toFixed(1)}` : null].filter(Boolean).join(' · '),
          href: `#/movies/${isTv ? 'series' : 'movie'}/tmdb-${it.id}`,
        };
      });
    }
    const cinRes = await api(`/api/cinema/search?q=${encodeURIComponent(q)}`, { signal });
    return ((cinRes && cinRes.items) || []).slice(0, 7).map((it) => {
      const isMovie = it.type === 'movie';
      const rating = Number(it.rating || 0);
      return {
        id: it.id,
        title: it.title || '',
        thumb: it.poster || '',
        meta: [T(isMovie ? 'movies.type_movie' : 'movies.type_tv'), it.year, rating > 0 ? `★ ${rating.toFixed(1)}` : (it.rating ? `★ ${it.rating}` : null)].filter(Boolean).join(' · '),
        href: `#/movies/${it.type === 'tv' ? 'series' : it.type}/${encodeURIComponent(it.id)}`,
      };
    });
  }
  const r = await api(`/api/search?q=${encodeURIComponent(q)}`, { signal });
  return ((r && r.results) || []).slice(0, 7).map((m) => ({
    id: m.id,
    title: title(m),
    thumb: cover(m) || '',
    meta: [FORMAT[m.format] || m.format, m.seasonYear, m.averageScore ? `${m.averageScore}%` : null].filter(Boolean).join(' · '),
    href: `#/media/${m.id}`,
  }));
}

function scheduleSearchAc(raw) {
  const input = document.getElementById('search-input');
  const q = String(raw || '').trim();
  if (q.length < 2) { closeSearchAc(); return; }
  const mode = currentSearchMode();
  const key = `${mode}:${q.toLowerCase()}`;
  const hit = acCache.get(key);
  if (hit && Date.now() - hit.at < AC_TTL) {
    clearTimeout(acTimer);
    acTimer = 0;
    if (acAbort) { acAbort.abort(); acAbort = null; }
    acSeq += 1;
    renderSearchAc(hit.items);
    return;
  }
  clearTimeout(acTimer);
  acTimer = setTimeout(async () => {
    if (acAbort) acAbort.abort();
    const ctl = new AbortController();
    acAbort = ctl;
    const seq = ++acSeq;
    renderSearchAc([], { loading: true });
    try {
      const items = await fetchSearchSuggestions(q, mode, ctl.signal);
      if (seq !== acSeq || currentSearchMode() !== mode || (input && input.value.trim() !== q)) return;
      acCache.set(key, { at: Date.now(), items });
      while (acCache.size > AC_MAX_CACHE) acCache.delete(acCache.keys().next().value);
      renderSearchAc(items);
    } catch (e) {
      if (e && e.name === 'AbortError') return;
      if (seq === acSeq) closeSearchAc();
    }
  }, 280);
}

let routeSeq = 0;
const scrollMemory = window.AiyoriUX.createScrollMemory();
let renderedRoute = null;       // hash da tela já desenhada; null enquanto carrega (não grava rolagem de skeleton)

const jumpTo = (top) => window.scrollTo({ top, behavior: 'instant' });

/** Listas que chegam depois do render ainda não têm altura: insiste por até 2 s, sem brigar com o usuário. */
function restoreScroll(y) {
  jumpTo(y);
  if (!y) return;
  let tries = 0;
  let timer = 0;
  const stop = () => clearInterval(timer);
  timer = viewScope.interval(() => { if (Math.abs(window.scrollY - y) < 2 || ++tries > 20) stop(); else jumpTo(y); }, 100);
  for (const type of ['wheel', 'touchstart', 'pointerdown', 'keydown']) viewScope.on(window, type, stop, { passive: true });
}

async function route(event) {
  // oldURL: a tela pode ter reescrito o próprio hash (filtros) depois de desenhada
  if (renderedRoute !== null) scrollMemory.save(event && event.oldURL ? new URL(event.oldURL).hash : renderedRoute, window.scrollY);
  renderedRoute = null;
  closeSearchAc();
  closeEpMenus();
  HoverPreview.hideNow();
  const np = document.getElementById('notif-pop');
  if (np && !np.hidden) {
    np.hidden = true;
    const nb = document.getElementById('notif-btn');
    if (nb) nb.setAttribute('aria-expanded', 'false');
  }
  document.querySelectorAll('dialog[open]').forEach((d) => { if (d.id !== 'onboarding') d.close(); });
  resetViewScope();                            // listeners/timers/observers da tela anterior

  // cada navegação ganha um <main> novo: uma tela lenta de rota anterior (ex.: AniList) termina no nó antigo, já
  // descartado, em vez de sobrescrever a tela atual (corrida entre rotas, também ao trocar o idioma da interface)
  const stale = document.getElementById('view');
  const view = stale.cloneNode(false);
  view.className = '';
  view.removeAttribute('style');
  stale.replaceWith(view);
  const seq = ++routeSeq;
  const isCinema = syncAppMode();
  const rawHash = (location.hash || '#/library').slice(2);
  const [hashPath, hashQuery] = rawHash.split('?');
  let [, page = 'library', arg = '', arg2 = ''] = `/${hashPath}`.split('/');
  if (page === 'providers') {
    const targetHash = `#/plugins${hashQuery ? `?${hashQuery}` : ''}`;
    try { history.replaceState(history.state, '', targetHash); } catch { location.hash = targetHash; }
    page = 'plugins';
  } else if (page === 'movies' && arg === 'addons') {
    const targetHash = `#/movies/plugins${hashQuery ? `?${hashQuery}` : ''}`;
    try { history.replaceState(history.state, '', targetHash); } catch { location.hash = targetHash; }
    arg = 'plugins';
  }
  if (page === 'movies' && ['downloads', 'settings', 'notebook'].includes(arg)) [page, arg] = [arg, ''];
  const queryParams = new URLSearchParams(hashQuery || '');
  document.querySelectorAll('a[href$="/downloads"], a[href$="/settings"]').forEach((a) => {
    if (a.closest('.sidebar, .bottom-nav, #more-sheet')) a.setAttribute('href', `${isCinema ? '#/movies' : '#'}/${a.getAttribute('href').split('/').pop()}`);
  });
  document.querySelectorAll('[data-app-switch]').forEach((el) => {
    const on = el.dataset.appSwitch === (isCinema ? 'cinema' : 'anime');
    el.classList.toggle('active', on);
    if (on) el.setAttribute('aria-current', 'true'); else el.removeAttribute('aria-current');
  });
  const mobPill = document.getElementById('mobile-mode-pill');
  const mobLbl = document.getElementById('mobile-mode-label');
  if (mobPill) mobPill.setAttribute('href', isCinema ? '#/library' : '#/movies');
  if (mobLbl) mobLbl.textContent = isCinema ? T('mode.anime') : T('mode.cinema_short');
  const topSearch = document.getElementById('search-input');
  if (topSearch) setSearchPlaceholder(topSearch, isCinema);

  if (page !== 'discover') discoverLiveSearch = null;
  const cinemaNavKey = isCinema && page === 'movies'
    ? (['library', 'discover', 'addons', 'plugins'].includes(arg) ? `movies-${arg}` : (queryParams.get('type') === 'movie' ? 'movies-movie' : (queryParams.get('type') === 'tv' ? 'movies-tv' : 'movies-home')))
    : (isCinema && page === 'notebook' ? 'movies-notebook' : page);
  document.querySelectorAll('nav a[data-nav], .bottom-nav [data-nav]').forEach((a) => {
    const on = a.dataset.nav === cinemaNavKey || (a.dataset.nav === 'more' && MORE_PAGES.has(page));
    a.classList.toggle('active', on);
    if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  closeMore();
  document.body.dataset.page = page;
  const routeKey = location.hash;
  const returning = window.AiyoriUX.visitHistory(history);
  setTopLoading(true);
  loading(view);
  try {
    if (page === 'library' || page === 'home') await viewLibrary(view);
    else if (page === 'movies' && window.AiyoriMovies) await window.AiyoriMovies.viewMovies(view, arg, arg2, queryParams);
    else if (page === 'calendar' && window.AiyoriCalendar) await window.AiyoriCalendar.viewCalendar(view);
    else if (page === 'continue') await viewContinue(view);
    else if (page === 'discover') await viewDiscover(view, decodeURIComponent(arg));
    else if (page === 'lists') await viewLists(view);
    else if (page === 'notebook') await viewNotebook(view);
    else if (page === 'downloads') await viewDownloads(view);
    else if (page === 'remote' && window.AiyoriRemote) await window.AiyoriRemote.view(view);
    else if (page === 'offline' && window.AiyoriOffline) await window.AiyoriOffline.view(view);
    else if (page === 'plugins' && window.AiyoriPlugins) await window.AiyoriPlugins.view(view, { mode: 'anime', queryParams });
    else if (page === 'media' && /^\d+$/.test(arg)) await viewMedia(view, arg, queryParams.get('tab') || 'eps');
    else if (page === 'settings' && isCinema && window.AiyoriCinemaSettings) await window.AiyoriCinemaSettings.view(view, queryParams);
    else if (page === 'settings') await viewSettings(view, queryParams);
    else go('#/library');
  } catch (e) {
    if ((e && e.name === 'AbortError') || seq !== routeSeq) return;
    view.replaceChildren(h('div', { class: 'empty glass' }, h('p', { text: T('a.error', { err: e.message }) }),
      h('button', { class: 'btn', onclick: route, text: T('a.retry') })));
  } finally {
    if (seq === routeSeq) setTopLoading(false);
  }
  if (seq !== routeSeq) return;
  animateIn(view);
  view.focus({ preventScroll: true });
  renderedRoute = routeKey;
  restoreScroll(returning ? scrollMemory.recall(routeKey) : 0);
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
  initDesktopShell();
  // troca de idioma da interface: re-renderiza a tela atual e o status do motor
  window.AiyoriI18n.onChange(() => { refreshStatus().catch(() => {}); route(); });
  const searchIn = document.getElementById('search-input');
  const searchForm = document.getElementById('search-form');
  const searchAc = document.getElementById('search-ac');
  searchForm.addEventListener('submit', (e) => {
    e.preventDefault();
    if (performance.now() - acSelectedAt < 400) return;
    if (searchAc && !searchAc.hidden && acIdx >= 0 && acItems[acIdx]) {
      selectSearchAcItem(acItems[acIdx]);
      return;
    }
    closeSearchAc();
    const q = searchIn.value.trim();
    if (document.documentElement.dataset.appMode === 'cinema') {
      go(q ? `#/movies?q=${encodeURIComponent(q)}` : '#/movies');
    } else if (discoverLiveSearch) discoverLiveSearch(q);
    else if (q) go(`#/discover/${encodeURIComponent(q)}`);
    else go('#/discover');
  });
  searchIn.addEventListener('input', () => {
    if (discoverLiveSearch) discoverLiveSearch(searchIn.value);
    scheduleSearchAc(searchIn.value);
  });
  searchIn.addEventListener('focus', () => {
    if (!searchAc || !searchAc.hidden) return;
    const q = searchIn.value.trim();
    if (q.length >= 2) {
      const hit = acCache.get(`${currentSearchMode()}:${q.toLowerCase()}`);
      if (hit && Date.now() - hit.at < AC_TTL) renderSearchAc(hit.items);
    }
  });
  searchIn.addEventListener('keydown', (e) => {
    if (!searchAc || searchAc.hidden) return;
    if (e.key === 'ArrowDown') {
      if (!acItems.length) return;
      e.preventDefault();
      setSearchAcActive(acIdx < acItems.length - 1 ? acIdx + 1 : 0);
    } else if (e.key === 'ArrowUp') {
      if (!acItems.length) return;
      e.preventDefault();
      setSearchAcActive(acIdx <= 0 ? acItems.length - 1 : acIdx - 1);
    } else if (e.key === 'Enter' && acIdx >= 0 && acItems[acIdx]) {
      e.preventDefault();
      e.stopPropagation();
      selectSearchAcItem(acItems[acIdx]);
    } else if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      closeSearchAc();
    }
  });
  document.addEventListener('click', (e) => {
    if (searchAc && !searchAc.hidden && !searchForm.contains(e.target)) closeSearchAc();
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
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { closeSearchAc(); closeMore(); closeEpMenus(); HoverPreview.hideNow(); const np = document.getElementById('notif-pop'); if (np) np.hidden = true; } });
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
  visibleInterval(() => refreshNotifications().catch(() => {}), 60000);
  document.addEventListener('click', closeEpMenus);
  // Rolagem: leitura de scrollY no rAF (1×/quadro) e classe só quando o estado muda.
  let scrolledState = null, scrollRaf = 0;
  window.addEventListener('scroll', () => {
    HoverPreview.hideNow();
    if (scrollRaf) return;
    scrollRaf = requestAnimationFrame(() => {
      scrollRaf = 0;
      const s = window.scrollY > 12;
      if (s !== scrolledState) { scrolledState = s; document.body.classList.toggle('is-scrolled', s); }
    });
  }, { passive: true });
  // Pré-carrega mapa da biblioteca local uma vez para ícones ✓ no Calendário/Hover
  api('/api/library').then((lib) => { if (!LOCAL_MEDIA_MAP.size) syncLocalMediaMap(lib.entries); }).catch(() => {});
  history.scrollRestoration = 'manual';   // o roteador restaura depois de desenhar a tela
  document.addEventListener('keydown', (e) => {
    if (window.AiyoriUX.isPaletteShortcut(e, window.AiyoriUX.isEditable(e.target)) && openPalette()) e.preventDefault();
  });
  window.addEventListener('hashchange', route);
  window.addEventListener('popstate', syncAppMode);
  route();
  const poll = () => refreshStatus().catch(() => {});
  poll().then((st) => {
    const ver = (st && st.version) || currentHubVersion;
    if (ver) window.AiyoriWhatsNew.checkOnStartup(ver).catch(() => {});
  });
  visibleInterval(poll, 30000);
  // Indicador discreto de atualização no header
  const bindUpdBtn = (id) => {
    const b = document.getElementById(id);
    if (b) b.addEventListener('click', () => window.AiyoriUpdate.openModal());
  };
  bindUpdBtn('header-upd-btn');
  bindUpdBtn('header-upd-btn-mob');
  setTimeout(() => window.AiyoriUpdate.check().catch(() => {}), 800);
});

// ---------- UX de atualização (indicador no header + modal) ----------
const AiyoriUpdate = (() => {
  const FALLBACK_URL = 'https://github.com/lecheyes/Aiyori-Hub/releases/latest';
  let state = { available: false, version: '', url: FALLBACK_URL, notes: '', tauri: false };

  function syncButtons() {
    const show = Boolean(state.available && state.version);
    const tip = show ? T('upd.header_tip_ver', { v: state.version }) : T('upd.header_tip');
    for (const id of ['header-upd-btn', 'header-upd-btn-mob']) {
      const btn = document.getElementById(id);
      if (!btn) continue;
      btn.hidden = !show;
      btn.title = tip;
      btn.dataset.tip = tip;
      btn.setAttribute('aria-label', tip);
    }
  }

  function setState(next) {
    if (!next || typeof next !== 'object') {
      state = { available: false, version: '', url: FALLBACK_URL, notes: '', tauri: false };
    } else {
      state = {
        available: Boolean(next.available && next.version),
        version: String(next.version || '').replace(/^v/i, '').trim(),
        url: String(next.url || FALLBACK_URL),
        notes: String(next.notes || next.body || '').trim(),
        tauri: Boolean(next.tauri),
      };
    }
    syncButtons();
    return state;
  }

  async function check() {
    const isTauri = Boolean(window.AiyoriSettings && window.AiyoriSettings.isTauriDesktop && window.AiyoriSettings.isTauriDesktop());
    const invoke = isTauri && ((window.__TAURI__ && window.__TAURI__.core && window.__TAURI__.core.invoke)
      || (window.__TAURI_INTERNALS__ && window.__TAURI_INTERNALS__.invoke));
    const [ghInfo, tauriInfo] = await Promise.all([
      api('/api/update/check').catch(() => null),
      invoke ? invoke('check_app_update').catch(() => null) : Promise.resolve(null),
    ]);
    if (isTauri && tauriInfo && tauriInfo.available && tauriInfo.version) {
      return setState({
        available: true,
        version: tauriInfo.version,
        url: (ghInfo && ghInfo.url) || tauriInfo.url || FALLBACK_URL,
        notes: tauriInfo.body || (ghInfo && ghInfo.notes) || '',
        tauri: true,
      });
    }
    if (ghInfo && ghInfo.has_update && ghInfo.latest) {
      return setState({
        available: true,
        version: ghInfo.latest,
        url: ghInfo.url || FALLBACK_URL,
        notes: ghInfo.notes || '',
        tauri: false,
      });
    }
    return setState(null);
  }

  function openModal() {
    if (!state.available || !state.version) return;
    const prev = document.getElementById('upd-modal');
    if (prev) prev.remove();
    const dlg = h('dialog', { id: 'upd-modal', class: 'glass upd-modal', 'aria-labelledby': 'upd-modal-title' });
    const close = () => { try { if (dlg.open) dlg.close(); } catch { /* noop */ } dlg.remove(); };
    dlg.addEventListener('close', () => dlg.remove(), { once: true });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) close(); });

    const verLine = currentHubVersion
      ? T('upd.modal_versions', { cur: currentHubVersion, next: state.version })
      : `v${state.version}`;
    const notesText = state.notes
      ? state.notes.slice(0, 600)
      : T('upd.modal_default_notes');
    const progFill = h('div', { class: 'upd-progress-fill' });
    const progBar = h('div', { class: 'upd-progress', hidden: true }, progFill);
    const errBox = h('p', { class: 'upd-modal-err', role: 'alert', hidden: true });

    let primaryBtn;
    if (state.tauri) {
      primaryBtn = h('button', { class: 'btn primary', type: 'button', id: 'upd-modal-install', text: T('upd.modal_install') });
      primaryBtn.addEventListener('click', async () => {
        primaryBtn.disabled = true;
        primaryBtn.textContent = T('upd.downloading_init');
        progBar.hidden = false;
        errBox.hidden = true;
        const invoke = (window.__TAURI__ && window.__TAURI__.core && window.__TAURI__.core.invoke)
          || (window.__TAURI_INTERNALS__ && window.__TAURI_INTERNALS__.invoke);
        try {
          if (invoke) await invoke('install_app_update');
        } catch (err) {
          primaryBtn.disabled = false;
          primaryBtn.textContent = T('upd.retry');
          errBox.hidden = false;
          errBox.textContent = T('upd.error', { err: (err && err.message) || String(err) });
        }
      });
    } else {
      primaryBtn = h('a', {
        class: 'btn primary',
        id: 'upd-modal-release',
        href: state.url || FALLBACK_URL,
        target: '_blank',
        rel: 'noopener noreferrer',
        text: T('upd.modal_open_release'),
      });
    }

    put(dlg, h('div', { class: 'dlg upd-modal-body' },
      h('div', { class: 'upd-modal-head' },
        h('h3', { id: 'upd-modal-title', text: T('upd.modal_title', { v: state.version }) }),
        h('span', { class: 'pill pill-soft', text: verLine })),
      h('p', { class: 'muted upd-modal-notes', text: notesText }),
      progBar,
      errBox,
      h('div', { class: 'dlg-actions' },
        h('button', { class: 'btn ghost', type: 'button', text: T('common.close'), onclick: close }),
        primaryBtn)));
    document.body.appendChild(dlg);
    dlg.showModal();
  }

  return { check, setState, openModal, getState: () => ({ ...state }) };
})();
window.AiyoriUpdate = AiyoriUpdate;

// ---------- Modal "Novidades da versão" (What's New) ----------
const AiyoriWhatsNew = (() => {
  const LS_KEY = 'aiyori-hub-last-seen-version';
  const ITEM_KEYS = ['wn.item_1', 'wn.item_2', 'wn.item_3', 'wn.item_4', 'wn.item_5'];

  function readLocalSeen() {
    try { return String(localStorage.getItem(LS_KEY) || '').trim(); } catch { return ''; }
  }

  function writeLocalSeen(ver) {
    try { if (ver) localStorage.setItem(LS_KEY, ver); } catch { /* quota */ }
  }

  function shouldShow(cfg, currentVer) {
    const cur = String(currentVer || '').trim();
    if (!cur || !cfg || cfg.onboardingCompleted === false) return false;
    const seen = String((cfg.is_local ? cfg.last_seen_version : (readLocalSeen() || cfg.last_seen_version)) || '').trim();
    return Boolean(seen && seen !== cur);
  }

  async function persistSeen(ver) {
    const clean = String(ver || currentHubVersion || '').trim();
    if (!clean) return;
    writeLocalSeen(clean);
    if (window.AiyoriPrefs && window.AiyoriPrefs.isLocal()) {
      try {
        await api('/api/config', { method: 'POST', body: { last_seen_version: clean } });
        await window.AiyoriPrefs.load(true);
      } catch { /* fallback localStorage já gravado */ }
    }
  }

  function open(ver) {
    const displayVer = String(ver || currentHubVersion || '4.0.0').replace(/^v/i, '');
    const prev = document.getElementById('whats-new-modal');
    if (prev) prev.remove();
    const dlg = h('dialog', { id: 'whats-new-modal', class: 'glass whats-new-modal', 'aria-labelledby': 'wn-title' });
    const acknowledge = () => {
      persistSeen(displayVer).catch(() => {});
      try { if (dlg.open) dlg.close(); } catch { /* noop */ }
      dlg.remove();
    };
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); acknowledge(); });
    dlg.addEventListener('close', () => dlg.remove(), { once: true });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) acknowledge(); });

    const list = h('ul', { class: 'wn-list' }, ITEM_KEYS.map((k) => h('li', { text: T(k) })));
    put(dlg, h('div', { class: 'dlg wn-body' },
      h('div', { class: 'wn-head' },
        h('h3', { id: 'wn-title', text: T('wn.title') }),
        h('span', { class: 'pill pill-soft', text: `v${displayVer}` })),
      h('p', { class: 'muted', text: T('wn.sub') }),
      list,
      h('div', { class: 'dlg-actions' },
        h('button', { class: 'btn primary', type: 'button', id: 'wn-ack-btn', text: T('wn.ack'), onclick: acknowledge }))));
    document.body.appendChild(dlg);
    dlg.showModal();
  }

  async function checkOnStartup(ver) {
    const cur = String(ver || currentHubVersion || '').trim();
    if (!cur || !window.AiyoriPrefs) return false;
    const cfg = await window.AiyoriPrefs.load();
    if (!cfg || cfg.onboardingCompleted === false || document.getElementById('onboarding')) return false;
    const seen = String((cfg.is_local ? cfg.last_seen_version : (readLocalSeen() || cfg.last_seen_version)) || '').trim();
    if (seen && seen !== cur) {
      open(cur);
      return true;
    }
    if (!seen) await persistSeen(cur);
    return false;
  }

  return { open, checkOnStartup, shouldShow, persistSeen };
})();
window.AiyoriWhatsNew = AiyoriWhatsNew;

window.AiyoriHub = { LANGS, scan, refresh: route, api, h, put, toast, title, cover, go, setBackdrop, fadeImg, animateIn, viewScope, fmtTime, speak, hideAnimated, showAnimated, reducedMotion, hasLocalEpisode, openPlayer, openExternalUrl, createCarousel, svgIcon, speakSvgIcon, setRemoteActive, FILTER_ICONS, getVersion: () => currentHubVersion, setDiscoverLiveSearch: (fn) => { discoverLiveSearch = fn; } };


