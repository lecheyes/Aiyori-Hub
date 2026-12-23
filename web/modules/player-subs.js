/* Aiyori Hub — Player: carregamento/polling de legendas, overlay de estudo e menu unificado CC. */
'use strict';

(() => {
  const CUE_REFRESH_MS = 4000;
  const CUE_REFRESH_MAX = 120;
  const CUE_CHAIN_MAX_MS = 8 * 60 * 1000;
  const SPOILER_REVEAL_PAUSE_LS = 'aiyori-remote-spoiler-reveal-pause';

  function loadRevealOnPause() {
    try {
      const raw = localStorage.getItem(SPOILER_REVEAL_PAUSE_LS);
      return raw === null ? true : raw === '1';
    } catch {
      return true;
    }
  }

  function saveRevealOnPause(val) {
    try { localStorage.setItem(SPOILER_REVEAL_PAUSE_LS, val ? '1' : '0'); } catch { /* ignora */ }
  }

  function create(ctx) {
    const {
      S, $, T, v, api, h, put, toast, look, menu, prefs, LANGS,
      cueTime, note, wake, closeQueue, trackName, audioOptions, setSubOff,
      onToggleShadowing, onTick,
    } = ctx;

    const sourceLabel = (src) => (['embedded', 'external', 'upload', 'ai'].includes(src) ? T(`cc.${src}`) : '');
    const cuePos = () => { const vid = v(); return vid.readyState > 0 ? cueTime() : (S.startPos || 0); };
    const cuesUrl = (key) => `/api/files/${S.file}/cues?track=${encodeURIComponent(key)}&target=${encodeURIComponent(S.target)}&at=${Math.max(0, cuePos()).toFixed(1)}`;

    /** Carrega a linha original `key`; a tradução vem junto (faixa dupla, pronta, upload ou IA). */
    async function loadCues(key, request) {
      const req = ++S.cueReq;
      stopCueChain();
      S.cueLoading = false; S.cueSeekPending = false;
      S.cues = []; S.cur = -1; S.aux = []; S.acur = -1; S.auxInfo = null; S.track = key || '';
      if (key) S.lastTrack = key;
      renderCue(); updateCcButton();
      if (!key || S.subOff) { note(''); return; }
      note(request ? T('p.retranslating') : T('p.loading_subs'));
      S.cueLoading = true;
      try {
        const r = await (request ? request() : api(cuesUrl(key)));
        if (req !== S.cueReq || S.subOff) return; // outra faixa, vídeo ou legendas desligadas enquanto carregava
        S.cueLoading = false;
        applyCues(r);
        if (r.partial && !r.warning) {
          startCueChain();
          if (S.cueSeekPending) { S.cueSeekPending = false; refreshCues(); }
        }
      } catch (e) { if (req === S.cueReq) { S.cueLoading = false; note(e.message, 6000); } }
    }

    /** Encerra a cadeia de atualização da tradução parcial; todo caminho de saída passa por aqui. */
    function stopCueChain() {
      clearTimeout(S.cueTimer); S.cueTimer = 0; S.cueChain = null;
    }

    function startCueChain() {
      stopCueChain();
      S.cueChain = { n: 0, t0: Date.now(), busy: false, again: false };
      if (!document.hidden) S.cueTimer = setTimeout(refreshCues, CUE_REFRESH_MS);
    }

    /** Um pedido por vez, sem apagar as falas já mostradas; só reagenda enquanto a resposta for parcial e sem erro. */
    async function refreshCues() {
      clearTimeout(S.cueTimer); S.cueTimer = 0;
      const chain = S.cueChain;
      if (!chain) return;
      if (!S.file || !S.track || S.subOff) { stopCueChain(); return; }
      if (document.hidden) return;
      if (chain.busy) { chain.again = true; return; }
      if (chain.n >= CUE_REFRESH_MAX || Date.now() - chain.t0 >= CUE_CHAIN_MAX_MS) { stopCueChain(); note(''); return; }
      chain.n++; chain.busy = true; chain.again = false;
      const req = S.cueReq;
      let r = null, err = null;
      try { r = await api(cuesUrl(S.track)); } catch (e) { err = e; }
      chain.busy = false;
      if (S.cueChain !== chain || req !== S.cueReq) return;
      if (!r || !r.partial || r.warning) {
        stopCueChain();
        if (r) applyCues(r); else note(err && err.message ? err.message : '', 6000);
        return;
      }
      applyCues(r);
      if (document.hidden) return;
      if (chain.again) refreshCues(); else S.cueTimer = setTimeout(refreshCues, CUE_REFRESH_MS);
    }

    function applyCues(r) {
      S.cues = r.cues; S.src = r.source || 'en';
      S.aux = r.aux_cues || []; S.acur = -1;
      S.auxInfo = r.aux_track ? { track: r.aux_track, source: r.aux_source, label: r.aux_label, lang: r.aux_lang } : null;
      updateCcButton();
      note(r.warning ? T('p.no_translation', { err: r.warning }) : (r.partial && r.progress ? T('p.translating_progress', r.progress) : r.translated ? '' : (S.src.split('-')[0] === S.target.split('-')[0] ? '' : T('p.translation_off'))), r.warning ? 6000 : 0);
      S.cur = -1; onTick();
    }

    function cueAt(list, t) {
      // busca binária pelo último cue que começou antes de t
      let lo = 0, hi = list.length - 1, ans = -1;
      while (lo <= hi) { const m = (lo + hi) >> 1; if (list[m].start <= t) { ans = m; lo = m + 1; } else hi = m - 1; }
      for (let i = ans; i >= 0 && i > ans - 4; i--) if (list[i].end >= t) return i;
      return -1;
    }

    /** Texto da tradução no instante atual: trilha independente ou `tr` pareado da IA. */
    function auxText() {
      if (S.aux.length) return S.acur >= 0 ? S.aux[S.acur].text : '';
      const c = S.cur >= 0 ? S.cues[S.cur] : null;
      return (c && c.tr) || '';
    }

    // um Segmenter por idioma (antes: um novo a cada fala renderizada, carregando o dicionário ICU de novo)
    const segCache = new Map();
    const seg = (lang) => {
      if (!segCache.has(lang)) { let s = null; try { s = new Intl.Segmenter(lang, { granularity: 'word' }); } catch { /* sem suporte */ } segCache.set(lang, s); }
      return segCache.get(lang);
    };

    function studyLine(text) {
      const frag = document.createDocumentFragment();
      const s = seg(S.src);
      if (!s) { frag.append(text); return frag; }
      for (const part of s.segment(text)) {
        if (part.isWordLike) {
          const lvl = S.vocabMap.get(part.segment.trim().toLowerCase());
          frag.append(h('span', { class: lvl ? `w srs-${lvl}` : 'w', 'data-w': part.segment, text: part.segment }));
        } else frag.append(part.segment);
      }
      return frag;
    }

    /** ✦ monocromático (SVG) para explicar a frase; só aparece no hover da legenda ou com o vídeo pausado. */
    function sparkle() {
      const ns = 'http://www.w3.org/2000/svg';
      const svg = document.createElementNS(ns, 'svg');
      svg.setAttribute('viewBox', '0 0 24 24');
      svg.setAttribute('aria-hidden', 'true');
      const path = document.createElementNS(ns, 'path');
      path.setAttribute('d', 'M12 2c.4 4.6 2.4 7.6 7.6 8.6L22 12l-2.4.4C14.4 13.4 12.4 16.4 12 22c-.4-5.6-2.4-8.6-7.6-9.6L2 12l2.4-1.4C9.6 9.6 11.6 6.6 12 2z');
      svg.append(path);
      return h('button', { type: 'button', class: 'bulb', title: T('p.explain_phrase'), 'aria-label': T('p.explain_phrase'), 'data-bulb': '1' }, svg);
    }

    /** Modo Spoiler: marca qual linha é o auxílio (tradução) e limpa a revelação por toque a cada fala nova. */
    function markAux(auxEl) {
      const blurOn = !!(window.AiyoriPrefs.get() || {}).sub_blur_aux;
      $('pl-subs').classList.toggle('blur-aux', blurOn);
      $('pl-subs').classList.toggle('blur-reveal-pause', blurOn && loadRevealOnPause());
      const fresh = S.revealCue !== S.cur;
      S.revealCue = S.cur;
      for (const el of [$('pl-support'), $('pl-study')]) {
        el.classList.toggle('is-aux', el === auxEl);
        if (el !== auxEl || fresh) el.classList.remove('reveal');
      }
    }

    function applyCueStyle(box, origEl, cue) {
      const style = cue && cue.style && typeof cue.style === 'object' ? cue.style : null;
      const isTop = Boolean((cue && cue.top) || (style && style.align === 'top'));
      box.classList.toggle('sub-top', isTop);
      for (const el of [$('pl-support'), $('pl-study')]) {
        el.classList.remove('sub-italic', 'sub-bold');
        el.style.color = '';
      }
      if (!origEl || !style) return;
      if (style.italic) origEl.classList.add('sub-italic');
      if (style.bold) origEl.classList.add('sub-bold');
      if (typeof style.color === 'string' && /^#[0-9a-fA-F]{6}$/.test(style.color)) {
        origEl.style.color = style.color;
      }
    }

    function renderCue() {
      const box = $('pl-subs');
      const sup = $('pl-support'); const st = $('pl-study');
      if (S.subOff) {
        box.hidden = true;
        sup.textContent = ''; st.textContent = ''; markAux(null); applyCueStyle(box, null, null);
        return;
      }
      const c = S.cur >= 0 ? S.cues[S.cur] : null;
      const tr = auxText();
      const dual = S.display === 'dual';
      box.hidden = !c && !tr;
      box.classList.toggle('plain', !S.student && !dual);
      if (!c && !tr) { sup.textContent = ''; st.textContent = ''; markAux(null); applyCueStyle(box, null, null); return; }
      if (!S.student) {
        sup.textContent = dual && tr && c ? c.text : '';
        st.replaceChildren(tr || c.text);
        markAux(tr ? st : null);
        applyCueStyle(box, dual && tr && c ? sup : (tr ? null : st), c);
        return;
      }
      if (S.invert || !dual) {                 // linha única no Modo Estudante é sempre a original clicável
        sup.textContent = dual ? tr : '';
        if (c) st.replaceChildren(studyLine(c.text), sparkle());
        else st.textContent = '';
        markAux(dual && tr ? sup : null);
        applyCueStyle(box, c ? st : null, c);
      } else {
        if (c) sup.replaceChildren(studyLine(c.text)); else sup.textContent = '';
        st.textContent = tr || (c ? c.text : '');
        markAux(tr ? st : null);
        applyCueStyle(box, c ? sup : null, c);
      }
      look.layout();
    }

    function syncChanged() { S.cur = -1; renderCue(); onTick(); }

    // ---------- menu Legendas (fonte da tradução, legenda pronta, upload, IA, glossário) ----------
    const cc = { lang: '', role: 'aux', view: null, busy: false, input: null, list: null, run: null, pages: [] };
    const ccOpen = () => !$('pl-ccbox').hidden && !$('pl-ccbox').classList.contains('closing');

    function sourceText(a) {
      if (!a) return '—';
      if (a.track === 'none') return T('cc.no_tr');
      if (a.source === 'embedded') return `${T('cc.embedded')} ${(a.lang || '').toUpperCase()}`.trim();
      return sourceLabel(a.source) || a.source || '—';
    }

    function updateCcButton() {
      const label = S.subOff ? T('common.off') : sourceText(S.auxInfo);
      $('pl-cc-src').textContent = label;
      $('pl-cc').title = T('cc.tip', { src: label });
      $('pl-cc').classList.toggle('sub-off', S.subOff);
      if (ccOpen()) renderCc();
      window.AiyoriMenu.refresh();
    }

    const ccRow = (text, value, onclick, o = {}) => h('button', { type: 'button', class: 'pm-row', role: 'menuitem', disabled: !!o.disabled, onclick },
      h('span', { class: 'pm-label', text }), value ? h('span', { class: 'pm-value', text: value }) : null,
      o.chev ? h('span', { class: 'pm-chev', 'aria-hidden': 'true', text: '›' }) : null);
    const ccRadio = (text, on, run) => h('button', { type: 'button', class: 'pm-row radio', role: 'menuitemradio', 'aria-checked': String(!!on), onclick: run },
      h('span', { class: 'pm-label', text }));
    const ccBack = () => { if (cc.view === 'page' && cc.pages.length > 1) cc.pages.pop(); else { cc.view = null; cc.pages = []; } renderCc(); };
    const ccNav = { push: (page) => { cc.pages.push(page); renderCc(); }, pop: () => { cc.pages.pop(); if (!cc.pages.length) cc.view = null; renderCc(); }, render: () => renderCc() };
    const ccPage = (page) => { cc.view = 'page'; cc.pages = [page]; renderCc(); };
    const ccHead = (title) => h('button', { type: 'button', class: 'pm-back', role: 'menuitem', onclick: ccBack },
      h('span', { 'aria-hidden': 'true', text: '‹' }), h('b', { text: title }));
    const auxName = (a) => (!a || a.source === 'ai' ? T('cc.ai_auto') : a.track === 'none' ? T('cc.none') : sourceText(a));
    const roleNames = () => ({ aux: T('cc.role_aux'), original: T('cc.role_orig') });

    function renderCc() {
      const subs = (S.info && S.info.subtitles) || [];
      const box = $('pl-ccbox');
      const pick = (fn) => () => { fn(); cc.view = null; renderCc(); };
      let kids;
      if (cc.view === 'page' && cc.pages.length) {
        const page = cc.pages[cc.pages.length - 1];
        kids = [ccHead(page.title), ...page.items().map((it) => window.AiyoriMenu.row(it, ccNav))];
      } else if (cc.view === 'aux') {
        const cur = (S.auxInfo && S.auxInfo.track) || 'ai';
        kids = [ccHead(T('cc.translation')), ccRadio(T('cc.ai_auto'), cur === 'ai', pick(() => chooseAux('ai'))),
          ccRadio(T('cc.none'), cur === 'none', pick(() => chooseAux('none'))),
          ...subs.filter((s) => s.text && s.key !== S.track).map((s) =>
            ccRadio(`${trackName(s)}${s.code ? ` [${s.code}]` : ''}`, cur === s.key, pick(() => chooseAux(s.key))))];
      } else if (cc.view === 'target') {
        kids = [ccHead(T('cc.target_lang')), ...Object.entries(LANGS).map(([k, t]) =>
          ccRadio(t, S.target === k, pick(() => chooseTargetLang(k))))];
      } else if (cc.view === 'lang') {
        kids = [ccHead(T('cc.search_lang')), ...Object.entries(LANGS).map(([k, t]) =>
          ccRadio(t, (cc.lang || S.target) === k, pick(() => { cc.lang = k; })))];
      } else if (cc.view === 'shadow') {
        const delays = [['auto', T('sh.delay_auto')], [2, '2s'], [3, '3s'], [4, '4s']];
        kids = [ccHead(T('sh.title')),
          window.AiyoriMenu.row({ type: 'switch', text: T('sh.enable'), on: S.shadowing, run: onToggleShadowing }, ccNav),
          { type: 'head', text: T('sh.pause_len') },
          ...delays.map(([val, lbl]) => ccRadio(lbl, S.shadowDelay === val, () => { S.shadowDelay = val; renderCc(); })),
          h('small', { class: 'pm-note muted', text: T('sh.note') })].map((it) => (it && it.nodeType ? it : window.AiyoriMenu.row(it, ccNav)));
      } else if (cc.view === 'role') {
        kids = [ccHead(T('cc.apply_to')), ...Object.entries(roleNames()).map(([k, t]) => ccRadio(t, cc.role === k, pick(() => { cc.role = k; })))];
      } else if (cc.view === 'search') {
        kids = [ccHead(T('cc.ready')),
          h('form', { class: 'pm-search', onsubmit: (e) => { e.preventDefault(); cc.run(); } }, cc.input,
            h('button', { class: 'pm-step', type: 'submit', text: T('common.search') })),
          h('small', { class: 'pm-note muted', text: T('cc.search_meta', { lang: LANGS[cc.lang || S.target] || cc.lang, role: cc.role === 'aux' ? T('cc.applies_aux') : T('cc.applies_orig') }) }),
          cc.list];
      } else {
        const { track, subs: style, delay, audio } = window.AiyoriMenu.pages;
        const multiAudio = audioOptions().length > 1;
        kids = [h('b', { class: 'pm-title', text: T('cc.title') }),
          window.AiyoriMenu.row({ type: 'switch', text: T('cc.enabled'), on: !S.subOff,
            run: () => setSubOff(!S.subOff) }, ccNav),
          ccRow(track.title, track.value(), () => ccPage(track), { chev: true }),
          ccRow(T('cc.translation'), auxName(S.auxInfo), () => { cc.view = 'aux'; renderCc(); }, { chev: true, disabled: S.subOff }),
          ccRow(T('cc.target_lang'), LANGS[S.target] || S.target, () => { cc.view = 'target'; renderCc(); }, { chev: true, disabled: S.subOff }),
          multiAudio ? ccRow(audio.title, audio.value(), () => ccPage(audio), { chev: true }) : null,
          window.AiyoriMenu.row({ type: 'switch', text: T('menu.blur_aux'), on: !!prefs.get().sub_blur_aux,
            run: () => prefs.set({ sub_blur_aux: !prefs.get().sub_blur_aux }) }, ccNav),
          prefs.get().sub_blur_aux ? window.AiyoriMenu.row({ type: 'switch', text: T('rem.sub_reveal_pause'), on: loadRevealOnPause(),
            run: () => { saveRevealOnPause(!loadRevealOnPause()); renderCue(); renderCc(); } }, ccNav) : null,
          ccRow(style.title, style.value(), () => ccPage(style), { chev: true }),
          ccRow(delay.title, delay.value(), () => ccPage(delay), { chev: true }),
          ccRow(T('sh.title'), S.shadowing ? (S.shadowDelay === 'auto' ? T('sh.delay_auto') : `${S.shadowDelay}s`) : T('common.off'),
            () => { cc.view = 'shadow'; renderCc(); }, { chev: true }),
          h('hr', { class: 'pm-sep' }),
          ccRow(T('cc.search_lang'), LANGS[cc.lang || S.target] || cc.lang, () => { cc.view = 'lang'; renderCc(); }, { chev: true }),
          ccRow(T('cc.apply_to'), roleNames()[cc.role], () => { cc.view = 'role'; renderCc(); }, { chev: true }),
          h('hr', { class: 'pm-sep' }),
          ccRow(T('cc.search_ready'), '', openSearch, { chev: true }),
          ccRow(T('cc.load_file'), '', () => $('cc-file').click()),
          ccRow(cc.busy ? T('cc.retranslating') : T('cc.retranslate'), '', retranslate, { disabled: S.subOff || !S.track || cc.busy }),
          ccRow(T('cc.glossary'), '', () => { closeCc(); window.AiyoriStudy.openGlossary(S.mediaId, S.title, $('player')); }, { chev: true, disabled: !S.mediaId }),
          h('small', { class: 'pm-note muted', text: T('cc.note') })].filter(Boolean);
      }
      box.replaceChildren(...kids);
    }

    function openCc() { cc.view = null; cc.pages = []; look.closePanel(); closeQueue(); menu.close(); wake(); renderCc(); window.AiyoriHub.showAnimated($('pl-ccbox')); $('pl-cc').classList.add('on'); }
    function closeCc() {
      if (!ccOpen()) return;
      if ($('pl-ccbox').contains(document.activeElement)) document.activeElement.blur();
      window.AiyoriHub.hideAnimated($('pl-ccbox')); $('pl-cc').classList.remove('on');
    }
    const toggleCc = () => (ccOpen() ? closeCc() : openCc());

    async function chooseAux(value) {
      try { await api(`/api/files/${S.file}/subtitles/select`, { method: 'POST', body: { aux: value } }); }
      catch (e) { toast(e.message, 'bad'); return; }
      if (!S.subOff) loadCues(S.track);
    }

    async function chooseTargetLang(code) {
      if (!code || code === S.target) return;
      S.target = code;
      if (prefs.isLocal()) {
        api('/api/config', { method: 'POST', body: { translation: { target: code } } }).catch(() => {});
      }
      if (!S.subOff && S.track) loadCues(S.track);
      else updateCcButton();
    }

    /** Depois de aplicar/enviar: recarrega a lista de faixas e ativa a nova trilha. */
    async function afterApply(r) {
      try { S.info = { ...S.info, ...(await api(`/api/files/${S.file}`)) }; } catch { /* mantém a lista anterior */ }
      menu.refresh();
      const key = r.role === 'original' ? r.track : S.track;
      loadCues(key);
    }

    function openSearch() {
      cc.view = 'search';
      const lang = cc.lang || S.target; const role = cc.role;
      cc.input = h('input', { type: 'search', id: 'cc-q', class: 'pm-input', placeholder: T('cc.query_ph'), autocomplete: 'off' });
      cc.list = h('div', { class: 'pm-results', id: 'cc-results' });
      const use = async (r, button) => {
        button.disabled = true;
        try {
          const out = await api(`/api/files/${S.file}/subtitles/apply`, { method: 'POST', body: { token: r.token, role } });
          toast(T('cc.applied', { n: out.count }), 'ok');
          cc.view = null; closeCc();
          afterApply(out);
        } catch (e) { toast(e.message, 'bad'); button.disabled = false; }
      };
      const list = cc.list; const q = cc.input;
      cc.run = async () => {
        put(list, h('div', { class: 'loading' }, h('span', { class: 'spin' }), T('cc.searching')));
        let d;
        try { d = await api(`/api/files/${S.file}/subtitles/search?lang=${encodeURIComponent(lang)}${q.value.trim() ? `&q=${encodeURIComponent(q.value.trim())}` : ''}`); }
        catch (e) { put(list, h('p', { class: 'pm-note muted', text: e.message })); return; }
        if (!q.value) q.placeholder = `${T('cc.query_title', { title: d.query.title })}${d.query.episode != null ? T('cc.query_ep', { n: d.query.episode }) : ''}`;
        const rows = d.results.map((r) => {
          const meta = [r.provider_label, r.lang, r.episode != null ? `ep. ${r.episode}` : null, r.downloads ? T('cc.downloads', { n: r.downloads }) : null,
            r.hash_match ? T('cc.same_file') : null].filter(Boolean).join(' · ');
          const b = h('button', { type: 'button', class: 'pm-row pm-res', role: 'menuitem' },
            h('span', { class: 'pm-res-main' }, h('b', { text: r.name || T('cc.no_name') }), h('small', { class: 'muted', text: meta })),
            h('span', { class: 'pm-value', text: T('common.use') }));
          b.addEventListener('click', () => use(r, b));
          return b;
        });
        put(list, d.hint ? h('p', { class: 'pm-note muted', text: d.hint }) : null,
          ...d.errors.map((e) => h('p', { class: 'pm-note dl-err', text: `${e.provider}: ${e.error}` })),
          rows.length ? rows : (d.hint ? null : h('p', { class: 'pm-note muted', text: T('cc.none_found') })));
      };
      renderCc();
      cc.run();
    }

    async function uploadSub(file) {
      if (!file) return;
      if (file.size > 5 * 1024 * 1024) { toast(T('cc.too_big'), 'bad'); return; }
      const buf = await file.arrayBuffer();
      let content;
      try { content = new TextDecoder('utf-8', { fatal: true }).decode(buf); }
      catch { content = new TextDecoder('windows-1252').decode(buf); }   // SRT antigo em ANSI
      try {
        const r = await api(`/api/files/${S.file}/subtitles/upload`, { method: 'POST',
          body: { name: file.name, content, role: cc.role, lang: cc.lang || S.target } });
        toast(T('cc.loaded', { n: r.count }), 'ok');
        closeCc();
        afterApply(r);
      } catch (e) { toast(e.message, 'bad'); }
    }

    async function retranslate() {
      if (!S.track) { toast(T('cc.pick_first'), 'bad'); return; }
      cc.busy = true; renderCc();
      try { await loadCues(S.track, () => api(`/api/files/${S.file}/subtitles/retranslate`, { method: 'POST', body: { track: S.track, target: S.target, at: Number(Math.max(0, cuePos()).toFixed(1)) } })); }
      finally { cc.busy = false; if (ccOpen()) renderCc(); }
    }

    return {
      loadCues, stopCueChain, startCueChain, refreshCues, applyCues, cueAt,
      auxText, renderCue, syncChanged, ccOpen, updateCcButton, renderCc,
      openCc, closeCc, toggleCc, uploadSub, retranslate,
    };
  }

  window.AiyoriPlayerSubs = { create };
})();
