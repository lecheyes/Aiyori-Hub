/* Aiyori Hub — estudo ativo: Glossário por obra e revisão do Caderno em flashcards (SRS leve).
   Usa os utilitários globais de app.js (h, put, api, toast, speak). */
'use strict';

(() => {
  const T = (key, params) => window.t(key, params);
  const { api, h, toast, speakSvgIcon, svgIcon } = window.AiyoriHub;
  const exportSvg = () => {
    const s = svgIcon([
      ['path', { d: 'M12 3v12' }],
      ['path', { d: 'M7 10l5 5 5-5' }],
      ['path', { d: 'M5 21h14' }],
    ]);
    s.setAttribute('class', 'ico-svg');
    return s;
  };
  const importSvg = () => {
    const s = svgIcon([
      ['path', { d: 'M12 15V3' }],
      ['path', { d: 'M7 8l5-5 5 5' }],
      ['path', { d: 'M5 21h14' }],
    ]);
    s.setAttribute('class', 'ico-svg');
    return s;
  };

  /** <dialog> modal no `container` (o player, em tela cheia, precisa do diálogo dentro dele). */
  function modal(cls, container, ...kids) {
    const dlg = h('dialog', { class: `glass ${cls}` }, h('div', { class: 'dlg' }, ...kids));
    dlg.addEventListener('close', () => dlg.remove());
    (container || document.body).append(dlg);
    dlg.showModal();
    return dlg;
  }

  // ---------- glossário por obra ----------
  async function openGlossary(mediaId, name, container) {
    if (!mediaId) { toast(T('st.link_first'), 'bad'); return; }
    const list = h('div', { class: 'gloss-list', id: 'gloss-list' });
    const src = h('input', { type: 'text', id: 'gloss-src', placeholder: T('st.ph_src'), maxlength: '200', autocomplete: 'off' });
    const tgt = h('input', { type: 'text', id: 'gloss-tgt', placeholder: T('st.ph_tgt'), maxlength: '200', autocomplete: 'off' });
    const note = h('input', { type: 'text', id: 'gloss-note', placeholder: T('st.ph_note'), maxlength: '500', autocomplete: 'off' });
    const base = `/api/anime/${encodeURIComponent(mediaId)}/glossary`;
    const packBase = `/api/media/${encodeURIComponent(mediaId)}/glossary/pack`;
    const render = (items) => put(list, items.length ? items.map((g) => h('div', { class: 'gloss-item' },
      h('div', {}, h('b', { text: g.source_term }), h('span', { class: 'muted', text: ' → ' }), h('span', { text: g.target_term }),
        g.category ? h('span', { class: 'gloss-cat', text: g.category }) : null,
        g.note ? h('div', { class: 'muted', text: g.note }) : null),
      h('button', { class: 'icon', type: 'button', title: T('st.remove_term'), text: '✕', onclick: async (ev) => {
        const row = ev.currentTarget.closest('.gloss-item');
        try { await api(`${base}/${g.id}`, { method: 'DELETE' }); await window.AiyoriMotion.removeItem(row); load(); } catch (e) { toast(e.message, 'bad'); }
      } }))) : h('p', { class: 'muted', text: T('st.empty') }));
    const load = async () => {
      try { render((await api(base)).items); } catch (e) { put(list, h('p', { class: 'muted', text: e.message })); }
    };
    const add = async () => {
      try {
        await api(base, { method: 'POST', body: { source_term: src.value.trim(), target_term: tgt.value.trim(), note: note.value.trim() } });
        src.value = ''; tgt.value = ''; note.value = ''; src.focus();
        load();
      } catch (e) { toast(e.message, 'bad'); }
    };
    const fileIn = h('input', { type: 'file', accept: '.csv,.tsv,.txt,text/csv', hidden: true, id: 'gloss-file', onchange: async () => {
      const f = fileIn.files && fileIn.files[0]; fileIn.value = '';
      if (!f) return;
      if (f.size > 500000) { toast(T('st.import_big'), 'bad'); return; }
      try {
        const r = await api(`${base}/import`, { method: 'POST', body: { csv: await f.text() } });
        toast(T('st.imported', { added: r.added, updated: r.updated, skipped: r.skipped }), 'ok');
        render(r.items);
      } catch (e) { toast(e.message, 'bad'); }
    } });
    const packMode = h('select', { id: 'gloss-pack-mode', class: 'gloss-pack-mode', 'aria-label': T('st.pack_mode_aria') },
      h('option', { value: 'merge', text: T('st.pack_merge') }),
      h('option', { value: 'replace', text: T('st.pack_replace') }));
    const packFileIn = h('input', { type: 'file', accept: '.json,application/json', hidden: true, id: 'gloss-pack-file', onchange: async () => {
      const f = packFileIn.files && packFileIn.files[0]; packFileIn.value = '';
      if (!f) return;
      if (f.size > 512000) { toast(T('st.import_big'), 'bad'); return; }
      let parsed;
      try { parsed = JSON.parse(await f.text()); } catch { toast(T('st.pack_invalid'), 'bad'); return; }
      try {
        const r = await api(packBase, { method: 'POST', body: { mode: packMode.value, pack: parsed } });
        toast(T('st.pack_imported', { added: r.added, updated: r.updated, skipped: r.skipped, total: r.total }), 'ok');
        render(r.items);
      } catch (e) { toast(e.message, 'bad'); }
    } });
    let dlg = null;
    dlg = modal('gloss-dialog', container,
      h('h3', { text: T('st.gloss_title', { name: name || T('st.work') }) }),
      h('form', { class: 'gloss-form', onsubmit: (e) => { e.preventDefault(); add(); } }, src, tgt, note,
        h('button', { class: 'btn primary', type: 'submit', id: 'gloss-add', text: T('common.add') })),
      h('small', { class: 'muted', text: T('st.gloss_note') }),
      list,
      h('div', { class: 'gloss-pack-row' },
        h('a', { class: 'btn ghost gloss-pack-btn', id: 'gloss-pack-export', href: packBase, download: `aiyori-glossary-${mediaId}.json` },
          exportSvg(), h('span', { text: T('st.export_pack') })),
        h('button', { class: 'btn ghost gloss-pack-btn', type: 'button', id: 'gloss-pack-import', onclick: () => packFileIn.click() },
          importSvg(), h('span', { text: T('st.import_pack') })),
        packMode,
        packFileIn),
      h('div', { class: 'dlg-actions' },
        h('span', { class: 'inline' },
          h('a', { class: 'btn ghost', id: 'gloss-export', href: `${base}/export`, download: `aiyori-glossario-${mediaId}.csv`, text: T('st.export_csv') }),
          h('button', { class: 'btn ghost', type: 'button', id: 'gloss-import', text: T('st.import_csv'), onclick: () => fileIn.click() }),
          fileIn),
        h('button', { class: 'btn', type: 'button', text: T('common.close'), onclick: () => dlg.close() })));
    load();
    src.focus();
  }

  // ---------- flashcards ----------
  async function dueStats() {
    try {
      const r = await api('/api/vocab/due?limit=1');
      return { count: r.count, today: r.reviewed_today || 0, stats: r.stats || null };
    } catch { return { count: 0, today: 0, stats: null }; }
  }
  const dueCount = async () => (await dueStats()).count;

  async function openReview(onDone) {
    let queue;
    try { queue = (await api('/api/vocab/due?limit=200')).items; } catch (e) { toast(e.message, 'bad'); return; }
    if (!queue.length) { toast(T('st.nothing_due'), 'ok'); return; }
    const total = queue.length;
    let done = 0; let flipped = false; let busy = false;
    const counter = h('span', { class: 'muted', id: 'fc-count' });
    // cartão com duas faces empilhadas (grid) e flip 3D via classe .flipped (só transform)
    const frontFace = h('div', { class: 'fc-face fc-front' });
    const backFace = h('div', { class: 'fc-face fc-back', 'aria-hidden': 'true' });
    const card = h('div', { class: 'fc-card', id: 'fc-card', tabindex: '0', role: 'button', 'aria-label': T('st.flip') },
      h('div', { class: 'fc-inner' }, frontFace, backFace));
    const actions = h('div', { class: 'fc-actions', id: 'fc-actions' });
    const line = (text, cls) => (text ? h('p', { class: cls || '', text }) : null);
    const setFlip = (on, animate = true) => {
      if (!animate) { card.classList.add('no-anim'); void card.offsetWidth; }
      card.classList.toggle('flipped', on);
      backFace.setAttribute('aria-hidden', String(!on)); frontFace.setAttribute('aria-hidden', String(on));
      if (!animate) requestAnimationFrame(() => card.classList.remove('no-anim'));
    };

    const show = () => {
      counter.textContent = T('st.progress', { done, total, queue: queue.length });
      if (!queue.length) {
        setFlip(false, false);
        put(frontFace, h('div', { class: 'fc-term', text: T('st.done') }), h('p', { class: 'muted', text: T('st.done_note') }));
        put(backFace);
        put(actions, h('button', { class: 'btn primary', type: 'button', text: T('common.close'), onclick: () => dlg.close() }));
        return;
      }
      const it = queue[0];
      const term = it.termo || it.frase;
      const head = () => [
        h('div', { class: 'fc-term', lang: it.idioma_origem || null, text: term }),
        it.frase && it.frase !== term ? h('p', { class: 'fc-ctx', lang: it.idioma_origem || null, text: it.frase }) : null,
        h('button', { class: 'icon', type: 'button', title: T('st.listen'), 'aria-label': T('st.listen'), onclick: (e) => { e.stopPropagation(); speak(term, it.idioma_origem); } }, speakSvgIcon())];
      if (!flipped) {
        setFlip(false, false);
        put(frontFace, head(), h('p', { class: 'fc-hint muted', text: T('st.tap') }));
        put(backFace, head(), h('hr'),
          line(it.traducao, 'fc-answer'), line(it.pronunciacao, 'muted'), line(it.literal ? `Literal: ${it.literal}` : '', 'muted'),
          line(it.nota), line(it.traducao_frase && it.traducao_frase !== it.traducao ? it.traducao_frase : '', 'muted'),
          line(it.exemplo ? `${T('st.example', { text: it.exemplo })}${it.exemplo_traducao ? ` — ${it.exemplo_traducao}` : ''}` : '', 'muted'),
          line([it.titulo, it.tempo].filter(Boolean).join(' · '), 'muted'));
        put(actions, h('button', { class: 'btn primary', type: 'button', id: 'fc-flip', text: T('st.show'), onclick: flip }));
        return;
      }
      setFlip(true);
      const rate = (text, rating, cls, key) => h('button', { class: `btn ${cls}`, type: 'button', id: `fc-${rating}`,
        onclick: () => review(rating) }, h('span', { text }), h('kbd', { text: String(key) }));
      put(actions, rate(T('st.again'), 'again', 'bad', 1), rate(T('st.good'), 'good', '', 2), rate(T('st.easy'), 'easy', 'primary', 3));
    };
    const flip = () => { if (queue.length && !flipped) { flipped = true; show(); } };
    const review = async (rating) => {
      if (busy || !flipped || !queue.length) return;
      busy = true;
      const it = queue[0];
      try {
        await api(`/api/vocab/${encodeURIComponent(it.id)}/review`, { method: 'POST', body: { rating } });
        queue.shift();
        if (rating === 'again') queue.push(it);   // errou: volta no fim desta sessão
        else done++;
        flipped = false;
        show();
      } catch (e) { toast(e.message, 'bad'); }
      busy = false;
    };

    const dlg = modal('fc-dialog', null, h('div', { class: 'row-head' }, h('h3', { text: T('st.review_title') }), counter), card, actions,
      h('small', { class: 'muted fc-keys', text: T('st.keys') }));
    card.addEventListener('click', flip);
    dlg.addEventListener('keydown', (e) => {
      if (e.target.tagName === 'BUTTON' && (e.key === ' ' || e.key === 'Enter')) return;
      if (e.key === ' ') { e.preventDefault(); flip(); }
      else if (flipped && ['1', '2', '3'].includes(e.key)) { e.preventDefault(); review(['again', 'good', 'easy'][Number(e.key) - 1]); }
    });
    dlg.addEventListener('close', () => { if (onDone) onDone(); });
    show();
    card.focus();
  }

  window.AiyoriStudy = { openGlossary, openReview, dueCount, dueStats };
})();
