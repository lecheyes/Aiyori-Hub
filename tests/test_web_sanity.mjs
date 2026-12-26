/* Aiyori Hub — suíte de sanidade do frontend (zero dependências, Node nativo: node --test). */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const WEB_DIR = path.join(ROOT, 'web');
const LANG_DIR = path.join(WEB_DIR, 'lang');
const LANGS = ['pt-BR', 'en', 'es', 'ja'];

function makeStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
    dump: () => Object.fromEntries(store.entries()),
  };
}

function loadI18nEnv({ navLang = 'pt-BR', storedLang = null } = {}) {
  const ls = makeStorage(storedLang ? { 'aiyori-hub-lang': storedLang } : {});
  const ctx = {
    window: {},
    localStorage: ls,
    navigator: { language: navLang },
    document: {
      documentElement: { lang: '' },
      addEventListener: () => {},
      querySelectorAll: () => [],
      querySelector: () => null,
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(WEB_DIR, 'i18n.js'), 'utf8'), ctx, { filename: 'i18n.js' });
  for (const code of LANGS) {
    vm.runInContext(fs.readFileSync(path.join(LANG_DIR, `${code}.js`), 'utf8'), ctx, { filename: `${code}.js` });
  }
  return { ctx, ls };
}

function placeholders(str) {
  return [...String(str).matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
}

function loadLookEnv(initialStorage = {}) {
  const ls = makeStorage(initialStorage);
  const makeNode = (tag = 'div', attrs = {}, ...kids) => {
    const node = {
      tagName: String(tag).toUpperCase(),
      hidden: true,
      value: '',
      checked: false,
      textContent: '',
      children: kids.flat().filter(Boolean),
      classList: { contains: () => false, toggle: () => {} },
      style: { setProperty: () => {} },
      dataset: {},
      setAttribute: () => {},
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: () => {},
      contains: () => false,
      appendChild: (c) => { node.children.push(c); return c; },
      replaceChildren: (...cs) => { node.children = cs; },
    };
    if (attrs && typeof attrs === 'object') {
      for (const [k, v] of Object.entries(attrs)) {
        if (k === 'text') node.textContent = String(v);
        else node[k] = v;
      }
    }
    return node;
  };
  const elements = new Map();
  const getEl = (id) => {
    if (!elements.has(id)) elements.set(id, makeNode('div', { id }));
    return elements.get(id);
  };
  const ctx = {
    localStorage: ls,
    document: {
      getElementById: getEl,
      querySelector: () => null,
      addEventListener: () => {},
      activeElement: { blur: () => {} },
    },
    window: null,
    addEventListener: () => {},
    t: (k) => k,
    AiyoriI18n: { onChange: () => {} },
    AiyoriPrefs: { onChange: () => {}, get: () => ({ sub_gap: 8, sub_blur_aux: false }), set: () => {} },
    AiyoriHub: {
      h: (tag, attrs, ...kids) => makeNode(tag, attrs, ...kids),
      put: (parent, ...kids) => { parent.replaceChildren(...kids.flat().filter(Boolean)); },
      hideAnimated: () => {},
      showAnimated: () => {},
    },
    ResizeObserver: class { observe() {} },
    MutationObserver: class { observe() {} },
    requestAnimationFrame: (fn) => fn(),
    setTimeout,
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(WEB_DIR, 'look.js'), 'utf8'), ctx, { filename: 'look.js' });
  ctx.AiyoriLook.init();
  return { look: ctx.AiyoriLook, ls };
}

test('i18n: paridade exata de chaves e placeholders nos 4 idiomas', () => {
  const { ctx } = loadI18nEnv();
  const baseKeys = new Set(ctx.AiyoriI18n.keys('pt-BR'));
  assert.ok(baseKeys.size > 500, 'dicionário pt-BR deve conter as chaves da interface');

  const dicts = {};
  const capture = { window: { AiyoriI18n: { register: (c, d) => { dicts[c] = d; } } } };
  vm.createContext(capture);
  for (const code of LANGS) {
    vm.runInContext(fs.readFileSync(path.join(LANG_DIR, `${code}.js`), 'utf8'), capture, { filename: `${code}.js` });
  }

  for (const code of LANGS.slice(1)) {
    const curKeys = new Set(Object.keys(dicts[code]));
    const missing = [...baseKeys].filter((k) => !curKeys.has(k));
    const extra = [...curKeys].filter((k) => !baseKeys.has(k));
    assert.deepEqual(missing, [], `chaves faltando em ${code}: ${missing.slice(0, 10).join(', ')}`);
    assert.deepEqual(extra, [], `chaves extras em ${code}: ${extra.slice(0, 10).join(', ')}`);

    for (const k of baseKeys) {
      assert.deepEqual(
        placeholders(dicts[code][k]),
        placeholders(dicts['pt-BR'][k]),
        `placeholders divergentes em ${code}.${k}`,
      );
    }
  }
});

test('i18n: t() (interpolação, plural _one, fallbacks) e tErr()', () => {
  const { ctx } = loadI18nEnv({ storedLang: 'en' });
  ctx.AiyoriI18n.register('pt-BR', {
    'test.msg': 'Olá {name}',
    'test.count': '{n} itens',
    'test.count_one': '{n} item',
    'test.only_pt': 'Só PT',
    'addon_err.boom': 'Erro {n}',
  });
  ctx.AiyoriI18n.register('en', {
    'test.msg': 'Hello {name}',
    'test.count': '{n} items',
    'test.count_one': '{n} item',
    'addon_err.boom': 'Boom {n}',
  });

  assert.equal(ctx.t('test.msg', { name: 'Aiyori' }), 'Hello Aiyori');
  assert.equal(ctx.t('test.count', { n: 1 }), '1 item');
  assert.equal(ctx.t('test.count', { n: 3 }), '3 items');
  assert.equal(ctx.t('test.only_pt'), 'Só PT');
  assert.equal(ctx.t('test.nonexistent'), 'test.nonexistent');
  assert.equal(ctx.tErr('addon:boom:42'), 'Boom 42');
  assert.equal(ctx.tErr('mensagem livre'), 'mensagem livre');
});

function listJsFiles(dir, base = dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...listJsFiles(full, base));
    else if (entry.name.endsWith('.js')) out.push(path.relative(base, full).replace(/\\/g, '/'));
  }
  return out.sort();
}

