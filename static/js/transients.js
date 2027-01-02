/* =====================================================
   New supernovae and novae (v1.11) - static/js/transients.js

   The SkyTonight sub-tab of the objects that were not there before: what each one is, how bright
   it was the day it was found, and where it is tonight. Also the cards added to the events banner
   and the N12 alert for the browsers without Web Push.
   The list comes from the Transient Name Server and only exists once an admin has typed the
   contact name it asks for (App settings -> SkyTonight); until then nothing shows here.
   Rules and limits: docs/SKYTONIGHT.md#new-supernovae-and-novae.
   ===================================================== */

// The limits offered, in magnitudes. The server only keeps what is bright, or on a known galaxy.
const TRANSIENTS_MAGNITUDES = Object.freeze([12, 13, 14, 15, 16, 17]);
const TRANSIENTS_SORTS = Object.freeze(['newest', 'brightest', 'highest']);

const TRANSIENT_ICONS = Object.freeze({
    supernova: 'bi-stars',
    nova: 'bi-star-fill',
    cataclysmic: 'bi-star-half',
    tidal_disruption: 'bi-tornado',
    other: 'bi-star',
    unclassified: 'bi-question-circle',
});

const N12_ANNOUNCED_KEY = 'mab_n12_announced';
const N12_NEWS_DAYS = 3; // like the server (push_scheduler.py)

const _transientsView = { magnitude: 16, onlyTonight: true, faintOnGalaxies: false, sort: 'newest' };

/** Whether an admin has turned the list on (rendered in the page, then kept by app_settings.js). */
function transientsEnabled() {
    return document.body.dataset.transients === 'on';
}

/** Follow a change made in App settings without loading the page again. */
function setTransientsEnabled(enabled) {
    document.body.dataset.transients = enabled ? 'on' : 'off';
}

function _transientsLanguage() {
    return typeof i18n !== 'undefined' && i18n.getCurrentLanguage ? i18n.getCurrentLanguage() : undefined;
}

/** A date or moment of the server as "12 December", on the UTC day the discovery is reported for. */
function _transientDay(iso) {
    return new Intl.DateTimeFormat(_transientsLanguage(), { day: 'numeric', month: 'long', timeZone: 'UTC' })
        .format(new Date(iso));
}

function _transientNumber(value, digits = 1) {
    return new Intl.NumberFormat(_transientsLanguage(), {
        minimumFractionDigits: digits, maximumFractionDigits: digits,
    }).format(value);
}

function _transientAlert(kind, text) {
    const alert = document.createElement('div');
    alert.className = `alert alert-${kind}`;
    alert.textContent = text;
    return alert;
}

// ── The sub-tab ─────────────────────────────────────────────────────────────

/** Load the list and draw the sub-tab. */
async function showTransientsSection(container) {
    DOMUtils.clear(container);
    container.appendChild(_transientAlert('info', i18n.t('common.loading')));
    let data;
    let withActions;
    try {
        [data, withActions] = await Promise.all([
            fetchJSON('/api/skytonight/data/transients'),
            getSkyTonightDisplayAstrodex(),
        ]);
    } catch (error) {
        console.error('Could not load the new supernovae and novae:', error);
        DOMUtils.clear(container);
        container.appendChild(_transientAlert('danger', i18n.t('transients.load_failed')));
        return;
    }
    DOMUtils.clear(container);
    _renderTransientsState(container, data);
    if (data.state !== 'ready') return;

    const list = document.createElement('div');
    const draw = () => _renderTransientsList(list, data, withActions);
    container.appendChild(_buildTransientsFilters(draw));
    container.appendChild(list);
    draw();
}

/** What the list is, how recent it is, and what went wrong when something did. */
function _renderTransientsState(container, data) {
    if (data.state === 'off') {
        container.appendChild(_transientAlert('info', i18n.t('transients.off')));
        return;
    }

    const intro = document.createElement('p');
    intro.className = 'mb-2';
    intro.textContent = i18n.t('transients.intro');
    container.appendChild(intro);

    if (data.state === 'pending' && !data.failure) {
        container.appendChild(_transientAlert('info', i18n.t('transients.pending')));
    }
    if (data.stale) {
        container.appendChild(_transientAlert('warning', i18n.t('transients.stale', { date: _transientDay(data.through) })));
    }
    // Only an admin can act on it; the others are told when the list is missing or old
    if (data.failure && currentUser?.role === 'admin') {
        container.appendChild(_transientAlert('warning', i18n.t(`settings.tns_failure_${data.failure}`)));
    } else if (data.failure && data.state === 'pending') {
        container.appendChild(_transientAlert('warning', i18n.t('transients.load_failed')));
    }
    if (data.state !== 'ready') return;

    const source = document.createElement('p');
    source.className = 'small text-muted mb-3';
    const link = document.createElement('a');
    link.href = 'https://www.wis-tns.org/';
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = 'Transient Name Server';
    DOMUtils.append(source, `${i18n.t('transients.through', { date: _transientDay(data.through) })} ${i18n.t('transients.source')} `, link);
    container.appendChild(source);
}

