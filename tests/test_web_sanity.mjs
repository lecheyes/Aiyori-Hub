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

  assert.match(swSrc, /const\s+SW_VERSION\s*=\s*'1\.0\.0-r19'/);
  assert.match(swSrc, /const\s+OFF\s*=\s*'aiyori-offline-v1'/);

  const moduleFiles = listJsFiles(path.join(WEB_DIR, 'modules')).map((f) => `/modules/${f}`);
  assert.deepEqual(moduleFiles.sort(), [
    '/modules/catalog-views.js',
    '/modules/player-study.js',
    '/modules/player-subs.js',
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
});
