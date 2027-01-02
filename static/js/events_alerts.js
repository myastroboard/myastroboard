/**
 * Events Alert System for MyAstroBoard
 * 
 * Displays upcoming astronomical events as alerts/banners on the dashboard
 * with options to share as images on social media
 */

const API_ENDPOINT_EVENTS = `${API_BASE}/api/events/upcoming`;

// Cache for events data
let cachedEvents = null;
let cachedHighlights = []; // new supernovae and novae worth a card in the banner (transients.js)
let lastEventsUpdate = null;
const EVENTS_CACHE_DURATION = 5 * 60 * 1000; // 5 minutes
const EVENTS_ROTARY_INTERVAL = 5000; // 5 seconds
let eventsRotaryIntervalId = null;

function resolveEventIconClass(event) {
    return event?.icon_class || 'bi bi-star-fill';
}

function resolveEventBannerModifier(event) {
    const map = {
        'text-must-see':  'mustsee',
        'text-danger':    'critical',
        'text-warning':   'high',
        'text-info':      'medium',
        'text-secondary': 'low',
    };
    return map[event?.icon_color_class] || 'medium';
}

// Multi-day astro events (meteor showers, comet visibility windows) carry a start_time/end_time
// span around peak_time. Below this threshold the window is effectively instantaneous (eclipses,
// transits, moon phases...) and gets displayed/handled as a single moment instead.
const EVENT_RANGE_THRESHOLD_MS = 36 * 60 * 60 * 1000; // 36h

function _eventSpansMultipleDays(event) {
    if (!event?.start_time || !event?.end_time) return false;
    const start = new Date(event.start_time).getTime();
    const end = new Date(event.end_time).getTime();
    return Number.isFinite(start) && Number.isFinite(end) && (end - start) > EVENT_RANGE_THRESHOLD_MS;
}

// True when "now" falls within the event's start_time..end_time span - used to only
// offer the altitude-graph button (SkyTonight's per-target popup) while it's actually
// relevant to plan tonight's session, not for an event that's still months away.
function _eventIsActiveNow(event) {
    if (!event?.start_time || !event?.end_time) return false;
    const now = Date.now();
    const start = new Date(event.start_time).getTime();
    const end = new Date(event.end_time).getTime();
    return Number.isFinite(start) && Number.isFinite(end) && now >= start && now <= end;
}

// Short "Mon D" label in the observer's configured timezone, for date-range display.
function _formatShortDate(isoString, locale = navigator.language) {
    if (!isoString) return '';
    const date = new Date(isoString);
    if (isNaN(date.getTime())) return '';
    const tz = (typeof _getObservationTimezone === 'function') ? _getObservationTimezone() : undefined;
    const tzOpt = tz ? { timeZone: tz } : {};
    return new Intl.DateTimeFormat(locale, { month: 'short', day: 'numeric', ...tzOpt }).format(date);
}

/**
 * Render an event's timing: a single instant for most events, or a date range
 * (with peak called out) for multi-day windows like meteor showers/comets.
 */
function formatEventTiming(event) {
    if (!event.peak_time) return '';
    if (!_eventSpansMultipleDays(event)) {
        return formatTimeThenDate(event.peak_time);
    }
    return i18n.t('calendar.date_range_with_peak', {
        start: _formatShortDate(event.start_time),
        end: _formatShortDate(event.end_time),
        peak: _formatShortDate(event.peak_time),
    });
}

/**
 * When to look at a conjunction from here, or the two moments of an occultation: one sentence each.
 * Empty for every other event, and for a conjunction that cannot be seen.
 */
function eventViewingLines(event) {
    if (event?.viewing_lines) return event.viewing_lines; // already in words (transients.js)
    const details = event?.raw_data;
    if (!details) return [];
    if (details.contacts) {
        const clock = (iso) => formatTimeOnly(iso);
        return [['disappearance', 'disappears'], ['reappearance', 'reappears']].map(([name, key]) => {
            const contact = details.contacts[name];
            if (!contact.visible) return i18n.t(`calendar.${key}_hidden`, { time: clock(contact.time) });
            return i18n.t(`calendar.${key}`, {
                time: clock(contact.time),
                edge: i18n.t(contact.limb === 'lit' ? 'calendar.edge_lit' : 'calendar.edge_dark'),
                altitude: Math.round(contact.altitude_degrees),
            });
        });
    }
    if (!details.best_time) return [];
    const separation = Number(details.best_separation_degrees);
    return [i18n.t('calendar.best_seen', {
        when: formatTimeThenDate(details.best_time),
        altitude: Math.round(details.best_altitude_degrees),
        separation: separation.toFixed(separation < 1 ? 2 : 1),
    })];
}