function _buildTransientsSelect(id, labelKey, options, value, onChange) {
    const wrap = document.createElement('div');
    wrap.className = 'd-flex align-items-center gap-2';
    const label = document.createElement('label');
    label.className = 'form-label mb-0 small';
    label.htmlFor = id;
    label.textContent = i18n.t(labelKey);
    const select = document.createElement('select');
    select.className = 'form-select form-select-sm w-auto';
    select.id = id;
    options.forEach(([optionValue, text]) => {
        const option = document.createElement('option');
        option.value = String(optionValue);
        option.textContent = text;
        select.appendChild(option);
    });
    select.value = String(value);
    select.addEventListener('change', () => onChange(select.value));
    DOMUtils.append(wrap, label, select);
    return wrap;
}

function _buildTransientsSwitch(id, labelKey, checked, onChange) {
    const wrap = document.createElement('div');
    wrap.className = 'form-check form-switch mb-0';
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.className = 'form-check-input';
    input.id = id;
    input.setAttribute('role', 'switch');
    input.checked = checked;
    input.addEventListener('change', () => onChange(input.checked));
    const label = document.createElement('label');
    label.className = 'form-check-label small';
    label.htmlFor = id;
    label.textContent = i18n.t(labelKey);
    DOMUtils.append(wrap, input, label);
    return wrap;
}

function _buildTransientsFilters(draw) {
    const bar = document.createElement('div');
    bar.className = 'd-flex flex-wrap align-items-center gap-3 mb-3';
    const change = (name, read = (value) => value) => (value) => {
        _transientsView[name] = read(value);
        draw();
    };
    DOMUtils.append(
        bar,
        _buildTransientsSelect('transients-magnitude', 'common.labels.up_to_magnitude',
            TRANSIENTS_MAGNITUDES.map(value => [value, String(value)]), _transientsView.magnitude, change('magnitude', Number)),
        _buildTransientsSelect('transients-sort', 'transients.sort',
            TRANSIENTS_SORTS.map(value => [value, i18n.t(`transients.sort_${value}`)]), _transientsView.sort, change('sort')),
        _buildTransientsSwitch('transients-tonight', 'transients.only_tonight', _transientsView.onlyTonight, change('onlyTonight')),
        _buildTransientsSwitch('transients-galaxies', 'transients.faint_on_galaxies', _transientsView.faintOnGalaxies,
            change('faintOnGalaxies')),
    );
    return bar;
}

/** The objects that match the choices. A nearby supernova always does: it may brighten a lot. */
function _filterTransients(objects) {
    const compare = {
        newest: (a, b) => b.discovered.localeCompare(a.discovered),
        brightest: (a, b) => a.magnitude - b.magnitude,
        highest: (a, b) => (b.max_altitude ?? -90) - (a.max_altitude ?? -90),
    }[_transientsView.sort];
    return objects
        .filter(item => !_transientsView.onlyTonight || item.observable)
        .filter(item => item.nearby || item.magnitude <= _transientsView.magnitude
            || (_transientsView.faintOnGalaxies && item.galaxy))
        .sort(compare);
}

function _renderTransientsList(list, data, withActions) {
    DOMUtils.clear(list);
    const shown = _filterTransients(data.objects);

    const count = document.createElement('p');
    count.className = 'small text-muted mb-2';
    count.setAttribute('role', 'status');
    count.textContent = i18n.t('transients.count', { shown: shown.length, total: data.objects.length });
    list.appendChild(count);

    if (!data.night_start) list.appendChild(_transientAlert('info', i18n.t('transients.no_night')));
    if (shown.length === 0) {
        list.appendChild(_transientAlert('info', i18n.t('transients.none')));
        return;
    }
    const grid = document.createElement('div');
    grid.className = 'row row-cols-1 row-cols-md-2 row-cols-xxl-3 g-3';
    shown.forEach(item => grid.appendChild(_buildTransientCard(item, data, withActions)));
    list.appendChild(grid);
}

