// ======================
// SkyTonight sky map (Plotly scatterpolar)
// ======================
//
// The sky of tonight at one moment, seen from above:
//   r     = 90 - altitude  ->  centre = zenith, edge = horizon
//   theta = azimuth, clockwise from north (north at the top, east on the right)
//
// A night has several thousand targets. Only the best ones are drawn, one mark each, and the
// path across the sky is drawn for the selected target alone: a path per target hides the map.

const _SKY_MAP_LIMITS = [25, 50, 100, 0];   // 0 = every target that matches the filters
const _SKY_MAP_DEFAULT_LIMIT = 50;
const _SKY_MAP_DEFAULT_MIN_SCORE = 65;
const _SKY_MAP_MAX_LABELS = 14;
const _SKY_MAP_MAX_LABELS_SMALL = 7;
const _SKY_MAP_SMALL_RADIUS = 220;   // pixels: a phone
const _SKY_MAP_STEP_MS = 5 * 60 * 1000;
const _SKY_MAP_MARGIN = 30;
const _SKY_MAP_LABEL_FONT = 11;

// Order of the filter buttons. `symbol` is the Plotly marker; the shape repeats what the color says.
const _SKY_MAP_FAMILIES = [
    { key: 'galaxies', symbol: 'circle' },
    { key: 'nebulae', symbol: 'diamond' },
    { key: 'clusters', symbol: 'square' },
    { key: 'other', symbol: 'x' },
    { key: 'comets', symbol: 'triangle-up' },
    { key: 'bodies', symbol: 'circle' },
];

const _plotlyLoadState = { promise: null };

/** Lazily load the Plotly library, which only the sky map needs, so it isn't fetched on every page load. */
function _ensurePlotlyLoaded() {
    return ensureVendorScriptLoaded(
        () => typeof Plotly !== 'undefined',
        appUrl('/static/vendor/plotly/plotly-4.4.0.min.js?v=4.4.0'),
        null,
        _plotlyLoadState,
        'Plotly'
    );
}

/** Family of a target, which gives its color, its shape and its filter button. */
function _skyMapFamily(target) {
    if (target.category === 'bodies') return 'bodies';
    if (target.category === 'comets') return 'comets';
    const type = (target.type || '').toLowerCase();
    if (type.includes('galax')) return 'galaxies';
    if (/nebula|hii|supernova remnant|molecular cloud/.test(type)) return 'nebulae';
    if (/cluster|association/.test(type)) return 'clusters';
    return 'other';
}

/** Colors of the map for the theme in force, from static/css/bs_skytonight.css. */
function _skyMapColors() {
    const style = getComputedStyle(document.documentElement);
    const read = name => style.getPropertyValue(`--sky-map-${name}`).trim();
    const colors = { outside: style.getPropertyValue('--text-color').trim() };
    ['bg', 'hidden', 'grid', 'ink', 'ink-muted', ..._SKY_MAP_FAMILIES.map(family => family.key)]
        .forEach(name => { colors[name] = read(name); });
    return colors;
}

/**
 * Altitude and azimuth between two samples. The interpolation is done on the map's plane:
 * azimuth alone jumps by up to 180 degrees when a target passes near the zenith.
 */
function _skyMapPosition(target, index) {
    const last = target.alt.length - 1;
    const from = Math.max(0, Math.min(last, Math.floor(index)));
    const to = Math.min(last, from + 1);
    const share = Math.max(0, Math.min(1, index - from));
    const point = i => {
        const r = 90 - target.alt[i];
        const angle = target.az[i] * Math.PI / 180;
        return [r * Math.sin(angle), r * Math.cos(angle)];
    };
    const [x0, y0] = point(from);
    const [x1, y1] = point(to);
    const x = x0 + (x1 - x0) * share;
    const y = y0 + (y1 - y0) * share;
    return {
        alt: 90 - Math.hypot(x, y),
        az: (Math.atan2(x, y) * 180 / Math.PI + 360) % 360,
    };
}

/** Translated compass point (N, NE, ...) of an azimuth. */
function _skyMapCompass(azimuth) {
    const points = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
    return i18n.t(`cardinal_directions.${points[Math.round(azimuth / 45) % 8]}`);
}

