'use strict';
/* Aiyori Hub — Aba unificada de Plugins (#/plugins e #/movies/plugins).
 * Instalação em 1 clique de indexadores declarativos de Anime e addons de Cinema (Stremio),
 * registros JSON externos, importação .json e teste de conexão. DOM seguro via h()/put()/textContent. */
(() => {
  const H = () => window.AiyoriHub;
  const h = (...a) => H().h(...a);
  const put = (...a) => H().put(...a);
  const api = (...a) => H().api(...a);
  const toast = (...a) => H().toast(...a);
  const T = (k, p) => window.t(k, p);

  const svg = (paths, vb = '0 0 24 24') => {
    const el = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    el.setAttribute('class', 'ico-svg');
    el.setAttribute('viewBox', vb);
    el.setAttribute('aria-hidden', 'true');
    for (const [tag, attrs] of paths) {
      const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      el.appendChild(node);
    }
    return el;
  };

  const ICO_LINK = () => svg([
    ['path', { d: 'M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71' }],
    ['path', { d: 'M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71' }],
  ]);
  const ICO_UPLOAD = () => svg([
    ['path', { d: 'M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4' }],
    ['polyline', { points: '17 8 12 3 7 8' }],
    ['line', { x1: '12', y1: '3', x2: '12', y2: '15' }],
  ]);
  const ICO_LIST = () => svg([
    ['line', { x1: '8', y1: '6', x2: '21', y2: '6' }],
    ['line', { x1: '8', y1: '12', x2: '21', y2: '12' }],
    ['line', { x1: '8', y1: '18', x2: '21', y2: '18' }],
    ['line', { x1: '3', y1: '6', x2: '3.01', y2: '6' }],
    ['line', { x1: '3', y1: '12', x2: '3.01', y2: '12' }],
    ['line', { x1: '3', y1: '18', x2: '3.01', y2: '18' }],
  ]);

  const kindLabel = (kind) => {
    if (kind === 'cinema_addon') return T('plg.kind_cinema_addon');
    if (kind === 'subtitle_provider') return T('plg.kind_subtitle_provider');
    return T('plg.kind_anime_indexer');
  };

  const scopeLabel = (scope) => {
    if (scope === 'cinema') return T('plg.scope_cinema');
    if (scope === 'both') return T('plg.scope_both');
    return T('plg.scope_anime');
  };

  const sourceLabel = (item) => {
    if (item.source === 'builtin') return T('plg.src_builtin');
    if (item.source === 'registry') return item.registry_name || T('plg.src_registry');
    if (item.source === 'legacy') return T('plg.src_legacy');
    return T('plg.src_custom');
  };

  const healthLabel = (status, latencyMs) => {
    if (status === 'ok') {
      return latencyMs != null ? T('plg.health_ok_ms', { ms: latencyMs }) : T('plg.health_ok');
    }
    if (status === 'error') return T('plg.health_err');
    return T('plg.health_unknown');
  };

  function matchesQuery(item, q) {
    if (!q) return true;
    const hay = [item.name, item.id, item.description, item.host, item.adapter, ...(item.tags || [])]
      .filter(Boolean).join(' ').toLowerCase();
    return hay.includes(q);
  }

  function matchesScope(itemScope, filterScope) {
    if (filterScope === 'all') return true;
    return itemScope === filterScope || itemScope === 'both';
  }

  function openDialog(dlg, onCleanup) {
    document.body.appendChild(dlg);
    const close = () => {
      try { if (dlg.open) dlg.close(); } catch { /* noop */ }
      dlg.remove();
    };
    dlg.addEventListener('close', () => dlg.remove(), { once: true });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) close(); });
    if (typeof onCleanup === 'function') onCleanup(close);
    dlg.showModal();
    return close;
  }

  async function view(root, opts = {}) {
    const mode = opts.mode === 'cinema' ? 'cinema' : 'anime';
    const queryParams = opts.queryParams || new URLSearchParams();
    const { signal } = H().viewScope;
    H().setBackdrop(null, mode === 'cinema' ? 'cinema' : undefined);

    if (window.AiyoriPrefs) await window.AiyoriPrefs.load();
    if (!root.isConnected || signal.aborted) return;
    const isLocal = window.AiyoriPrefs ? window.AiyoriPrefs.isLocal() : true;

    const state = {
      tab: queryParams.get('tab') === 'installed' ? 'installed' : 'catalog',
      scope: ['anime', 'cinema', 'all'].includes(queryParams.get('scope')) ? queryParams.get('scope') : mode,
      q: '',
      catalog: [],
      installed: [],
      registries: [],
      summary: { total: 0, enabled: 0, healthy: 0, error: 0 },
      healthMeta: new Map(),
      openClosers: new Set(),
    };

    H().viewScope.onAbort(() => {
      for (const close of Array.from(state.openClosers)) close();
      state.openClosers.clear();
    });

    const trackDialog = (dlg) => {
      const close = openDialog(dlg, (c) => state.openClosers.add(c));
      dlg.addEventListener('close', () => state.openClosers.delete(close), { once: true });
      return close;
    };

    // ---- cabeçalho & barra de ações ----
    const summaryEl = h('div', { class: 'plg-summary', id: 'plg-summary' });
    const fileInput = h('input', {
      type: 'file',
      id: 'plg-file-input',
      accept: '.json,application/json',
      hidden: true,
    });

    const urlBtn = h('button', {
      class: 'btn ghost plg-act-btn',
      type: 'button',
      id: 'plg-btn-url',
      disabled: !isLocal ? true : null,
      onclick: () => openUrlDialog(),
    }, ICO_LINK(), h('span', { text: T('plg.install_url') }));

    const importBtn = h('button', {
      class: 'btn ghost plg-act-btn',
      type: 'button',
      id: 'plg-btn-import',
      disabled: !isLocal ? true : null,
      onclick: () => fileInput.click(),
    }, ICO_UPLOAD(), h('span', { text: T('plg.import_json') }));

    const regBtn = h('button', {
      class: 'btn ghost plg-act-btn',
      type: 'button',
      id: 'plg-btn-registries',
      onclick: () => openRegistriesDialog(),
    }, ICO_LIST(), h('span', { text: T('plg.manage_registries') }));

    fileInput.addEventListener('change', async () => {
      const file = fileInput.files && fileInput.files[0];
      fileInput.value = '';
      if (!file) return;
      if (file.size > 128 * 1024) {
        toast(T('plg.err_too_big'), 'bad');
        return;
      }
      let parsed;
      try {
        parsed = JSON.parse(await file.text());
      } catch {
        toast(T('plg.err_bad_json'), 'bad');
        return;
      }
      try {
        const res = await api('/api/plugins/install', {
          method: 'POST',
          body: { manifest: parsed, scope: state.scope === 'all' ? mode : state.scope },
        });
        toast(T('plg.installed_toast', { name: res.plugin.name }), 'ok');
        await loadAll();
        setTab('installed');
      } catch (e) {
        toast(e.message, 'bad');
      }
    });

    const header = h('div', { class: 'plg-head' },
      h('div', { class: 'plg-head-text' },
        h('h2', { text: T('plg.title') }),
        h('p', { class: 'muted', text: T('plg.desc') })),
      h('div', { class: 'plg-actions' }, urlBtn, importBtn, regBtn, fileInput));

    const localBanner = isLocal ? null : h('div', { class: 'plg-notice glass', role: 'status', text: T('plg.local_only') });

    // ---- abas e filtros ----
    const installedCount = h('span', { class: 'plg-tab-count', id: 'plg-inst-count', text: '0' });
    const tabCatBtn = h('button', {
      type: 'button',
      class: 'plg-tab',
      role: 'tab',
      id: 'plg-tab-catalog',
      'aria-controls': 'plg-pane-catalog',
      text: T('plg.tab_catalog'),
      onclick: () => setTab('catalog'),
    });
    const tabInstBtn = h('button', {
      type: 'button',
      class: 'plg-tab',
      role: 'tab',
      id: 'plg-tab-installed',
      'aria-controls': 'plg-pane-installed',
      onclick: () => setTab('installed'),
    }, h('span', { text: T('plg.tab_installed') }), installedCount);
    const tabsBar = h('div', { class: 'plg-tabs', role: 'tablist', 'aria-label': T('plg.title') }, tabCatBtn, tabInstBtn);

    const searchIn = h('input', {
      type: 'search',
      id: 'plg-search',
      class: 'plg-search-input',
      placeholder: T('plg.search_ph'),
      autocomplete: 'off',
      spellcheck: 'false',
      'aria-label': T('plg.search_ph'),
    });
    searchIn.addEventListener('input', () => {
      state.q = searchIn.value.trim().toLowerCase();
      render();
    });

    const scopeBtns = ['anime', 'cinema', 'all'].map((sc) => h('button', {
      type: 'button',
      class: 'plg-scope-pill',
      'data-scope': sc,
      text: sc === 'all' ? T('plg.scope_all') : scopeLabel(sc),
      onclick: () => {
        state.scope = sc;
        syncScopePills();
        render();
      },
    }));
    const scopeBar = h('div', { class: 'plg-scopes', role: 'group', 'aria-label': T('plg.scope_label') }, scopeBtns);

    const filtersBar = h('div', { class: 'plg-filters' },
      h('div', { class: 'plg-search-wrap' }, searchIn),
      scopeBar);

    const catPane = h('div', { class: 'plg-pane', role: 'tabpanel', id: 'plg-pane-catalog', 'aria-labelledby': 'plg-tab-catalog' });
    const instPane = h('div', { class: 'plg-pane', role: 'tabpanel', id: 'plg-pane-installed', 'aria-labelledby': 'plg-tab-installed' });

    const syncScopePills = () => {
      for (const b of scopeBtns) {
        const on = b.dataset.scope === state.scope;
        b.classList.toggle('active', on);
        b.setAttribute('aria-pressed', String(on));
      }
    };

    const setTab = (tab) => {
      state.tab = tab === 'installed' ? 'installed' : 'catalog';
      const isCat = state.tab === 'catalog';
      tabCatBtn.setAttribute('aria-selected', String(isCat));
      tabInstBtn.setAttribute('aria-selected', String(!isCat));
      catPane.hidden = !isCat;
      instPane.hidden = isCat;
    };

    // ---- renderização dos cards ----
    const renderBadges = (item) => h('div', { class: 'plg-badges' },
      h('span', { class: 'plg-pill', text: kindLabel(item.kind) }),
      h('span', { class: 'plg-pill scope', text: scopeLabel(item.scope) }),
      item.version ? h('span', { class: 'plg-pill ver', text: `v${item.version}` }) : null,
      item.official ? h('span', { class: 'plg-pill official', text: T('plg.official') }) : null,
      item.nsfw ? h('span', { class: 'plg-pill warn', text: 'NSFW' }) : null);

    const renderCatalogCard = (item) => {
      let actionEl;
      if (item.installed && item.update_available) {
        actionEl = h('button', {
          type: 'button',
          class: 'btn primary plg-btn-sm',
          disabled: !isLocal ? true : null,
          text: T('plg.update'),
          onclick: async (e) => {
            const btn = e.currentTarget;
            btn.disabled = true;
            btn.textContent = T('plg.updating');
            try {
              const r = await api(`/api/plugins/${encodeURIComponent(item.id)}/update`, { method: 'POST' });
              toast(T('plg.updated_toast', { name: r.plugin.name, v: r.version }), 'ok');
              await loadAll();
            } catch (err) {
              toast(err.message, 'bad');
              btn.disabled = false;
              btn.textContent = T('plg.update');
            }
          },
        });
      } else if (item.installed) {
        actionEl = h('span', { class: 'plg-installed-pill', text: T('plg.installed') });
      } else {
        actionEl = h('button', {
          type: 'button',
          class: 'btn primary plg-btn-sm plg-install-btn',
          disabled: !isLocal ? true : null,
          text: T('plg.install'),
          onclick: async (e) => {
            const btn = e.currentTarget;
            btn.disabled = true;
            btn.textContent = T('plg.installing');
            try {
              const r = await api('/api/plugins/install', {
                method: 'POST',
                body: { catalog_id: item.id, scope: item.scope },
              });
              toast(T('plg.installed_toast', { name: r.plugin.name }), 'ok');
              await loadAll();
            } catch (err) {
              toast(err.message, 'bad');
              btn.disabled = false;
              btn.textContent = T('plg.install');
            }
          },
        });
      }

      return h('article', { class: 'plg-card glass', 'data-plugin-id': item.id },
        h('div', { class: 'plg-card-top' },
          h('div', { class: 'plg-card-title-wrap' },
            h('h3', { class: 'plg-card-title', text: item.name }),
            h('span', { class: 'plg-origin', text: `${sourceLabel(item)}${item.host ? ` · ${item.host}` : ''}` })),
          actionEl),
        item.description ? h('p', { class: 'plg-card-desc', text: item.description }) : null,
        renderBadges(item));
    };

    const renderInstalledCard = (p) => {
      const meta = state.healthMeta.get(p.id) || {};
      const status = meta.status || p.health_status || 'unknown';
      const healthDot = h('span', { class: `plg-health-dot ${status}`, 'aria-hidden': 'true' });
      const healthText = h('span', { class: 'plg-health-text', text: healthLabel(status, meta.latency_ms) });
      const card = h('article', { class: `plg-card plg-inst-card glass${p.enabled ? '' : ' off'}`, 'data-plugin-id': p.id });

      const toggle = h('input', {
        type: 'checkbox',
        role: 'switch',
        'aria-label': `${T('plg.enable')}: ${p.name}`,
        disabled: !isLocal ? true : null,
      });
      toggle.checked = Boolean(p.enabled);
      toggle.addEventListener('change', async () => {
        const want = toggle.checked;
        toggle.disabled = true;
        try {
          const r = await api(`/api/plugins/${encodeURIComponent(p.id)}/toggle`, {
            method: 'POST',
            body: { enabled: want },
          });
          p.enabled = r.plugin.enabled;
          card.classList.toggle('off', !p.enabled);
          toast(T(p.enabled ? 'plg.enabled_toast' : 'plg.disabled_toast', { name: p.name }), 'ok');
          await loadAll();
        } catch (err) {
          toggle.checked = !want;
          toast(err.message, 'bad');
        } finally {
          if (isLocal) toggle.disabled = false;
        }
      });

      const testBtn = h('button', {
        type: 'button',
        class: 'btn ghost plg-btn-sm',
        disabled: !isLocal ? true : null,
        text: T('plg.test_conn'),
      });
      const feedback = h('p', { class: 'plg-feedback', role: 'status', 'aria-live': 'polite', hidden: true });
      testBtn.addEventListener('click', async () => {
        testBtn.disabled = true;
        testBtn.textContent = T('plg.testing');
        feedback.hidden = true;
        try {
          const r = await api(`/api/plugins/${encodeURIComponent(p.id)}/health`, { method: 'POST' });
          state.healthMeta.set(p.id, { status: r.status, latency_ms: r.latency_ms });
          p.health_status = r.status;
          healthDot.className = `plg-health-dot ${r.status}`;
          healthText.textContent = healthLabel(r.status, r.latency_ms);
          feedback.hidden = false;
          feedback.className = `plg-feedback ${r.ok ? 'ok' : 'bad'}`;
          feedback.textContent = r.ok
            ? T('plg.health_ok_ms', { ms: r.latency_ms })
            : `${T('plg.health_err')}${r.error ? `: ${r.error}` : ''}`;
        } catch (err) {
          feedback.hidden = false;
          feedback.className = 'plg-feedback bad';
          feedback.textContent = err.message;
        } finally {
          if (isLocal) testBtn.disabled = false;
          testBtn.textContent = T('plg.test_conn');
        }
      });

      const updateBtn = p.has_manifest_url ? h('button', {
        type: 'button',
        class: 'btn ghost plg-btn-sm',
        disabled: !isLocal ? true : null,
        text: T('plg.update'),
        onclick: async (e) => {
          const btn = e.currentTarget;
          btn.disabled = true;
          btn.textContent = T('plg.updating');
          try {
            const r = await api(`/api/plugins/${encodeURIComponent(p.id)}/update`, { method: 'POST' });
            toast(T(r.updated ? 'plg.updated_toast' : 'plg.up_to_date', { name: r.plugin.name, v: r.version }), 'ok');
            await loadAll();
          } catch (err) {
            toast(err.message, 'bad');
          } finally {
            if (isLocal) btn.disabled = false;
            btn.textContent = T('plg.update');
          }
        },
      }) : null;

      let armedTimer = 0;
      const removeBtn = h('button', {
        type: 'button',
        class: 'btn ghost plg-btn-sm plg-remove-btn',
        disabled: !isLocal ? true : null,
        text: T('plg.remove'),
      });
      removeBtn.addEventListener('click', async () => {
        if (!armedTimer) {
          removeBtn.textContent = T('plg.confirm_remove');
          removeBtn.classList.add('armed');
          armedTimer = setTimeout(() => {
            armedTimer = 0;
            removeBtn.textContent = T('plg.remove');
            removeBtn.classList.remove('armed');
          }, 4000);
          return;
        }
        clearTimeout(armedTimer);
        armedTimer = 0;
        removeBtn.disabled = true;
        try {
          await api(`/api/plugins/${encodeURIComponent(p.id)}`, { method: 'DELETE' });
          state.healthMeta.delete(p.id);
          toast(T('plg.removed_toast', { name: p.name }), 'ok');
          await loadAll();
        } catch (err) {
          toast(err.message, 'bad');
          if (isLocal) removeBtn.disabled = false;
        }
      });

      put(card,
        h('div', { class: 'plg-card-top' },
          h('div', { class: 'plg-card-title-wrap' },
            h('h3', { class: 'plg-card-title', text: p.name }),
            h('span', { class: 'plg-origin', text: `${sourceLabel(p)}${p.host ? ` · ${p.host}` : ''}` })),
          h('label', { class: 'switch-row plg-switch', title: T('plg.enable') },
            toggle,
            h('span', { class: 'switch', 'aria-hidden': 'true' }))),
        p.description ? h('p', { class: 'plg-card-desc', text: p.description }) : null,
        renderBadges(p),
        h('div', { class: 'plg-inst-foot' },
          h('div', { class: 'plg-health' }, healthDot, healthText),
          h('div', { class: 'plg-inst-acts' }, testBtn, updateBtn, removeBtn)),
        feedback);
      return card;
    };

    const render = () => {
      const filteredCat = state.catalog.filter((it) => matchesScope(it.scope, state.scope) && matchesQuery(it, state.q));
      const filteredInst = state.installed.filter((p) => matchesScope(p.scope, state.scope) && matchesQuery(p, state.q));

      installedCount.textContent = String(filteredInst.length);
      put(summaryEl,
        h('span', { class: 'plg-stat', text: T('plg.summary_total', { n: state.summary.total }) }),
        h('span', { class: 'plg-stat', text: T('plg.summary_enabled', { n: state.summary.enabled }) }));

      put(catPane, filteredCat.length
        ? h('div', { class: 'plg-grid' }, filteredCat.map(renderCatalogCard))
        : h('div', { class: 'empty glass', text: T('plg.empty_catalog') }));

      put(instPane, filteredInst.length
        ? h('div', { class: 'plg-grid' }, filteredInst.map(renderInstalledCard))
        : h('div', { class: 'empty glass', text: T('plg.empty_installed') }));
    };

    // ---- modais: instalar por URL & gerenciar registros ----
    function openUrlDialog() {
      const urlIn = h('input', {
        type: 'text',
        id: 'plg-url-input',
        placeholder: T('plg.url_ph'),
        autocomplete: 'off',
        spellcheck: 'false',
      });
      const scopeSel = h('select', { id: 'plg-url-scope' },
        h('option', { value: 'anime', text: T('plg.scope_anime') }),
        h('option', { value: 'cinema', text: T('plg.scope_cinema') }),
        h('option', { value: 'both', text: T('plg.scope_both') }));
      scopeSel.value = state.scope === 'all' ? mode : state.scope;
      const keyIn = h('input', {
        type: 'password',
        id: 'plg-url-apikey',
        name: 'aiyori-plugin-apikey',
        autocomplete: 'new-password',
        placeholder: T('plg.apikey_ph'),
      });
      const msg = h('p', { class: 'plg-feedback', role: 'status', 'aria-live': 'polite', hidden: true });
      const submitBtn = h('button', { class: 'btn primary', type: 'submit', text: T('plg.install') });
      const cancelBtn = h('button', { class: 'btn ghost', type: 'button', text: T('common.close') });

      const form = h('form', { class: 'dlg plg-dlg-body' },
        h('h3', { text: T('plg.install_url') }),
        h('p', { class: 'muted', text: T('plg.url_help') }),
        h('div', { class: 'field' }, h('label', { for: 'plg-url-input', text: T('plg.url_label') }), urlIn),
        h('div', { class: 'field' }, h('label', { for: 'plg-url-scope', text: T('plg.scope_label') }), scopeSel),
        h('div', { class: 'field' }, h('label', { for: 'plg-url-apikey', text: T('plg.apikey_label') }), keyIn),
        msg,
        h('div', { class: 'dlg-actions' }, cancelBtn, submitBtn));

      const dlg = h('dialog', { class: 'glass plg-dialog', id: 'plg-url-dlg' }, form);
      const close = trackDialog(dlg);
      cancelBtn.addEventListener('click', close);

      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        const url = urlIn.value.trim();
        if (!url) return;
        submitBtn.disabled = true;
        msg.hidden = true;
        try {
          const r = await api('/api/plugins/install', {
            method: 'POST',
            body: {
              manifest_url: url,
              scope: scopeSel.value,
              apikey: keyIn.value.trim(),
            },
          });
          toast(T('plg.installed_toast', { name: r.plugin.name }), 'ok');
          close();
          await loadAll();
          setTab('installed');
        } catch (err) {
          msg.hidden = false;
          msg.className = 'plg-feedback bad';
          msg.textContent = err.message;
        } finally {
          submitBtn.disabled = false;
        }
      });
    }

    function openRegistriesDialog() {
      const regList = h('div', { class: 'plg-reg-list' });
      const regUrlIn = h('input', {
        type: 'url',
        id: 'plg-reg-url',
        placeholder: 'https://example.org/registry.json',
        autocomplete: 'off',
        spellcheck: 'false',
        disabled: !isLocal ? true : null,
      });
      const regNameIn = h('input', {
        type: 'text',
        id: 'plg-reg-name',
        placeholder: T('plg.reg_name_ph'),
        disabled: !isLocal ? true : null,
      });
      const msg = h('p', { class: 'plg-feedback', role: 'status', 'aria-live': 'polite', hidden: true });
      const addBtn = h('button', { class: 'btn primary', type: 'submit', disabled: !isLocal ? true : null, text: T('plg.reg_add') });
      const refreshBtn = h('button', { class: 'btn ghost', type: 'button', disabled: !isLocal ? true : null, text: T('plg.reg_refresh') });
      const closeBtn = h('button', { class: 'btn ghost', type: 'button', text: T('common.close') });

      const drawRegs = () => {
        put(regList, state.registries.length
          ? state.registries.map((r) => h('div', { class: 'plg-reg-row' },
            h('div', { class: 'plg-reg-info' },
              h('b', { text: r.name }),
              h('small', { class: 'muted', text: `${r.url} · ${T('plg.reg_count', { n: r.count })}` })),
            h('button', {
              type: 'button',
              class: 'btn ghost plg-btn-sm plg-remove-btn',
              disabled: !isLocal ? true : null,
              text: T('plg.remove'),
              onclick: async () => {
                try {
                  await api(`/api/plugins/registries?url=${encodeURIComponent(r.url)}`, { method: 'DELETE' });
                  await loadAll();
                  drawRegs();
                } catch (err) {
                  toast(err.message, 'bad');
                }
              },
            })))
          : h('p', { class: 'muted', text: T('plg.reg_empty') }));
      };

      const form = h('form', { class: 'dlg plg-dlg-body' },
        h('h3', { text: T('plg.manage_registries') }),
        h('p', { class: 'muted', text: T('plg.reg_desc') }),
        h('div', { class: 'plg-reg-form' },
          h('div', { class: 'field' }, h('label', { for: 'plg-reg-url', text: T('plg.reg_url_label') }), regUrlIn),
          h('div', { class: 'field' }, h('label', { for: 'plg-reg-name', text: T('plg.reg_name_label') }), regNameIn),
          h('div', { class: 'inline' }, addBtn, refreshBtn)),
        msg,
        regList,
        h('div', { class: 'dlg-actions' }, closeBtn));

      const dlg = h('dialog', { class: 'glass plg-dialog', id: 'plg-reg-dlg' }, form);
      const close = trackDialog(dlg);
      closeBtn.addEventListener('click', close);
      drawRegs();

      refreshBtn.addEventListener('click', async () => {
        refreshBtn.disabled = true;
        msg.hidden = true;
        try {
          const r = await api('/api/plugins/registries/refresh', { method: 'POST', body: {} });
          await loadAll();
          drawRegs();
          msg.hidden = false;
          msg.className = `plg-feedback ${r.errors && r.errors.length ? 'bad' : 'ok'}`;
          msg.textContent = T('plg.reg_refreshed', { n: r.refreshed });
        } catch (err) {
          msg.hidden = false;
          msg.className = 'plg-feedback bad';
          msg.textContent = err.message;
        } finally {
          if (isLocal) refreshBtn.disabled = false;
        }
      });

      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        const url = regUrlIn.value.trim();
        if (!url) return;
        addBtn.disabled = true;
        msg.hidden = true;
        try {
          await api('/api/plugins/registries', {
            method: 'POST',
            body: { url, name: regNameIn.value.trim() },
          });
          regUrlIn.value = '';
          regNameIn.value = '';
          await loadAll();
          drawRegs();
          msg.hidden = false;
          msg.className = 'plg-feedback ok';
          msg.textContent = T('plg.reg_added');
        } catch (err) {
          msg.hidden = false;
          msg.className = 'plg-feedback bad';
          msg.textContent = err.message;
        } finally {
          if (isLocal) addBtn.disabled = false;
        }
      });
    }

    async function loadAll() {
      const [instRes, catRes] = await Promise.all([
        api('/api/plugins?scope=all', { signal }),
        api('/api/plugins/catalog?scope=all', { signal }),
      ]);
      if (!root.isConnected || signal.aborted) return;
      state.installed = Array.isArray(instRes && instRes.plugins) ? instRes.plugins : [];
      state.summary = (instRes && instRes.summary) || { total: state.installed.length, enabled: 0, healthy: 0, error: 0 };
      state.catalog = Array.isArray(catRes && catRes.items) ? catRes.items : [];
      state.registries = Array.isArray(catRes && catRes.registries) ? catRes.registries : [];
      render();
    }

    put(root, h('section', { class: 'plg-page', id: 'plg-page' },
      header,
      summaryEl,
      localBanner,
      tabsBar,
      filtersBar,
      catPane,
      instPane));

    syncScopePills();
    setTab(state.tab);
    await loadAll();
  }

  window.AiyoriPlugins = { view };
})();
