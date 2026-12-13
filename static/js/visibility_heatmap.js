/**
 * Year visibility heatmap - "which of my targets, and when?"
 *
 * Fetches GET /api/skytonight/visibility-heatmap and renders one row per target and one
 * column per week over the next 52 weeks, each cell the hours the target spends in the
 * observable band during astronomical darkness on that week's sampled night. Weeks holding
 * a Full Moon are drawn as light vertical bands. A switch counts only the hours with the
 * Moon below the horizon. Opened from the Wishlist (source=wishlist) and from the
 * SkyTonight DSO table (the targets currently listed). Deep-sky targets only.
 *
 * Colour is never the only signal: every cell carries its value in its tooltip and
 * accessible label, and the legend gives the hour range of each shade.
 */
/* global DOMUtils, i18n, fetchJSON, API_BASE, openModal, openVisibilityCalendar */
const VH_MODAL_ID = 'modal_full_close';

// Hour thresholds of the six shades (b0 = none ... b5 = more than 7 h). Winter nights give
// up to ~11 h of astronomical dark at mid latitudes, so the top shade starts high enough
// to still separate a good week from a great one.
const VH_BUCKET_LIMITS = [0, 1, 3, 5, 7];

const _vhState = {
    query: null,
    data: null,
    moonless: false,
    sort: 'best',
};

/**
 * Translate with an English fallback so the view still renders if a key is missing.
 * @param {string} key
 * @param {string} fallback
 * @param {Object} [params]
 * @returns {string}
 */
function _vhT(key, fallback, params) {
    if (typeof i18n !== 'undefined' && i18n.has(key)) {
        return i18n.t(key, params || {});
    }
    let text = fallback;
    if (params) {
        Object.keys(params).forEach((name) => {
            text = text.replace(new RegExp(`\\{${name}\\}`, 'g'), params[name]);
        });
    }
    return text;
}

/** @returns {string} active locale code for Intl formatting */
function _vhLocale() {
    return typeof i18n?.getCurrentLanguage === 'function' ? i18n.getCurrentLanguage() : navigator.language;
}

/**
 * Shade index of an hour value.
 * @param {number|null} hours
 * @returns {number|null} 0-5, or null when the week has no value
 */
function _vhBucket(hours) {
    if (hours === null || hours === undefined) return null;
    if (hours <= VH_BUCKET_LIMITS[0]) return 0;
    for (let i = 1; i < VH_BUCKET_LIMITS.length; i++) {
        if (hours <= VH_BUCKET_LIMITS[i]) return i;
    }
    return 5;
}

/**
 * Open the heatmap for the user's Wishlist.
 */
function openWishlistVisibilityHeatmap() {
    _vhOpen({ source: 'wishlist' }, _vhT('visibility_heatmap.title_wishlist', 'Wishlist - the year ahead'));
}

/**
 * Open the heatmap for a list of SkyTonight targets (catalogue ids or names).
 * @param {string[]} identifiers
 */
function openTargetsVisibilityHeatmap(identifiers) {
    const ids = (identifiers || []).map((id) => String(id || '').trim()).filter(Boolean);
    if (!ids.length) return;
    _vhOpen({ targets: ids.join(',') }, _vhT('visibility_heatmap.title_targets', 'Listed targets - the year ahead'));
}

/**
 * @param {Object} query - URL query parameters
 * @param {string} title
 */
async function _vhOpen(query, title) {
    const modalEl = document.getElementById(VH_MODAL_ID);
    const titleEl = document.getElementById(`${VH_MODAL_ID}_title`);
    const bodyEl = document.getElementById(`${VH_MODAL_ID}_body`);
    if (!modalEl || !titleEl || !bodyEl) return;

    _vhState.query = query;
    _vhState.data = null;
    titleEl.textContent = title;
    DOMUtils.clear(bodyEl);
    const loading = document.createElement('div');
    loading.className = 'text-center p-3';
    loading.textContent = _vhT('visibility_heatmap.loading', 'Computing the year ahead...');
    bodyEl.appendChild(loading);
    openModal(modalEl, { backdrop: true });

    try {
        const params = new URLSearchParams(query);
        const data = await fetchJSON(`${API_BASE}/api/skytonight/visibility-heatmap?${params.toString()}`);
        if (!data || data.error) throw new Error(data?.error || 'empty response');
        _vhState.data = data;
        _vhRender(bodyEl);
    } catch (error) {
        console.error('Failed to load the visibility heatmap:', error);
        DOMUtils.clear(bodyEl);
        const alert = document.createElement('div');
        alert.className = 'alert alert-danger';
        alert.textContent = _vhT('visibility_heatmap.error', 'Failed to load the year heatmap.');
        bodyEl.appendChild(alert);
    }
}

/**
 * Rows in the chosen order: by best week (the default - the grid then reads as a
 * diagonal through the year), by total hours, or as listed.
 * @param {Object[]} rows
 * @param {string} key - 'hours' or 'moonless_hours'
 * @returns {Object[]}
 */
