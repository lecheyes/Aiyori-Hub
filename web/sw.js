/* Aiyori Hub — service worker do PWA offline (só em contexto seguro: HTTPS ou localhost).
 * App shell: rede primeiro (o Hub manda Cache-Control: no-cache) com cópia para usar sem rede.
 * Episódios salvos no aparelho: /api/files/{id}, /cues, /prepare e /stream saem do OPFS/Cache API.
 * Progresso e palavras salvas sem rede entram numa fila e vão para POST /api/offline/sync ao reconectar. */
'use strict';

const SW_VERSION = '1.0.0-r32';
const SHELL = `aiyori-shell-${SW_VERSION}`;
const API = `aiyori-api-${SW_VERSION}`;
const OFF = 'aiyori-offline-v1';   // fixo: guarda mídias salvas e /__offline/pending (nunca invalidar em upgrades de shell)
const OPFS_DIR = 'aiyori-offline';
const SNAPSHOT = /^\/api\/(config|status|vocab|library|continue|lists)$/;   // última resposta boa, para abrir sem rede
const GLOSSARY = /^\/api\/anime\/(\d+)\/glossary$/;
const FILE = /^\/api\/files\/([0-9a-f]{20})(\/[a-z/]*)?$/;
let saved = null;            // Set de ids salvos no aparelho
let queue = Promise.resolve();

const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const offline = () => json({ detail: 'offline', offline: true }, 503);
const locked = (fn) => { const p = queue.then(fn, fn); queue = p.catch(() => {}); return p; };

function timeoutFetch(req, ms) {
  const ctl = new AbortController();
  const onAbort = () => ctl.abort();
  if (req && req.signal) {
    if (req.signal.aborted) ctl.abort();
    else req.signal.addEventListener('abort', onAbort, { once: true });
  }
  const timer = setTimeout(() => ctl.abort(), ms);
  return fetch(req, { signal: ctl.signal }).finally(() => {
    clearTimeout(timer);
    if (req && req.signal) req.signal.removeEventListener('abort', onAbort);
  });
}

async function readJson(key, fallback) {
  const hit = await (await caches.open(OFF)).match(key);
  if (!hit) return fallback;
  try { return await hit.json(); } catch { return fallback; }
}
async function writeJson(key, value) {
  await (await caches.open(OFF)).put(key, json(value));
}
async function loadSaved() {
  const list = await readJson('/__offline/index', []);
  saved = new Set(list.map((i) => i.fid));
  return saved;
}

self.addEventListener('install', (e) => {
  e.waitUntil((async () => {
    const cache = await caches.open(SHELL);
    let urls = ['/', '/fonts/GoogleSans.ttf'];
    try {
      const html = await (await fetch('/', { cache: 'no-cache' })).text();
      urls = urls.concat([...html.matchAll(/(?:src|href)="(\/[^"#?]+)"/g)].map((m) => m[1]));
    } catch { /* sem rede na instalação: o cache enche conforme o uso */ }
    await Promise.allSettled([...new Set(urls)].map((u) => cache.add(new Request(u, { cache: 'no-cache' }))));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) if (k.startsWith('aiyori-') && ![SHELL, API, OFF].includes(k)) await caches.delete(k);
    await loadSaved();
    await self.clients.claim();
  })());
});

self.addEventListener('message', (e) => {
  const type = e.data && e.data.type;
  if (type === 'offline-index') e.waitUntil(loadSaved());
  else if (type === 'sync') e.waitUntil(syncNow());
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  const p = url.pathname;
  if (p.startsWith('/api/offline/') || p.startsWith('/api/mediastream/') || p.includes('/embedded-sub/')
      || /\.(m3u8|ts|m4s)$/i.test(p) || p.startsWith('/ws/') || p === '/pair' || p === '/sw.js') return;
  const m = FILE.exec(p);
  if (m) {
    const sub = m[2] || '';
    if (saved && !saved.has(m[1]) && sub === '/stream') return;     // vídeo comum: direto para a rede, sem intermediário
    if (req.method === 'GET' || sub === '/prepare') { e.respondWith(fileRoute(req, m[1], sub, p)); return; }
  }
  if (p.startsWith('/api/')) {
    if (req.method === 'GET') e.respondWith(apiGet(req, p));
    else if (p === '/api/progress' || p === '/api/vocab') e.respondWith(apiQueue(req, p));
    else e.respondWith(fetch(req).catch(offline));
    return;
  }
  if (req.method === 'GET') e.respondWith(shell(req));
});

// ---------- app shell ----------
async function shell(req) {
  const cache = await caches.open(SHELL);
  try {
    const res = await timeoutFetch(req, 5000);
    if (res.ok && res.type === 'basic' && !res.redirected) cache.put(req, res.clone());
    return res;
  } catch {
    const hit = await cache.match(req, { ignoreSearch: true })
      || (req.mode === 'navigate' ? await cache.match('/') : null);
    return hit || new Response('offline', { status: 503, headers: { 'Content-Type': 'text/plain' } });
  }
}

// ---------- API ----------
async function apiGet(req, path) {
  const snap = SNAPSHOT.test(path);
  const isCinemaApi = path.startsWith('/api/cinema/');
  try {
    const res = snap ? await timeoutFetch(req, 6000) : (isCinemaApi ? await timeoutFetch(req, 15000) : await fetch(req));
    if (snap && res.ok) (await caches.open(API)).put(path, res.clone());
    return res;
  } catch {
    if (snap) {
      const hit = await (await caches.open(API)).match(path);
      if (hit && path === '/api/vocab') {
        const data = await hit.json().catch(() => ({ items: [] }));
        const pending = await readJson('/__offline/pending', { vocab: [] });
        return json({ ...data, items: [...(pending.vocab || []), ...(data.items || [])] });
      }
      if (hit) return hit;
    }
    const g = GLOSSARY.exec(path);
    if (g) return json({ items: await offlineGlossary(Number(g[1])) });
    return offline();
  }
}

async function offlineGlossary(mediaId) {
  for (const item of await readJson('/__offline/index', [])) {
    if (item.media_id !== mediaId) continue;
    const meta = await readJson(`/__offline/meta/${item.fid}`, null);
    if (meta && meta.glossary) return meta.glossary;
  }
  return [];
}

async function apiQueue(req, path) {
  const body = await req.clone().json().catch(() => null);
  try {
    return await fetch(req);
  } catch {
    if (!body) return offline();
    await locked(async () => {
      const pending = await readJson('/__offline/pending', { progress: {}, vocab: [] });
      pending.progress = pending.progress || {};
      pending.vocab = pending.vocab || [];
      if (path === '/api/progress' && body.file_id) {
        pending.progress[body.file_id] = { file_id: body.file_id, position: Number(body.position) || 0,
          duration: Number(body.duration) || 0, updated_at: Date.now() / 1000 };
      } else if (path === '/api/vocab') {
        pending.vocab = [body, ...pending.vocab].slice(0, 1000);
      }
      await writeJson('/__offline/pending', pending);
    });
    return path === '/api/progress' ? json({ ok: true, offline: true }) : json({ ...body, id: `off-${Date.now()}`, offline: true });
  }
}

function syncNow() {
  return locked(async () => {
    const pending = await readJson('/__offline/pending', null);
    const progress = Object.values((pending && pending.progress) || {});
    const vocab = (pending && pending.vocab) || [];
    if (!progress.length && !vocab.length) return;
    let res;
    try {
      res = await fetch('/api/offline/sync', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ progress, vocab }) });
    } catch { return; }
    if (!res.ok) return;
    const out = await res.json().catch(() => ({}));
    await (await caches.open(OFF)).delete('/__offline/pending');
    const clients = await self.clients.matchAll({ type: 'window' });
    const n = (out.progress_applied || 0) + (out.vocab_saved || 0);
    for (const c of clients) c.postMessage({ type: 'synced', applied: n });
  });
}