/** One line of {@link eventViewingLines} with its icon. */
function createEventViewingLine(text, className) {
    const line = document.createElement('div');
    line.className = className;
    DOMUtils.append(line, DOMUtils.createIcon('bi bi-eye', 'icon-inline me-1'), text);
    return line;
}

/**
 * Like getDaysUntilText, but a multi-day event reads as "happening now" for its whole
 * start_time..end_time span instead of only on the exact peak day.
 */
function getEventStatusText(event) {
    if (_eventSpansMultipleDays(event)) {
        const now = Date.now();
        const start = new Date(event.start_time).getTime();
        const end = new Date(event.end_time).getTime();
        if (now >= start && now <= end) return i18n.t('calendar.happening_now');
        if (now < start) return getDaysUntilText(Math.ceil((start - now) / 86400000));
    }
    return getDaysUntilText(event.days_until_event);
}

/**
 * Initialize events alert system
 */
function initializeEventsSystem() {
    loadAndDisplayEvents();
    
    // Refresh events periodically
    setInterval(loadAndDisplayEvents, 10 * 60 * 1000); // Every 10 minutes
}

/**
 * Clear events cache to force refresh
 */
function clearEventsCache() {
    cachedEvents = null;
    lastEventsUpdate = null;
}

/**
 * Load upcoming events from API
 */
async function loadAndDisplayEvents() {
    try {
        // Ensure translations are loaded before rendering any i18n strings
        await i18n.ready;

        // Check cache first
        const now = new Date().getTime();
        if (cachedEvents && lastEventsUpdate && (now - lastEventsUpdate) < EVENTS_CACHE_DURATION) {
            displayEvents(cachedEvents, cachedHighlights);
            return;
        }

        const currentLang = (typeof i18n !== 'undefined' && typeof i18n.getCurrentLanguage === 'function')
            ? i18n.getCurrentLanguage()
            : 'en';
        const [response, highlights] = await Promise.all([
            fetch(`${API_ENDPOINT_EVENTS}?lang=${encodeURIComponent(currentLang)}`),
            fetchTransientHighlights(),
        ]);

        if (!response.ok) {
            console.warn(`Failed to fetch events: ${response.status}`);
            return;
        }

        const eventsData = await response.json();
        cachedEvents = eventsData;
        cachedHighlights = highlights;
        lastEventsUpdate = new Date().getTime();
        displayEvents(eventsData, highlights);
    } catch (error) {
        console.error("Error loading events:", error);
    }
}

/**
 * Display events in the alerts container & timeline section
 * @param {object} eventsData
 * @param {Array<object>} [highlights] new supernovae and novae, shown in the banner only: they have no date to come
 */
function displayEvents(eventsData, highlights = []) {
    const container = document.getElementById('events-alerts-container');
    if (!container) {
        console.warn("Events alert container not found in DOM");
        return;
    }

    const timelineContainer = document.getElementById('calendar-display');
    if (!timelineContainer) {
        console.warn("Events timeline container not found in DOM");
        return;
    }

    // Clear existing alerts
    DOMUtils.clear(container);
    DOMUtils.clear(timelineContainer);
    stopEventsRotary();

    // Check if we have any upcoming events
    const nextEvent = eventsData.next_event;
    const eventsIn30Days = eventsData.events_next_30_days || [];    
    const visibleEvents = eventsIn30Days.filter(event => event.visibility);
    //const visibleEvents = eventsIn30Days; // Debug to see some events regardless of visibility for now

    //console.log("Events data received:", eventsData);
    //console.log("Next event:", nextEvent);
    //console.log("All events in next 30 days:", eventsIn30Days);
    //console.log("Visible events in next 30 days:", visibleEvents);


    // TIMELINE EVENTS MANAGEMENT
    // No events to display in timeline
    if (!nextEvent || eventsIn30Days.length === 0) {
        const noEventsMsg = document.createElement('div');
        noEventsMsg.className = 'alert alert-info';
        noEventsMsg.textContent = i18n.t('calendar.no_significant_events');
        timelineContainer.appendChild(noEventsMsg);

    // Events to display in timeline 
    } else {
        // Create event timeline
        const eventTimelineItems = createEventTimeline(eventsIn30Days);        
        timelineContainer.appendChild(eventTimelineItems);
    }

    // BANNER EVENTS MANAGEMENT
    // The next event first, then what has just appeared in the sky, then the other events
    const bannerEvents = nextEvent ? visibleEvents.slice() : [];
    bannerEvents.splice(1, 0, ...highlights.map(transientBannerEvent));

    // Nothing to show: hide the events banner
    if (bannerEvents.length === 0) {
        // No events to display
        container.style.display = 'none';
        return;
    }

    // Show the events banner
    container.style.display = 'block';

    // Display up to first 5 events in continuous rotary banner
    startEventsRotary(container, bannerEvents.slice(0, 5));
}