function _transientLine(text, className = '') {
    const line = document.createElement('div');
    line.className = `small ${className}`.trim();
    line.textContent = text;
    return line;
}

function _transientTypeLabel(item) {
    const key = `skytonight.type_${strToTranslateKey(item.object_type || '')}`;
    return i18n.has(key) ? i18n.t(key) : item.object_type;
}

/** "Up to 62° high at 23:40, observable for 5.2 h", or why not. */
function _transientTonight(item, timezone) {
    if (!item.observable) return i18n.t('transients.not_observable');
    return i18n.t('transients.tonight', {
        altitude: item.max_altitude,
        time: formatTimeOnlyInTimezone(item.best_time, timezone),
        hours: _transientNumber(item.hours),
    });
}

function _buildTransientBadges(item) {
    const badges = document.createElement('div');
    badges.className = 'd-flex flex-wrap gap-1 mb-2';
    const add = (className, text, title = '') => {
        const badge = document.createElement('span');
        badge.className = `badge ${className}`;
        badge.textContent = text;
        if (title) badge.title = title;
        badges.appendChild(badge);
    };
    add('bg-secondary', _transientTypeLabel(item));
    if (item.constellation) add('bg-light text-dark border', getConstellationDisplayName(item.constellation));
    if (item.nearby) add('bg-warning text-dark', i18n.t('transients.nearby'));
    if (item.in_astrodex) badges.appendChild(_buildCapturedBadge());
    return badges;
}

function _buildTransientCard(item, data, withActions) {
    const col = document.createElement('div');
    col.className = 'col';
    const card = document.createElement('div');
    card.className = 'card h-100';
    const body = document.createElement('div');
    body.className = 'card-body d-flex flex-column';

    const title = document.createElement('h3');
    title.className = 'h6 card-title mb-2';
    const link = document.createElement('a');
    // The address is built from the site and the designation, both checked by the server
    link.href = `${data.source_url}${encodeURIComponent(item.page)}`;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.title = i18n.t('transients.open_source');
    link.textContent = item.name;
    DOMUtils.append(title, DOMUtils.createIcon(`bi ${TRANSIENT_ICONS[item.kind] || 'bi-star'} icon-inline`), ' ', link);
    body.appendChild(title);
    body.appendChild(_buildTransientBadges(item));

    body.appendChild(_transientLine(i18n.t('transients.magnitude', {
        magnitude: _transientNumber(item.magnitude), date: _transientDay(item.discovered),
    })));
    if (item.galaxy) body.appendChild(_transientLine(i18n.t('transients.on_galaxy', { galaxy: item.galaxy })));
    body.appendChild(_transientLine(_transientTonight(item, data.timezone), item.observable ? 'text-success' : 'text-muted'));
    if (item.observable && item.moon_distance !== null) {
        body.appendChild(_transientLine(i18n.t('transients.moon', { distance: item.moon_distance }), 'text-muted'));
    }
    body.appendChild(_transientLine(`${item.ra_hms}  ${item.dec_dms}`, 'text-muted font-monospace'));
    if (item.nearby) body.appendChild(_transientLine(i18n.t('transients.nearby_help'), 'mt-2'));
    if (item.kind === 'unclassified') body.appendChild(_transientLine(i18n.t('transients.unclassified_help'), 'text-muted mt-2'));

    body.appendChild(_buildTransientActions(item, withActions));
    card.appendChild(body);
    col.appendChild(card);
    return col;
}

function _buildTransientActions(item, withActions) {
    const row = document.createElement('div');
    row.className = 'd-flex flex-wrap gap-2 mt-auto pt-3';
    const addButton = (icon, className, text, onClick) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `btn btn-sm ${className}`;
        if (icon) button.appendChild(DOMUtils.createIcon(`bi ${icon} icon-inline`));
        button.appendChild(document.createTextNode(text));
        button.addEventListener('click', () => onClick(button));
        row.appendChild(button);
        return button;
    };

    const chartTitle = i18n.t('common.labels.altitude_vs_time');
    addButton('bi-graph-up', 'btn-outline-secondary', i18n.t('common.labels.altitude'),
        () => showAlttimePopup(`${item.name} - ${chartTitle}`, item.id));
    addButton('bi-aspect-ratio', 'btn-outline-secondary', i18n.t('common.labels.framing'), () => openFraming(item.name));
    if (!withActions) return row;

    // The two actions of the Beginner cards (skytonight.js), with this list's own field names
    const target = { ...item, preferred_name: item.name, catalogue_id: item.catalogue, alttime_file: item.id };
    const plan = addButton('', 'btn-outline-primary',
        i18n.t(item.in_plan_my_night ? 'beginner_catalog.in_plan' : 'beginner_catalog.plan_it'),
        async (button) => {
            await _beginnerCatalogAddToPlan(target, button);
            item.in_plan_my_night = target.in_plan === true;
        });
    plan.disabled = Boolean(item.in_plan_my_night);
    const captured = addButton(item.in_astrodex ? '' : 'bi-plus-circle', 'btn-outline-success',
        i18n.t(item.in_astrodex ? 'beginner_catalog.captured' : 'navbar.astrodex'),
        async (button) => {
            await _beginnerCatalogAddToAstrodex(target, button);
            item.in_astrodex = target.in_astrodex === true;
        });
    captured.disabled = Boolean(item.in_astrodex);
    if (typeof buildWishlistButton === 'function') {
        row.appendChild(buildWishlistButton({
            name: item.name,
            catalogue: item.catalogue,
            type: item.object_type,
            constellation: (item.constellation || '').toLowerCase(),
            source: 'skytonight',
        }, Boolean(item.in_wishlist)));
    }
    return row;
}

