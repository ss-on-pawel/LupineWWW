/* Windowed catalogue: at most ten 100-row pages in memory, ~40 rows in DOM. */
(() => {
    'use strict';
    const configNode = document.getElementById('catalog-config');
    if (!configNode) return;
    const config = JSON.parse(configNode.textContent);
    const $ = id => document.getElementById('catalog-' + id);
    const PAGE = 100, HEIGHT = 40, BUFFER = 8, CACHE_PAGES = 10;
    const columns = new Map(config.columns.map(c => [c.key, c]));
    const storageKey = 'lupine-catalog-columns-v1';
    let fields = [...config.defaults];
    try {
        const saved = JSON.parse(localStorage.getItem(storageKey));
        if (Array.isArray(saved) && saved.length && saved.every(k => columns.has(k))) fields = [...new Set(saved)];
    } catch (_) { /* Storage may be unavailable. */ }
    const state = {generation: 0, total: 0, known: false, ordering: '-updated_at', cache: new Map(), pending: new Map(), cursors: new Map(), filters: [], error: '', frame: 0};
    const operators = {contains: 'zawiera', equals: 'równa się', in: 'jeden z', eq: '=', gt: '>', lt: '<', between: 'od, do', before: 'przed', after: 'po'};
    let filterCounter = 0, debounce, childController, childId, childPage = 1;
    const el = (tag, text, cls) => { const node = document.createElement(tag); if (text !== undefined) node.textContent = text; if (cls) node.className = cls; return node; };

    function params(extra = {}) {
        const p = new URLSearchParams({fields: fields.join(','), page_size: PAGE, ordering: state.ordering,
            search: $('search').value.trim(), asset_scope: $('scope').value, hierarchy: $('hierarchy').value,
            location: $('all').checked ? '' : $('location').value});
        for (const f of state.filters) if (f.value.trim()) p.append(`filter__${f.field}__${f.operator}`, f.value.trim());
        for (const [k, v] of Object.entries(extra)) p.set(k, v);
        return p;
    }
    function recordUrl(id) {
        return `/assets/${id}/` + (config.branch ? '?' + new URLSearchParams({branch: config.branch, next: location.pathname + location.search}) : '');
    }
    function persistQuery() {
        const url = new URL(location.href);
        for (const key of [...url.searchParams.keys()]) if (key.startsWith('filter__') || ['fields','ordering','search','asset_scope','hierarchy','location'].includes(key)) url.searchParams.delete(key);
        for (const [key, value] of params()) if (key !== 'page_size' && value) url.searchParams.append(key, value);
        history.replaceState(null, '', url);
    }
    function layout() {
        const grid = fields.map(k => k === 'name' || k === 'location' ? 'minmax(300px,1fr)' : 'minmax(175px,1fr)').join(' ');
        const width = fields.reduce((n, k) => n + (k === 'name' || k === 'location' ? 300 : 175), 0);
        $('table').style.width = `max(100%, ${width}px)`;
        $('head').style.gridTemplateColumns = grid;
        $('head').replaceChildren();
        for (const key of fields) {
            const cell = el('div'); cell.setAttribute('role', 'columnheader');
            const active = state.ordering.replace(/^-/, '') === key;
            if (active) cell.setAttribute('aria-sort', state.ordering.startsWith('-') ? 'descending' : 'ascending');
            const button = el('button', columns.get(key).label + (active ? (state.ordering.startsWith('-') ? ' ↓' : ' ↑') : ''));
            button.type = 'button'; button.onclick = () => { state.ordering = state.ordering === key ? '-' + key : key; reset(); };
            cell.append(button); $('head').append(cell);
        }
        $('body').style.setProperty('--catalog-grid', grid);
        $('table').setAttribute('aria-colcount', fields.length);
        $('order-label').textContent = 'Sortowanie: ' + (columns.get(state.ordering.replace(/^-/, ''))?.label || 'ID') + (state.ordering.startsWith('-') ? ' ↓' : ' ↑');
    }
    function summary() {
        const first = Math.min(Math.floor(Math.max(0, $('viewport').scrollTop - 42) / HEIGHT) + 1, state.total);
        $('summary').classList.toggle('catalog-error', Boolean(state.error));
        $('summary').textContent = state.error || (!state.known ? 'Wczytywanie kartoteki…' :
            `${state.total.toLocaleString('pl-PL')} ${$('hierarchy').value === '1' ? 'pozycji najwyższego poziomu' : 'pozycji'} · od pozycji ${first.toLocaleString('pl-PL')}` + (state.pending.size ? ' · Wczytywanie…' : ''));
        $('table').setAttribute('aria-rowcount', state.total + 1);
        $('viewport').setAttribute('aria-busy', state.pending.size ? 'true' : 'false');
    }
    function cachePage(page, payload) {
        state.cache.delete(page); state.cache.set(page, payload.results);
        while (state.cache.size > CACHE_PAGES) state.cache.delete(state.cache.keys().next().value);
        if (payload.pagination.next_cursor) {
            state.cursors.set(page + 1, payload.pagination.next_cursor);
            while (state.cursors.size > 20) state.cursors.delete(state.cursors.keys().next().value);
        }
    }
    async function load(page) {
        if (state.cache.has(page) || state.pending.has(page)) return;
        const generation = state.generation, controller = new AbortController();
        state.pending.set(page, controller); summary();
        const extra = {page};
        if (state.cursors.has(page)) extra.cursor = state.cursors.get(page);
        try {
            const response = await fetch(config.api + '?' + params(extra), {signal: controller.signal, headers: {'X-Requested-With': 'XMLHttpRequest'}});
            const payload = await response.json();
            if (!response.ok) throw new Error(payload.error || 'Nie udało się pobrać kartoteki.');
            if (generation !== state.generation) return;
            state.total = payload.pagination.total_items; state.known = true; state.error = '';
            cachePage(payload.pagination.page, payload);
        } catch (error) {
            if (generation === state.generation && error.name !== 'AbortError') state.error = error.message + ' Użyj przycisku Odśwież.';
        } finally {
            if (generation === state.generation && state.pending.get(page) === controller) { state.pending.delete(page); schedule(); }
        }
    }
    function render() {
        state.frame = 0;
        const top = Math.max(0, $('viewport').scrollTop - 42);
        const start = Math.max(0, Math.floor(top / HEIGHT) - BUFFER);
        const end = Math.min(state.total, start + Math.ceil($('viewport').clientHeight / HEIGHT) + 2 * BUFFER);
        $('body').style.height = (state.total * HEIGHT) + 'px';
        const fragment = document.createDocumentFragment(), required = new Set();
        for (let i = start; i < end; i++) {
            const page = Math.floor(i / PAGE) + 1;
            required.add(page);
            const data = state.cache.get(page)?.[i % PAGE];
            const row = el('div', undefined, 'catalog-row' + (data?.context_only ? ' context' : ''));
            row.setAttribute('role', 'row'); row.setAttribute('aria-rowindex', i + 2);
            row.style.top = (i * HEIGHT) + 'px'; row.style.gridTemplateColumns = 'var(--catalog-grid)';
            row.style.width = '100%';
            if (data) makeRecordClickable(row, data.id);
            for (const key of fields) {
                const value = data ? (data.cells[key] ?? '') : '…';
                const cell = el('div', undefined, 'catalog-cell'); cell.setAttribute('role', 'cell'); cell.title = String(value);
                if (key === 'name' && data) { const link = el('a', value || 'Otwórz kartotekę'); link.href = recordUrl(data.id); cell.append(link); }
                else cell.textContent = value;
                if (data?.has_children && key === fields[0]) {
                    const button = el('button', 'Skład'); button.type = 'button';
                    button.onclick = () => openChildren(data.id); cell.append(button);
                }
                row.append(cell);
            }
            if (data?.context_only) row.title = 'Zestaw zawierający element dopasowany do filtrów.';
            fragment.append(row);
        }
        $('body').replaceChildren(fragment); summary();
        // Cancel off-screen requests too: fast scrolling cannot grow the queue indefinitely.
        for (const [page, controller] of state.pending) if (!required.has(page) && state.known) { controller.abort(); state.pending.delete(page); }
        if (!state.error) for (const page of required) void load(page);
    }
    function schedule() { if (!state.frame) state.frame = requestAnimationFrame(render); }
    function makeRecordClickable(row, id) {
        row.tabIndex = 0;
        row.onclick = event => {
            if (event.target.closest('a,button,input,select') || window.getSelection()?.toString()) return;
            window.location.assign(recordUrl(id));
        };
        row.onkeydown = event => {
            if (event.target === row && event.key === 'Enter') { event.preventDefault(); window.location.assign(recordUrl(id)); }
        };
    }
    function reset() {
        persistQuery();
        state.generation++;
        for (const controller of state.pending.values()) controller.abort();
        state.pending.clear(); state.cache.clear(); state.cursors.clear();
        state.total = 0; state.known = false; state.error = ''; $('viewport').scrollTop = 0;
        $('children').close(); childController?.abort();
        layout(); schedule();
        if (!$('all').checked && !$('location').value) { state.known = true; state.error = 'Wybierz lokalizację lub włącz wszystkie dostępne lokalizacje.'; return; }
        void load(1);
    }
    function drawColumns() {
        $('columns').replaceChildren();
        for (const c of config.columns) {
            const label = el('label'), input = el('input'); input.type = 'checkbox'; input.checked = fields.includes(c.key); input.value = c.key;
            input.onchange = () => {
                const selected = [...$('columns').querySelectorAll('input:checked')].map(node => node.value);
                if (!selected.length) { input.checked = true; return; }
                fields = selected; try { localStorage.setItem(storageKey, JSON.stringify(fields)); } catch (_) { /* optional */ }
                reset();
            };
            label.append(input, document.createTextNode(c.label)); $('columns').append(label);
        }
    }
    function drawFilters() {
        $('filters').replaceChildren();
        for (const f of state.filters) {
            const row = el('div', undefined, 'catalog-filter'), field = el('select'), operator = el('select');
            field.setAttribute('aria-label', 'Pole warunku'); operator.setAttribute('aria-label', 'Operator warunku');
            for (const spec of config.filters) { const option = el('option', spec.label); option.value = spec.field; option.selected = spec.field === f.field; field.append(option); }
            const spec = config.filters.find(s => s.field === f.field);
            for (const op of spec.operators) { const option = el('option', operators[op] || op); option.value = op; option.selected = op === f.operator; operator.append(option); }
            let value;
            if (spec.choices.length && f.operator !== 'in') {
                value = el('select'); value.append(el('option', 'Wybierz wartość')); value.firstChild.value = '';
                for (const choice of spec.choices) { const option = el('option', choice.label); option.value = choice.value; option.selected = choice.value === f.value; value.append(option); }
            } else { value = el('input'); value.value = f.value; value.placeholder = f.operator === 'between' ? 'od,do (daty: RRRR-MM-DD)' : f.operator === 'in' ? 'Wartości oddzielone przecinkiem' : spec.type === 'date' ? 'RRRR-MM-DD' : 'Wartość'; }
            value.setAttribute('aria-label', 'Wartość warunku');
            field.onchange = () => { f.field = field.value; f.operator = config.filters.find(s => s.field === f.field).operators[0]; f.value = ''; drawFilters(); reset(); };
            operator.onchange = () => { f.operator = operator.value; f.value = ''; drawFilters(); reset(); };
            value.onchange = () => { f.value = value.value; reset(); };
            const remove = el('button', 'Usuń'); remove.type = 'button'; remove.onclick = () => { state.filters = state.filters.filter(item => item.id !== f.id); drawFilters(); reset(); };
            for (const [caption, control] of [['Pole', field], ['Warunek', operator], ['Wartość', value]]) {
                const label = el('label', caption); label.append(control); row.append(label);
            }
            row.append(remove); $('filters').append(row);
        }
    }
    async function openChildren(id, page = 1) {
        childController?.abort(); childController = new AbortController(); const controller = childController;
        childId = id; childPage = page;
        if (!$('children').open) $('children').showModal();
        $('child-status').textContent = 'Wczytywanie…'; $('child-table').replaceChildren();
        $('child-prev').disabled = true; $('child-next').disabled = true;
        try {
            const response = await fetch(config.api + '?' + params({child_of: id, page, page_size: 100}), {signal: controller.signal});
            const payload = await response.json(); if (!response.ok) throw new Error(payload.error || 'Nie udało się pobrać składu.');
            if (controller !== childController || !$('children').open) return;
            const table = el('table'), head = el('tr'), body = el('tbody'), thead = el('thead');
            for (const key of fields) head.append(el('th', columns.get(key).label)); thead.append(head); table.append(thead);
            for (const data of payload.results) {
                const row = el('tr'); makeRecordClickable(row, data.id);
                for (const key of fields) {
                    const cell = el('td');
                    if (key === 'name') { const link = el('a', data.cells[key] || 'Otwórz kartotekę'); link.href = recordUrl(data.id); cell.append(link); }
                    else cell.textContent = data.cells[key];
                    row.append(cell);
                }
                body.append(row);
            }
            table.append(body);
            $('child-table').append(table); $('child-status').textContent = `${payload.pagination.total_items} elementów · strona ${payload.pagination.page} z ${payload.pagination.total_pages}`;
            $('child-prev').disabled = page <= 1; $('child-next').disabled = !payload.pagination.has_next;
        } catch (error) { if (error.name !== 'AbortError') $('child-status').textContent = error.message; }
    }
    for (const path of config.locations) { const option = el('option', path); option.value = path; $('location').append(option); }
    $('all').onchange = () => {
        const select = $('location'); select.disabled = $('all').checked;
        if ($('all').checked) { select.dataset.previous = select.value; select.value = ''; }
        else select.value = select.dataset.previous || config.locations[0] || '';
        select.options[0].textContent = $('all').checked ? (config.allLocationsLabel || 'Wszystkie lokalizacje') : 'Wybierz lokalizację';
        reset();
    };
    for (const id of ['location', 'scope', 'hierarchy']) $(id).onchange = reset;
    $('search').oninput = () => { clearTimeout(debounce); debounce = setTimeout(reset, 300); };
    $('refresh').onclick = reset;
    $('clear').onclick = () => { state.filters = []; $('search').value = ''; drawFilters(); reset(); };
    $('add-filter').onclick = () => { if (state.filters.length >= 20) return; const spec = config.filters[0]; state.filters.push({id: ++filterCounter, field: spec.field, operator: spec.operators[0], value: ''}); drawFilters(); };
    $('export').onclick = () => { if (!$('all').checked && !$('location').value) return; window.location.assign(config.export + '?' + params()); };
    $('viewport').addEventListener('scroll', schedule, {passive: true}); window.addEventListener('resize', schedule);
    $('go').onclick = () => { const index = Math.min(state.total, Math.max(1, Number($('jump').value) || 1)); $('viewport').scrollTop = (index - 1) * HEIGHT; schedule(); };
    $('child-close').onclick = () => $('children').close(); $('children').addEventListener('close', () => childController?.abort());
    $('child-prev').onclick = () => openChildren(childId, childPage - 1); $('child-next').onclick = () => openChildren(childId, childPage + 1);
    const initial = new URLSearchParams(location.search);
    const savedFields = (initial.get('fields') || '').split(',');
    if (savedFields.length && savedFields.every(k => columns.has(k))) fields = [...new Set(savedFields)];
    if (columns.has((initial.get('ordering') || '').replace(/^-/, ''))) state.ordering = initial.get('ordering');
    $('search').value = initial.get('search') || '';
    if ([...$('scope').options].some(o => o.value === initial.get('asset_scope'))) $('scope').value = initial.get('asset_scope');
    $('hierarchy').value = initial.get('hierarchy') === '1' ? '1' : '0';
    const savedLocation = initial.get('location');
    if (savedLocation && config.locations.includes(savedLocation)) { $('all').checked = false; $('location').disabled = false; $('location').value = savedLocation; }
    $('location').options[0].textContent = $('all').checked ? (config.allLocationsLabel || 'Wszystkie lokalizacje') : 'Wybierz lokalizację';
    for (const [key, value] of initial) {
        const match = /^filter__(.+)__([^_]+)$/.exec(key);
        const spec = match && config.filters.find(s => s.field === match[1] && s.operators.includes(match[2]));
        if (spec && state.filters.length < 20) state.filters.push({id: ++filterCounter, field: match[1], operator: match[2], value});
    }
    drawColumns(); drawFilters(); reset();
})();