function stopEventsRotary() {
    if (eventsRotaryIntervalId) {
        clearInterval(eventsRotaryIntervalId);
        eventsRotaryIntervalId = null;
    }
}

function startEventsRotary(container, events) {
    if (!container || !events || events.length === 0) {
        return;
    }

    let currentIndex = 0;
    DOMUtils.clear(container);
    const cards = events.map(createEventAlertCard);

    if (events.length === 1) {
        container.appendChild(cards[0]);
        return;
    }

    // Every card stays in the page, one over the other, and only one is visible: the banner
    // keeps the height of the tallest, so the page below does not move at each turn.
    const slides = document.createElement('div');
    slides.className = 'event-banner-slides';
    slides.append(...cards);
    cards[currentIndex].classList.add('is-active');
    container.appendChild(slides);

    // Build dots navigation. Each dot is a button with a generous padded hit area
    // (the visible dot itself stays small) so it's actually tappable on mobile.
    const dotsNav = document.createElement('div');
    dotsNav.className = 'event-banner-dots';
    events.forEach((event, i) => {
        const dot = document.createElement('button');
        dot.type = 'button';
        dot.className = 'event-banner-dot-hit';
        dot.setAttribute('aria-label', event?.title || `${i + 1}`);
        dot.appendChild(document.createElement('span')).className = 'event-banner-dot' + (i === 0 ? ' active' : '');
        dot.addEventListener('click', () => {
            currentIndex = i;
            if (eventsRotaryIntervalId) {
                clearInterval(eventsRotaryIntervalId);
                eventsRotaryIntervalId = null;
            }
            showEvent(currentIndex);
            eventsRotaryIntervalId = setInterval(() => {
                currentIndex = (currentIndex + 1) % events.length;
                showEvent(currentIndex);
            }, EVENTS_ROTARY_INTERVAL);
        });
        dotsNav.appendChild(dot);
    });
    container.appendChild(dotsNav);

    function showEvent(idx) {
        cards.forEach((card, i) => card.classList.toggle('is-active', i === idx));
        dotsNav.querySelectorAll('.event-banner-dot').forEach((dot, i) => {
            dot.classList.toggle('active', i === idx);
        });
    }

    eventsRotaryIntervalId = setInterval(() => {
        currentIndex = (currentIndex + 1) % events.length;
        showEvent(currentIndex);
    }, EVENTS_ROTARY_INTERVAL);
}

/**
 * Create a prominent banner card for an event
 */