function _vhSortedRows(rows, key) {
    const total = (row) => (row[key] || []).reduce((sum, value) => sum + (value || 0), 0);
    const best = (row) => {
        let index = -1;
        let value = 0;
        (row[key] || []).forEach((hours, i) => {
            if (hours !== null && hours > value) {
                value = hours;
                index = i;
            }
        });
        return index;
    };
    const copy = [...rows];
    if (_vhState.sort === 'total') {
        copy.sort((a, b) => total(b) - total(a));
    } else if (_vhState.sort === 'best') {
        copy.sort((a, b) => {
            const ia = best(a);
            const ib = best(b);
            if (ia === -1 || ib === -1) return (ia === -1) - (ib === -1);
            return ia - ib;
        });
    }
    return copy;
}

/**
 * @param {HTMLElement} bodyEl
 */
function _vhRender(bodyEl) {
    const data = _vhState.data;
    DOMUtils.clear(bodyEl);

    bodyEl.appendChild(_vhToolbar(bodyEl));

    const rows = data.rows || [];
    if (!rows.length) {
        const empty = document.createElement('div');
        empty.className = 'alert alert-info mt-3';
        empty.textContent = _vhT('visibility_heatmap.empty', 'No deep-sky target with known coordinates to show.');
        bodyEl.appendChild(empty);
    } else {
        bodyEl.appendChild(_vhTable(data, rows));
    }

    bodyEl.appendChild(_vhFooter(data));
}

/**
 * Sort selector and the "moonless hours only" switch.
 * @param {HTMLElement} bodyEl
 * @returns {HTMLElement}
 */
function _vhToolbar(bodyEl) {
    const bar = document.createElement('div');
    bar.className = 'vh-toolbar';

    const sortSelect = document.createElement('select');
    sortSelect.className = 'form-select form-select-sm w-auto';
    sortSelect.setAttribute('aria-label', _vhT('visibility_heatmap.sort_label', 'Sort'));
    [
        { value: 'best', label: _vhT('visibility_heatmap.sort_best', 'By best week') },
        { value: 'total', label: _vhT('visibility_heatmap.sort_total', 'By hours over the year') },
        { value: 'list', label: _vhT('visibility_heatmap.sort_list', 'As listed') },
    ].forEach((option) => {
        const element = document.createElement('option');
        element.value = option.value;
        element.textContent = option.label;
        element.selected = option.value === _vhState.sort;
        sortSelect.appendChild(element);
    });
    sortSelect.addEventListener('change', () => {
        _vhState.sort = sortSelect.value;
        _vhRender(bodyEl);
    });
    bar.appendChild(sortSelect);

    const switchWrap = document.createElement('div');
    switchWrap.className = 'form-check form-switch mb-0';
    const input = document.createElement('input');
    input.className = 'form-check-input';
    input.type = 'checkbox';
    input.id = 'vh-moonless-switch';
    input.checked = _vhState.moonless;
    input.addEventListener('change', () => {
        _vhState.moonless = input.checked;
        _vhRender(bodyEl);
    });
    const label = document.createElement('label');
    label.className = 'form-check-label';
    label.htmlFor = input.id;
    label.textContent = _vhT('visibility_heatmap.moonless_switch', 'Count only hours with the Moon down');
    switchWrap.appendChild(input);
    switchWrap.appendChild(label);
    bar.appendChild(switchWrap);

    return bar;
}

/**
 * The grid: a month header row, then one row per target with its name in a sticky column.
 * @param {Object} data
 * @param {Object[]} rows
 * @returns {HTMLElement}
 */