// ---------- episódios salvos ----------
async function fileRoute(req, fid, sub, path) {
  const set = saved || await loadSaved();
  if (!set.has(fid)) return sub === '/stream' || req.method !== 'GET' ? fetch(req).catch(offline) : apiGet(req, path);
  const meta = await readJson(`/__offline/meta/${fid}`, null);
  if (!meta) return fetch(req).catch(offline);
  if (sub === '') {
    const info = JSON.parse(JSON.stringify(meta.info));
    const pending = await readJson('/__offline/pending', { progress: {} });
    const p = (pending.progress || {})[fid];
    if (p && info.file) Object.assign(info.file, { position: p.position, duration: p.duration });
    return json(info);
  }
  if (sub === '/cues') return json(meta.cues);
  if (sub === '/prepare' || sub === '/prepare/status') return json({ state: 'ready', percent: 100, mode: 'direct' });
  if (sub === '/stream') return streamLocal(req, fid);
  return fetch(req).catch(offline);
}

async function videoBlob(fid) {
  try {
    const root = await navigator.storage.getDirectory();
    const dir = await root.getDirectoryHandle(OPFS_DIR);
    return await (await dir.getFileHandle(`${fid}.mp4`)).getFile();
  } catch { /* sem OPFS: Cache API */ }
  const hit = await (await caches.open(OFF)).match(`/__offline/video/${fid}`);
  return hit ? hit.blob() : null;
}

async function streamLocal(req, fid) {
  const blob = await videoBlob(fid);
  if (!blob) return json({ detail: 'offline video missing' }, 404);
  const size = blob.size;
  const base = { 'Content-Type': 'video/mp4', 'Accept-Ranges': 'bytes' };
  const range = /bytes=(\d*)-(\d*)/.exec(req.headers.get('range') || '');
  if (!range) return new Response(blob, { status: 200, headers: { ...base, 'Content-Length': String(size) } });
  let start = range[1] ? Number(range[1]) : 0;
  let end = range[2] ? Number(range[2]) : size - 1;
  if (!range[1] && range[2]) { start = Math.max(0, size - Number(range[2])); end = size - 1; }
  end = Math.min(end, size - 1);
  if (start >= size || start > end) return new Response(null, { status: 416, headers: { 'Content-Range': `bytes */${size}` } });
  return new Response(blob.slice(start, end + 1), { status: 206, headers: { ...base,
    'Content-Range': `bytes ${start}-${end}/${size}`, 'Content-Length': String(end - start + 1) } });
}