function createEventAlertCard(event) {
    const banner = document.createElement('div');
    banner.className = `event-banner event-banner--${resolveEventBannerModifier(event)}`;

    // Left icon circle
    const iconWrap = document.createElement('div');
    iconWrap.className = 'event-banner__icon';
    iconWrap.appendChild(DOMUtils.createIcon(resolveEventIconClass(event)));
    banner.appendChild(iconWrap);

    // Content area
    const content = document.createElement('div');
    content.className = 'event-banner__content';

    const titleRow = document.createElement('div');
    titleRow.className = 'event-banner__title-row';

    const titleEl = document.createElement('div');
    titleEl.className = 'event-banner__title';
    titleEl.textContent = event.title || '';
    titleRow.appendChild(titleEl);

    if (event.importance === 'critical') {
        const mustSeeBadge = document.createElement('span');
        mustSeeBadge.className = 'event-banner__badge';
        mustSeeBadge.appendChild(DOMUtils.createIcon('bi bi-star-fill', 'icon-inline me-1'));
        mustSeeBadge.appendChild(document.createTextNode(i18n.t('calendar.importance.critical')));
        titleRow.appendChild(mustSeeBadge);
    }

    content.appendChild(titleRow);

    if (event.description) {
        const descEl = document.createElement('div');
        descEl.className = 'event-banner__desc';
        descEl.textContent = event.description;
        content.appendChild(descEl);
    }

    const hasPeak = event.peak_time && event.days_until_event !== undefined;
    const timing = event.timing_text || (hasPeak ? `${formatEventTiming(event)} · ${getEventStatusText(event)}` : '');
    if (timing) {
        const metaEl = document.createElement('div');
        metaEl.className = 'event-banner__meta';
        metaEl.appendChild(DOMUtils.createIcon('bi bi-calendar-event text-danger', 'icon-inline me-1'));
        metaEl.appendChild(document.createTextNode(timing));
        content.appendChild(metaEl);
    }

    eventViewingLines(event).forEach(text => content.appendChild(createEventViewingLine(text, 'event-banner__meta')));

    if (event.altitude_limited) {
        const altitudeNoteEl = document.createElement('div');
        altitudeNoteEl.className = 'event-banner__meta text-warning';
        altitudeNoteEl.appendChild(DOMUtils.createIcon('bi bi-exclamation-triangle-fill', 'icon-inline me-1'));
        altitudeNoteEl.appendChild(document.createTextNode(i18n.t('calendar.altitude_limited_note')));
        content.appendChild(altitudeNoteEl);
    }

    banner.appendChild(content);

    // Action button
    const actionEl = document.createElement('div');
    actionEl.className = 'event-banner__action';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-sm event-banner__btn';
    btn.setAttribute('aria-label', i18n.t('calendar.details'));
    btn.appendChild(DOMUtils.createIcon('bi bi-journal-text', 'icon-inline'));
    const btnLabel = document.createElement('span');
    btnLabel.className = 'event-banner__btn-label';
    btnLabel.textContent = ' ' + i18n.t('calendar.details');
    btn.appendChild(btnLabel);
    btn.addEventListener('click', (e) => {
        e.preventDefault();
        if (event.open) event.open();
        else scrollToEventDetails(event.event_type, event.structure_key);
    });
    actionEl.appendChild(btn);
    banner.appendChild(actionEl);

    return banner;
}

/**
 * Create timeline items for a list of events
 */