/**
 * Choose which names fit on the map, best score first, and on which side of their mark.
 * @param {Array<{x: number, y: number, size: number, text: string, label: boolean, always?: boolean,
 *   target?: Object}>} marks - in pixels from the centre of the map; `always` keeps the name even where it covers something
 * @param {number} maxNames - hours, which have no target, do not count
 * @param {number} radius - of the map: a name stays inside, its color is made for the night sky
 * @returns {Map<number, string>} index of the mark -> Plotly text position
 */
function _skyMapPlaceLabels(marks, maxNames, radius) {
    const taken = marks.map(mark => [
        mark.x - mark.size / 2, mark.y - mark.size / 2, mark.x + mark.size / 2, mark.y + mark.size / 2,
    ]);
    const placed = new Map();
    let names = 0;
    const height = _SKY_MAP_LABEL_FONT + 3;
    marks.forEach((mark, index) => {
        if (!mark.label || (mark.target && names >= maxNames)) return;
        const width = mark.text.length * _SKY_MAP_LABEL_FONT * 0.7;
        const gap = mark.size / 2 + 2;
        const sides = {
            'middle right': [mark.x + gap, mark.y - height / 2],
            'middle left': [mark.x - gap - width, mark.y - height / 2],
            'top center': [mark.x - width / 2, mark.y - gap - height],
            'bottom center': [mark.x - width / 2, mark.y + gap],
        };
        for (const [side, [left, top]] of Object.entries(sides)) {
            const box = [left, top, left + width, top + height];
            const inside = Math.hypot(
                Math.max(Math.abs(box[0]), Math.abs(box[2])), Math.max(Math.abs(box[1]), Math.abs(box[3]))
            ) <= radius;
            const free = inside && taken.every((other, i) => i === index ||
                box[2] < other[0] || box[0] > other[2] || box[3] < other[1] || box[1] > other[3]);
            if (free) {
                placed.set(index, side);
                taken.push(box);
                if (mark.target) names++;
                return;
            }
        }
        if (mark.always) {
            const [left, top] = sides['top center'];
            placed.set(index, 'top center');
            taken.push([left, top, left + width, top + height]);
        }
    });
    return placed;
}

/** Small drawing of a family's mark, for its filter button and the table. */
function _skyMapSwatch(family) {
    const svgNs = 'http://www.w3.org/2000/svg';
    const shapes = {
        galaxies: ['circle', { cx: 8, cy: 8, r: 4 }],
        nebulae: ['path', { d: 'M8 3L13 8L8 13L3 8Z' }],
        clusters: ['rect', { x: 4.5, y: 4.5, width: 7, height: 7 }],
        other: ['path', { d: 'M5 3.5L8 6.5L11 3.5L12.5 5L9.5 8L12.5 11L11 12.5L8 9.5L5 12.5L3.5 11L6.5 8L3.5 5Z' }],
        comets: ['path', { d: 'M8 3L12.5 11.5H3.5Z' }],
        bodies: ['circle', { cx: 8, cy: 8, r: 6 }],
    };
    const svg = document.createElementNS(svgNs, 'svg');
    svg.setAttribute('viewBox', '0 0 16 16');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('class', `sky-map-swatch sky-map-swatch-${family}`);
    const [tag, attributes] = shapes[family];
    const shape = document.createElementNS(svgNs, tag);
    Object.entries(attributes).forEach(([name, value]) => shape.setAttribute(name, String(value)));
    svg.appendChild(shape);
    return svg;
}

function _skyMapElement(tag, className = '', text = null) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== null) element.textContent = text;
    return element;
}

/** Filter button that stays pressed. */
function _skyMapToggle(content, pressed, onToggle) {
    const button = _skyMapElement('button', 'sky-map-chip');
    button.type = 'button';
    DOMUtils.append(button, ...content);
    const show = value => button.setAttribute('aria-pressed', String(value));
    show(pressed);
    button.addEventListener('click', () => show(onToggle()));
    return button;
}

/**
 * Render the sky map, its filters and its table into `container`.
 * The caller has put a loading message there; it stays until the data is in.
 */
