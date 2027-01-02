// ======================
// Week outlook
// ======================
// Which of the next seven nights to keep free: one cell per night, and a detail on click with
// the hours of that night and its best targets. Scores and texts come from /api/week-outlook.

let weekOutlookData = null;
// Only the last load may draw: a slow answer must not replace a newer one
let weekOutlookLoads = 0;

const WEEK_VERDICT_ICONS = {
    clear: 'bi-moon-stars-fill',
    clear_moon: 'bi-moon-fill',
    cloudy: 'bi-cloud-moon-fill',
    overcast: 'bi-clouds-fill',
    rain: 'bi-cloud-rain-heavy-fill',
    windy: 'bi-wind',
    hazy: 'bi-cloud-haze2-fill',
    turbulent: 'bi-tornado',
    no_darkness: 'bi-sunset-fill',
    no_data: 'bi-question-circle'
};

function weekText(key, values) {
    return i18n.t(`week_outlook.${key}`, values);
}

/** Quality level of a 0-10 score, on the scale of "Tonight's Score". */
function weekScoreLevel(score) {
    if (score >= 8) return 'excellent';
    if (score >= 6) return 'good';
    if (score >= 4) return 'fair';
    return score >= 2 ? 'poor' : 'bad';
}

function weekScoreColor(score) {
    if (score >= 6) return 'text-success';
    return score >= 4 ? 'text-warning' : 'text-danger';
}

/** "Thu 7" or "Thursday, 7 January": the evening a night begins, whatever the browser's time zone. */
function weekNightName(date, options) {
    return new Intl.DateTimeFormat(i18n.getCurrentLanguage(), { ...options, timeZone: 'UTC' })
        .format(new Date(`${date}T12:00:00Z`));
}

function weekNightLongName(date) {
    return weekNightName(date, { weekday: 'long', day: 'numeric', month: 'long' });
}

function weekNumber(value, digits = 1) {
    return new Intl.NumberFormat(i18n.getCurrentLanguage(), { maximumFractionDigits: digits }).format(value);
}

/** A 0-10 value, always with its decimal: 7.0 next to 6.8. */
function weekScore(value) {
    return new Intl.NumberFormat(i18n.getCurrentLanguage(), { minimumFractionDigits: 1, maximumFractionDigits: 1 })
        .format(value);
}

/** A "HH:MM" clock reading of the observing site, in the 12 or 24 hour format the user chose. */
function weekClock(text) {
    const match = /^(\d{2}):(\d{2})$/.exec(text || '');
    return match ? formatTimeOnlyInTimezone(`2000-01-01T${match[1]}:${match[2]}:00Z`, 'UTC') : '-';
}

function weekPercent(value) {
    return `${weekNumber(value, 0)}${i18n.t('units.percent')}`;
}

function weekWind(value) {
    return `${weekNumber(value, 0)} ${i18n.t('units.wind_speed_kmh')}`;
}

function weekDewLabel(level) {
    return i18n.t(`common.quality_scale.${String(level).toLowerCase()}`);
}

function weekDewColor(level) {
    if (level === 'CRITICAL' || level === 'HIGH') return 'text-danger';
    return level === 'MODERATE' ? 'text-warning' : 'text-success';
}

function weekElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
}

// ----------------------
// The seven cells
// ----------------------

async function loadWeekOutlook() {
    const display = document.getElementById('week-outlook-display');
    if (!display) return;
    const load = ++weekOutlookLoads;
    if (!weekOutlookData) weekOutlookMessage(display, weekText('loading'));

    try {
        const data = await fetchJSONWithRetry('/api/week-outlook', {}, {
            maxAttempts: 6,
            baseDelayMs: 2000,
            maxDelayMs: 20000,
            timeoutMs: 15000,
            shouldRetryData: (payload) => payload && payload.status === 'pending'
        });
        if (load !== weekOutlookLoads) return;
        weekOutlookData = data && Array.isArray(data.nights) ? data : null;
        renderWeekOutlook();
    } catch (error) {
        if (load !== weekOutlookLoads) return;
        console.error('Error loading the week outlook:', error);
        weekOutlookData = null;
        weekOutlookMessage(display, weekText('error'));
    }
}

function weekOutlookMessage(display, message) {
    DOMUtils.clear(display);
    display.appendChild(weekElement('p', 'text-muted fst-italic mb-0', message));
}

