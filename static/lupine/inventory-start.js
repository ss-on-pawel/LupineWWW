(() => {
    const form = document.getElementById('inventory-start-form');
    if (!form) return;
    const tree = JSON.parse(document.getElementById('inventory-start-tree')?.textContent || '{"parents":{},"branches":{}}');
    const branch = form.elements.branch;
    const picker = document.getElementById('inventory-location-picker');
    const search = document.getElementById('inventory-location-search');
    const rows = [...form.querySelectorAll('[data-location]')];
    const summary = document.getElementById('inventory-summary-content');
    const status = document.getElementById('inventory-summary-status');
    const number = new Intl.NumberFormat('pl-PL');
    const modeAll = () => form.querySelector('[name="scope_mode"]:checked')?.value === 'all';
    const allowed = () => branch?.value
        ? new Set((tree.branches[branch.value] || []).map(String))
        : new Set(rows.map(row => row.dataset.location));

    const update = () => {
        const ids = allowed();
        const term = (search?.value || '').toLocaleLowerCase();
        document.querySelector('.inventory-location-tree')?.classList.toggle('is-searching', Boolean(term));
        const selected = new Set(rows.filter(row => row.querySelector('input').checked).map(row => row.dataset.location));
        let visible = 0, covered = 0;
        for (const row of rows) {
            const id = row.dataset.location;
            const input = row.querySelector('input');
            let cursor = tree.parents[id], inherited = false;
            const seen = new Set([id]);
            while (cursor != null && !seen.has(String(cursor))) {
                seen.add(String(cursor));
                if (selected.has(String(cursor))) inherited = true;
                cursor = tree.parents[String(cursor)];
            }
            input.disabled = !ids.has(id) || modeAll();
            row.hidden = !ids.has(id) || !row.dataset.search.toLocaleLowerCase().includes(term);
            if (!row.hidden) visible++;
            if (ids.has(id) && (input.checked || inherited)) covered++;
            row.classList.toggle('inventory-location-inherited', inherited);
            input.setAttribute('aria-description', inherited ? 'Objęta wyborem lokalizacji nadrzędnej.' : 'Obejmuje lokalizacje podrzędne.');
        }
        if (picker) picker.hidden = modeAll();
        const count = document.getElementById('inventory-selection-count');
        if (count) count.textContent = `W zakresie: ${number.format(covered)} z ${number.format(ids.size)}`;
        const empty = document.getElementById('inventory-no-locations');
        if (empty) empty.hidden = visible > 0;
        const caption = document.getElementById('inventory-all-caption');
        if (caption) caption.textContent = branch?.value ? 'Cała wybrana filia' : 'Cały dostępny zakres';
    };

    const element = (tag, className, text) => {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    };
    const setStatus = (state, label) => {
        status.dataset.state = state;
        status.textContent = label;
        summary.setAttribute('aria-busy', state === 'loading' ? 'true' : 'false');
    };
    const stats = (locations, assets) => {
        const container = element('div', 'inventory-summary-stats');
        for (const [name, value, label] of [['locations', locations, 'Lokalizacje'], ['assets', assets, 'Aktywne kartoteki']]) {
            const cell = element('div');
            const count = element('span', 'inventory-stat-value', value == null ? '—' : number.format(value));
            count.dataset.stat = name;
            cell.append(count, element('span', 'inventory-stat-label', label));
            container.append(cell);
        }
        return container;
    };
    const showMessage = (text, state = 'loading') => {
        summary.replaceChildren(stats(null, null), element('p', 'inventory-summary-message', text));
        setStatus(state, state === 'loading' ? 'Sprawdzanie…' : 'Sprawdź wybór');
    };
    const renderSummary = (data) => {
        summary.replaceChildren(stats(data.location_count, data.asset_count));
        const details = element('dl', 'inventory-summary-details');
        const scope = element('div');
        const roots = element('dd', 'inventory-summary-roots');
        if (modeAll()) {
            roots.textContent = branch?.value ? branch.selectedOptions[0].textContent : 'Wszystkie dostępne lokalizacje';
        } else {
            const list = element('ul');
            for (const path of data.roots) list.append(element('li', '', path));
            roots.append(list);
        }
        scope.append(element('dt', '', 'Zakres'), roots);
        const types = element('div');
        types.append(element('dt', '', 'Rodzaje środków'), element('dd', '', data.asset_types.join(', ')));
        details.append(scope, types);
        summary.append(details);
        if (!data.asset_count) summary.append(element('p', 'inventory-summary-message', 'Wybrany zakres nie zawiera aktywnych kartotek wskazanych rodzajów.'));
        setStatus('ready', data.asset_count ? 'Gotowe' : 'Pusty zakres');
    };

    let timer, controller, revision = 0;
    const preview = async () => {
        clearTimeout(timer);
        const current = ++revision;
        controller?.abort();
        controller = new AbortController();
        const data = new FormData(form);
        data.set('action', 'preview');
        showMessage('Obliczanie zakresu spisu…');
        try {
            const response = await fetch(form.getAttribute('action') || window.location.href, {
                method: 'POST', body: data, headers: {'Accept': 'application/json'}, signal: controller.signal,
            });
            if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) throw new Error('preview');
            const result = await response.json();
            if (current !== revision) return;
            if (!result.ok) {
                showMessage(Object.values(result.errors).flat().map(error => error.message).join(' '), 'error');
                return;
            }
            renderSummary(result.summary);
        } catch (error) {
            if (error.name !== 'AbortError' && current === revision) {
                showMessage('Nie udało się pobrać podsumowania. Użyj „Sprawdź zakres”, aby spróbować ponownie.', 'error');
            }
        }
    };
    const changed = () => {
        update(); clearTimeout(timer); ++revision; controller?.abort();
        showMessage('Obliczanie zakresu spisu…');
        timer = setTimeout(preview, 250);
    };
    form.addEventListener('change', event => {
        if (event.target === branch) rows.forEach(row => { row.querySelector('input').checked = false; });
        changed();
    });
    form.addEventListener('submit', event => {
        if (event.submitter?.id === 'inventory-preview') {
            event.preventDefault();
            preview();
        }
    });
    search?.addEventListener('input', update);
    for (const [id, name, checked] of [
        ['inventory-select-all', 'root_locations', true], ['inventory-clear-all', 'root_locations', false],
        ['inventory-types-all', 'asset_types', true], ['inventory-types-clear', 'asset_types', false],
    ]) {
        document.getElementById(id)?.addEventListener('click', () => {
            form.querySelectorAll(`input[name="${name}"]`).forEach(input => { if (!input.disabled) input.checked = checked; });
            changed();
        });
    }
    update(); preview();
})();