function createEventTimeline(events) {
    const timelineListUl = document.createElement('ul');
    timelineListUl.className = 'timeline-with-icons ms-3';

    events.forEach(event => {
        //console.log(event);

        const item = document.createElement('li');
        item.className = 'timeline-item mb-3 rounded p-2 ps-3';

        // Icon
        const iconSpan = document.createElement('span');
        iconSpan.className = 'timeline-icon';
        iconSpan.appendChild(DOMUtils.createIcon(resolveEventIconClass(event), 'text-white'));        
        // Class following the event visibility true/false
        const visibilityBadge = document.createElement('span');
        visibilityBadge.classList.add('badge', 'ms-2', 'bg-opacity-75');
        if (event.visibility) {
            iconSpan.classList.add('bg-success');
            visibilityBadge.classList.add('bg-success');
            visibilityBadge.textContent = i18n.t('common.labels.visible');
        } else {
            iconSpan.classList.add('bg-danger');
            visibilityBadge.classList.add('bg-danger');
            visibilityBadge.textContent = i18n.t('calendar.invisible');
        }
        // Add opacity to bg
        //iconSpan.classList.add('bg-opacity-50');
        item.appendChild(iconSpan);
        
        //Second badge after visible for importance level
        const importanceBadge = document.createElement('span');
        importanceBadge.classList.add('badge', 'ms-1', 'bg-opacity-75');
        // inline replace string text-* by bg-* for badge color        
        importanceBadge.classList.add(event.icon_color_class.replace('text-', 'bg-'));
        if (event.importance === 'critical') {
            importanceBadge.appendChild(DOMUtils.createIcon('bi bi-star-fill', 'icon-inline me-1'));
        }
        importanceBadge.appendChild(document.createTextNode(i18n.t(`calendar.importance.${event.importance}`)));

        // Title
        const title = document.createElement('h5');
        title.className = 'fw-bold';
        title.textContent = `${event.title || ''}`;
        title.appendChild(visibilityBadge);
        title.appendChild(importanceBadge);
        item.appendChild(title);

        // Add timing information if available
        if (event.peak_time && event.days_until_event !== undefined) {
            const date = document.createElement('p');
            date.className = 'text-muted fw-bold';
            date.appendChild(DOMUtils.createIcon('bi bi-calendar-event text-danger', 'icon-inline'));
            date.appendChild(document.createTextNode(`${formatEventTiming(event)} - ${getEventStatusText(event)}`));
            item.appendChild(date);
        }

        // Description
        const description = document.createElement('p');
        description.className = 'text-muted';
        description.textContent = event.description ?? '';
        item.appendChild(description);
        eventViewingLines(event).forEach(text => item.appendChild(createEventViewingLine(text, 'small mb-1')));

        // Site-specific note: this event is real, but the target never clears
        // the configured altitude/airmass floor from this location (e.g. a
        // comet passing too far south to rise above the horizon here).
        if (event.altitude_limited) {
            const altitudeNote = document.createElement('p');
            altitudeNote.className = 'text-warning small mb-1';
            altitudeNote.appendChild(DOMUtils.createIcon('bi bi-exclamation-triangle-fill', 'icon-inline me-1'));
            altitudeNote.appendChild(document.createTextNode(i18n.t('calendar.altitude_limited_note')));
            item.appendChild(altitudeNote);
        }

        // Altitude-vs-time graph: only offered for event types that carry a
        // SkyTonight target_id (comets today), and only while the event is
        // actually active, since it's meant for planning tonight's session.
        if (event.target_id && _eventIsActiveNow(event)) {
            const altGraphBtn = document.createElement('button');
            altGraphBtn.type = 'button';
            altGraphBtn.className = 'btn btn-sm btn-outline-secondary mb-1';
            altGraphBtn.appendChild(DOMUtils.createIcon('bi bi-graph-up', 'icon-inline me-1'));
            altGraphBtn.appendChild(document.createTextNode(i18n.t('common.labels.altitude_vs_time')));
            altGraphBtn.addEventListener('click', (evt) => {
                evt.preventDefault();
                if (typeof showAlttimePopup === 'function') {
                    showAlttimePopup(event.title, event.target_id);
                }
            });
            item.appendChild(altGraphBtn);
        }

        if (typeof shareEvent === 'function' && typeof createShareButton === 'function') {
            const shareBtn = createShareButton(() => shareEvent(event, {
                timing: formatEventTiming(event),
                status: event.days_until_event !== undefined ? getEventStatusText(event) : '',
            }), 'btn btn-sm btn-outline-secondary mb-1 ms-1');
            item.appendChild(shareBtn);
        }

        timelineListUl.appendChild(item);
    });

    return timelineListUl;
}


/**
 * Get human-readable text for days until event
 */
function getDaysUntilText(daysUntil) {
    if (daysUntil < 0) return i18n.t('calendar.happening_now');
    if (daysUntil === 0) return i18n.t('calendar.today');
    if (daysUntil === 1) return i18n.t('calendar.tomorrow');
    return i18n.t('calendar.in_days', { days: daysUntil });
}

/**
 * Generate and download shareable image for an event
 */
/**
 * Scroll to event details section
 */