function renderWeekOutlook() {
    const display = document.getElementById('week-outlook-display');
    if (!display) return;
    if (!weekOutlookData || !weekOutlookData.nights.length) {
        weekOutlookMessage(display, weekText('pending'));
        return;
    }
    DOMUtils.clear(display);
    display.appendChild(buildWeekHeadline());

    const band = weekElement('div', 'week-band');
    weekOutlookData.nights.forEach((night, index) => band.appendChild(buildWeekNight(night, index)));
    display.appendChild(band);
}

/** The sentence that answers the question before the cells do. */
function buildWeekHeadline() {
    const best = weekOutlookData.nights.find((night) => night.date === weekOutlookData.best_date);
    const line = weekElement('p', 'week-headline');
    if (!best) {
        DOMUtils.append(line, DOMUtils.createIcon('bi bi-cloud-slash icon-inline'), weekText('no_best'));
        return line;
    }
    const key = best.confidence === 'trend' ? 'best_line_trend' : 'best_line';
    DOMUtils.append(
        line,
        DOMUtils.createIcon('bi bi-star-fill icon-inline text-warning'),
        weekText(key, { night: weekNightLongName(best.date) })
    );
    return line;
}

function buildWeekNight(night, index) {
    const isBest = night.date === weekOutlookData.best_date;
    const isTrend = night.confidence === 'trend';
    const verdict = weekText(`verdict.${night.verdict}`);
    const name = index === 0 ? weekText('tonight') : weekNightName(night.date, { weekday: 'short', day: 'numeric' });

    const cell = weekElement('button', 'card week-night');
    cell.type = 'button';
    if (isBest) cell.classList.add('week-night-best');
    if (isTrend) cell.classList.add('week-night-trend');
    cell.addEventListener('click', () => openWeekNight(night.date));

    cell.appendChild(weekElement('span', 'week-night-day', name));
    cell.appendChild(DOMUtils.createIcon(`bi ${WEEK_VERDICT_ICONS[night.verdict] || 'bi-moon'}`, 'week-night-icon'));

    const score = weekElement('span', 'week-night-score', night.available ? weekScore(night.score) : '-');
    score.classList.add(night.available ? weekScoreColor(night.score) : 'text-muted');
    cell.appendChild(score);
    cell.appendChild(weekElement('span', 'week-night-verdict', verdict));

    const facts = weekElement('span', 'week-night-facts');
    if (night.available) {
        const clear = weekText('clear_short', { percent: weekNumber(night.clear_sky_percent, 0) });
        facts.appendChild(buildWeekFact('bi-clouds', clear, 'astro_weather.cloud_layers'));
        facts.appendChild(buildWeekFact('bi-wind', weekWind(night.wind_kmh), 'weather.wind'));
        facts.appendChild(buildWeekFact(
            `bi-droplet-half ${weekDewColor(night.dew_risk)}`, weekDewLabel(night.dew_risk), 'astro_weather.dew_risk'
        ));
    }
    if (night.darkness !== 'none') {
        const moonless = weekText('moonless_short', { hours: weekNumber(night.moonless_hours) });
        facts.appendChild(buildWeekFact('bi-moon', moonless, 'week_outlook.moonless'));
    }
    cell.appendChild(facts);

    const flag = weekElement('span', 'week-night-flag');
    if (isBest) {
        DOMUtils.append(flag, DOMUtils.createIcon('bi bi-star-fill icon-inline'), weekText('best_badge'));
    } else if (isTrend) {
        flag.textContent = weekText('trend_badge');
        flag.title = weekText('trend_hint');
    }
    cell.appendChild(flag);

    // Read aloud as one sentence rather than a list of figures
    const spoken = [weekNightLongName(night.date), night.available ? `${weekScore(night.score)}/10` : '', verdict];
    cell.setAttribute('aria-label', weekText('open_detail', { night: spoken.filter(Boolean).join(', ') }));
    return cell;
}

function buildWeekFact(icon, value, labelKey) {
    const fact = weekElement('span', 'week-night-fact');
    fact.title = i18n.t(labelKey);
    DOMUtils.append(fact, DOMUtils.createIcon(`bi ${icon}`), value);
    return fact;
}

// ----------------------
// Detail of one night
// ----------------------

