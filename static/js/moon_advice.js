/* =====================================================
   Moon-aware filter advice (v1.10) - static/js/moon_advice.js

   One banner, shared by SkyTonight (Deep Sky Objects) and Plan My Night: tonight's Moon
   in one sentence, what the chosen equipment changes, and (SkyTonight only) the
   "Suits tonight's Moon" toggle. The server returns a level and figures
   (GET /api/skytonight/moon-advice); the sentence is built here from i18n keys.
   Rules and thresholds: docs/SKYTONIGHT.md#moon-aware-filter-advice.
   ===================================================== */

// Levels on which "Suits tonight's Moon" removes targets (dark and partial nights suit them all).
const MOON_ADVICE_FILTERING_LEVELS = new Set(['moderate', 'moonlit']);

const MOON_ADVICE_LEVEL_ICONS = {
    dark: 'bi-stars',
    partial: 'bi-moon',
    moderate: 'bi-moon-fill',
    moonlit: 'bi-brightness-high',
};

/** The interface language, for number and date formats. */
function _moonAdviceLanguage() {
    return typeof i18n !== 'undefined' && i18n.getCurrentLanguage ? i18n.getCurrentLanguage() : undefined;
}

/** A YYYY-MM-DD local date as a day label in the interface language (full month name: an
 * abbreviated one ends with a dot in some languages, doubling the sentence's own). */
function _moonAdviceDateLabel(isoDate) {
    if (!isoDate) return '';
    const date = new Date(`${isoDate}T12:00:00Z`);
    return new Intl.DateTimeFormat(_moonAdviceLanguage(), {
        weekday: 'short', day: 'numeric', month: 'long', timeZone: 'UTC',
    }).format(date);
}

/** The main sentence for a level, with its figures. */
function _moonAdviceSentence(advice) {
    const params = {
        percent: Math.round(advice.illumination_percent ?? 0),
        hours: advice.moonless_hours != null
            ? new Intl.NumberFormat(_moonAdviceLanguage(), { minimumFractionDigits: 1, maximumFractionDigits: 1 })
                .format(advice.moonless_hours)
            : '',
    };
    let text = i18n.t(`moon_advice.level_${advice.level}`, params);
    if (advice.next_dark_date && (advice.level === 'moderate' || advice.level === 'moonlit')) {
        text += ' ' + i18n.t('moon_advice.next_dark', { date: _moonAdviceDateLabel(advice.next_dark_date) });
    }
    return text;
}

/** The equipment sentence, or '' when the equipment does not change the advice. */
function _moonAdviceEquipmentSentence(advice) {
    const equipment = advice.equipment;
    if (!equipment) return '';
    if (equipment.kind === 'no_line') return i18n.t('moon_advice.equipment_no_line');
    const key = equipment.kind === 'mono_line' ? 'moon_advice.equipment_mono_line' : 'moon_advice.equipment_line';
    return i18n.t(key, { filter: equipment.filter_name || '' });
}

/**
 * Fetch tonight's advice and render the banner into `container` (cleared first).
 * Leaves the container empty when the advice is unavailable or the request fails.
 *
 * @param {HTMLElement|string} container
 * @param {object} [options]
 * @param {string|null} [options.combinationId] equipment combination to take into account
 * @param {boolean} [options.withToggle] show the "Suits tonight's Moon" toggle, on the nights
 *        it removes targets (moderate and moonlit)
 * @param {boolean} [options.toggled] current state of that toggle
 * @param {function(boolean):void} [options.onToggle] called with the new state
 * @returns {Promise<object|null>} the advice rendered, with `has_toggle`, or null
 */