function scrollToEventDetails(eventType, structureKey = null) {
    const normalizedEventType = String(eventType || '').toLowerCase();
    const normalizedStructureKey = String(structureKey || '').toLowerCase();

    let mainTabName = 'forecast-astro';
    let subTabName = '';

    if (normalizedStructureKey) {
        const structureMap = {
            moon: 'moon',
            sun: 'sun',
            aurora: 'aurora',
            iss: 'orbital-stations',
            css: 'orbital-stations',
            calendar: 'calendar'
        };
        subTabName = structureMap[normalizedStructureKey] || '';
    }

    // Map event types to corresponding tabs
    if (!subTabName && normalizedEventType.includes('eclipse')) {
        subTabName = normalizedEventType.includes('solar') ? 'sun' : 'moon';
    } else if (!subTabName && normalizedEventType === 'aurora') {
        subTabName = 'aurora';
    } else if (!subTabName && (normalizedEventType.includes('iss') || normalizedEventType.includes('css'))) {
        subTabName = 'orbital-stations';
    } else if (!subTabName && normalizedEventType === 'moon phase') {
        subTabName = 'moon';
    } else if (!subTabName && (normalizedEventType.includes('planetary') || 
               normalizedEventType.includes('conjunction') || 
               normalizedEventType.includes('opposition') || 
               normalizedEventType.includes('elongation') || 
               normalizedEventType.includes('retrograde'))) {
        // Navigate to calendar for planetary events overview
        subTabName = 'calendar';
    } else if (!subTabName && (normalizedEventType.includes('equinox') || 
               normalizedEventType.includes('solstice') || 
               normalizedEventType.includes('zodiacal light') || 
               normalizedEventType.includes('milky way'))) {
        // Navigate to calendar for special phenomena overview
        subTabName = 'calendar';
    } else if (!subTabName && (normalizedEventType.includes('meteor shower') || 
               normalizedEventType.includes('comet') || 
               normalizedEventType.includes('asteroid occultation'))) {
        // Navigate to calendar for solar system events overview
        subTabName = 'calendar';
    } else if (!subTabName && normalizedEventType.includes('sidereal')) {
        // Navigate to calendar for sidereal time info
        subTabName = 'calendar';
    } else if (!subTabName) {
        // Default to calendar for any unknown event types
        subTabName = 'calendar';
    }

    if (subTabName === 'orbital-stations') {
        // Orbital Stations details live under Spaceflight tab, not Astrophotography.
        mainTabName = 'spaceflight';
    }

    // First, make sure the target main tab is active
    const mainTab = document.querySelector(`[data-tab="${mainTabName}"]`);
    if (mainTab) {
        mainTab.click();
    }
    
    // Then trigger the sub-tab switch
    setTimeout(() => {
        const subTab = document.querySelector(`[data-subtab="${subTabName}"]`);
        if (subTab) {
            subTab.click();
            // Scroll to top after tab switch
            setTimeout(() => window.scrollTo(0, 0), 100);
        }
    }, 100);
}

// Initialize when document is ready
document.addEventListener('DOMContentLoaded', initializeEventsSystem);

window.addEventListener('i18nLanguageChanged', () => {
    clearEventsCache();
    loadAndDisplayEvents();
});

function _checkEclipseNotifications(eventsData) {
    if (typeof notificationManager === 'undefined') return;
    const events = eventsData?.upcoming_events;
    if (!Array.isArray(events)) return;

    const now    = Date.now();

    for (const event of events) {
        const peakTime = event.peak_time ? new Date(event.peak_time).getTime() : null;
        if (!peakTime || peakTime <= now) continue;

        const type = event.event_type;
        let triggerId, titleKey, bodyKey;

        if (type === 'Lunar Eclipse' && notificationManager.isTriggerEnabled('N4')) {
            triggerId = 'N4'; titleKey = 'notifications.n4_title'; bodyKey = 'notifications.n4_body';
        } else if (type === 'Solar Eclipse' && notificationManager.isTriggerEnabled('N5')) {
            triggerId = 'N5'; titleKey = 'notifications.n5_title'; bodyKey = 'notifications.n5_body';
        } else {
            continue;
        }

        const leadMs  = notificationManager.getLeadMinutes(triggerId) * 60 * 1000;
        const msUntil = peakTime - now;
        if (msUntil > leadMs) continue;
        if (notificationManager.wasRecentlyNotified(triggerId, 4 * 60 * 60 * 1000)) continue;

        const minutes = Math.round(msUntil / 60000);
        notificationManager.notify(
            triggerId,
            i18n.t(titleKey),
            i18n.t(bodyKey, { minutes }),
            { url: '#forecast-astro/moon' }
        );
        break; // one eclipse notification per check cycle
    }
}