function openWeekNight(date) {
    const night = weekOutlookData && weekOutlookData.nights.find((candidate) => candidate.date === date);
    if (!night) return;
    const time = (iso) => formatTimeOnlyInTimezone(iso, weekOutlookData.timezone);

    const body = weekElement('div', 'week-detail');
    body.appendChild(weekElement('p', 'week-detail-verdict', weekText(`verdict.${night.verdict}`)));
    body.appendChild(weekElement('p', 'mb-1', weekText(`dark_${night.darkness}`, {
        start: time(night.start),
        end: time(night.end)
    })));
    if (night.confidence === 'trend') body.appendChild(weekElement('p', 'text-muted small mb-1', weekText('trend_hint')));
    if (night.darkness !== 'none' && !night.available) {
        body.appendChild(weekElement('p', 'text-muted fst-italic', weekText('no_forecast')));
    }

    if (night.available) {
        const plate = weekElement('div', 'mb-3');
        body.appendChild(plate);
        DOMUtils.buildStatPlate(plate, buildWeekFigures(night));
        body.appendChild(weekElement('h6', 'week-detail-title', weekText('hours_title')));
        body.appendChild(buildWeekHours(night, time));
    }

    if (night.darkness !== 'none') {
        body.appendChild(weekElement('h6', 'week-detail-title', weekText('targets_title')));
        const targets = weekElement('div', '', weekText('targets_loading'));
        body.appendChild(targets);
        loadWeekTargets(night.date, targets);
    }
    body.appendChild(weekElement('p', 'text-muted small mb-0 mt-3', weekText('updated', {
        date: formatTimeThenDate(weekOutlookData.generated_at)
    })));

    createModal(weekText('detail_title', { night: weekNightLongName(night.date) }), body, 'lg');
    openModal('modal_lg_close');
}

function buildWeekFigures(night) {
    return {
        hero: {
            value: `${weekScore(night.score)}/10`,
            label: i18n.t(`common.quality_scale.${weekScoreLevel(night.score)}`),
            hint: weekText('good_hours', { hours: night.good_hours })
        },
        figures: [
            { icon: 'bi-clouds', value: weekPercent(night.clear_sky_percent), label: i18n.t('astro_weather.cloud_layers') },
            {
                icon: 'bi-moon',
                value: `${weekNumber(night.moonless_hours)} h`,
                label: weekText('moonless'),
                hint: weekText('moon_lit', { percent: weekNumber(night.moon_illumination_percent, 0) })
            },
            {
                icon: 'bi-wind',
                value: weekWind(night.wind_kmh),
                label: i18n.t('weather.wind'),
                hint: weekText('wind_max', { speed: weekWind(night.wind_max_kmh) })
            },
            {
                icon: 'bi-droplet-half',
                value: weekDewLabel(night.dew_risk),
                label: i18n.t('astro_weather.dew_risk'),
                hint: `${i18n.t('common.labels.humidity')} ${weekPercent(night.humidity_percent)}`
            },
            { icon: 'bi-eye', value: `${weekScore(night.seeing_pickering)}/10`, label: i18n.t('common.labels.seeing') },
            { icon: 'bi-stars', value: weekPercent(night.transparency_percent), label: i18n.t('common.labels.transparency') },
            {
                icon: 'bi-cloud-rain',
                value: `${weekNumber(night.precipitation_mm)} ${i18n.t('units.precipitation_mm')}`,
                label: i18n.t('weather.precipitation')
            }
        ]
    };
}

function buildWeekHours(night, time) {
    const columns = [
        [weekText('hour'), (hour) => time(hour.time)],
        [i18n.t('common.labels.score'), (hour) => weekScore(hour.score), (hour) => `fw-bold ${weekScoreColor(hour.score)}`],
        [i18n.t('astro_weather.cloud_layers'), (hour) => weekPercent(hour.clear_sky_percent)],
        [i18n.t('weather.wind'), (hour) => weekWind(hour.wind_kmh)],
        [i18n.t('astro_weather.dew_risk'), (hour) => weekDewLabel(hour.dew_risk), (hour) => weekDewColor(hour.dew_risk)],
        [i18n.t('weather.precipitation'), (hour) => `${weekNumber(hour.precipitation_mm)} ${i18n.t('units.precipitation_mm')}`],
        [i18n.t('common.labels.seeing'), (hour) => weekScore(hour.seeing_pickering)],
        [i18n.t('common.labels.transparency'), (hour) => weekPercent(hour.transparency_percent)],
        [i18n.t('common.labels.moon'), (hour) => (hour.moon_altitude > 0 ? `${weekNumber(hour.moon_altitude, 0)}°` : '-')]
    ];
    const wrapper = weekElement('div', 'table-responsive mb-3');
    const table = weekElement('table', 'table table-sm week-hours');
    const head = document.createElement('tr');
    columns.forEach(([label]) => {
        const cell = weekElement('th', '', label);
        cell.scope = 'col';
        head.appendChild(cell);
    });
    const thead = document.createElement('thead');
    thead.appendChild(head);
    const tbody = document.createElement('tbody');
    night.hours.forEach((hour) => {
        const row = document.createElement('tr');
        columns.forEach(([, value, className]) => {
            row.appendChild(weekElement('td', className ? className(hour) : '', value(hour)));
        });
        tbody.appendChild(row);
    });
    table.appendChild(thead);
    table.appendChild(tbody);
    wrapper.appendChild(table);
    return wrapper;
}