async function renderMoonAdvice(container, options = {}) {
    const target = typeof container === 'string' ? document.getElementById(container) : container;
    if (!target) return;

    let advice;
    try {
        const query = options.combinationId ? `?combination_id=${encodeURIComponent(options.combinationId)}` : '';
        advice = await fetchJSON(`/api/skytonight/moon-advice${query}`);
    } catch (error) {
        console.warn('Moon advice unavailable', error);
        DOMUtils.clear(target);
        return null;
    }
    DOMUtils.clear(target);
    if (!advice || !advice.available || !advice.level) return null;

    const banner = document.createElement('div');
    banner.className = `moon-advice moon-advice--${advice.level}`;
    banner.setAttribute('role', 'note');

    const icon = DOMUtils.createIcon(`bi ${MOON_ADVICE_LEVEL_ICONS[advice.level] || 'bi-moon'} moon-advice-icon`);
    banner.appendChild(icon);

    const body = document.createElement('div');
    body.className = 'moon-advice-body';
    const sentence = document.createElement('div');
    sentence.className = 'moon-advice-text';
    sentence.textContent = _moonAdviceSentence(advice);
    body.appendChild(sentence);

    const equipmentText = _moonAdviceEquipmentSentence(advice);
    if (equipmentText) {
        const equipmentLine = document.createElement('div');
        equipmentLine.className = 'moon-advice-equipment';
        equipmentLine.textContent = equipmentText;
        body.appendChild(equipmentLine);
    }

    const hint = document.createElement('div');
    hint.className = 'moon-advice-hint';
    hint.textContent = i18n.t('moon_advice.rule_of_thumb');
    body.appendChild(hint);
    banner.appendChild(body);

    advice.has_toggle = Boolean(options.withToggle) && MOON_ADVICE_FILTERING_LEVELS.has(advice.level);
    if (advice.has_toggle) {
        const status = document.createElement('div');
        status.className = 'moon-advice-status';
        status.setAttribute('aria-live', 'polite');
        status.hidden = true;
        body.appendChild(status);

        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'btn btn-sm moon-advice-toggle';
        toggle.addEventListener('click', () => {
            const next = toggle.getAttribute('aria-pressed') !== 'true';
            if (typeof options.onToggle === 'function') options.onToggle(next);
        });
        banner.appendChild(toggle);
    }

    target.appendChild(banner);
    // After the banner is in the page: setMoonAdviceToggleState looks the button up there.
    if (advice.has_toggle) setMoonAdviceToggleState(target, Boolean(options.toggled));
    return advice;
}

/**
 * Show the toggle on or off without re-fetching the advice. When on, the status line says how
 * many targets the filter keeps (`shown`), or that the table is being filtered (`busy`).
 *
 * @param {HTMLElement|string} container the container given to renderMoonAdvice
 * @param {boolean} toggled
 * @param {object} [state]
 * @param {number|null} [state.shown] targets left in the table
 * @param {boolean} [state.busy] the filtered table is loading
 */
function setMoonAdviceToggleState(container, toggled, state = {}) {
    const target = typeof container === 'string' ? document.getElementById(container) : container;
    const toggle = target?.querySelector('.moon-advice-toggle');
    if (!toggle) return;
    toggle.classList.toggle('btn-primary', toggled);
    toggle.classList.toggle('btn-outline-primary', !toggled);
    toggle.setAttribute('aria-pressed', toggled ? 'true' : 'false');
    toggle.disabled = Boolean(state.busy);
    DOMUtils.clear(toggle);
    DOMUtils.append(
        toggle,
        DOMUtils.createIcon(`bi ${toggled ? 'bi-funnel-fill' : 'bi-funnel'} icon-inline`),
        i18n.t('moon_advice.suits_tonight')
    );

    const banner = toggle.closest('.moon-advice');
    banner?.classList.toggle('moon-advice--filtering', toggled);
    const status = banner?.querySelector('.moon-advice-status');
    if (!status) return;
    status.hidden = !toggled;
    if (!toggled) {
        status.textContent = '';
    } else if (state.busy) {
        status.textContent = i18n.t('common.loading');
    } else if (state.shown != null) {
        status.textContent = i18n.t('moon_advice.filter_on', { count: state.shown });
    }
}
