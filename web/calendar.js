/* Aiyori Hub — Calendário de Lançamentos (modos Semanal e Mensal, estilo Seanime).
   Usa window.AiyoriHub (api, h, put, title, cover, go, setBackdrop, fadeImg, animateIn, hasLocalEpisode). */
'use strict';

(() => {
  const T = (key, params) => window.t(key, params);
  // nomes de mês e de dia no idioma da interface (Intl); a semana começa na segunda
  const loc = () => window.AiyoriI18n.lang;
  const cap = (s) => s.replace(/\.$/, '').replace(/^./, (c) => c.toLocaleUpperCase(loc()));
  const monthNames = (style) => Array.from({ length: 12 }, (_, i) => cap(new Date(2024, i, 1).toLocaleDateString(loc(), { month: style })));
  const MONTHS = { at: (i) => monthNames('long')[i] };
  const SHORT_MONTHS = { at: (i) => monthNames('short')[i] };
  const weekdayNames = () => Array.from({ length: 7 }, (_, i) => cap(new Date(2024, 0, 1 + i).toLocaleDateString(loc(), { weekday: 'short' })));
  const MAX_CELL_ITEMS = 4;
  const MAX_WEEK_ITEMS = 10;
  const MAX_AGENDA_ITEMS = 6;
  const MODE_KEY = 'aiyori-hub-cal-mode';

  const pad2 = (n) => String(n).padStart(2, '0');
  const dateKey = (y, m, d) => `${y}-${pad2(m)}-${pad2(d)}`;
  const dateKeyOf = (dt) => dateKey(dt.getFullYear(), dt.getMonth() + 1, dt.getDate());

  function localNoon(d = new Date()) {
    return new Date(d.getFullYear(), d.getMonth(), d.getDate(), 12, 0, 0, 0);
  }
  function addDays(d, n) {
    const out = new Date(d.getTime());
    out.setDate(out.getDate() + n);
    return out;
  }
  function mondayOf(d) {
    const offset = (d.getDay() + 6) % 7; // 0 = Seg .. 6 = Dom
    return addDays(d, -offset);
  }
  function formatWeekRange(mon, sun) {
    const d1 = mon.getDate();
    const d2 = sun.getDate();
    const m1 = SHORT_MONTHS.at(mon.getMonth());
    const m2 = SHORT_MONTHS.at(sun.getMonth());
    const y1 = mon.getFullYear();
    const y2 = sun.getFullYear();
    if (y1 !== y2) return `${d1} ${m1} ${y1} – ${d2} ${m2} ${y2}`;
    if (mon.getMonth() !== sun.getMonth()) return `${d1} ${m1} – ${d2} ${m2} ${y2}`;
    return `${d1} – ${d2} ${m2} ${y2}`;
  }

  let anchor = localNoon();
  let curScope = 'all';
  let curMode = localStorage.getItem(MODE_KEY) === 'week' ? 'week' : 'month';

  function shiftPeriod(delta) {
    if (curMode === 'week') {
      anchor = addDays(anchor, delta * 7);
    } else {
      anchor = new Date(anchor.getFullYear(), anchor.getMonth() + delta, 15, 12, 0, 0, 0);
    }
  }

  function groupAllByLocalDay(items) {
    const map = new Map();
    const seen = new Set();
    const sorted = [...(items || [])].sort((a, b) => (a.airingAt || 0) - (b.airingAt || 0));
    for (const it of sorted) {
      if (!it.airingAt || !it.media) continue;
      const uid = it.id || `${it.media.id}-${it.episode}-${it.airingAt}`;
      if (seen.has(uid)) continue;
      seen.add(uid);
      const dt = new Date(it.airingAt * 1000);
      const key = dateKeyOf(dt);
      if (!map.has(key)) map.set(key, []);
      map.get(key).push({ ...it, _time: `${pad2(dt.getHours())}:${pad2(dt.getMinutes())}` });
    }
    return map;
  }

  function eventNode(it, hub, extraCls = '', onPick = null) {
    const { h, title, cover, go, fadeImg, hasLocalEpisode } = hub;
    const m = it.media;
    const img = cover(m);
    const have = hasLocalEpisode && hasLocalEpisode(m.id, it.episode);
    return h('button', { class: `cal-ev${extraCls ? ' ' + extraCls : ''}${have ? ' have' : ''}`, type: 'button',
      title: `${title(m)} — ${T('cal.ep', { n: it.episode })} (${it._time})${have ? ` · ${T('cal.in_library')}` : ''}`,
      onclick: () => { if (onPick) onPick(); go(`#/media/${m.id}`); } },
    img ? fadeImg({ src: img, alt: '' }) : h('span', { class: 'cal-ev-ph', text: '◫' }),
    h('span', { class: 'cal-ev-info' },
      h('b', { text: title(m) }),
      h('span', { class: 'cal-ev-meta' },
        h('span', { class: 'cal-time', text: it._time }),
        h('span', { class: 'cal-ep', text: T('cal.ep', { n: it.episode }) }),
        have ? h('span', { class: 'cal-have', title: T('cal.in_library'), text: '✓' }) : null)));
  }

  function openDayModal(dayTitle, evs, hub) {
    const { h } = hub;
    const dlg = h('dialog', { class: 'glass cal-day-dlg' });
    const close = () => dlg.close();
    dlg.append(h('div', { class: 'dlg' },
      h('div', { class: 'cal-dlg-head' },
        h('div', { class: 'inline' },
          h('h3', { text: dayTitle }),
          h('span', { class: 'count', text: T('cal.n_releases', { n: evs.length }) })),
        h('button', { class: 'icon', type: 'button', 'aria-label': T('common.close'), text: '✕', onclick: close })),
      h('div', { class: 'cal-dlg-list' }, evs.map((it) => eventNode(it, hub, 'cal-ev-lg', close)))));
    dlg.addEventListener('close', () => dlg.remove());
    dlg.addEventListener('click', (e) => { if (e.target === dlg) close(); });
    document.body.append(dlg);
    dlg.showModal();
  }

  async function viewCalendar(view) {
    const hub = window.AiyoriHub;
    const { api, h, put, setBackdrop, animateIn } = hub;
    setBackdrop(null);

    const body = h('div', { class: 'cal-body' });
    const periodLabel = h('strong', { class: 'cal-month-label', id: 'cal-period-label' });
    const btnWeek = h('button', { class: 'cal-sc-btn', id: 'cal-mode-week', type: 'button', text: T('cal.week') });
    const btnMonth = h('button', { class: 'cal-sc-btn', id: 'cal-mode-month', type: 'button', text: T('cal.month') });
    const btnAll = h('button', { class: 'cal-sc-btn', type: 'button', text: T('cal.all') });
    const btnList = h('button', { class: 'cal-sc-btn', type: 'button', text: T('cal.mine') });
    const prevBtn = h('button', { class: 'icon', id: 'cal-prev', type: 'button', title: T('cal.prev'), 'aria-label': T('cal.prev'), text: '←' });
    const nextBtn = h('button', { class: 'icon', id: 'cal-next', type: 'button', title: T('cal.next'), 'aria-label': T('cal.next'), text: '→' });
    const todayBtn = h('button', { class: 'btn ghost small', id: 'cal-today', type: 'button', text: T('cal.today') });

    const syncControls = () => {
      btnWeek.classList.toggle('on', curMode === 'week');
      btnMonth.classList.toggle('on', curMode === 'month');
      btnAll.classList.toggle('on', curScope === 'all');
      btnList.classList.toggle('on', curScope === 'list');
    };

    let reqSeq = 0;
    const load = async () => {
      const mySeq = ++reqSeq;
      syncControls();
      const mon = mondayOf(anchor);
      const sun = addDays(mon, 6);
      const curYear = anchor.getFullYear();
      const curMonth = anchor.getMonth() + 1;
      periodLabel.textContent = curMode === 'week'
        ? formatWeekRange(mon, sun)
        : `${MONTHS.at(curMonth - 1)} ${curYear}`;

      put(body, h('div', { class: 'loading' }, h('span', { class: 'spin' }), T('cal.loading')));

      const pairs = curMode === 'week'
        ? [[mon.getFullYear(), mon.getMonth() + 1], [sun.getFullYear(), sun.getMonth() + 1]]
          .filter(([y, m], idx, arr) => idx === 0 || arr[0][0] !== y || arr[0][1] !== m)
        : [[curYear, curMonth]];

      let responses;
      try {
        responses = await Promise.all(pairs.map(([y, m]) => api(`/api/anilist/schedule?year=${y}&month=${m}&scope=${curScope}`)));
      } catch (e) {
        if (mySeq !== reqSeq) return;
        put(body, h('div', { class: 'empty glass' }, h('p', { text: T('cal.load_error', { err: e.message }) }),
          h('button', { class: 'btn', type: 'button', onclick: load, text: T('cal.retry') })));
        return;
      }
      if (mySeq !== reqSeq) return;

      const mergedItems = responses.flatMap((r) => r.items || []);
      const anyError = responses.find((r) => r.error)?.error || null;
      const isOffline = responses.some((r) => r.offline || r.cached);

      if (anyError && !mergedItems.length) {
        put(body, h('div', { class: 'empty glass' }, h('p', { text: T('cal.anilist_down', { err: anyError }) }),
          h('button', { class: 'btn', type: 'button', onclick: load, text: T('cal.retry') })));
        return;
      }

      const todayKey = dateKeyOf(new Date());
      const byDay = groupAllByLocalDay(mergedItems);

      const gridCells = [];
      const agendaDays = [];

      if (curMode === 'week') {
        const weekDates = Array.from({ length: 7 }, (_, i) => addDays(mon, i));
        const hasAnyInWeek = weekDates.some((d) => (byDay.get(dateKeyOf(d)) || []).length > 0);
        if (curScope === 'list' && !hasAnyInWeek) {
          put(body, h('div', { class: 'empty glass' },
            h('p', { text: T('cal.empty_week') }),
            h('button', { class: 'btn primary', type: 'button', text: T('cal.see_all'), onclick: () => { curScope = 'all'; load(); } })));
          return;
        }
        weekDates.forEach((dt, i) => {
          const k = dateKeyOf(dt);
          const isToday = k === todayKey;
          const evs = byDay.get(k) || [];
          const dow = weekdayNames()[i];
          const dNum = dt.getDate();
          const mNum = dt.getMonth() + 1;
          const dayTitle = `${dow}, ${pad2(dNum)}/${pad2(mNum)}/${dt.getFullYear()}`;
          const visibleEvs = evs.slice(0, MAX_WEEK_ITEMS);
          const hiddenCount = Math.max(0, evs.length - MAX_WEEK_ITEMS);

          gridCells.push(h('div', { class: 'cal-dow', text: `${dow} · ${pad2(dNum)}/${pad2(mNum)}` }));
          agendaDays.push({ dt, k, isToday, evs, dow, dNum, mNum, dayTitle });
          // guardamos células abaixo dos cabeçalhos após montar os 7 cabeçalhos
          weekDates[i]._cell = h('div', { class: `cal-cell week-cell${isToday ? ' today' : ''}` },
            h('div', { class: 'cal-cell-head' },
              h('span', { class: `cal-num${isToday ? ' today' : ''}`, text: String(dNum) }),
              evs.length ? h('span', { class: 'cal-cnt', text: String(evs.length) }) : null),
            evs.length ? h('div', { class: 'cal-items' },
              visibleEvs.map((it) => eventNode(it, hub)),
              hiddenCount ? h('button', { class: 'cal-more-btn', type: 'button', text: T('cal.more', { n: hiddenCount }),
                onclick: () => openDayModal(dayTitle, evs, hub) }) : null)
              : h('div', { class: 'muted small cal-empty-day', text: T('cal.no_eps') }));
        });
        weekDates.forEach((dt) => gridCells.push(dt._cell));
      } else {
        const monthHasAny = [...byDay.keys()].some((k) => k.startsWith(`${curYear}-${pad2(curMonth)}-`));
        if (curScope === 'list' && !monthHasAny) {
          put(body, h('div', { class: 'empty glass' },
            h('p', { text: T('cal.empty_month') }),
            h('button', { class: 'btn primary', type: 'button', text: T('cal.see_all'), onclick: () => { curScope = 'all'; load(); } })));
          return;
        }
        weekdayNames().forEach((w) => gridCells.push(h('div', { class: 'cal-dow', text: w })));
        const first = new Date(curYear, curMonth - 1, 1);
        const startOffset = (first.getDay() + 6) % 7;
        const daysInMonth = new Date(curYear, curMonth, 0).getDate();
        const prevDays = new Date(curYear, curMonth - 1, 0).getDate();
        const totalCells = Math.ceil((startOffset + daysInMonth) / 7) * 7;

        for (let i = 0; i < totalCells; i++) {
          let dayNum;
          let isOther = false;
          let k = '';
          if (i < startOffset) {
            dayNum = prevDays - startOffset + 1 + i;
            isOther = true;
          } else if (i >= startOffset + daysInMonth) {
            dayNum = i - (startOffset + daysInMonth) + 1;
            isOther = true;
          } else {
            dayNum = i - startOffset + 1;
            k = dateKey(curYear, curMonth, dayNum);
          }
          const isToday = !isOther && k === todayKey;
          const evs = !isOther ? (byDay.get(k) || []) : [];
          const dow = weekdayNames()[i % 7];
          const dayTitle = `${dow}, ${pad2(dayNum)}/${pad2(curMonth)}/${curYear}`;
          const visibleEvs = evs.slice(0, MAX_CELL_ITEMS);
          const hiddenCount = Math.max(0, evs.length - MAX_CELL_ITEMS);

          gridCells.push(h('div', { class: `cal-cell${isOther ? ' other' : ''}${isToday ? ' today' : ''}` },
            h('div', { class: 'cal-cell-head' },
              h('span', { class: `cal-num${isToday ? ' today' : ''}`, text: String(dayNum) }),
              evs.length ? h('span', { class: 'cal-cnt', text: String(evs.length) }) : null),
            evs.length ? h('div', { class: 'cal-items' },
              visibleEvs.map((it) => eventNode(it, hub)),
              hiddenCount ? h('button', { class: 'cal-more-btn', type: 'button', text: T('cal.more', { n: hiddenCount }),
                onclick: () => openDayModal(dayTitle, evs, hub) }) : null) : null));

          if (!isOther && (evs.length || isToday)) {
            agendaDays.push({ k, isToday, evs, dow, dNum: dayNum, mNum: curMonth, dayTitle });
          }
        }
      }

      const agendaNodes = agendaDays.map(({ isToday, evs, dow, dNum, mNum, dayTitle }) => {
        const agVisible = evs.slice(0, MAX_AGENDA_ITEMS);
        const agHidden = Math.max(0, evs.length - MAX_AGENDA_ITEMS);
        return h('div', { class: `cal-ag-day glass${isToday ? ' today' : ''}` },
          h('div', { class: 'cal-ag-head' },
            h('span', { class: `cal-num${isToday ? ' today' : ''}`, text: String(dNum) }),
            h('b', { text: `${dow}, ${pad2(dNum)}/${pad2(mNum)}` }),
            isToday ? h('span', { class: 'chip accent', text: T('cal.today') }) : null,
            evs.length ? h('span', { class: 'count', text: String(evs.length) }) : null),
          evs.length ? h('div', { class: 'cal-items' },
            agVisible.map((it) => eventNode(it, hub)),
            agHidden ? h('button', { class: 'cal-more-btn', type: 'button', text: T('cal.more', { n: agHidden }),
              onclick: () => openDayModal(dayTitle, evs, hub) }) : null)
            : h('div', { class: 'muted small', text: T('cal.no_day') }));
      });

      const offlineBanner = isOffline
        ? h('div', { class: 'cal-warn' },
          h('span', { class: 'chip', text: T('cal.offline_cached') }),
          h('button', { class: 'btn ghost sm', type: 'button', id: 'cal-refresh-btn', text: T('cal.refresh'), onclick: () => load() }))
        : null;

      put(body, offlineBanner,
        h('div', { class: `cal-grid${curMode === 'week' ? ' week-mode' : ''}`, role: 'grid',
          'aria-label': T('cal.aria', { label: periodLabel.textContent }) }, gridCells),
        h('div', { class: 'cal-agenda' }, agendaNodes.length ? agendaNodes
          : h('div', { class: 'empty glass', text: T('cal.none_period') })));
      animateIn(body);
    };

    prevBtn.addEventListener('click', () => { shiftPeriod(-1); load(); });
    nextBtn.addEventListener('click', () => { shiftPeriod(1); load(); });
    todayBtn.addEventListener('click', () => { anchor = localNoon(); load(); });
    btnWeek.addEventListener('click', () => {
      if (curMode !== 'week') { curMode = 'week'; localStorage.setItem(MODE_KEY, 'week'); load(); }
    });
    btnMonth.addEventListener('click', () => {
      if (curMode !== 'month') { curMode = 'month'; localStorage.setItem(MODE_KEY, 'month'); load(); }
    });
    btnAll.addEventListener('click', () => { if (curScope !== 'all') { curScope = 'all'; load(); } });
    btnList.addEventListener('click', () => { if (curScope !== 'list') { curScope = 'list'; load(); } });

    put(view,
      h('div', { class: 'cal-head' },
        h('div', { class: 'cal-title-wrap' },
          h('h2', { text: T('cal.title') }),
          h('p', { class: 'muted', text: T('cal.sub') })),
        h('div', { class: 'cal-controls' },
          h('div', { class: 'cal-nav' }, prevBtn, periodLabel, nextBtn, todayBtn),
          h('div', { class: 'cal-scope', role: 'group', 'aria-label': T('cal.view_mode') }, btnWeek, btnMonth),
          h('div', { class: 'cal-scope', role: 'group', 'aria-label': T('cal.filter') }, btnAll, btnList))),
      body);

    await load();
  }

  window.AiyoriCalendar = { viewCalendar };
})();