// ── The events banner ───────────────────────────────────────────────────────

function openTransientsTab() {
    switchMainTab('skytonight');
    switchSubTab('skytonight', 'skytonight-transients');
}

/** The remarkable ones of the last weeks, observable tonight: `[]` when there is none, or on failure. */
async function fetchTransientHighlights() {
    if (!transientsEnabled()) return [];
    try {
        const data = await fetchJSON('/api/skytonight/transients/highlights');
        return (data.objects || []).map(item => ({ ...item, timezone: data.timezone }));
    } catch (error) {
        console.warn('Could not load the highlights of the new supernovae and novae:', error);
        return [];
    }
}

/** A highlight in the shape of the events of the banner (events_alerts.js). */
function transientBannerEvent(item) {
    return {
        title: i18n.t(`transients.highlight_${item.kind}`, { name: item.name }),
        description: [
            item.galaxy ? i18n.t('transients.on_galaxy', { galaxy: item.galaxy }) : '',
            i18n.t('transients.magnitude_at_discovery', { magnitude: _transientNumber(item.magnitude) }),
        ].filter(Boolean).join(' · '),
        timing_text: i18n.t('transients.banner_when', { date: _transientDay(item.discovered) }),
        viewing_lines: [_transientTonight(item, item.timezone)],
        icon_class: `bi ${TRANSIENT_ICONS[item.kind] || 'bi-star'}`,
        icon_color_class: 'text-must-see',
        open: openTransientsTab,
    };
}

// ── N12, for the browsers without Web Push ──────────────────────────────────

/** Same rule as the server (_check_n12_new_object): each object once, for the active location. */
async function checkNewObjectNotification() {
    if (!transientsEnabled() || !notificationManager.isTriggerEnabled('N12')) return;
    const data = await fetchJSON('/api/skytonight/data/transients');
    const hour = Number(new Intl.DateTimeFormat('en-US', { timeZone: data.timezone, hour: '2-digit', hourCycle: 'h23' }).format(new Date()));
    if (hour < 9 || hour >= 21) return; // news, not an alarm: by day only, like N10
    const limit = notificationManager.getMagnitudeLimit();
    let announced = [];
    try {
        announced = JSON.parse(localStorage.getItem(N12_ANNOUNCED_KEY)) || [];
    } catch (_error) {
        announced = [];
    }
    const item = (data.objects || []).find(candidate => candidate.observable
        && ['supernova', 'nova'].includes(candidate.kind)
        && (candidate.magnitude <= limit || candidate.nearby)
        && Date.now() - Date.parse(candidate.news_at) <= N12_NEWS_DAYS * 24 * 60 * 60 * 1000
        && !announced.includes(candidate.id));
    if (!item) return;

    const shown = await notificationManager.notify(
        'N12',
        i18n.t(`settings.push_n12_title_${item.kind}`),
        i18n.t(item.magnitude > limit ? 'settings.push_n12_body_nearby' : 'settings.push_n12_body', {
            name: item.galaxy ? `${item.name} (${item.galaxy})` : item.name,
            magnitude: _transientNumber(item.magnitude),
            altitude: item.max_altitude,
            time: formatTimeOnlyInTimezone(item.best_time, data.timezone),
        }),
        { url: '#skytonight/skytonight-transients', tag: `mab-N12-${item.id}` }
    );
    if (shown) localStorage.setItem(N12_ANNOUNCED_KEY, JSON.stringify([...announced, item.id].slice(-50)));
}