async function _renderSkyMap(container) {
    const showMessage = level => {
        DOMUtils.clear(container);
        container.appendChild(
            _skyMapElement('div', `alert alert-${level} mt-3`, tSkyTonightCompat('no_data_available'))
        );
    };

    let skymap;
    try {
        [, skymap] = await Promise.all([_ensurePlotlyLoaded(), fetchJSON('/api/skytonight/skymap')]);
    } catch (error) {
        console.error('Sky map unavailable:', error);
        showMessage('danger');
        return;
    }
    const targets = (skymap?.targets || []).filter(target => target.alt?.length && target.az?.length);
    if (targets.length === 0) {
        showMessage('info');
        return;
    }
    targets.forEach(target => { target.family = _skyMapFamily(target); });

    // Times of the samples. Results calculated before they were recorded have none: the map then
    // shows the middle of the night, without the time slider.
    const sampleCount = targets[0].alt.length;
    const sampleTimes = (skymap.times_utc || []).map(time => new Date(`${time}Z`).getTime());
    const hasTimes = sampleTimes.length === sampleCount && sampleCount > 1 && sampleTimes.every(Number.isFinite);
    const nightStart = hasTimes ? sampleTimes[0] : 0;
    const nightEnd = hasTimes ? sampleTimes[sampleCount - 1] : 0;
    const timezone = skymap.timezone || 'UTC';
    const formatTime = ms => formatTimeOnlyInTimezone(new Date(ms).toISOString(), timezone);

    const constraints = skymap.constraints || {};
    const altitudeMin = constraints.altitude_constraint_min ?? 30;
    const horizonProfile = constraints.horizon_profile || [];
    const lowestAltitude = azimuth => Math.max(altitudeMin, _horizonAltAtAz(azimuth, horizonProfile) ?? 0);

    const isNight = hasTimes && Date.now() >= nightStart && Date.now() <= nightEnd;
    const state = {
        families: new Set(_SKY_MAP_FAMILIES.map(family => family.key)),
        constellations: new Set(),   // empty = all of them
        messierOnly: false,
        minScore: _SKY_MAP_DEFAULT_MIN_SCORE / 100,
        limit: _SKY_MAP_DEFAULT_LIMIT,
        time: isNight ? Date.now() : (nightStart + nightEnd) / 2,
        selected: null,
        shown: [],
    };
    const sampleIndex = () => hasTimes ? _alttimeFractionalIndex(sampleTimes, state.time, true) : (sampleCount - 1) / 2;

    // -- Page structure --------------------------------------------------------
    DOMUtils.clear(container);
    const row = _skyMapElement('div', 'row g-3 mt-1');
    container.appendChild(row);
    const addCard = columnClass => {
        const column = _skyMapElement('div', columnClass);
        const card = _skyMapElement('div', 'card h-100');
        const header = _skyMapElement('div', 'card-header d-flex justify-content-between align-items-center fw-semibold');
        const body = _skyMapElement('div', 'card-body p-3');
        card.append(header, body);
        column.appendChild(card);
        row.appendChild(column);
        return { card, header, body };
    };

    const mapCard = addCard('col-12 col-xl-8');
    const mapTitle = _skyMapElement('span');
    DOMUtils.append(mapTitle, DOMUtils.createIcon('bi bi-globe2 icon-inline'), tSkyTonightCompat('sky_map_title'));
    const resetButton = _skyMapElement('button', 'btn btn-sm btn-outline-secondary');
    resetButton.type = 'button';
    DOMUtils.append(
        resetButton, DOMUtils.createIcon('bi bi-arrows-fullscreen icon-inline'), tSkyTonightCompat('sky_map_reset_view')
    );
    mapCard.header.append(mapTitle, resetButton);

    const timeLabel = _skyMapElement('output', 'sky-map-time-value');
    if (hasTimes) mapCard.body.appendChild(buildTimeBar());
    const mapDiv = _skyMapElement('div', 'sky-map-plotly');
    const detail = _skyMapElement('div', 'sky-map-detail');
    detail.setAttribute('aria-live', 'polite');
    mapCard.body.append(mapDiv, detail);

    const mapFooter = _skyMapElement('div', 'card-footer text-muted small');
    const hiddenLegend = _skyMapElement('div', 'd-flex align-items-center gap-2');
    hiddenLegend.append(
        _skyMapElement('span', 'sky-map-hidden-swatch'),
        _skyMapElement('span', '', tSkyTonightCompat(
            horizonProfile.length ? 'sky_map_hidden_horizon' : 'sky_map_hidden_altitude', { altitude: altitudeMin }
        ))
    );
    mapFooter.append(hiddenLegend, _skyMapElement('div', 'mt-1', tSkyTonightCompat('sky_map_hint')));
    mapCard.card.appendChild(mapFooter);

    const listCard = addCard('col-12 col-xl-4');
    const listTitle = _skyMapElement('span');
    DOMUtils.append(listTitle, DOMUtils.createIcon('bi bi-funnel icon-inline'), i18n.t('common.labels.targets'));
    const countLine = _skyMapElement('span', 'text-muted small fw-normal');
    listCard.body.classList.add('sky-map-list');
    listCard.header.append(listTitle, countLine);
    buildFilters(listCard.body);
    const tableBody = buildTable(listCard.body);

    // -- Time slider -----------------------------------------------------------
    function buildTimeBar() {
        const bar = _skyMapElement('div', 'sky-map-time');
        const slider = _skyMapElement('input', 'form-range sky-map-range');
        slider.type = 'range';
        slider.min = '0';
        slider.max = String(Math.floor((nightEnd - nightStart) / _SKY_MAP_STEP_MS));
        slider.value = String(Math.round((state.time - nightStart) / _SKY_MAP_STEP_MS));
        slider.setAttribute('aria-label', tSkyTonightCompat('sky_map_time'));
        state.time = nightStart + Number(slider.value) * _SKY_MAP_STEP_MS;
        const showTime = () => {
            timeLabel.textContent = formatTime(state.time);
            slider.setAttribute('aria-valuetext', timeLabel.textContent);
        };
        showTime();
        let pending = false;
        slider.addEventListener('input', () => {
            state.time = nightStart + Number(slider.value) * _SKY_MAP_STEP_MS;
            showTime();
            if (pending) return;
            pending = true;
            requestAnimationFrame(() => {
                pending = false;
                draw();
                showDetail();
            });
        });
        bar.append(
            timeLabel,
            _skyMapElement('span', 'text-muted small', formatTime(nightStart)),
            slider,
            _skyMapElement('span', 'text-muted small', formatTime(nightEnd))
        );
        return bar;
    }

    // -- Filters ---------------------------------------------------------------
    function buildFilters(parent) {
        const toggleIn = (set, value) => {
            if (!set.delete(value)) set.add(value);
            applyFilters();
            return set.has(value);
        };
        const families = _skyMapElement('div', 'd-flex gap-2 flex-wrap mb-3');
        const present = new Set(targets.map(target => target.family));
        _SKY_MAP_FAMILIES.filter(({ key }) => present.has(key)).forEach(({ key }) => {
            families.appendChild(_skyMapToggle(
                [_skyMapSwatch(key), tSkyTonightCompat(`sky_map_filter_${key}`)], true, () => toggleIn(state.families, key)
            ));
        });
        if (targets.some(target => target.messier)) {
            families.appendChild(_skyMapToggle(
                [DOMUtils.createIcon('bi bi-star icon-inline'), 'Messier'],
                false,
                () => {
                    state.messierOnly = !state.messierOnly;
                    applyFilters();
                    return state.messierOnly;
                }
            ));
        }
        parent.appendChild(families);

        const limits = _skyMapElement('div', 'btn-group btn-group-sm w-100 mb-3 sky-map-limits');
        limits.setAttribute('role', 'group');
        limits.setAttribute('aria-label', tSkyTonightCompat('sky_map_limit'));
        _SKY_MAP_LIMITS.forEach(limit => {
            const button = _skyMapElement(
                'button', 'btn btn-outline-primary',
                limit ? tSkyTonightCompat('sky_map_limit_best', { count: limit }) : tSkyTonightCompat('sky_map_limit_all')
            );
            button.type = 'button';
            const show = () => {
                button.classList.toggle('active', state.limit === limit);
                button.setAttribute('aria-pressed', String(state.limit === limit));
            };
            show();
            button.addEventListener('click', () => {
                state.limit = limit;
                limits.dispatchEvent(new Event('limitchange'));
                applyFilters();
            });
            limits.addEventListener('limitchange', show);
            limits.appendChild(button);
        });
        parent.appendChild(limits);

        const scoreLabel = _skyMapElement('label', 'form-label small text-muted mb-1');
        const scoreValue = _skyMapElement('span', 'fw-semibold', `${_SKY_MAP_DEFAULT_MIN_SCORE}%`);
        DOMUtils.append(scoreLabel, `${tSkyTonightCompat('sky_map_min_score')}: `, scoreValue);
        const scoreSlider = _skyMapElement('input', 'form-range sky-map-range mb-2');
        scoreSlider.id = 'sky-map-min-score';
        scoreLabel.htmlFor = scoreSlider.id;
        scoreSlider.type = 'range';
        scoreSlider.min = '0';
        scoreSlider.max = '100';
        scoreSlider.step = '5';
        scoreSlider.value = String(_SKY_MAP_DEFAULT_MIN_SCORE);
        scoreSlider.addEventListener('input', () => { scoreValue.textContent = `${scoreSlider.value}%`; });
        scoreSlider.addEventListener('change', () => {
            state.minScore = Number(scoreSlider.value) / 100;
            applyFilters();
        });
        parent.append(scoreLabel, scoreSlider);

        const names = [...new Set(targets.map(target => target.constellation).filter(Boolean))]
            .map(name => ({ name, label: _translatedConstellation(name) }))
            .sort((a, b) => a.label.localeCompare(b.label));
        if (names.length < 2) return;
        const details = _skyMapElement('details', 'sky-map-constellations mb-3');
        const summary = _skyMapElement('summary', 'small text-muted');
        const chosen = _skyMapElement('span', 'fw-semibold');
        DOMUtils.append(summary, `${i18n.t('common.labels.constellations')}: `, chosen);
        const buttons = _skyMapElement('div', 'sky-map-constellation-filter d-flex flex-wrap gap-1 mt-2');
        const showChosen = () => {
            const labels = names.filter(({ name }) => state.constellations.has(name)).map(({ label }) => label);
            chosen.textContent = labels.length ? labels.join(', ') : tSkyTonightCompat('sky_map_constellations_all');
        };
        names.forEach(({ name, label }) => {
            buttons.appendChild(_skyMapToggle([label], false, () => {
                const pressed = toggleIn(state.constellations, name);
                showChosen();
                return pressed;
            }));
        });
        showChosen();
        details.append(summary, buttons);
        parent.appendChild(details);
    }

    // -- Table -----------------------------------------------------------------
    function buildTable(parent) {
        const wrap = _skyMapElement('div', 'sky-map-legend-wrap');
        const table = _skyMapElement('table', 'table table-sm table-hover table-borderless sky-map-legend mb-0');
        const headerRow = table.createTHead().insertRow();
        [
            tSkyTonightCompat('sky_map_col_rank'),
            i18n.t('common.labels.name'),
            i18n.t('common.labels.type'),
            i18n.t('common.labels.score'),
            i18n.t('common.labels.constellation'),
        ].forEach(label => {
            const cell = _skyMapElement('th', '', label);
            cell.scope = 'col';
            headerRow.appendChild(cell);
        });
        const body = table.createTBody();
        wrap.appendChild(table);
        parent.appendChild(wrap);
        return body;
    }

    function scoreBadge(target) {
        if (target.score == null) return document.createTextNode('-');
        const badge = _skyMapElement(
            'span', `badge ${_astroScoreBadgeClass(target.score)}`, `${Math.round(target.score * 100)}%`
        );
        badge.title = tSkyTonightCompat(_astroScoreTierKey(target.score));
        return badge;
    }

    function fillTable() {
        const rows = state.shown.map(target => {
            const tableRow = document.createElement('tr');
            tableRow.dataset.targetId = target.id;
            const name = _skyMapElement('button', 'sky-map-name', target.name);
            name.type = 'button';
            name.title = target.name;
            DOMUtils.append(tableRow.insertCell(), String(target.n));
            const nameCell = tableRow.insertCell();
            nameCell.append(_skyMapSwatch(target.family), name);
            DOMUtils.append(tableRow.insertCell(), tSkyTonightType(target.type || target.category));
            tableRow.insertCell().appendChild(scoreBadge(target));
            DOMUtils.append(
                tableRow.insertCell(), target.constellation ? _translatedConstellation(target.constellation) : '-'
            );
            tableRow.addEventListener('click', () => select(target));
            return tableRow;
        });
        tableBody.replaceChildren(...rows);
    }

    // -- Selected target -------------------------------------------------------
    function select(target) {
        state.selected = target;
        draw();
        showSelection();
    }

    function showSelection() {
        tableBody.querySelectorAll('tr').forEach(tableRow => {
            tableRow.classList.toggle('sky-map-row-selected', tableRow.dataset.targetId === state.selected?.id);
        });
        showDetail();
    }

    function showDetail() {
        DOMUtils.clear(detail);
        const target = state.selected;
        if (!target) {
            detail.appendChild(_skyMapElement('span', 'text-muted small', tSkyTonightCompat('sky_map_no_match')));
            return;
        }
        const title = _skyMapElement('div', 'sky-map-detail-title');
        title.append(_skyMapSwatch(target.family), _skyMapElement('strong', '', target.name), scoreBadge(target));
        const kind = [tSkyTonightType(target.type || target.category)];
        if (target.constellation) kind.push(_translatedConstellation(target.constellation));
        title.appendChild(_skyMapElement('span', 'text-muted small', kind.join(' - ')));

        const facts = _skyMapElement('div', 'small');
        if (hasTimes) {
            const now = _skyMapPosition(target, sampleIndex());
            const time = formatTime(state.time);
            const peak = target.alt.indexOf(Math.max(...target.alt));
            facts.append(
                _skyMapElement('div', '', now.alt >= 0
                    ? tSkyTonightCompat('sky_map_position', {
                        time, altitude: Math.round(now.alt), direction: _skyMapCompass(now.az),
                    })
                    : tSkyTonightCompat('sky_map_below_horizon', { time })),
                _skyMapElement('div', 'text-muted', tSkyTonightCompat('sky_map_highest', {
                    altitude: Math.round(target.alt[peak]), time: formatTime(sampleTimes[peak]),
                }))
            );
        }
        const chartButton = _skyMapElement('button', 'btn btn-sm btn-outline-primary');
        chartButton.type = 'button';
        const chartLabel = i18n.t('common.labels.altitude_vs_time');
        DOMUtils.append(chartButton, DOMUtils.createIcon('bi bi-graph-up icon-inline'), chartLabel);
        chartButton.addEventListener('click', () => showAlttimePopup(`${target.name} - ${chartLabel}`, target.id));
        detail.append(title, facts, chartButton);
    }

    // -- Map -------------------------------------------------------------------
    /** Ring between the edge of the map and the lowest usable altitude. */
    function hiddenTrace(colors) {
        const azimuths = Array.from({ length: 361 }, (_, i) => i);
        // The inner outline runs the other way round, which leaves its inside unfilled.
        return {
            type: 'scatterpolar', mode: 'lines', fill: 'toself', fillcolor: colors.hidden,
            r: [...azimuths.map(() => 90), ...azimuths.map(azimuth => 90 - lowestAltitude(azimuth)).reverse()],
            theta: [...azimuths, ...[...azimuths].reverse()],
            line: { width: 0 }, hoverinfo: 'skip',
        };
    }

    /** Path of the selected target above the horizon. */
    function pathTraces(target, colors) {
        const color = colors[target.family];
        const path = {
            type: 'scatterpolar', mode: 'lines', hoverinfo: 'skip', theta: target.az,
            r: target.alt.map(altitude => altitude >= 0 ? 90 - altitude : null),
        };
        return [
            { ...path, line: { color, width: 9 }, opacity: 0.22 },
            { ...path, line: { color, width: 2.5 } },
        ];
    }

    /** Where the selected target is at each full hour; every other hour has its time as a label. */
    function hourMarks(target) {
        if (!target || !hasTimes) return [];
        const marks = [];
        const quarter = 15 * 60 * 1000;
        const parts = new Intl.DateTimeFormat('en-GB', {
            hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: timezone,
        });
        for (let ms = Math.ceil(nightStart / quarter) * quarter; ms <= nightEnd; ms += quarter) {
            const [hour, minute] = parts.format(new Date(ms)).split(':').map(Number);
            if (minute !== 0) continue;
            const position = _skyMapPosition(target, _alttimeFractionalIndex(sampleTimes, ms, true));
            if (position.alt < 0) continue;
            marks.push({ ...position, size: 5, text: hour % 2 === 0 ? formatTime(ms) : '' });
        }
        return marks;
    }

    function draw() {
        const colors = _skyMapColors();
        const index = sampleIndex();
        // Best score first, the selected target before all: it gets its name whatever its rank.
        const marks = state.shown
            .map(target => ({ target, ...(_skyMapPosition(target, index)) }))
            .filter(mark => mark.alt >= 0)
            .sort((a, b) => Number(b.target === state.selected) - Number(a.target === state.selected) ||
                Number(b.target.family === 'bodies') - Number(a.target.family === 'bodies') ||
                a.target.n - b.target.n);
        const range = mapDiv._fullLayout?.polar?.radialaxis?.range?.[1] || 90;
        const radius = Math.min(mapDiv.clientWidth, mapDiv.clientHeight) / 2 - _SKY_MAP_MARGIN;
        const small = radius < _SKY_MAP_SMALL_RADIUS;
        const crowded = state.shown.length > 200;
        marks.forEach(mark => {
            mark.usable = mark.alt >= lowestAltitude(mark.az);
            mark.size = mark.target.family === 'bodies'
                ? 14
                : (crowded ? 4 : 5) + (crowded ? 6 : 12) * Math.max(0, (mark.target.score ?? 0) - 0.5);
            if (small) mark.size *= 0.7;
            mark.text = mark.target.name;
            mark.always = mark.target === state.selected;
            mark.label = mark.usable || mark.always || mark.target.family === 'bodies';
        });

        // Names: placed in pixels, so they depend on the size of the map and on its zoom.
        const rotation = (mapDiv._fullLayout?.polar?.angularaxis?.rotation ?? 90) - 90;
        const inPixels = mark => {
            const r = (90 - mark.alt) / range * radius;
            const angle = (mark.az - rotation) * Math.PI / 180;
            return { ...mark, x: r * Math.sin(angle), y: -r * Math.cos(angle), label: mark.label && r <= radius };
        };
        const hours = hourMarks(state.selected);
        const placed = _skyMapPlaceLabels(
            [...marks, ...hours.map(mark => ({ ...mark, label: Boolean(mark.text) }))].map(inPixels),
            small ? _SKY_MAP_MAX_LABELS_SMALL : _SKY_MAP_MAX_LABELS,
            radius
        );

        const familyTraces = _SKY_MAP_FAMILIES.map(family => {
            // Reversed: the best targets are drawn last, over the others.
            const own = marks.filter(mark => mark.target.family === family.key).reverse();
            return {
                type: 'scatterpolar', mode: 'markers',
                r: own.map(mark => 90 - mark.alt), theta: own.map(mark => mark.az),
                customdata: own.map(mark => mark.target.id),
                hovertext: own.map(mark => [
                    `<b>${escapeHtml(mark.target.name)}</b>`,
                    escapeHtml(tSkyTonightType(mark.target.type || mark.target.category)),
                    `AstroScore: ${mark.target.score == null ? '-' : `${Math.round(mark.target.score * 100)}%`}`,
                    `${escapeHtml(i18n.t('common.labels.altitude'))}: ${Math.round(mark.alt)}°`,
                ].join('<br>')),
                hoverinfo: 'text',
                marker: {
                    symbol: family.symbol, color: colors[family.key],
                    size: own.map(mark => mark.size),
                    opacity: own.map(mark => mark.usable ? 1 : 0.4),
                    line: { color: colors.bg, width: 1 },
                },
            };
        });

        const labelled = [...placed].map(([i, side]) => ({ ...(marks[i] || hours[i - marks.length]), side }));
        const selectedColor = state.selected && colors[state.selected.family];
        const traces = [
            hiddenTrace(colors),
            ...(state.selected ? pathTraces(state.selected, colors) : []),
            {
                type: 'scatterpolar', mode: 'markers', hoverinfo: 'skip',
                r: hours.map(mark => 90 - mark.alt), theta: hours.map(mark => mark.az),
                marker: { size: 5, color: colors.bg, line: { color: selectedColor, width: 1.5 } },
            },
            ...familyTraces,
            {
                // The invisible markers keep the names clear of the marks.
                type: 'scatterpolar', mode: 'markers+text', hoverinfo: 'skip',
                marker: { size: labelled.map(mark => mark.size + 3), opacity: 0 },
                r: labelled.map(mark => 90 - mark.alt), theta: labelled.map(mark => mark.az),
                text: labelled.map(mark => mark.always ? `<b>${escapeHtml(mark.text)}</b>` : escapeHtml(mark.text)),
                textposition: labelled.map(mark => mark.side),
                textfont: {
                    size: labelled.map(mark => mark.target ? _SKY_MAP_LABEL_FONT : _SKY_MAP_LABEL_FONT - 2),
                    color: labelled.map(mark => mark.usable ? colors.ink : colors['ink-muted']),
                },
            },
        ];
        const selectedMark = marks.find(mark => mark.target === state.selected);
        if (selectedMark) {
            traces.push({
                type: 'scatterpolar', mode: 'markers', hoverinfo: 'skip',
                r: [90 - selectedMark.alt], theta: [selectedMark.az],
                marker: { symbol: 'circle-open', size: selectedMark.size + 9, color: colors.ink, line: { width: 2 } },
            });
        }

        const layout = {
            paper_bgcolor: 'rgba(0,0,0,0)',
            autosize: true,
            showlegend: false,
            // Keeps the zoom when the map is redrawn.
            uirevision: 'sky-map',
            // On a touch screen a drag scrolls the page.
            dragmode: window.matchMedia('(pointer: coarse)').matches ? false : 'zoom',
            margin: { t: _SKY_MAP_MARGIN, r: _SKY_MAP_MARGIN, b: _SKY_MAP_MARGIN, l: _SKY_MAP_MARGIN },
            hoverlabel: { bgcolor: colors.bg, bordercolor: colors.grid, font: { color: colors.ink }, align: 'left' },
            polar: {
                bgcolor: colors.bg,
                radialaxis: {
                    range: [0, 90], angle: 90, tickangle: 90,
                    tickvals: [30, 60], ticktext: ['60°', '30°'],
                    tickfont: { size: 10, color: colors['ink-muted'] },
                    gridcolor: colors.grid, showline: false, ticks: '',
                },
                angularaxis: {
                    direction: 'clockwise', rotation: 90,
                    tickvals: [0, 45, 90, 135, 180, 225, 270, 315],
                    ticktext: [0, 45, 90, 135, 180, 225, 270, 315].map(_skyMapCompass),
                    tickfont: { size: 12, color: colors.outside },
                    gridcolor: colors.grid, linecolor: colors.grid, ticks: '',
                },
            },
        };
        // Plotly 4 shows an "Upload to Cloud" button by default (cloud.plotly.com): no third parties.
        return Plotly.react(
            mapDiv, traces, layout, { responsive: false, displayModeBar: false, displaylogo: false, showSendToCloud: false }
        );
    }

    function applyFilters() {
        // The Moon and the planets are landmarks: neither the score nor the number of targets hides them.
        const matching = targets.filter(target => {
            if (!state.families.has(target.family)) return false;
            if (state.messierOnly && !target.messier) return false;
            if (state.constellations.size && !state.constellations.has(target.constellation)) return false;
            return target.family === 'bodies' || target.score == null || target.score >= state.minScore;
        });
        let room = state.limit || Infinity;
        state.shown = matching.filter(target => target.family === 'bodies' || room-- > 0);
        if (!state.shown.includes(state.selected)) {
            state.selected = state.shown.find(target => target.family !== 'bodies') || state.shown[0] || null;
        }
        countLine.textContent = tSkyTonightCompat('sky_map_count', {
            count: state.shown.length, total: matching.length,
        });
        fillTable();
        showSelection();
        return draw();
    }

    await applyFilters();

    mapDiv.on('plotly_click', event => {
        const target = targets.find(candidate => candidate.id === event.points?.[0]?.customdata);
        if (target) select(target);
    });
    // After a zoom, more names fit.
    mapDiv.on('plotly_relayout', change => {
        if (Object.keys(change || {}).some(key => key.startsWith('polar'))) draw();
    });
    resetButton.addEventListener('click', () => {
        Plotly.relayout(mapDiv, {
            'polar.radialaxis.range': [0, 90], 'polar.radialaxis.angle': 90, 'polar.angularaxis.rotation': 90,
        });
    });

    new ResizeObserver(async () => {
        if (!mapDiv.clientWidth) return;   // hidden tab
        await Plotly.Plots.resize(mapDiv);
        draw();
    }).observe(mapDiv);
    const themeObserver = new MutationObserver(() => {
        if (!mapDiv.isConnected) themeObserver.disconnect();
        else if (mapDiv.clientWidth) draw();
    });
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
}