test('segurança CSP/DOM e sintaxe JS: todos os arquivos em web/ (incl. subpastas) e HTML sem inline', () => {
  const jsFiles = listJsFiles(WEB_DIR);
  assert.ok(jsFiles.length >= 25, 'esperado conjunto completo de scripts em web/ e subpastas');
  assert.ok(jsFiles.some((f) => f.startsWith('modules/')), 'módulos em web/modules/ devem ser validados');
  assert.ok(jsFiles.some((f) => f.startsWith('lang/')), 'dicionários em web/lang/ devem ser validados');
  const badJs = /\b(innerHTML|outerHTML|eval\s*\(|new\s+Function\b|document\.write\s*\()/;
  for (const file of jsFiles) {
    const src = fs.readFileSync(path.join(WEB_DIR, file), 'utf8');
    new vm.Script(src, { filename: `web/${file}` });
    const match = badJs.exec(src);
    assert.equal(match, null, `padrão proibido "${match?.[0]}" em web/${file}`);
  }

  for (const htmlFile of ['index.html', 'pair.html']) {
    const html = fs.readFileSync(path.join(WEB_DIR, htmlFile), 'utf8');
    assert.equal(/<script(?![^>]*\bsrc=)[^>]*>/i.test(html), false, `<script> inline em web/${htmlFile}`);
    assert.equal(/\sstyle\s*=/i.test(html), false, `atributo style= em web/${htmlFile}`);
    assert.equal(/\son[a-z]+\s*=/i.test(html), false, `handler on*= em web/${htmlFile}`);
  }
});

test('look.js: sanitização de localStorage corrompido, clamp e isolamento de auxOffset por arquivo', () => {
  const { look, ls } = loadLookEnv({
    'aiyori-hub-look': '{json invalido',
  });
  assert.equal(look.offset(), 0);
  assert.equal(look.auxOffset(), 0);

  look.set('offset', 99);
  assert.equal(look.offset(), 5, 'offset deve ser limitado ao máximo (5s)');
  look.set('offset', -99);
  assert.equal(look.offset(), -5, 'offset deve ser limitado ao mínimo (-5s)');
  look.set('offset', 'nao-numero');
  assert.equal(look.offset(), 0, 'offset não numérico deve voltar ao padrão');

  look.bindFile('0123456789abcdef0123');
  look.set('auxOffset', 2.5);
  assert.equal(look.auxOffset(), 2.5);

  const mainSaved = JSON.parse(ls.getItem('aiyori-hub-look'));
  assert.equal('auxOffset' in mainSaved, false, 'auxOffset não deve ser gravado em aiyori-hub-look');
  const auxSaved = JSON.parse(ls.getItem('aiyori-hub-auxsync'));
  assert.equal(auxSaved['0123456789abcdef0123'], 2.5);

  look.bindFile('fedcba9876543210fedc');
  assert.equal(look.auxOffset(), 0, 'arquivo diferente começa com auxOffset 0');
  look.bindFile('0123456789abcdef0123');
  assert.equal(look.auxOffset(), 2.5, 'retornar ao arquivo restaura seu auxOffset');

  look.set('auxOffset', 0);
  assert.equal(JSON.parse(ls.getItem('aiyori-hub-auxsync'))['0123456789abcdef0123'], undefined);
});

test('sw.js: versionamento de SHELL/API, preservação de OFF e regexes SNAPSHOT/FILE', () => {
  const src = fs.readFileSync(path.join(WEB_DIR, 'sw.js'), 'utf8');
  assert.match(src, /const\s+SW_VERSION\s*=\s*'[^']+'/);
  assert.match(src, /const\s+SHELL\s*=\s*`aiyori-shell-\$\{SW_VERSION\}`/);
  assert.match(src, /const\s+API\s*=\s*`aiyori-api-\$\{SW_VERSION\}`/);
  assert.match(src, /const\s+OFF\s*=\s*'aiyori-offline-v1'/);
  assert.match(src, /!\[SHELL,\s*API,\s*OFF\]\.includes\(k\)/);

  const snapMatch = /const\s+SNAPSHOT\s*=\s*(\/[^;]+\/)/.exec(src);
  const fileMatch = /const\s+FILE\s*=\s*(\/[^;]+\/)/.exec(src);
  assert.ok(snapMatch && fileMatch, 'regexes SNAPSHOT e FILE devem existir');

  const SNAPSHOT = vm.runInNewContext(snapMatch[1]);
  const FILE = vm.runInNewContext(fileMatch[1]);
  assert.equal(SNAPSHOT.test('/api/vocab'), true);
  assert.equal(SNAPSHOT.test('/api/library'), true);
  assert.equal(SNAPSHOT.test('/api/offline/sync'), false);
  assert.equal(FILE.test('/api/files/0123456789abcdef0123/stream'), true);
  assert.equal(FILE.test('/api/files/invalido/stream'), false);
});

test('offline.js, release-picker.js e index.html: ciclo de vida e precache PWA', () => {
  const offlineSrc = fs.readFileSync(path.join(WEB_DIR, 'offline.js'), 'utf8');
  const rpSrc = fs.readFileSync(path.join(WEB_DIR, 'release-picker.js'), 'utf8');
  const html = fs.readFileSync(path.join(WEB_DIR, 'index.html'), 'utf8');
  const swSrc = fs.readFileSync(path.join(WEB_DIR, 'sw.js'), 'utf8');

  assert.match(offlineSrc, /const\s+BATCH_ACTIVE\s*=\s*\['queued',\s*'running'\]/);
  assert.match(offlineSrc, /BATCH_ACTIVE\.includes\(bv\.state\)/);
  assert.match(offlineSrc, /addEventListener\('hashchange',\s*close\)/);
  assert.match(offlineSrc, /removeEventListener\('hashchange',\s*close\)/);

  assert.match(rpSrc, /addEventListener\('hashchange',\s*close\)/);
  assert.match(rpSrc, /removeEventListener\('hashchange',\s*close\)/);

  assert.match(html, /<script\s+src="\/release-picker\.js"\s+defer><\/script>/);
  assert.match(swSrc, /const\s+OFF\s*=\s*'aiyori-offline-v1'/);
  assert.match(swSrc, /matchAll\(\/\(\?:src\|href\)=/);
});

test('módulos em web/modules/, precache SW r4 e botão de diagnóstico i18n', () => {
  const swSrc = fs.readFileSync(path.join(WEB_DIR, 'sw.js'), 'utf8');
  const html = fs.readFileSync(path.join(WEB_DIR, 'index.html'), 'utf8');
  const settingsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'settings-view.js'), 'utf8');

  assert.match(swSrc, /const\s+SW_VERSION\s*=\s*'1\.0\.0-r41'/);
  assert.match(swSrc, /const\s+OFF\s*=\s*'aiyori-offline-v1'/);

  const moduleFiles = listJsFiles(path.join(WEB_DIR, 'modules')).map((f) => `/modules/${f}`);
  assert.deepEqual(moduleFiles.sort(), [
    '/modules/catalog-views.js',
    '/modules/player-study.js',
    '/modules/player-subs.js',
    '/modules/plugins-view.js',
    '/modules/remote-view.js',
    '/modules/settings-view.js',
  ]);
  const cached = new Set([...html.matchAll(/(?:src|href)="(\/[^"#?]+)"/g)].map((m) => m[1]));
  for (const mod of moduleFiles) {
    assert.ok(html.includes(`<script src="${mod}" defer></script>`), `${mod} deve estar carregado em web/index.html`);
    assert.ok(cached.has(mod), `${mod} deve ser capturado pelo precache do sw.js`);
  }

  assert.match(settingsSrc, /\/api\/maintenance\/diagnostics/);
  assert.match(settingsSrc, /id:\s*'st-diagnostics-btn'/);
  assert.match(settingsSrc, /\/api\/ai\/local\/models/);
  assert.match(settingsSrc, /id:\s*'cfg-local-url'/);
  assert.match(settingsSrc, /id:\s*'cfg-local-detect'/);
  const studySrc = fs.readFileSync(path.join(WEB_DIR, 'study.js'), 'utf8');
  assert.match(studySrc, /\/glossary\/pack/);
  assert.match(studySrc, /id:\s*'gloss-pack-export'/);
  assert.match(studySrc, /id:\s*'gloss-pack-import'/);
  assert.match(studySrc, /id:\s*'gloss-pack-mode'/);
  const diagKeys = [
    'diag.title', 'diag.btn', 'diag.generating', 'diag.downloaded', 'diag.note',
    'set.provider_local', 'set.local_url', 'set.local_model', 'set.local_detect',
    'st.export_pack', 'st.import_pack', 'st.pack_merge', 'st.pack_replace', 'st.pack_imported',
  ];
  for (const code of LANGS) {
    const src = fs.readFileSync(path.join(LANG_DIR, `${code}.js`), 'utf8');
    for (const k of diagKeys) {
      assert.ok(src.includes(`"${k}":`), `chave ${k} faltando em web/lang/${code}.js`);
    }
  }
});

test('remote-view.js: rota #/remote, protocolo WS dinâmico, anti-elástico, Wake Lock e i18n', () => {
  const appSrc = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
  const remoteSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'remote-view.js'), 'utf8');
  const swSrc = fs.readFileSync(path.join(WEB_DIR, 'sw.js'), 'utf8');

  assert.match(appSrc, /page === 'remote' && window\.AiyoriRemote/);
  assert.match(remoteSrc, /location\.protocol === 'https:' \? 'wss:' : 'ws:'/);
  assert.match(remoteSrc, /\/ws\/remote\?role=controller/);
  assert.match(remoteSrc, /lastCommandSeq/);
  assert.match(remoteSrc, /wakeLock/);
  assert.match(remoteSrc, /requestAnimationFrame/);
  assert.match(remoteSrc, /cues_sync/);
  assert.match(remoteSrc, /subtitle_state/);
  assert.match(remoteSrc, /function cueAt\(/);
  assert.match(remoteSrc, /spoilerMode/);
  assert.match(remoteSrc, /revealSpoilerOnPause/);
  assert.match(remoteSrc, /aiyori-remote-sub-swap/);
  assert.match(remoteSrc, /aiyori-remote-spoiler-reveal-pause/);
  assert.match(remoteSrc, /'1080p'/);
  assert.match(remoteSrc, /cr_request/);
  assert.match(remoteSrc, /cr_response/);
  assert.match(remoteSrc, /open_episode/);
  assert.match(remoteSrc, /rm-pane-catalog/);
  assert.match(remoteSrc, /rm-tabs/);
  assert.match(remoteSrc, /ext_state/);
  assert.match(remoteSrc, /retranslate/);
  assert.match(remoteSrc, /clear_sub_cache/);
  assert.match(remoteSrc, /set_provider/);
  assert.match(remoteSrc, /select_track/);
  assert.match(remoteSrc, /rm-ext-drawer/);
  assert.match(remoteSrc, /rm-ext-alert/);
  assert.match(remoteSrc, /sync_srs/);
  assert.match(remoteSrc, /srsSync/);
  assert.match(remoteSrc, /provider_fallback/);
  assert.match(remoteSrc, /producerConnected/);
  assert.match(remoteSrc, /function markProducerOnline\(/);
  assert.match(remoteSrc, /stageFsBtn/);
  assert.match(remoteSrc, /rm-stream-actions/);
  assert.match(remoteSrc, /rm-stream-scroll/);
  assert.equal(/spoilerHintEl|spoilerOverride|rm-spoiler-hint/.test(remoteSrc), false, 'dica e override manual de spoiler devem estar removidos');
  assert.match(remoteSrc, /swapEmphasis/);
  assert.match(remoteSrc, /function seekPrevCue\(/);
  assert.match(remoteSrc, /function seekRepeatCue\(/);
  assert.match(remoteSrc, /function seekNextCue\(/);
  assert.match(remoteSrc, /\/api\/explain/);
  assert.match(remoteSrc, /\/api\/vocab/);
  assert.match(remoteSrc, /autoPauseOnLookup/);
  assert.match(remoteSrc, /pausedByStudy/);
  assert.match(remoteSrc, /shadowing/);
  assert.match(remoteSrc, /Intl\.Segmenter/);
  assert.match(remoteSrc, /speak\(/);
  assert.match(remoteSrc, /RTCPeerConnection/);
  assert.match(remoteSrc, /rtc_state/);
  assert.match(remoteSrc, /rtc_join/);
  assert.match(remoteSrc, /rtc_leave/);
  assert.match(remoteSrc, /rtc_offer/);
  assert.match(remoteSrc, /rtc_answer/);
  assert.match(remoteSrc, /rtc_ice/);
  assert.match(remoteSrc, /rtc_control/);
  assert.match(remoteSrc, /requestFullscreen/);
  assert.match(remoteSrc, /srcObject/);
  assert.match(remoteSrc, /id:\s*'rm-study-sheet'/);
  assert.match(remoteSrc, /rm-hud-top/);
  assert.match(remoteSrc, /hud-hidden/);
  assert.match(remoteSrc, /function revealHud\(/);
  assert.match(remoteSrc, /next_episode/);
  assert.match(remoteSrc, /hasNextEpisode/);
  assert.match(remoteSrc, /nextEpBtn\.disabled\s*=\s*!state\.hasNextEpisode/);
  assert.match(remoteSrc, /fsNextEpBtn\.disabled\s*=\s*!state\.hasNextEpisode/);
  assert.match(remoteSrc, /playoutDelayHint/);
  assert.match(remoteSrc, /is-fullscreen/);
  assert.match(remoteSrc, /aiyori-remote-video-offset/);
  assert.match(remoteSrc, /aiyori-remote-sub-size/);
  assert.match(remoteSrc, /aiyori-remote-fit/);
  assert.match(remoteSrc, /explainLineBtn/);
  assert.match(remoteSrc, /getStats/);
  assert.equal(/pc\.addTransceiver\(/.test(remoteSrc), false, 'não deve criar transceivers antes do setRemoteDescription(offer)');
  assert.match(swSrc, /p\.startsWith\('\/ws\/'\)/);

  const settingsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'settings-view.js'), 'utf8');
  assert.match(settingsSrc, /\/api\/remote\/status/);
  assert.match(settingsSrc, /href:\s*'#\/remote'/);
  assert.match(appSrc, /\/api\/remote\/status/);
  assert.match(appSrc, /setRemoteActive/);

  const cssSrc = fs.readFileSync(path.join(WEB_DIR, 'styles.css'), 'utf8');
  const rmIdx = cssSrc.indexOf('/* ---------- Controle Remoto Mobile (remote-view.js) ---------- */');
  assert.ok(rmIdx > 0, 'seção CSS do Controle Remoto deve existir');
  const rmCss = cssSrc.slice(rmIdx);
  assert.equal(/#[0-9a-fA-F]{3,8}\b|rgba?\((?!var\()|hsla?\(/.test(rmCss), false, 'bloco .rm-* não deve conter cores literais');
  assert.match(rmCss, /\.rm-stage\.is-video\.hud-hidden\s+\.rm-hud-top\s*\{[^}]*transform:\s*translateY\(-100%\)[^}]*pointer-events:\s*none/);
  assert.match(rmCss, /\.rm-stream-bar\s*\{[^}]*flex-wrap:\s*nowrap/);
  assert.match(rmCss, /\.rm-stream-actions\s*\{/);
  assert.match(rmCss, /\.rm-cat-search\s+input\.rm-cat-input\s*\{/);
  assert.equal(/\.rm-cat-grid\s*\{[^}]*repeat\(2/.test(rmCss), false, '.rm-cat-grid não deve usar 2 colunas em card estreito');
  assert.match(rmCss, /\.rm-fs-btn\s*\{[^}]*white-space:\s*nowrap/);
  assert.match(rmCss, /\.rm-fs-skip\s*\{[^}]*white-space:\s*nowrap/);
  assert.match(rmCss, /\.rm-fs-seek-row\s*\{[^}]*width:\s*100%/);
  assert.match(rmCss, /\.rm-stage\.is-video\[data-sub-size="lg"\]\s+\.rm-cue-main/);
  assert.equal(rmCss.includes('.rm-spoiler-hint'), false, '.rm-spoiler-hint deve estar removido');
  assert.match(rmCss, /width:\s*fit-content/);
  assert.match(rmCss, /\.rm-sub-overlay\.is-empty/);
  assert.match(rmCss, /@media\s*\(orientation:\s*landscape\)\s*and\s*\(max-height:\s*540px\)/);
  assert.match(rmCss, /#rm-study-sheet\s*\{[^}]*pointer-events:\s*auto/);

  const remoteKeys = [
    'nav.remote', 'rem.title', 'rem.skip_intro', 'rem.status_connected',
    'rem.notice_autoplay', 'rem.wake_on', 'rem.wake_off',
    'rem.sub_stage_aria', 'rem.sub_empty', 'rem.sub_swap', 'rem.sub_spoiler',
    'rem.cue_prev', 'rem.cue_repeat', 'rem.cue_next', 'rem.cue_nav_aria',
    'rem.auto_pause', 'rem.shadowing', 'rem.shadow_paused', 'rem.study_save',
    'rem.study_speak_word', 'rem.study_speak_line', 'rem.open_remote',
    'rem.session_active', 'rem.session_active_title', 'rem.session_idle',
    'rem.stream_live', 'rem.stream_watch', 'rem.stream_stop', 'rem.stream_connecting',
    'rem.stream_unmute', 'rem.stream_fullscreen', 'rem.stream_exit_fullscreen',
    'rem.stream_quality', 'rem.stream_pc_audio', 'rem.stream_pc_audio_on',
    'rem.stream_phone_vol', 'rem.stream_help_btn', 'rem.stream_black_hint',
    'rem.next_episode', 'rem.notice_next_ep_unavailable', 'rem.stream_reconnecting',
    'rem.stream_video_offset', 'rem.stream_fit_contain', 'rem.stream_fit_cover',
    'rem.sub_waiting_track', 'rem.sub_translating_stage', 'rem.sub_translating_progress',
    'rem.sub_ready_gap', 'rem.study_explain_line', 'rem.sub_size_aria',
    'rem.sub_size_sm', 'rem.sub_size_md', 'rem.sub_size_lg',
    'rem.sub_reveal_pause', 'rem.sub_reveal_pause_tip',
    'rem.tab_control', 'rem.tab_catalog',
    'rem.cat_continue', 'rem.cat_watchlist', 'rem.cat_search_ph', 'rem.cat_refresh', 'rem.cat_back',
    'rem.cat_explore', 'rem.cat_sort_popular', 'rem.cat_sort_new', 'rem.cat_sort_simulcast',
    'rem.cat_genre_all', 'rem.cat_genre', 'rem.cat_load_more', 'rem.cat_filters_aria',
    'rem.cat_loading', 'rem.cat_empty', 'rem.cat_search_hint', 'rem.cat_opening',
    'rem.cat_seasons', 'rem.cat_episodes', 'rem.cat_season_n', 'rem.cat_ep_n',
    'rem.cat_err_auth', 'rem.cat_err_offline', 'rem.cat_err_generic', 'rem.cat_err_timeout',
    'rem.ext_btn', 'rem.ext_title', 'rem.ext_provider', 'rem.ext_tracks', 'rem.ext_no_tracks',
    'rem.ext_configured', 'rem.ext_unconfigured',
    'rem.ext_retranslate', 'rem.ext_clear_cache', 'rem.ext_retranslating', 'rem.ext_cache_cleared',
    'rem.ext_keepalive_on', 'rem.ext_keepalive_off', 'rem.ext_cache_hit', 'rem.ext_cache_miss',
    'rem.ext_err_rate_limit', 'rem.ext_err_bad_key', 'rem.ext_err_no_key', 'rem.ext_err_network',
    'rem.ext_err_no_track', 'rem.ext_err_generic',
    'rem.ext_srs_label', 'rem.ext_srs_synced', 'rem.ext_srs_syncing', 'rem.ext_srs_idle',
    'rem.ext_srs_error', 'rem.ext_sync_srs', 'rem.ext_syncing_notice', 'rem.notice_provider_fallback',
    'rem.skip_intro_fallback', 'rem.cat_audio', 'rem.ext_audio', 'rem.ext_audio_none',
    'rem.ext_target_lang', 'rem.ext_switching_audio',
  ];
  for (const code of LANGS) {
    const src = fs.readFileSync(path.join(LANG_DIR, `${code}.js`), 'utf8');
    for (const k of remoteKeys) {
      assert.ok(src.includes(`"${k}":`), `chave ${k} faltando em web/lang/${code}.js`);
    }
    assert.equal(src.includes('"rem.sub_reveal_hint":'), false, `chave órfã rem.sub_reveal_hint em web/lang/${code}.js`);
  }

  assert.match(remoteSrc, /async function loadCatalogSection\(section\)\s*\{[\s\S]*?cat\.searchTimer[\s\S]*?cat\.detailSeq\s*\+=\s*1;/);
  assert.match(remoteSrc, /async function openSeriesDetail\(item\)\s*\{[\s\S]*?cat\.searchTimer[\s\S]*?const seq = \+\+cat\.detailSeq;/);

  // Explore / Browse: pill, filtros, Carregar mais com proteção de corrida e params limitados
  assert.match(remoteSrc, /onclick:\s*\(\)\s*=>\s*loadCatalogSection\('browse'\)/);
  assert.match(remoteSrc, /sendCrRequest\('categories',\s*\{\}\)/);
  assert.match(remoteSrc, /function browseParams\(start\)\s*\{\s*const params = \{ sort: cat\.browse\.sort, start, n: 24 \};/);
  assert.match(remoteSrc, /async function loadMoreBrowse\(\)\s*\{[\s\S]*?cat\.browse\.loadingMore[\s\S]*?const seq = cat\.listSeq;[\s\S]*?seq !== cat\.listSeq/);
  assert.match(remoteSrc, /class: 'rm-cat-more-btn'/);
  for (const sel of ['.rm-cat-filters', '.rm-cat-chip', '.rm-cat-genre-sel', '.rm-cat-more-btn']) {
    assert.ok(cssSrc.includes(sel), `CSS ${sel} ausente`);
  }
  const browseCss = cssSrc.slice(cssSrc.indexOf('/* Explore / Browse'), cssSrc.indexOf('/* ---------- Drawer Extens'));
  assert.doesNotMatch(browseCss, /#[0-9a-fA-F]{3,8}\b|\brgba?\(\s*\d/, 'Explore CSS deve usar apenas tokens');
});

function loadSettingsEnv() {
  const makeNode = (tag = 'div', attrs = {}, ...kids) => {
    const listeners = new Map();
    const node = {
      tagName: String(tag).toUpperCase(),
      hidden: false,
      disabled: false,
      textContent: '',
      className: '',
      id: '',
      href: '',
      target: '',
      rel: '',
      style: { width: '' },
      attrs: {},
      children: [],
      setAttribute(k, v) { node.attrs[k] = String(v); },
      getAttribute(k) { return node.attrs[k]; },
      removeAttribute(k) { delete node.attrs[k]; },
      addEventListener(ev, fn) { listeners.set(ev, [...(listeners.get(ev) || []), fn]); },
      async dispatch(ev) {
        for (const fn of (listeners.get(ev) || [])) await fn({ target: node });
      },
      replaceChildren(...cs) { node.children = cs.flat().filter(Boolean); },
      append(...cs) { node.children.push(...cs.flat().filter(Boolean)); },
    };
    if (attrs && typeof attrs === 'object') {
      for (const [k, v] of Object.entries(attrs)) {
        if (k === 'text') node.textContent = String(v);
        else if (k === 'class') node.className = String(v);
        else if (k === 'role' || k === 'aria-live' || k === 'aria-busy') node.attrs[k] = String(v);
        else node[k] = v;
      }
    }
    if (kids.length) node.children = kids.flat().filter(Boolean);
    return node;
  };
  const ctx = {
    window: null,
    document: { body: makeNode('body') },
    t: (k, params) => {
      let s = k;
      if (params) {
        for (const [pk, pv] of Object.entries(params)) s += `:${pk}=${pv}`;
      }
      return s;
    },
    h: (tag, attrs, ...kids) => makeNode(tag, attrs, ...kids),
    put: (parent, ...kids) => { parent.replaceChildren(...kids.flat().filter(Boolean)); },
    extLink: (href, text, cls) => makeNode('a', { href, text, class: cls, target: '_blank', rel: 'noopener noreferrer' }),
    api: async () => null,
    svgIcon: () => makeNode('svg'),
    setBackdrop: () => {},
    toast: () => {},
    URL,
    Set,
    Promise,
    Number,
    Math,
    String,
    Object,
    Boolean,
    setTimeout,
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(WEB_DIR, 'modules', 'settings-view.js'), 'utf8'), ctx, { filename: 'settings-view.js' });
  return { settings: ctx.AiyoriSettings, makeNode };
}

test('settings-view.js: Tauri updater automático, progresso, bloqueio de clique duplo, erro e fallback navegador/LAN', async () => {
  const { settings, makeNode } = loadSettingsEnv();

  // 1) Detecção estrita de Tauri + loopback
  const mockInvoke = async () => null;
  assert.equal(settings.isTauriDesktop({ location: { protocol: 'http:', hostname: '127.0.0.1' } }), false);
  assert.equal(settings.isTauriDesktop({ location: { protocol: 'http:', hostname: '127.0.0.1' }, __TAURI__: { core: { invoke: mockInvoke } } }), true);
  assert.equal(settings.isTauriDesktop({ location: { protocol: 'http:', hostname: 'localhost' }, __TAURI_INTERNALS__: { invoke: mockInvoke } }), true);
  assert.equal(settings.isTauriDesktop({ location: { protocol: 'tauri:', hostname: 'localhost' }, __TAURI_INTERNALS__: { invoke: mockInvoke } }), true);
  assert.equal(settings.isTauriDesktop({ location: { protocol: 'http:', hostname: '192.168.1.25' }, __TAURI__: { core: { invoke: mockInvoke } } }), false);

  // 2) Fallback em navegador / LAN (nunca chama invoke)
  let invokeCalled = false;
  const browserSlot = makeNode('div', { id: 'upd-slot' });
  await settings.mountUpdateControl(browserSlot, {
    win: {
      location: { protocol: 'http:', hostname: '192.168.1.25' },
      __TAURI__: { core: { invoke: async () => { invokeCalled = true; return null; } } },
    },
    fetchApi: async () => ({ available: true, latest: '2.1.0', url: 'https://github.com/lecheyes/Aiyori-Hub/releases/tag/v2.1.0' }),
  });
  assert.equal(invokeCalled, false);
  assert.equal(browserSlot.children.length, 1);
  assert.equal(browserSlot.children[0].tagName, 'A');
  assert.equal(browserSlot.children[0].className, 'upd-badge');
  assert.equal(browserSlot.children[0].href, 'https://github.com/lecheyes/Aiyori-Hub/releases/tag/v2.1.0');

  // 3) Tauri desktop: progresso, bloqueio de clique duplo e erro com link manual
  let progressHandler = null;
  let unlistenCalls = 0;
  let installCalls = 0;
  let rejectInstall = null;
  const tauriWin = {
    location: { protocol: 'http:', hostname: '127.0.0.1' },
    __TAURI__: {
      core: {
        invoke: async (cmd) => {
          if (cmd === 'check_app_update') {
            return {
              available: true,
              currentVersion: '2.0.1',
              version: '2.1.0',
              url: 'https://github.com/lecheyes/Aiyori-Hub/releases/latest',
            };
          }
          if (cmd === 'install_app_update') {
            installCalls += 1;
            return new Promise((_, reject) => { rejectInstall = reject; });
          }
          throw new Error(`unexpected cmd ${cmd}`);
        },
      },
      event: {
        listen: async (name, cb) => {
          assert.equal(name, 'aiyori-update-progress');
          progressHandler = cb;
          return async () => { unlistenCalls += 1; };
        },
      },
    },
  };
  const desktopSlot = makeNode('div', { id: 'upd-slot' });
  await settings.mountUpdateControl(desktopSlot, {
    win: tauriWin,
    fetchApi: async () => ({ available: true, latest: '2.1.0', url: 'https://github.com/lecheyes/Aiyori-Hub/releases/tag/v2.1.0' }),
  });
  const [btn, bar, errRow] = desktopSlot.children;
  assert.equal(btn.id, 'upd-auto-btn');
  assert.equal(btn.textContent, 'upd.action:v=2.1.0');
  assert.equal(bar.hidden, true);
  assert.equal(errRow.hidden, true);

  // Dispara clique e simula clique duplo enquanto está baixando
  const firstClick = btn.dispatch('click');
  await Promise.resolve();
  await btn.dispatch('click');
  assert.equal(installCalls, 1, 'clique duplo deve ser bloqueado');
  assert.equal(btn.disabled, true);
  assert.equal(bar.hidden, false);
  const barFill = bar.children[0];

  // Eventos de progresso
  progressHandler({ payload: { stage: 'downloading', percent: 42 } });
  assert.equal(btn.textContent, 'upd.downloading:p=42');
  assert.equal(barFill.style.width, '42%');

  progressHandler({ payload: { stage: 'verifying' } });
  assert.equal(btn.textContent, 'upd.verifying');
  assert.equal(barFill.style.width, '100%');

  progressHandler({ payload: { stage: 'installing' } });
  assert.equal(btn.textContent, 'upd.installing');
  assert.equal(barFill.style.width, '100%');

  // Falha de assinatura/rede -> reabilita botão e mostra link manual
  rejectInstall(new Error('signature mismatch'));
  await firstClick;
  assert.equal(unlistenCalls, 1);
  assert.equal(btn.disabled, false);
  assert.equal(btn.textContent, 'upd.action:v=2.1.0');
  assert.equal(bar.hidden, true);
  assert.equal(errRow.hidden, false);
  assert.match(errRow.children[0].textContent, /signature mismatch/);
  assert.equal(errRow.children[1].className, 'upd-manual-link');
  assert.equal(errRow.children[1].href, 'https://github.com/lecheyes/Aiyori-Hub/releases/tag/v2.1.0');

  // 4) Paridade dos 4 locales e CSS sem cores literais no bloco .upd-*
  const updKeys = [
    'upd.action', 'upd.downloading_init', 'upd.downloading',
    'upd.verifying', 'upd.installing', 'upd.error', 'upd.manual_link',
  ];
  for (const code of LANGS) {
    const langSrc = fs.readFileSync(path.join(LANG_DIR, `${code}.js`), 'utf8');
    for (const k of updKeys) {
      assert.ok(langSrc.includes(`"${k}":`), `chave ${k} faltando em web/lang/${code}.js`);
    }
  }
  const cssSrc = fs.readFileSync(path.join(WEB_DIR, 'styles.css'), 'utf8');
  const updStart = cssSrc.indexOf('.upd-slot {');
  const updEnd = cssSrc.indexOf('@media (max-width: 767px) { .local-add', updStart);
  assert.ok(updStart > 0 && updEnd > updStart, 'bloco CSS .upd-* deve existir');
  const updCss = cssSrc.slice(updStart, updEnd);
  assert.equal(/#[0-9a-fA-F]{3,8}\b|rgba?\((?!var\()|hsla?\(/.test(updCss), false, 'bloco .upd-* não deve conter cores literais');
});

test('aria2c 1-clique, alinhamento Remote Control e espaçamento CSS sem cores literais', () => {
  const downloadsSrc = fs.readFileSync(path.join(WEB_DIR, 'downloads.js'), 'utf8');
  assert.equal(downloadsSrc.includes('1_Instalar.bat'), false, 'downloads.js não deve citar 1_Instalar.bat');
  assert.equal(downloadsSrc.includes('instalar_aria2.py'), false, 'downloads.js não deve citar instalar_aria2.py');
  assert.ok(downloadsSrc.includes('/api/tools/aria2/install'), 'downloads.js deve chamar /api/tools/aria2/install');
  assert.ok(downloadsSrc.includes('/api/tools/aria2/status'), 'downloads.js deve consultar /api/tools/aria2/status');

  const requiredKeys = [
    'dl.aria_title', 'dl.aria_missing_desc', 'dl.aria_install', 'dl.aria_busy',
    'dl.aria_ready', 'dl.aria_installed', 'dl.aria_err', 'dl.aria_unsupported',
    'dl.aria_local_only', 'bk.exporting', 'bk.exported',
  ];
  for (const code of LANGS) {
    const src = fs.readFileSync(path.join(LANG_DIR, `${code}.js`), 'utf8');
    assert.equal(src.includes('1_Instalar.bat'), false, `${code}.js não deve citar 1_Instalar.bat`);
    assert.equal(src.includes('instalar_aria2.py'), false, `${code}.js não deve citar instalar_aria2.py`);
    assert.equal(src.includes('venv\\Scripts\\python.exe'), false, `${code}.js não deve citar venv\\Scripts\\python.exe`);
    for (const k of requiredKeys) {
      assert.ok(src.includes(`"${k}":`), `chave ${k} faltando em web/lang/${code}.js`);
    }
  }

  const cssSrc = fs.readFileSync(path.join(WEB_DIR, 'styles.css'), 'utf8');
  assert.ok(cssSrc.includes(':not(.nbadge):not(.rm-nav-dot)'), 'sidebar deve excluir .rm-nav-dot das regras de span oculto');
  assert.ok(cssSrc.includes('.sidebar .rm-nav-dot { position: absolute;'), 'sidebar recolhida deve posicionar .rm-nav-dot como absolute');
  assert.ok(cssSrc.includes('body.side-expanded .sidebar .rm-nav-dot { position: static; margin-left: auto; }'), 'sidebar expandida deve devolver .rm-nav-dot ao fluxo');
  assert.ok(cssSrc.includes('.set-pane .panel > * + * { margin-top: 12px; }'), 'ritmo vertical de .set-pane .panel deve valer globalmente');

  const toolStart = cssSrc.indexOf('.tool-install {');
  const toolEnd = cssSrc.indexOf('.unmatched {', toolStart);
  assert.ok(toolStart > 0 && toolEnd > toolStart, 'bloco CSS .tool-install/.tool-progress deve existir');
  const toolCss = cssSrc.slice(toolStart, toolEnd);
  assert.equal(/#[0-9a-fA-F]{3,8}\b|rgba?\((?!var\()|hsla?\(/.test(toolCss), false, 'bloco .tool-* não deve conter cores literais');

  const paneStart = cssSrc.indexOf('.set-pane .panel > * + *');
  const paneEnd = cssSrc.indexOf('.settings-save {', paneStart);
  assert.ok(paneStart > 0 && paneEnd > paneStart, 'bloco CSS .set-pane .panel deve existir');
  const paneCss = cssSrc.slice(paneStart, paneEnd);
  assert.equal(/#[0-9a-fA-F]{3,8}\b|rgba?\((?!var\()|hsla?\(/.test(paneCss), false, 'bloco .set-pane .panel não deve conter cores literais');

  const settingsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'settings-view.js'), 'utf8');
  assert.ok(settingsSrc.includes("T('bk.exporting')") && settingsSrc.includes("T('bk.exported')"), 'exportação de backup deve exibir estado e toast');
});

test('Cinema ↔ Animes: cancelamento por AbortSignal, limpeza de ciclo de vida e overlays seguros', () => {
  const appSrc = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
  const cinemaSrc = fs.readFileSync(path.join(WEB_DIR, 'cinema.js'), 'utf8');
  const moviesSrc = fs.readFileSync(path.join(WEB_DIR, 'movies.js'), 'utf8');
  const catSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'catalog-views.js'), 'utf8');
  const swSrc = fs.readFileSync(path.join(WEB_DIR, 'sw.js'), 'utf8');
  const cssSrc = fs.readFileSync(path.join(WEB_DIR, 'styles.css'), 'utf8');

  assert.match(appSrc, /if\s*\(opts\.signal\)\s*init\.signal\s*=\s*opts\.signal;/);
  assert.match(appSrc, /ab\.name\s*=\s*'AbortError'/);
  assert.match(appSrc, /if\s*\(\(e\s*&&\s*e\.name\s*===\s*'AbortError'\)\s*\|\|\s*seq\s*!==\s*routeSeq\)\s*return;/);
  assert.match(appSrc, /view\.className\s*=\s*'';/);
  assert.match(appSrc, /closeSearchAc\(\);/);
  assert.match(appSrc, /viewScope\.onAbort\(\(\)\s*=>\s*\{[\s\S]*?removeEventListener\('mousemove',\s*onMove\)[\s\S]*?removeEventListener\('mouseup',\s*onUp\)[\s\S]*?removeEventListener\('blur',\s*onUp\)/);

  assert.match(cinemaSrc, /H\(\)\.viewScope\.interval\(/);
  assert.match(cinemaSrc, /H\(\)\.viewScope\.onAbort\(stop\)/);
  assert.match(cinemaSrc, /\/api\/cinema\/home\?type=.*\{ signal \}/);
  assert.match(cinemaSrc, /\/api\/cinema\/search\?q=.*\{ signal \}/);
  assert.match(cinemaSrc, /\/api\/cinema\/meta\/.*\{ signal \}/);
  assert.match(cinemaSrc, /\/api\/cinema\/streams\/.*\{ signal \}/);
  assert.match(cinemaSrc, /\/api\/cinema\/discover\?.*\{ signal \}/);
  assert.match(cinemaSrc, /r\.duration\s*>\s*0\s*\?/);

  assert.match(moviesSrc, /Number\(item\.vote_average\s*\|\|\s*item\.rating\s*\|\|\s*0\)/);
  assert.match(moviesSrc, /viewDetail:\s*viewCinemaDetail/);
  assert.match(catSrc, /api\('\/api\/library',\s*\{\s*signal\s*\}\)/);
  assert.match(swSrc, /const\s+isCinemaApi\s*=\s*path\.startsWith\('\/api\/cinema\/'\)/);
  assert.match(swSrc, /timeoutFetch\(req,\s*15000\)/);

  assert.match(cssSrc, /\.hero-fade\s*\{[^}]*pointer-events:\s*none;/);
  assert.match(cssSrc, /\.media-hero-fade\s*\{[^}]*pointer-events:\s*none;/);
});

test('Autocomplete de busca: spellcheck=false, AbortController, teclado, tokens CSS e 4 locales', () => {
  const html = fs.readFileSync(path.join(WEB_DIR, 'index.html'), 'utf8');
  const appSrc = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
  const cinemaSrc = fs.readFileSync(path.join(WEB_DIR, 'cinema.js'), 'utf8');
  const cssSrc = fs.readFileSync(path.join(WEB_DIR, 'styles.css'), 'utf8');

  assert.match(html, /id="search-input"[^>]*autocomplete="off"/);
  assert.match(html, /id="search-input"[^>]*spellcheck="false"/);
  assert.match(html, /id="search-input"[^>]*role="combobox"/);
  assert.match(html, /id="search-input"[^>]*aria-controls="search-ac"/);
  assert.match(html, /id="search-ac"[^>]*role="listbox"/);
  assert.equal(/class:\s*'cinema-search'/.test(cinemaSrc), false, 'cinema.js não deve duplicar barra de busca no toolbar');
  assert.match(cinemaSrc, /document\.getElementById\('search-input'\)/);
  assert.match(cinemaSrc, /class:\s*'cinema-select-wrap'/);
  assert.match(cssSrc, /\.set-tabs-wrap\s*\{[^}]*padding-bottom:\s*84px;/);
  const selStart = cssSrc.indexOf('.cinema-select-wrap {');
  const selEnd = cssSrc.indexOf('html[data-app-mode="cinema"] .cinema-pills {', selStart);
  assert.ok(selStart > 0 && selEnd > selStart, 'bloco CSS .cinema-select-wrap deve existir');
  const selCss = cssSrc.slice(selStart, selEnd);
  assert.equal(/#[0-9a-fA-F]{3,8}\b|rgba?\((?!var\()|hsla?\(/.test(selCss), false, 'bloco .cinema-select-wrap não deve conter cores literais');

  assert.match(appSrc, /acSelectedAt\s*=\s*performance\.now\(\)/);
  assert.match(appSrc, /performance\.now\(\)\s*-\s*acSelectedAt\s*<\s*400/);
  assert.match(appSrc, /searchIn\.addEventListener\('focus',[\s\S]*?if\s*\(!searchAc\s*\|\|\s*!searchAc\.hidden\)\s*return;/);
  assert.match(appSrc, /function\s+scheduleSearchAc\(/);
  assert.match(appSrc, /function\s+fetchSearchSuggestions\(/);
  assert.match(appSrc, /new\s+AbortController\(\)/);
  assert.match(appSrc, /,\s*280\);/);
  assert.match(appSrc, /currentSearchMode\(\)\s*!==\s*mode/);
  for (const key of ['ArrowDown', 'ArrowUp', 'Enter', 'Escape']) {
    assert.ok(appSrc.includes(`'${key}'`), `autocomplete deve tratar tecla ${key}`);
  }
  assert.equal(/\.innerHTML\b/.test(appSrc), false, 'app.js não deve usar innerHTML');

  const acStart = cssSrc.indexOf('.search-ac {');
  const acEnd = cssSrc.indexOf('main { margin-left:', acStart);
  assert.ok(acStart > 0 && acEnd > acStart, 'bloco CSS .search-ac deve existir');
  const acCss = cssSrc.slice(acStart, acEnd);
  assert.equal(/#[0-9a-fA-F]{3,8}\b|rgba?\((?!var\()|hsla?\(/.test(acCss), false, 'bloco .search-ac não deve conter cores literais');

  const searchKeys = ['search.suggestions_aria', 'search.loading', 'search.no_suggestions'];
  for (const code of LANGS) {
    const langSrc = fs.readFileSync(path.join(LANG_DIR, `${code}.js`), 'utf8');
    for (const k of searchKeys) {
      assert.ok(langSrc.includes(`"${k}":`), `chave ${k} faltando em web/lang/${code}.js`);
    }
  }
});

test('Tauri splash: usa logo oficial offline (logo.png) em vez do triângulo SVG genérico', () => {
  const splashDir = path.join(WEB_DIR, '..', 'src-tauri', 'splash');
  const splashHtml = fs.readFileSync(path.join(splashDir, 'index.html'), 'utf8');
  const splashLogo = path.join(splashDir, 'logo.png');
  const webLogo = path.join(WEB_DIR, 'logo.png');

  assert.match(splashHtml, /<img\s+class="emblem"\s+src="logo\.png"/);
  assert.equal(splashHtml.includes('M32 16 L48 44 L16 44 Z'), false, 'splash não deve conter triângulo SVG genérico');
  assert.equal(fs.existsSync(splashLogo), true, 'src-tauri/splash/logo.png deve existir');
  assert.equal(fs.readFileSync(splashLogo).equals(fs.readFileSync(webLogo)), true, 'splash/logo.png deve ser idêntico a web/logo.png');
});

test('desktop shell: delegação de links externos, contextmenu, atalhos de browser e drag-and-drop no Tauri', () => {
  const appSrc = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
  const swSrc = fs.readFileSync(path.join(WEB_DIR, 'sw.js'), 'utf8');

  assert.match(swSrc, /const\s+SW_VERSION\s*=\s*'1\.0\.0-r41'/);
  assert.match(appSrc, /function\s+isTauriDesktop\(/);
  assert.match(appSrc, /function\s+isExternalHttpUrl\(/);
  assert.match(appSrc, /function\s+openExternalUrl\(/);
  assert.match(appSrc, /invoke\('open_external_url',\s*\{\s*url:\s*parsed\.href\s*\}\)/);
  assert.match(appSrc, /function\s+isEditableContextTarget\(/);
  assert.match(appSrc, /addEventListener\('auxclick'/);
  assert.match(appSrc, /addEventListener\('contextmenu'/);
  assert.match(appSrc, /k === 's' \|\| k === 'p' \|\| k === 'u' \|\| k === 'j' \|\| k === 'h'/);
  assert.match(appSrc, /addEventListener\('dragover',\s*blockDrop\)/);
  assert.match(appSrc, /addEventListener\('drop',\s*blockDrop\)/);
  assert.match(appSrc, /if\s*\(extra\.external\)\s*openExternalUrl\(extra\.external\);/);
  assert.match(appSrc, /initDesktopShell\(\);/);
  assert.match(appSrc, /openExternalUrl,\s*createCarousel/);
});

test('remote subtitle overlay: não renderiza rem.sub_ready_gap nem pílula vazia entre falas', () => {
  const remoteSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'remote-view.js'), 'utf8');
  const cssSrc = fs.readFileSync(path.join(WEB_DIR, 'styles.css'), 'utf8');

  assert.equal(remoteSrc.includes('sub_ready_gap'), false, 'remote-view.js não deve renderizar rem.sub_ready_gap');
  assert.match(remoteSrc, /class:\s*'rm-sub-overlay is-empty'/);
  assert.match(remoteSrc, /if\s*\(!cue\s*\|\|\s*\(!orig\s*&&\s*!tr\)\)\s*\{[\s\S]*?stageEmptyEl\.textContent\s*=\s*'';[\s\S]*?stageEmptyEl\.hidden\s*=\s*true;[\s\S]*?subOverlayEl\.classList\.add\('is-empty'\);/);
  assert.match(cssSrc, /\.rm-stage\.is-video\s+\.rm-sub-overlay\.is-empty\s*\{[^}]*opacity:\s*0;[^}]*visibility:\s*hidden;[^}]*pointer-events:\s*none;/);
});

test('Fase 2 v3.0: Skip OP/ED/Recap, selos Filler/Recap, paridade i18n e SW r27', () => {
  const swSrc = fs.readFileSync(path.join(WEB_DIR, 'sw.js'), 'utf8');
  const appSrc = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
  const playerSrc = fs.readFileSync(path.join(WEB_DIR, 'player.js'), 'utf8');
  const barSrc = fs.readFileSync(path.join(WEB_DIR, 'playerbar.js'), 'utf8');
  const shortcutsSrc = fs.readFileSync(path.join(WEB_DIR, 'shortcuts.js'), 'utf8');
  const settingsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'settings-view.js'), 'utf8');
  const stylesSrc = fs.readFileSync(path.join(WEB_DIR, 'styles.css'), 'utf8');
  const playerCssSrc = fs.readFileSync(path.join(WEB_DIR, 'player.css'), 'utf8');

  assert.match(swSrc, /const\s+SW_VERSION\s*=\s*'1\.0\.0-r41'/);

  // Chaves i18n nos 4 locales (sem emojis).
  const requiredKeys = [
    'bar.recap',
    'bar.preview',
    'p.skip_recap',
    'p.skip_preview',
    'ep.flag_filler',
    'ep.flag_recap',
    'set.auto_skip',
    'set.auto_skip_d',
    'sc.act_skip_segment',
  ];
  const emojiRe = /\p{Extended_Pictographic}/u;
  for (const loc of ['pt-BR', 'en', 'es', 'ja']) {
    const src = fs.readFileSync(path.join(WEB_DIR, 'lang', `${loc}.js`), 'utf8');
    for (const k of requiredKeys) {
      const m = src.match(new RegExp(`"${k.replace(/\./g, '\\.')}":\\s*"([^"]+)"`));
      assert.ok(m, `Chave ${k} ausente em ${loc}.js`);
      assert.equal(emojiRe.test(m[1]), false, `Emoji proibido em ${loc}.js -> ${k}`);
    }
  }

  // Isolamento Anime vs Cinema para flags de filler/recap.
  assert.match(appSrc, /dataset\.appMode\s*!==\s*'cinema'[\s\S]{0,120}\/api\/anime\/\$\{m\.id\}\/episode-flags/);
  assert.equal(appSrc.includes('innerHTML'), false, 'app.js não deve usar innerHTML');

  // CSS usando apenas tokens ui-polish (sem hex/rgb literal nas regras de flag/skip).
  const fillerRule = stylesSrc.match(/\.ep-flag-filler\s*\{[^}]+\}/);
  const recapRule = stylesSrc.match(/\.ep-flag-recap\s*\{[^}]+\}/);
  assert.ok(fillerRule && recapRule, 'Regras .ep-flag-filler e .ep-flag-recap devem existir');
  assert.equal(/#[0-9a-f]{3,8}/i.test(fillerRule[0] + recapRule[0]), false);
  assert.equal(/rgba?\(\s*\d/.test(fillerRule[0] + recapRule[0]), false);
  assert.match(playerCssSrc, /\.pl-seg\.recap,\s*\.pl-seg\.preview\s*\{/);

  // Player skip-times + barra + atalho Shift+S + toggle em Configurações.
  assert.match(playerSrc, /\/api\/episodes\/\$\{fileId\}\/skip-times/);
  assert.match(playerSrc, /skip_segment:/);
  assert.match(barSrc, /bar\.recap/);
  assert.match(barSrc, /bar\.preview/);
  assert.match(shortcutsSrc, /skip_segment:\s*'Shift\+S'/);
  assert.match(settingsSrc, /id:\s*'cfg-auto-skip'/);
  assert.match(settingsSrc, /skip_mode:\s*autoSkip\.checked\s*\?\s*'auto'\s*:\s*'button'/);
});

test('Fase 3 v3.0: AniList OAuth Sync, isolamento Cinema, i18n sem emojis e SW r28', () => {
  const swSrc = fs.readFileSync(path.join(WEB_DIR, 'sw.js'), 'utf8');
  const settingsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'settings-view.js'), 'utf8');
  const appSrc = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
  const playerSrc = fs.readFileSync(path.join(WEB_DIR, 'player.js'), 'utf8');
  const listsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'catalog-views.js'), 'utf8');
  const stylesSrc = fs.readFileSync(path.join(WEB_DIR, 'styles.css'), 'utf8');

  assert.match(swSrc, /const\s+SW_VERSION\s*=\s*'1\.0\.0-r41'/);
  assert.match(settingsSrc, /id:\s*'anilist-sync-panel'/);
  assert.match(settingsSrc, /\/api\/anilist\/connect/);
  assert.match(settingsSrc, /\/api\/anilist\/disconnect/);
  assert.match(settingsSrc, /\/api\/anilist\/sync/);
  assert.match(settingsSrc, /openExternalUrl/);
  assert.equal(/client_secret\s*[:=]\s*['"][^'"]+['"]/i.test(settingsSrc + appSrc + playerSrc + listsSrc), false);
  assert.equal(settingsSrc.includes('innerHTML'), false);
  assert.equal(listsSrc.includes('innerHTML'), false);
  assert.equal(playerSrc.includes('innerHTML'), false);
  assert.match(playerSrc, /done\s*>=\s*0\.85/);
  assert.match(playerSrc, /anilistNotified/);
  assert.match(appSrc, /loadAnilistBar/);
  assert.match(appSrc, /dataset\.appMode\s*!==\s*'cinema'/);
  assert.match(listsSrc, /\/api\/anilist\/list/);

  const anilistCss = stylesSrc.slice(stylesSrc.indexOf('/* AniList OAuth Sync'));
  assert.ok(anilistCss.length > 50, 'bloco CSS AniList OAuth Sync deve existir');
  assert.equal(/#[0-9a-f]{3,8}/i.test(anilistCss), false, 'CSS AniList não deve conter hex literal');
  assert.equal(/rgba?\(\s*\d/.test(anilistCss), false, 'CSS AniList não deve conter rgb/rgba literal');

  const alKeys = [
    'al.title', 'al.client_id', 'al.open_auth', 'al.token_label', 'al.connect',
    'al.connected_as', 'al.auto_sync', 'al.allow_downgrade', 'al.sync_now',
    'al.disconnect', 'al.token_expired', 'al.toast_synced', 'al.toast_queued',
    'al.status_CURRENT', 'al.status_PLANNING', 'al.status_COMPLETED',
    'al.status_PAUSED', 'al.status_DROPPED', 'al.status_REPEATING',
    'al.pending_badge', 'al.save', 'al.saved',
  ];
  const emojiRe = /\p{Extended_Pictographic}/u;
  for (const loc of ['pt-BR', 'en', 'es', 'ja']) {
    const src = fs.readFileSync(path.join(WEB_DIR, 'lang', `${loc}.js`), 'utf8');
    for (const k of alKeys) {
      const m = src.match(new RegExp(`"${k.replace(/\./g, '\\.')}":\\s*"([^"]+)"`));
      assert.ok(m, `Chave ${k} ausente em ${loc}.js`);
      assert.equal(emojiRe.test(m[1]), false, `Emoji proibido em ${loc}.js -> ${k}`);
    }
  }
});

test('Fase 4 v3.0: Mediastream FFmpeg/HLS, legendas separadas, i18n sem emojis e SW r29', () => {
  const swSrc = fs.readFileSync(path.join(WEB_DIR, 'sw.js'), 'utf8');
  const playerSrc = fs.readFileSync(path.join(WEB_DIR, 'player.js'), 'utf8');
  const subsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'player-subs.js'), 'utf8');
  const menuSrc = fs.readFileSync(path.join(WEB_DIR, 'player-menu.js'), 'utf8');
  const settingsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'settings-view.js'), 'utf8');
  const playerCss = fs.readFileSync(path.join(WEB_DIR, 'player.css'), 'utf8');

  assert.match(swSrc, /const\s+SW_VERSION\s*=\s*'1\.0\.0-r41'/);
  assert.match(swSrc, /p\.startsWith\('\/api\/mediastream\/'\)/);
  assert.match(swSrc, /\\\.?\(m3u8\|ts\|m4s\)|\\.\(m3u8\|ts\|m4s\)/);

  assert.equal(playerSrc.includes('innerHTML'), false);
  assert.equal(subsSrc.includes('innerHTML'), false);
  assert.equal(menuSrc.includes('innerHTML'), false);
  assert.equal(settingsSrc.includes('innerHTML'), false);

  assert.match(playerSrc, /\/api\/episodes\/\$\{fileId\}\/stream-info/);
  assert.match(playerSrc, /\/api\/mediastream\/start/);
  assert.match(playerSrc, /setStreamBadge/);
  assert.match(menuSrc, /videoMode/);
  assert.match(menuSrc, /videoQuality/);
  assert.match(settingsSrc, /id:\s*'mediastream-panel'/);
  assert.match(settingsSrc, /\/api\/mediastream\/cleanup/);

  const badgeRule = playerCss.match(/\.pl-stream-badge\s*\{[^}]+\}/);
  assert.ok(badgeRule, '.pl-stream-badge deve existir em player.css');
  assert.equal(/#[0-9a-f]{3,8}/i.test(badgeRule[0]), false);
  assert.equal(/rgba?\(\s*\d/.test(badgeRule[0]), false);

  const msKeys = [
    'menu.video_mode', 'menu.video_quality', 'menu.vm_auto', 'menu.vm_direct', 'menu.vm_hls', 'menu.vq_source',
    'ms.title', 'ms.ok', 'ms.missing', 'ms.status_line', 'ms.usage_line',
    'ms.lan_quality', 'ms.lan_quality_d', 'ms.clear_btn', 'ms.cleared',
    'ms.local_only', 'ms.starting', 'ms.badge_direct', 'ms.badge_remux', 'ms.badge_transcode',
  ];
  const emojiRe = /\p{Extended_Pictographic}/u;
  for (const loc of ['pt-BR', 'en', 'es', 'ja']) {
    const src = fs.readFileSync(path.join(WEB_DIR, 'lang', `${loc}.js`), 'utf8');
    for (const k of msKeys) {
      const m = src.match(new RegExp(`"${k.replace(/\./g, '\\.')}":\\s*"([^"]+)"`));
      assert.ok(m, `Chave ${k} ausente em ${loc}.js`);
      assert.equal(emojiRe.test(m[1]), false, `Emoji proibido em ${loc}.js -> ${k}`);
    }
  }
});

test('Fase 5 v3.0: Aba unificada Plugins, escopo Cinema/Animes, tokens CSS, i18n e SW r30', () => {
  const swSrc = fs.readFileSync(path.join(WEB_DIR, 'sw.js'), 'utf8');
  const html = fs.readFileSync(path.join(WEB_DIR, 'index.html'), 'utf8');
  const appSrc = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
  const moviesSrc = fs.readFileSync(path.join(WEB_DIR, 'movies.js'), 'utf8');
  const pluginsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'plugins-view.js'), 'utf8');
  const settingsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'settings-view.js'), 'utf8');
  const cinSetSrc = fs.readFileSync(path.join(WEB_DIR, 'cinema-settings.js'), 'utf8');
  const stylesSrc = fs.readFileSync(path.join(WEB_DIR, 'styles.css'), 'utf8');

  assert.match(swSrc, /const\s+SW_VERSION\s*=\s*'1\.0\.0-r41'/);
  assert.ok(html.includes('<script src="/modules/plugins-view.js" defer></script>'));
  assert.ok(html.includes('href="#/plugins"'));
  assert.ok(html.includes('href="#/movies/plugins"'));

  assert.match(appSrc, /page === 'plugins' && window\.AiyoriPlugins/);
  assert.match(moviesSrc, /arg1 === 'plugins' && window\.AiyoriPlugins/);
  assert.match(settingsSrc, /id:\s*'set-plugins-panel'/);
  assert.match(settingsSrc, /href:\s*'#\/plugins'/);
  assert.match(cinSetSrc, /href:\s*'#\/movies\/plugins'/);

  assert.equal(/innerHTML|outerHTML|\beval\s*\(|new\s+Function/.test(pluginsSrc), false);
  assert.match(pluginsSrc, /\/api\/plugins\/install/);
  assert.match(pluginsSrc, /\/api\/plugins\/registries/);
  assert.match(pluginsSrc, /\/api\/plugins\/registries\/refresh/);
  assert.match(pluginsSrc, /\/toggle/);
  assert.match(pluginsSrc, /\/health/);
  assert.match(pluginsSrc, /\/update/);

  const plgCssIdx = stylesSrc.indexOf('/* ---------- Plugins unificados');
  assert.ok(plgCssIdx > 0, 'bloco CSS .plg-* deve existir');
  const plgCss = stylesSrc.slice(plgCssIdx);
  assert.equal(/#[0-9a-fA-F]{3,8}\b|\brgba?\(\s*\d|\bhsla?\(/.test(plgCss), false, 'CSS .plg-* deve usar apenas tokens ui-polish');

  const plgKeys = [
    'nav.plugins', 'plg.title', 'plg.desc', 'plg.tab_catalog', 'plg.tab_installed',
    'plg.scope_anime', 'plg.scope_cinema', 'plg.scope_both', 'plg.scope_all',
    'plg.install', 'plg.installed', 'plg.update', 'plg.remove', 'plg.test_conn',
    'plg.install_url', 'plg.import_json', 'plg.manage_registries',
    'plg.settings_title', 'plg.settings_cta', 'plg.local_only',
  ];
  const emojiRe = /\p{Extended_Pictographic}/u;
  for (const loc of LANGS) {
    const src = fs.readFileSync(path.join(LANG_DIR, `${loc}.js`), 'utf8');
    for (const k of plgKeys) {
      const m = src.match(new RegExp(`"${k.replace(/\./g, '\\.')}":\\s*"([^"]+)"`));
      assert.ok(m, `Chave ${k} ausente em ${loc}.js`);
      assert.equal(emojiRe.test(m[1]), false, `Emoji proibido em ${loc}.js -> ${k}`);
    }
  }
});

test('v3.1: update indicator, Whats New, unified plugins, legacy redirects and zero PT leaks in en.js', () => {
  const html = fs.readFileSync(path.join(WEB_DIR, 'index.html'), 'utf8');
  const appSrc = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
  const moviesSrc = fs.readFileSync(path.join(WEB_DIR, 'movies.js'), 'utf8');
  const cinemaSrc = fs.readFileSync(path.join(WEB_DIR, 'cinema.js'), 'utf8');
  const cinSetSrc = fs.readFileSync(path.join(WEB_DIR, 'cinema-settings.js'), 'utf8');
  const settingsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'settings-view.js'), 'utf8');
  const pluginsSrc = fs.readFileSync(path.join(WEB_DIR, 'modules', 'plugins-view.js'), 'utf8');

  // 1) Indicador de update no header + modal Novidades da versão (last_seen_version)
  assert.ok(html.includes('id="header-upd-btn"'));
  assert.ok(html.includes('id="header-upd-btn-mob"'));
  assert.match(appSrc, /window\.AiyoriUpdate\s*=\s*AiyoriUpdate/);
  assert.match(appSrc, /window\.AiyoriWhatsNew\s*=\s*AiyoriWhatsNew/);
  assert.match(appSrc, /last_seen_version/);
  assert.match(settingsSrc, /id:\s*'set-whats-new'/);
  assert.equal(settingsSrc.includes("id: 'whats-new-btn'"), false, 'Settings não deve duplicar What\'s New no rodapé do card Dados');
  assert.match(cinSetSrc, /id:\s*'cin-whats-new'/);

  // 2) Remoção de ícones/abas legadas e redirecionamento de rotas legadas
  assert.equal(html.includes('href="#/providers"'), false, 'sidebar/more-sheet não deve ter link #/providers');
  assert.equal(html.includes('href="#/movies/addons"'), false, 'sidebar/more-sheet não deve ter link #/movies/addons');
  assert.equal(cinemaSrc.includes('href: \'#/movies/addons\''), false, 'Home/Detalhe do Cinema não deve apontar para #/movies/addons');
  assert.equal(cinSetSrc.includes("['addons', 'cset.tab.addons'"), false, 'Cinema settings não deve ter aba duplicada Addons & Catalog');
  assert.equal(settingsSrc.includes('set-open-providers'), false, 'Settings não deve ter botão legado Provedores');
  assert.match(appSrc, /if\s*\(page === 'providers'\)/);
  assert.match(moviesSrc, /if\s*\(arg1 === 'addons'\)/);

  // 3) Templates .example exigem configuração (nunca instalam 1-clique) + ações avançadas
  assert.match(pluginsSrc, /isTemplateItem/);
  assert.match(pluginsSrc, /openTemplateConfigDialog/);
  assert.match(pluginsSrc, /openEditJsonDialog/);
  assert.match(pluginsSrc, /openTestSearchDialog/);
  assert.match(pluginsSrc, /\/reorder/);
  assert.match(pluginsSrc, /\/test-search/);
  assert.match(pluginsSrc, /\\\.example/);

  // 4) Paridade de chaves v3.1 nos 4 locales e zero vazamento de português em en.js
  const v31Keys = [
    'upd.header_tip', 'upd.header_tip_ver', 'upd.modal_title', 'upd.modal_versions',
    'upd.modal_install', 'upd.modal_open_release',
    'wn.title', 'wn.sub', 'wn.open_btn', 'wn.ack',
    'wn.item_1', 'wn.item_2', 'wn.item_3', 'wn.item_4', 'wn.item_5',
    'plg.configure', 'plg.edit_json', 'plg.test_search', 'plg.move_up', 'plg.move_down',
    'plg.err_example_url', 'plg.err_url_blocked', 'plg.tpl.anime-rss-standard.name',
    'cset.ui_lang_help', 'cal.offline_cached', 'cal.refresh', 'subs.prov_jimaku', 'tts.style_neutral',
  ];
  const emojiRe = /\p{Extended_Pictographic}/u;
  for (const loc of LANGS) {
    const src = fs.readFileSync(path.join(LANG_DIR, `${loc}.js`), 'utf8');
    for (const k of v31Keys) {
      const m = src.match(new RegExp(`"${k.replace(/\./g, '\\.')}":\\s*"([^"]+)"`));
      assert.ok(m, `Chave ${k} ausente em ${loc}.js`);
      assert.equal(emojiRe.test(m[1]), false, `Emoji proibido em ${loc}.js -> ${k}`);
    }
  }
  const enSrc = fs.readFileSync(path.join(LANG_DIR, 'en.js'), 'utf8');
  for (const rx of [/genérico/i, /Indexador RSS/i, /Provedor de Legendas/i, /japonês/i, /URL bloqueada/i, /\bNeutra\b/]) {
    assert.equal(rx.test(enSrc), false, `Termo PT vazado em en.js: ${rx}`);
  }
});

function extractBlock(src, header) {
  const start = src.indexOf(header);
  assert.notEqual(start, -1, `trecho não encontrado: ${header}`);
  let depth = 0;
  for (let i = src.indexOf('{', start + header.length - 1); i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}' && --depth === 0) return src.slice(start, i + 1);
  }
  throw new Error(`bloco sem fim: ${header}`);
}

test('remote-view.js: só ações de vídeo esperam confirmação de seq', () => {
  const src = fs.readFileSync(path.join(WEB_DIR, 'modules', 'remote-view.js'), 'utf8');
  const actions = src.match(/const VIDEO_ACTIONS = new Set\(\[[\s\S]*?\]\);/);
  assert.ok(actions, 'VIDEO_ACTIONS deve existir');
  const sent = [];
  const ctx = { performance: { now: () => 1000 }, applyOptimistic() {}, sendRaw: (m) => sent.push(m),
    producerInfo: null, supportsCap: () => true };
  vm.createContext(ctx);
  vm.runInContext(`let seq = 0, lastSentSeq = 0, lastSentAt = 0, pausedByStudy = false, shadowPausedCueId = null, shadowNotice = false;
    ${actions[0]}
    ${extractBlock(src, 'function sendCommand(action, value, opts = {}) {')}`, ctx);
  const run = (code) => vm.runInContext(code, ctx);

  for (const a of ['set_provider', 'set_target_lang', 'select_track', 'retranslate', 'clear_sub_cache',
    'sync_srs', 'switch_audio_version', 'open_episode']) run(`sendCommand('${a}', null)`);
  assert.equal(run('lastSentSeq'), 0, 'ações sem vídeo não podem travar o progresso');
  assert.equal(sent.length, 8);
  assert.equal(sent.at(-1).seq, 8, 'o seq continua crescendo');

  for (const a of ['play', 'pause', 'toggle', 'seek', 'seek_relative', 'set_rate', 'set_volume',
    'toggle_mute', 'skip_intro', 'next_episode']) {
    run(`sendCommand('${a}', 1)`);
    assert.equal(run('lastSentSeq'), sent.at(-1).seq, `${a} espera confirmação`);
  }
  const pending = run('lastSentSeq');
  run("sendCommand('set_provider', null)");
  assert.equal(run('lastSentSeq'), pending, 'ação de ajuste não apaga a espera pendente');
});

test('remote-view.js: comando recusado libera a espera e tem aviso traduzido', () => {
  const src = fs.readFileSync(path.join(WEB_DIR, 'modules', 'remote-view.js'), 'utf8');
  assert.match(src, /code === 'invalid_command'[\s\S]{0,200}lastSentSeq = 0/);
  assert.match(src, /T\('rem\.notice_invalid'\)/);
  for (const code of LANGS) {
    const lang = fs.readFileSync(path.join(LANG_DIR, `${code}.js`), 'utf8');
    assert.match(lang, /rem\.notice_invalid/, `${code} sem rem.notice_invalid`);
  }
});

test('downloads.js: polling da tela pausa com a aba oculta e retoma ao voltar', () => {
  const src = fs.readFileSync(path.join(WEB_DIR, 'downloads.js'), 'utf8');
  const block = extractBlock(src, 'function pollWhileVisible(list, refresh) {');
  const handlers = {};
  let tick = null;
  let cleared = 0;
  let calls = 0;
  const document = { hidden: false, querySelector: () => null };
  const scope = {
    interval: (fn) => { tick = fn; return 1; },
    on: (_t, ev, fn) => { handlers[ev] = fn; },
  };
  const ctx = { document, window: { AiyoriHub: { viewScope: scope } }, clearInterval: () => { cleared++; } };
  vm.createContext(ctx);
  vm.runInContext(block, ctx);
  const list = { isConnected: true };
  ctx.pollWhileVisible(list, () => { calls++; });
  tick(); assert.equal(calls, 1);
  document.hidden = true; tick(); handlers.visibilitychange(); assert.equal(calls, 1);
  document.hidden = false; handlers.visibilitychange(); assert.equal(calls, 2);
  list.isConnected = false; tick(); handlers.visibilitychange();
  assert.equal(calls, 2); assert.equal(cleared, 1);
});

test('remote-view.js: UI segue as capabilities do produtor (protocolo v2)', () => {
  const src = fs.readFileSync(path.join(WEB_DIR, 'modules', 'remote-view.js'), 'utf8');
  const ctx = { window: {} };
  vm.createContext(ctx);
  vm.runInContext(src, ctx, { filename: 'remote-view.js' });
  const { supportsCap, compatNotices } = ctx.window.AiyoriRemote;

  const info = { protocol: 2, has_key: true, capabilities: { actions: ['play'], providers: ['groq'], target_langs: [] } };
  assert.equal(supportsCap(info, 'actions', 'play'), true);
  assert.equal(supportsCap(info, 'actions', 'retranslate'), false);
  assert.equal(supportsCap(info, 'providers', 'gemini'), false);
  assert.equal(supportsCap(info, 'target_langs', 'en'), false);
  assert.equal(supportsCap(null, 'actions', 'retranslate'), true);
  assert.equal(supportsCap({ protocol: 1 }, 'actions', 'retranslate'), true);

  const notices = (i) => Array.from(compatNotices(i));
  assert.deepEqual(notices(null), []);
  assert.deepEqual(notices(info), []);
  assert.deepEqual(notices({ protocol: 2, has_key: null }), []);
  assert.deepEqual(notices({ protocol: 1, has_key: false }), ['rem.ext_compat_legacy', 'rem.ext_compat_no_key']);

  for (const action of ['skip_intro', 'next_episode', 'retranslate', 'clear_sub_cache', 'sync_srs',
    'set_provider', 'set_target_lang', 'select_track', 'switch_audio_version', 'set_rate', 'set_volume', 'toggle_mute']) {
    assert.ok(src.includes(`'data-cap': '${action}'`), `controle sem data-cap: ${action}`);
  }
  assert.match(src, /msg\.type === 'producer_capabilities'/);
});

function loadUx() {
  const ctx = { window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(WEB_DIR, 'ux.js'), 'utf8'), ctx);
  return ctx.window.AiyoriUX;
}
// objetos vindos do vm têm outro protótipo: compara pelo conteúdo
const plain = (x) => JSON.parse(JSON.stringify(x));

test('Bloco 4: rolagem por rota só é restaurada em entrada já visitada do histórico', () => {
  const ux = loadUx();
  const mem = ux.createScrollMemory(2);
  mem.save('#/a', 300);
  assert.equal(mem.recall('#/a'), 300);
  assert.equal(mem.recall('#/nunca'), 0);
  mem.save('#/b', 1); mem.save('#/c', 2);
  assert.equal(mem.recall('#/a'), 0, 'limite descarta a rota mais antiga');

  const history = { state: null, replaceState(state) { this.state = state; } };
  assert.equal(ux.visitHistory(history), false, 'navegação para frente');
  assert.equal(ux.visitHistory(history), true, 'voltar/avançar para a mesma entrada');
  history.state = { outro: 1 };
  assert.equal(ux.visitHistory(history), false);
  assert.equal(history.state.outro, 1, 'não apaga o state de terceiros');
});

test('Bloco 4: atalhos e ações da paleta respeitam campos de texto e o modo ativo', () => {
  const ux = loadUx();
  const key = (k, extra = {}) => ({ key: k, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, ...extra });
  assert.equal(ux.isPaletteShortcut(key('k', { ctrlKey: true }), true), true, 'Ctrl+K vale até dentro de campo');
  assert.equal(ux.isPaletteShortcut(key('K', { metaKey: true }), false), true);
  assert.equal(ux.isPaletteShortcut(key('/'), false), true);
  assert.equal(ux.isPaletteShortcut(key('/'), true), false);
  assert.equal(ux.isPaletteShortcut(key('k'), false), false);
  assert.equal(ux.isPaletteShortcut(key('k', { ctrlKey: true, altKey: true }), false), false, 'AltGr');
  for (const tagName of ['INPUT', 'TEXTAREA', 'SELECT']) assert.equal(ux.isEditable({ tagName }), true);
  assert.equal(ux.isEditable({ tagName: 'DIV', isContentEditable: true }), true);
  assert.equal(ux.isEditable({ tagName: 'BUTTON' }), false);

  const anime = plain(ux.paletteActions('anime')).map((a) => a.href);
  assert.deepEqual(anime, ['#/library', '#/discover', '#/movies', '#/calendar', '#/plugins', '#/downloads', '#/remote', '#/settings']);
  const cinema = plain(ux.paletteActions('cinema')).map((a) => a.href);
  assert.deepEqual(cinema, ['#/movies', '#/movies/discover', '#/library', '#/movies/plugins', '#/movies/downloads', '#/remote', '#/movies/settings']);
  const labels = { 'nav.home': 'Início', 'nav.calendar': 'Calendário' };
  const found = ux.filterActions(ux.paletteActions('anime'), 'calendario', (k) => labels[k] || k);
  assert.deepEqual(plain(found).map((a) => a.href), ['#/calendar'], 'ignora acentos');
});

test('Bloco 4: contagem de não vistos considera a melhor versão de cada episódio', () => {
  const ux = loadUx();
  const f = (episode, position, extra = {}) => ({ id: `${episode}-${position}`, season: 1, episode, position, duration: 100, ...extra });
  assert.equal(ux.unwatchedCount([f(1, 95), f(1, 0), f(2, 10), f(3, 0, { duration: 0 })]), 2);
  assert.equal(ux.unwatchedCount([f(1, 90), f(1, 90, { season: 2, id: 'x', position: 0 })]), 1, 'temporadas não se misturam');
  assert.equal(ux.unwatchedCount([f(null, 0, { id: 'a' }), f(null, 99, { id: 'b' })]), 1, 'sem número: por arquivo');
  assert.equal(ux.unwatchedCount([]), 0);
});

test('Bloco 4: Media Session é opcional, tolera ação não suportada e é limpa ao fechar', () => {
  const ux = loadUx();
  assert.doesNotThrow(() => { const none = ux.createMediaSession(null, null); none.set({}, { play() {} }); none.state('playing'); none.clear(); });

  const handlers = new Map();
  const session = {
    metadata: null, playbackState: 'none',
    setActionHandler(action, fn) {
      if (action === 'seekbackward') throw new TypeError('não suportada');
      handlers.set(action, fn);
    },
  };
  class Meta { constructor(init) { Object.assign(this, init); } }
  const ms = ux.createMediaSession(session, Meta);
  ms.set({ title: 'Obra', artist: 'Episódio 3', artwork: '/capa.jpg' }, { play: () => 1, nexttrack: null });
  assert.equal(session.metadata.title, 'Obra');
  assert.deepEqual(plain(session.metadata.artwork), [{ src: '/capa.jpg' }]);
  assert.equal(typeof handlers.get('play'), 'function');
  assert.equal(handlers.get('nexttrack'), null, 'sem próximo episódio o botão some');
  ms.state('paused');
  assert.equal(session.playbackState, 'paused');
  ms.clear();
  assert.equal(session.metadata, null);
  assert.equal(session.playbackState, 'none');
  assert.ok([...handlers.values()].every((fn) => fn === null));
});

test('Bloco 4: integração no SPA (carregamento, precache, CSS, CSP e i18n)', () => {
  const read = (...p) => fs.readFileSync(path.join(WEB_DIR, ...p), 'utf8');
  const html = read('index.html');
  assert.ok(html.indexOf('/ux.js') > 0 && html.indexOf('/ux.js') < html.indexOf('/app.js'), 'ux.js antes de app.js');
  const app = read('app.js');
  assert.match(app, /scrollRestoration\s*=\s*'manual'/);
  assert.match(app, /AiyoriUX\.visitHistory\(/);
  assert.match(app, /function\s+openPalette\(/);
  assert.match(app, /hide_episode_spoilers/);
  // reescrever a URL não pode apagar a marca de entrada visitada (senão o "voltar" cai no topo)
  for (const file of ['app.js', 'cinema.js', 'movies.js', 'modules/catalog-views.js']) {
    assert.doesNotMatch(read(...file.split('/')), /replaceState\(null/, file);
  }
  assert.match(app, /\.oldURL/);
  assert.match(read('player.js'), /createMediaSession\(/);
  assert.match(read('prefs.js'), /hide_episode_spoilers:\s*false/);
  assert.match(read('modules', 'settings-view.js'), /hide_episode_spoilers/);
  assert.match(read('modules', 'catalog-views.js'), /unwatched:\s*window\.AiyoriUX\.unwatchedCount\(/);
  const css = read('styles.css');
  assert.match(css, /\.spoiler:not\(\.revealed\):not\(:hover\):not\(:focus-within\)/);
  assert.match(css, /\.palette\b/);
  for (const file of ['ux.js', 'app.js']) assert.doesNotMatch(read(file), /\.innerHTML\s*=/);
  const keys = ['pal.title', 'pal.placeholder', 'pal.empty', 'pal.searching', 'set.hide_spoilers', 'set.hide_spoilers_d', 'ep.reveal', 'a.unwatched_n', 'a.unwatched_n_one'];
  for (const code of LANGS) {
    for (const k of keys) assert.ok(read('lang', `${code}.js`).includes(`"${k}":`), `${code} sem ${k}`);
  }
});

test('hideAnimated espera a animação CSS de saída terminar antes de esconder', () => {
  const src = fs.readFileSync(path.join(WEB_DIR, 'app.js'), 'utf8');
  const code = src.match(/function hideAnimated\(el, after\) \{[\s\S]*?\nfunction showAnimated[^\n]*/)[0];
  const timers = [];
  const make = new Function('reducedMotion', 'setTimeout', 'clearTimeout', 'getComputedStyle',
    `${code}\nreturn { hideAnimated, showAnimated };`);
  const api = make(() => false, (fn, ms) => timers.push({ fn, ms, off: false }) - 1,
    (i) => { if (timers[i]) timers[i].off = true; }, () => ({ animationDuration: '0.22s' }));
  const cls = new Set();
  const el = { hidden: false, classList: { add: (c) => cls.add(c), remove: (c) => cls.delete(c), contains: (c) => cls.has(c) } };

  api.hideAnimated(el);
  assert.ok(timers[0].ms >= 220, `timer de ${timers[0].ms}ms corta um sheet de 220ms`);

  // fechar, reabrir e fechar de novo: o timer antigo não pode encurtar o segundo fechamento
  api.showAnimated(el);
  api.hideAnimated(el);
  assert.equal(timers[0].off, true);
  timers[1].fn();
  assert.equal(el.hidden, true);
});