/**
 * N9 - heads-up ahead of a multi-day solar-system event's peak (meteor shower, comet
 * visibility window...). Unlike eclipses/transits, these events carry a start_time..end_time
 * span around peak_time, but the trigger still follows the same "notify N before peak" shape
 * as every other trigger - just in days instead of minutes, via the same lead_minutes field
 * (stored as day-equivalent minutes, see the N9 lead select in the settings UI).
 */
function _checkSolsysWindowNotifications(eventsData) {
    if (typeof notificationManager === 'undefined') return;
    if (!notificationManager.isTriggerEnabled('N9')) return;
    const events = eventsData?.upcoming_events;
    if (!Array.isArray(events)) return;

    const now = Date.now();
    const leadMs = notificationManager.getLeadMinutes('N9') * 60 * 1000;

    for (const event of events) {
        // A conjunction also lasts days, but it is N11 that announces the ones worth it
        if (!_eventSpansMultipleDays(event) || event.raw_data?.remarkable !== undefined) continue;
        const peak = event.peak_time ? new Date(event.peak_time).getTime() : null;
        if (!peak || peak <= now) continue; // already at/past peak - too late for a heads-up

        const msUntil = peak - now;
        if (msUntil > leadMs) continue;
        if (notificationManager.wasRecentlyNotified('N9', 20 * 60 * 60 * 1000)) continue;

        // Calendar days (the same field the calendar list renders), not a rounded duration:
        // a peak 11 h out is "0 days" once rounded, which reads wrong in every language and
        // can be tomorrow anyway. 0 = today, 1 = tomorrow, both get their own wording.
        const days = Number.isFinite(event.days_until_event)
            ? event.days_until_event
            : Math.round(msUntil / 86400000);
        let bodyKey = 'notifications.n9_body';
        if (days <= 0) bodyKey = 'notifications.n9_body_today';
        else if (days === 1) bodyKey = 'notifications.n9_body_tomorrow';
        notificationManager.notify(
            'N9',
            i18n.t('notifications.n9_title'),
            i18n.t(bodyKey, { title: event.title, days }),
            { url: '#forecast-astro/calendar', tag: `mab-N9-${event.event_type}-${event.peak_time}` }
        );
        break; // one solar-system-window notification per check cycle
    }
}

const N11_ANNOUNCED_KEY = 'myastroboard_remarkable_announced';

/**
 * N11 - a remarkable event the location can see (close conjunction, occultation, Lunar X), for the
 * browsers without Web Push. Same rule as the server (_check_n11_remarkable): each event once.
 */
function _checkRemarkableNotifications(eventsData) {
    if (typeof notificationManager === 'undefined' || !notificationManager.isTriggerEnabled('N11')) return;
    const leadMs = notificationManager.getLeadMinutes('N11') * 60 * 1000;
    const now = Date.now();
    let announced = [];
    try {
        announced = JSON.parse(localStorage.getItem(N11_ANNOUNCED_KEY)) || [];
    } catch (_error) {
        announced = [];
    }

    for (const event of eventsData?.upcoming_events || []) {
        const details = event.raw_data;
        if (details?.remarkable !== true) continue;
        const when = details.best_time || event.peak_time;
        const contact = Object.values(details.contacts || {}).find(item => item.time === when);
        const altitude = contact?.altitude_degrees ?? details.best_altitude_degrees ?? details.raw_data?.best_moon_altitude_deg;
        const msUntil = Date.parse(when) - now;
        // The day, not the time: a new calculation may move the moment by a few minutes
        const id = `${event.event_type} ${details.title} ${String(when).slice(0, 10)}`;
        if (!(msUntil > 0 && msUntil <= leadMs) || !Number.isFinite(altitude) || announced.includes(id)) continue;

        const minutes = Math.round(msUntil / 60000);
        notificationManager.notify(
            'N11',
            i18n.t('settings.push_n11_title'),
            i18n.t(minutes >= 90 ? 'settings.push_n11_body' : 'settings.push_n11_body_soon', {
                title: event.title,
                time: formatTimeOnly(when),
                hours: Math.round(msUntil / 3600000),
                minutes,
                altitude: Math.round(altitude),
            }),
            { url: '#forecast-astro/calendar', tag: `mab-N11-${id}` }
        ).then((shown) => {
            if (shown) localStorage.setItem(N11_ANNOUNCED_KEY, JSON.stringify([...announced, id].slice(-20)));
        });
        break; // one per check cycle
    }
}
