/* Aiyori Hub — Player: estudo (SRS, Shadowing, explicação IA, Caderno e navegação por falas). */
'use strict';

(() => {
  function create(ctx) {
    const { S, $, T, v, api, h, toast, cueTime, videoTime, subs, sheetMode } = ctx;

    let popCtx = null;

    function syncVocabMap(items) {
      S.vocabMap = new Map();
      for (const it of (items || [])) {
        const k = String(it.termo || '').trim().toLowerCase();
        if (!k) continue;
        const days = Number((it.srs && it.srs.interval_days) || 0);
        const lvl = days >= 14 ? 'mastered' : 'learning';
        if (S.vocabMap.get(k) !== 'mastered') S.vocabMap.set(k, lvl);
      }
    }

    function clearShadowTimer() {
      if (S.shadowTimer) { clearTimeout(S.shadowTimer); S.shadowTimer = 0; }
      updateShadowBadge(false);
    }

    function updateShadowBadge(waiting = false) {
      const el = $('pl-shadow');
      if (!el) return;
      el.hidden = !S.shadowing;
      el.classList.toggle('waiting', !!waiting);
      el.textContent = !S.shadowing ? '' : (waiting ? T('sh.repeat_now') : T('sh.active'));
    }

    function toggleShadowing() {
      S.shadowing = !S.shadowing;
      S.shadowWaitCue = -1;
      if (!S.shadowing) clearShadowTimer();
      else updateShadowBadge(false);
      toast(S.shadowing ? T('sh.enabled_toast') : T('sh.disabled_toast'));
      if (subs.ccOpen()) subs.renderCc();
    }

    /** Pausa automaticamente ao fim da fala no modo Shadowing; retorna true quando pausou. */
    function checkShadowing(vid, t) {
      if (S.shadowing && !vid.paused && !S.shadowTimer && S.cur >= 0) {
        const curCue = S.cues[S.cur];
        if (curCue && t >= curCue.end && S.shadowWaitCue !== S.cur) {
          S.shadowWaitCue = S.cur;
          vid.pause();
          const ms = S.shadowDelay === 'auto' ? Math.min(6000, Math.max(2000, (curCue.end - curCue.start) * 1000)) : S.shadowDelay * 1000;
          updateShadowBadge(true);
          S.shadowTimer = setTimeout(() => {
            S.shadowTimer = 0;
            updateShadowBadge(false);
            if (S.file && S.shadowing) v().play().catch(() => {});
          }, ms);
          return true;
        }
      }
      return false;
    }

    async function explain(word, anchor) {
      const c = S.cues[S.cur];
      if (!c) return;
      clearShadowTimer();
      const wasPlaying = popCtx ? popCtx.wasPlaying : !v().paused;
      v().pause();
      const mine = { word, cue: c, data: null, wasPlaying };
      popCtx = mine;
      const pop = $('pl-pop');
      $('pop-word').textContent = word;
      $('pop-body').replaceChildren(h('div', { class: 'loading' }, h('span', { class: 'spin' }), T('p.consulting')));
      window.AiyoriHub.showAnimated(pop);
      place(pop, anchor);
      if (window.AiyoriOffline && window.AiyoriOffline.isOffline()) {   // explicação nova precisa do Hub
        const tr = subs.auxText();
        $('pop-body').replaceChildren(...[h('div', { class: 'muted', text: T('off.no_ai') }), tr ? h('div', { class: 'tr', text: tr }) : null].filter(Boolean));
        return;
      }
      try {
        const d = await api('/api/explain', { method: 'POST', body: { word, sentence: c.text, translation: subs.auxText(), source: S.src, target: S.target } });
        if (popCtx !== mine) return;          // fechou ou trocou de palavra enquanto consultava
        mine.data = d;
        $('pop-body').replaceChildren(...[
          d.traducao ? h('div', { class: 'tr', text: d.traducao }) : null,
          d.pronunciation ? h('div', { class: 'muted', text: d.pronunciation }) : null,
          d.literal ? h('div', { class: 'muted', text: T('p.literal', { text: d.literal }) }) : null,
          d.nota ? h('div', { text: d.nota }) : null,
          d.exemplo ? h('div', { class: 'ex' }, h('div', { text: d.exemplo }), d.exemplo_traducao ? h('div', { class: 'muted', text: d.exemplo_traducao }) : null) : null,
          !d.traducao && !d.nota ? h('div', { class: 'muted', text: T('p.no_data') }) : null].filter(Boolean));
      } catch (e) {
        if (popCtx !== mine) return;
        const tr = subs.auxText();
        $('pop-body').replaceChildren(...[h('div', { class: 'muted', text: e.message }), tr ? h('div', { class: 'tr', text: tr }) : null].filter(Boolean));
      }
    }

    function place(pop, anchor) {
      if (sheetMode()) { pop.classList.add('sheet'); pop.style.left = ''; pop.style.top = ''; return; }
      pop.classList.remove('sheet');
      const pr = $('player').getBoundingClientRect();
      const r = anchor ? anchor.getBoundingClientRect() : { left: pr.width / 2, top: pr.height * 0.7, width: 0 };
      const w = pop.offsetWidth; const ph = pop.offsetHeight;
      pop.style.left = `${Math.max(10, Math.min(pr.width - w - 10, r.left + r.width / 2 - w / 2))}px`;
      const maxTop = Math.max(10, pr.height - ph - 12);
      pop.style.top = `${Math.min(maxTop, Math.max(12, r.top - ph - 14))}px`;
    }

    /** Fecha a explicação; no bottom sheet retoma o vídeo se ele estava tocando. */
    function hidePop(resume = false) {
      const pop = $('pl-pop');
      const ctxPop = popCtx; popCtx = null;
      // o sheet desliza a partir de onde o dedo soltou; a posição é limpa depois de fechar
      window.AiyoriHub.hideAnimated(pop, () => { pop.style.transform = ''; });
      if (pop.hidden) pop.style.transform = '';
      if (resume === true && ctxPop && ctxPop.wasPlaying && S.file) v().play().catch(() => {});
    }

    async function saveVocab(word) {
      const c = S.cues[S.cur];
      if (!c) return;
      const d = (popCtx && popCtx.data) || {};
      const tr = subs.auxText();
      const o = S.info.origin;   // filme/série: guarda de onde veio o cartão
      const code = o && o.season != null ? ` S${String(o.season).padStart(2, '0')}E${String(o.episode).padStart(2, '0')}` : '';
      const from = o ? { titulo: `${o.title}${code}`, imdb_id: o.imdb_id, temporada: o.season ?? '', episodio: o.episode ?? '' } : { titulo: S.title, anilist_id: S.mediaId || '' };
      try {
        await api('/api/vocab', { method: 'POST', body: {
          termo: word || c.text, frase: c.text, traducao: d.traducao || (word ? '' : tr), traducao_frase: tr,
          nota: d.nota || '', literal: d.literal || '', pronunciacao: d.pronunciation || '',
          exemplo: d.exemplo || '', exemplo_traducao: d.exemplo_traducao || '',
          idioma_origem: S.src, idioma_destino: S.target, fonte: 'Aiyori Hub', ...from,
          tempo: window.AiyoriHub.fmtTime(videoTime(c.start)) } });
        toast(T('p.saved_hub'), 'ok');
        const k = String(word || c.text).trim().toLowerCase();
        if (k && !S.vocabMap.has(k)) { S.vocabMap.set(k, 'learning'); subs.renderCue(); }
      } catch (e) { toast(e.message, 'bad'); }
    }

    function jump(delta) {
      if (!S.cues.length) return;
      clearShadowTimer(); S.shadowWaitCue = -1;
      const t = cueTime();
      let i = S.cur;
      if (i < 0) { i = S.cues.findIndex((c) => c.start > t); i = delta > 0 ? i : i - 1; }
      else i += delta;
      i = Math.max(0, Math.min(S.cues.length - 1, i));
      v().currentTime = videoTime(S.cues[i].start + 0.01);
      v().play().catch(() => {});
    }

    function repeat() {
      clearShadowTimer(); S.shadowWaitCue = -1;
      const idx = S.cur >= 0 ? S.cur : subs.cueAt(S.cues, cueTime());
      const c = idx >= 0 ? S.cues[idx] : null;
      if (c) { v().currentTime = videoTime(c.start + 0.01); v().play().catch(() => {}); }
    }

    return {
      syncVocabMap, clearShadowTimer, updateShadowBadge, toggleShadowing, checkShadowing,
      explain, place, hidePop, getPopCtx: () => popCtx, saveVocab, jump, repeat,
    };
  }

  window.AiyoriPlayerStudy = { create };
})();