async function loadWeekTargets(date, container) {
    try {
        const data = await fetchJSON(`/api/week-outlook/${encodeURIComponent(date)}/targets`);
        // The detail may be closed by now: the nodes are then off the page, and filling them is harmless
        DOMUtils.clear(container);
        if (!data.targets.length) {
            container.textContent = weekText('targets_none');
            return;
        }
        const list = weekElement('ul', 'week-targets');
        data.targets.forEach((target) => list.appendChild(buildWeekTarget(target)));
        container.appendChild(list);
    } catch (error) {
        console.error('Error loading the targets of a night:', error);
        container.textContent = weekText('targets_error');
    }
}

function buildWeekTarget(target) {
    const item = weekElement('li', 'week-target');
    const names = target.catalogue_names || {};
    const others = [names.Messier, names.CommonName].filter((name) => name && name !== target.preferred_name);

    const title = weekElement('div', 'week-target-title');
    const name = weekElement('button', 'btn btn-link p-0 fw-bold', target.preferred_name);
    name.type = 'button';
    name.addEventListener('click', () => showObjectInfoModal(target.preferred_name));
    title.appendChild(name);
    if (others.length) title.appendChild(weekElement('span', 'text-muted small', others.join(', ')));
    const score = weekElement(
        'span', `badge ${_astroScoreBadgeClass(target.astro_score)}`, weekPercent(target.astro_score * 100)
    );
    score.title = 'AstroScore';
    title.appendChild(score);
    item.appendChild(title);

    item.appendChild(weekElement('div', 'text-muted small', [
        collectionTypeLabel(target.object_type),
        weekText('target_best', { time: weekClock(target.max_altitude_time), altitude: weekNumber(target.max_altitude, 0) }),
        weekText('target_hours', { hours: weekNumber(target.observable_hours) })
    ].filter(Boolean).join(' · ')));
    return item;
}

window.addEventListener('i18nLanguageChanged', () => {
    if (weekOutlookData) renderWeekOutlook();
});

// ----------------------
// Notification N10
// ----------------------

const WEEK_ANNOUNCED_KEY = 'myastroboard_week_best_night';

/** "Tonight", "Tomorrow night" or "Thursday night": how the notification names a night. */
function weekNightSpoken(date, today) {
    const days = Math.round((Date.parse(date) - Date.parse(today)) / 86400000);
    const weekdays = ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday'];
    const name = { 0: 'tonight', 1: 'tomorrow' }[days] || weekdays[new Date(`${date}T12:00:00Z`).getUTCDay()];
    return weekText(`night_names.${name}`);
}

/**
 * N10 - the best night of the week ahead, for the browsers without Web Push. Same rule as the
 * server (_check_n10_best_night): an announced night stands until it is over or no longer good.
 */
function _checkWeekOutlookN10(data) {
    if (typeof notificationManager === 'undefined' || !notificationManager.isTriggerEnabled('N10')) return;
    const nights = Array.isArray(data?.nights) ? data.nights : [];
    const best = nights.find((night) => night.date === data.best_date);
    if (!best) return;

    const site = Object.fromEntries(new Intl.DateTimeFormat('en-US', {
        timeZone: data.timezone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', hourCycle: 'h23'
    }).formatToParts(new Date()).map((part) => [part.type, part.value]));
    const hour = Number(site.hour);
    if (hour < 9 || hour >= 21) return;

    const announced = localStorage.getItem(WEEK_ANNOUNCED_KEY);
    if (nights.some((night) => night.date === announced && night.good)) return;
    if (notificationManager.wasRecentlyNotified('N10', 20 * 60 * 60 * 1000)) return;

    const body = best.confidence === 'forecast' ? 'settings.push_n10_body' : 'settings.push_n10_body_trend';
    notificationManager.notify(
        'N10',
        i18n.t('settings.push_n10_title'),
        i18n.t(body, {
            night: weekNightSpoken(best.date, `${site.year}-${site.month}-${site.day}`),
            score: best.score.toFixed(1),
            hours: best.moonless_hours.toFixed(1)
        }),
        { url: '#forecast-astro/astro-weather', tag: `mab-N10-${best.date}` }
    ).then((shown) => {
        if (shown) localStorage.setItem(WEEK_ANNOUNCED_KEY, best.date);
    });
}