function _vhTable(data, rows) {
    const locale = _vhLocale();
    const weeks = data.weeks || [];
    const key = _vhState.moonless ? 'moonless_hours' : 'hours';
    const dateFmt = new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'short' });
    const monthFmt = new Intl.DateTimeFormat(locale, { month: 'short' });
    const weekDates = weeks.map((week) => new Date(`${week.date}T12:00:00`));

    const scroll = document.createElement('div');
    scroll.className = 'vh-scroll';
    const table = document.createElement('table');
    table.className = 'vh-table';

    // Month header: a label over the first week of each month.
    const thead = document.createElement('thead');
    const headRow = document.createElement('tr');
    const corner = document.createElement('th');
    corner.className = 'vh-name';
    corner.scope = 'col';
    headRow.appendChild(corner);
    weeks.forEach((week, index) => {
        const th = document.createElement('th');
        th.scope = 'col';
        th.className = 'vh-month';
        if (week.full_moon) th.classList.add('vh-fullmoon');
        const date = weekDates[index];
        const previous = index > 0 ? weekDates[index - 1] : null;
        if (!previous || previous.getMonth() !== date.getMonth()) {
            // Positioned out of the flow: a month name must not widen its week column.
            const label = document.createElement('span');
            label.className = 'vh-month-label';
            th.classList.add('vh-month--start');
            label.textContent = monthFmt.format(date);
            th.appendChild(label);
        }
        th.title = dateFmt.format(date);
        headRow.appendChild(th);
    });
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = document.createElement('tbody');
    _vhSortedRows(rows, key).forEach((row) => {
        const tr = document.createElement('tr');
        const nameCell = document.createElement('th');
        nameCell.scope = 'row';
        nameCell.className = 'vh-name';
        const link = document.createElement('button');
        link.type = 'button';
        link.className = 'btn btn-link btn-sm p-0 vh-name-link';
        link.textContent = row.name || row.id;
        link.title = _vhT('visibility_heatmap.open_calendar', 'Open the visibility calendar of this target');
        link.addEventListener('click', () => {
            if (typeof openVisibilityCalendar === 'function') openVisibilityCalendar(row.id || row.name, null, row.name);
        });
        nameCell.appendChild(link);
        tr.appendChild(nameCell);

        const values = row[key] || [];
        weeks.forEach((week, index) => {
            const td = document.createElement('td');
            const value = values[index];
            const bucket = _vhBucket(value);
            td.className = bucket === null ? 'vh-cell vh-cell--none' : `vh-cell vh-cell--b${bucket}`;
            if (week.full_moon) td.classList.add('vh-fullmoon');
            if (index === row.best_week && !_vhState.moonless) td.classList.add('vh-cell--best');
            const tip = [
                `${row.name || row.id} - ${dateFmt.format(weekDates[index])}`,
                value === null || value === undefined
                    ? _vhT('visibility_heatmap.tip_unknown', 'Not computed')
                    : _vhT('visibility_heatmap.tip_hours', 'Observable in darkness: {h} h', {
                        h: Number(row.hours[index] ?? 0).toFixed(1),
                    }),
                value === null || value === undefined
                    ? ''
                    : _vhT('visibility_heatmap.tip_moonless', 'With the Moon down: {h} h', {
                        h: Number(row.moonless_hours[index] ?? 0).toFixed(1),
                    }),
                week.moon_illumination_pct === null || week.moon_illumination_pct === undefined
                    ? ''
                    : _vhT('visibility_heatmap.tip_moon', 'Moon {p}% lit', { p: Math.round(week.moon_illumination_pct) }),
            ].filter(Boolean).join('\n');
            td.title = tip;
            td.setAttribute('aria-label', tip.replace(/\n/g, ', '));
            tr.appendChild(td);
        });
        tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    scroll.appendChild(table);
    return scroll;
}

/**
 * Legend (one swatch per shade with its hour range), the Full Moon band, what was left
 * out, and the constraints the hours were counted against.
 * @param {Object} data
 * @returns {HTMLElement}
 */
function _vhFooter(data) {
    const footer = document.createElement('div');
    footer.className = 'vh-footer small text-muted';

    const legend = document.createElement('div');
    legend.className = 'vc-legend';
    const labels = [
        _vhT('visibility_heatmap.legend_none', 'none'),
        '0-1 h',
        '1-3 h',
        '3-5 h',
        '5-7 h',
        '> 7 h',
    ];
    labels.forEach((text, bucket) => {
        const item = document.createElement('span');
        const swatch = document.createElement('span');
        swatch.className = `vc-legend-swatch vh-cell--b${bucket}`;
        item.appendChild(swatch);
        item.appendChild(document.createTextNode(` ${text}`));
        legend.appendChild(item);
    });
    const moonItem = document.createElement('span');
    const moonSwatch = document.createElement('span');
    moonSwatch.className = 'vc-legend-swatch vh-legend-fullmoon';
    moonItem.appendChild(moonSwatch);
    moonItem.appendChild(document.createTextNode(` ${_vhT('visibility_heatmap.legend_full_moon', 'Full Moon week')}`));
    legend.appendChild(moonItem);
    footer.appendChild(legend);

    const explain = document.createElement('div');
    explain.className = 'mt-2';
    explain.textContent = _vhT(
        'visibility_heatmap.explain',
        'One night sampled per week. Hours with the target between {min} and {max} deg, above your horizon, in astronomical darkness. Framed cell: best week.',
        { min: Math.round(data.constraints?.altitude_min ?? 0), max: Math.round(data.constraints?.altitude_max ?? 90) },
    );
    footer.appendChild(explain);

    const skipped = data.unsupported || [];
    if (skipped.length) {
        const skippedEl = document.createElement('div');
        skippedEl.className = 'mt-1';
        skippedEl.textContent = _vhT('visibility_heatmap.skipped', 'Not shown (moving or unknown position): {names}', {
            names: skipped.map((item) => item.name).join(', '),
        });
        footer.appendChild(skippedEl);
    }
    if (data.truncated) {
        const truncatedEl = document.createElement('div');
        truncatedEl.className = 'mt-1';
        truncatedEl.textContent = _vhT('visibility_heatmap.truncated', 'Only the first {n} targets are shown.', {
            n: data.max_targets,
        });
        footer.appendChild(truncatedEl);
    }
    return footer;
}
