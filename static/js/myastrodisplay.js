/**
 * My settings -> My screens: pair and manage MyAstroDisplay desk screens.
 *
 * The sub-tab only shows while the admin has the MyAstroDisplay connector on: every
 * /api/myastrodisplay/* route answers 404 otherwise, which is what refreshMyScreensNav()
 * probes. A screen displays a 6-digit code; the user types it here, the screen collects its
 * own token on its next poll (a few seconds). Each screen then follows a location of the
 * user's: their default one, a fixed one, or a rotation of 2 to 4.
 *
 * Admins also get the list of every screen of the instance, to revoke a lost one.
 */

/* global DOMUtils, i18n, appUrl, fetchJSONOnce, formatDateTime */

const MY_SCREENS_ROTATION_MIN = 2;
const MY_SCREENS_ROTATION_MAX = 4;
const MY_SCREENS_BRIGHTNESS_MIN = 5;
const MY_SCREENS_ROTATIONS = [0, 90, 180, 270];
// Automatic page turn: seconds per page (null = off); the server refuses anything outside 10-300
const MY_SCREENS_CAROUSEL_MIN_S = 10;
const MY_SCREENS_CAROUSEL_MAX_S = 300;
const MY_SCREENS_CAROUSEL_DEFAULT_S = 20;
// The screen polls pair/poll every 5 s: reload the list a little after that, twice.
const MY_SCREENS_RELOAD_AFTER_CLAIM_MS = [6000, 15000];

const myScreensState = {
    data: null,
    reloadTimers: [],
};

/** Show the My screens sub-tab when the connector is on (probe without logging a 404). */
async function refreshMyScreensNav() {
    const item = document.getElementById('my-screens-nav-item');
    if (!item) return false;
    let enabled = false;
    try {
        const response = await fetch(appUrl('/api/myastrodisplay/devices'), { credentials: 'same-origin' });
        enabled = response.ok;
    } catch (_error) {
        enabled = false;
    }
    item.classList.toggle('d-none', !enabled);
    return enabled;
}

function _msJsonOptions(method, body) {
    return {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body),
    };
}

function _msErrorText(error) {
    const code = error?.data?.error;
    if (error?.status === 429) return i18n.t('myastrodisplay.error_rate_limited');
    if (code === 'too_many_devices') {
        return i18n.t('myastrodisplay.error_too_many_devices', { max: myScreensState.data?.max_devices ?? '' });
    }
    if (code === 'invalid_code') return i18n.t('myastrodisplay.error_invalid_code');
    if (code === 'invalid_location') return i18n.t('myastrodisplay.error_invalid_location');
    if (code === 'invalid_display') return i18n.t('myastrodisplay.error_invalid_display');
    return i18n.t('myastrodisplay.error_generic');
}

function _msAlert(type, message) {
    const div = document.createElement('div');
    div.className = `alert alert-${type} py-2 mb-2`;
    div.setAttribute('role', type === 'danger' ? 'alert' : 'status');
    div.textContent = message;
    return div;
}

function _msSetMessage(type, message) {
    const box = document.getElementById('my-screens-message');
    if (!box) return;
    DOMUtils.clear(box);
    if (message) box.appendChild(_msAlert(type, message));
}

function _msClearReloadTimers() {
    myScreensState.reloadTimers.forEach(clearTimeout);
    myScreensState.reloadTimers = [];
}

/** Entry point of the sub-tab (app.js switchSubTab). */
async function loadMyScreens() {
    const container = document.getElementById('my-screens-content');
    if (!container) return;
    try {
        myScreensState.data = await fetchJSONOnce(appUrl('/api/myastrodisplay/devices'));
    } catch (error) {
        DOMUtils.clear(container);
        container.appendChild(_msAlert('danger', _msErrorText(error)));
        return;
    }
    _renderMyScreens(myScreensState.data);
}

/** The three sections of the sub-tab: pair form, the user's screens, every screen (admins). */
function _renderMyScreens(data) {
    const pair = document.getElementById('my-screens-content');
    if (pair) {
        DOMUtils.clear(pair);
        pair.appendChild(_buildPairForm(data));
    }

    const count = document.getElementById('my-screens-count');
    if (count) {
        count.textContent = `${data.devices.length} / ${data.max_devices}`;
        count.setAttribute('title', i18n.t('myastrodisplay.count', { count: data.devices.length, max: data.max_devices }));
    }

    const devices = document.getElementById('my-screens-devices');
    if (devices) {
        DOMUtils.clear(devices);
        if (!data.devices.length) {
            const empty = document.createElement('div');
            empty.className = 'bg-features p-3 rounded text-muted';
            empty.textContent = i18n.t('myastrodisplay.no_devices');
            devices.appendChild(empty);
        } else {
            const grid = document.createElement('div');
            grid.className = 'row row-cols-1 row-cols-md-2 row-cols-lg-3 g-3';
            data.devices.forEach(device => grid.appendChild(_buildDeviceCard(device, data.locations)));
            devices.appendChild(grid);
        }
    }

    const admin = document.getElementById('my-screens-admin');
    if (admin) {
        admin.classList.toggle('d-none', !data.is_admin);
        if (data.is_admin) _loadAllScreens();
    }
}

function _msField(id, labelKey, input) {
    const col = document.createElement('div');
    col.className = 'col-12 col-md-6';
    const label = document.createElement('label');
    label.className = 'form-label';
    label.setAttribute('for', id);
    label.textContent = i18n.t(labelKey);
    input.id = id;
    col.append(label, input);
    return col;
}

function _buildPairForm(data) {
    const form = document.createElement('form');
    form.noValidate = true;

    const panel = document.createElement('div');
    panel.className = 'bg-features p-3 rounded';

    const title = document.createElement('h5');
    title.textContent = i18n.t('myastrodisplay.pair_title');
    panel.appendChild(title);

    const codeInput = document.createElement('input');
    codeInput.type = 'text';
    codeInput.className = 'form-control my-screens-code-input';
    codeInput.inputMode = 'numeric';
    codeInput.autocomplete = 'one-time-code';
    codeInput.maxLength = 7;
    codeInput.placeholder = '123 456';
    codeInput.required = true;

    const nameInput = document.createElement('input');
    nameInput.type = 'text';
    nameInput.className = 'form-control';
    nameInput.maxLength = 40;
    nameInput.placeholder = i18n.t('myastrodisplay.name_placeholder');

    const row = document.createElement('div');
    row.className = 'row g-3';
    row.append(
        _msField('my-screens-code', 'myastrodisplay.code_label', codeInput),
        _msField('my-screens-name', 'myastrodisplay.name_label', nameInput),
    );
    panel.appendChild(row);

    if (data.server_url) {
        const address = document.createElement('div');
        address.className = 'form-text mt-3';
        address.textContent = i18n.t('myastrodisplay.server_address', { url: data.server_url });
        panel.appendChild(address);
    }

    const message = document.createElement('div');
    message.id = 'my-screens-message';
    message.className = 'mt-2';
    panel.appendChild(message);
    form.appendChild(panel);

    const actions = document.createElement('div');
    actions.className = 'button-group mt-2';
    const button = document.createElement('button');
    button.type = 'submit';
    button.className = 'btn btn-primary';
    button.appendChild(DOMUtils.createIcon('bi bi-link-45deg icon-inline'));
    button.appendChild(document.createTextNode(` ${i18n.t('myastrodisplay.pair_button')}`));
    button.disabled = data.devices.length >= data.max_devices;
    actions.appendChild(button);
    form.appendChild(actions);

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        button.disabled = true;
        _msSetMessage(null, '');
        try {
            await fetchJSONOnce(
                appUrl('/api/myastrodisplay/devices/pair'),
                _msJsonOptions('POST', { code: codeInput.value, name: nameInput.value }),
            );
            codeInput.value = '';
            nameInput.value = '';
            _msSetMessage('success', i18n.t('myastrodisplay.pair_claimed'));
            _msClearReloadTimers();
            myScreensState.reloadTimers = MY_SCREENS_RELOAD_AFTER_CLAIM_MS.map(delay => setTimeout(loadMyScreens, delay));
        } catch (error) {
            _msSetMessage('danger', _msErrorText(error));
        } finally {
            button.disabled = (myScreensState.data?.devices.length ?? 0) >= (myScreensState.data?.max_devices ?? 1);
        }
    });
    return form;
}

function _msLastSeen(device) {
    return device.last_seen_at
        ? i18n.t('myastrodisplay.last_seen', { time: formatDateTime(device.last_seen_at) })
        : i18n.t('myastrodisplay.never_seen');
}

function _msFirmware(device) {
    return device.firmware
        ? i18n.t('myastrodisplay.firmware', { version: device.firmware })
        : i18n.t('myastrodisplay.firmware_unknown');
}

function _msMeta(device) {
    return `${_msFirmware(device)} - ${_msLastSeen(device)}`;
}

function _msLabel(forId, key) {
    const label = document.createElement('label');
    label.className = 'form-label small mb-1';
    label.setAttribute('for', forId);
    label.textContent = i18n.t(key);
    return label;
}

/** A 5-100 % brightness slider with its label and live value; returns ``{ block, input }``. */
function _msBrightness(id, labelKey, value) {
    const block = document.createElement('div');
    block.className = 'mb-2';
    const label = _msLabel(id, labelKey);
    label.classList.add('d-flex', 'justify-content-between', 'w-100');
    const shown = document.createElement('span');
    shown.className = 'text-muted';
    label.appendChild(shown);
    const input = document.createElement('input');
    input.type = 'range';
    input.id = id;
    input.className = 'form-range';
    input.min = String(MY_SCREENS_BRIGHTNESS_MIN);
    input.max = '100';
    input.step = '5';
    input.value = String(value);
    const sync = () => { shown.textContent = i18n.t('myastrodisplay.brightness_value', { value: input.value }); };
    input.addEventListener('input', sync);
    sync();
    block.append(label, input);
    return { block, input };
}

/** The display block of a screen card: orientation, brightness, an optional dimmed time window and page turning. */
function _msDisplaySection(uid, display) {
    const current = display || {};
    const dim = current.dim || null;
    const section = document.createElement('div');
    section.className = 'border-top pt-3 mt-3';
    const heading = document.createElement('h6');
    heading.className = 'mb-2';
    heading.appendChild(DOMUtils.createIcon('bi bi-brightness-high icon-inline'));
    heading.appendChild(document.createTextNode(` ${i18n.t('myastrodisplay.display_title')}`));
    section.appendChild(heading);

    const rotationSelect = document.createElement('select');
    rotationSelect.id = `${uid}-rotation`;
    rotationSelect.className = 'form-select form-select-sm mb-3';
    MY_SCREENS_ROTATIONS.forEach(degrees => {
        const option = document.createElement('option');
        option.value = String(degrees);
        option.textContent = i18n.t('myastrodisplay.rotation_value', { value: degrees });
        rotationSelect.appendChild(option);
    });
    rotationSelect.value = String(MY_SCREENS_ROTATIONS.includes(current.rotation) ? current.rotation : 0);
    section.append(_msLabel(rotationSelect.id, 'myastrodisplay.screen_rotation_label'), rotationSelect);

    const brightness = _msBrightness(`${uid}-brightness`, 'myastrodisplay.brightness_label', current.brightness_pct ?? 80);
    section.appendChild(brightness.block);

    const switchWrap = document.createElement('div');
    switchWrap.className = 'form-check form-switch mb-2';
    const dimToggle = document.createElement('input');
    dimToggle.type = 'checkbox';
    dimToggle.className = 'form-check-input';
    dimToggle.id = `${uid}-dim`;
    dimToggle.checked = Boolean(dim);
    const dimLabel = document.createElement('label');
    dimLabel.className = 'form-check-label small';
    dimLabel.setAttribute('for', dimToggle.id);
    dimLabel.textContent = i18n.t('myastrodisplay.dim_label');
    switchWrap.append(dimToggle, dimLabel);
    section.appendChild(switchWrap);

    const dimBlock = document.createElement('div');
    const hint = document.createElement('p');
    hint.className = 'small text-muted mb-2';
    hint.textContent = i18n.t('myastrodisplay.dim_hint');
    const times = document.createElement('div');
    times.className = 'row g-2 mb-2';
    const timeInput = (suffix, key, value) => {
        const col = document.createElement('div');
        col.className = 'col-6';
        const input = document.createElement('input');
        input.type = 'time';
        input.id = `${uid}-${suffix}`;
        input.className = 'form-control form-control-sm';
        input.value = value;
        col.append(_msLabel(input.id, key), input);
        times.appendChild(col);
        return input;
    };
    const start = timeInput('dim-start', 'myastrodisplay.dim_start', dim?.start || '22:00');
    const end = timeInput('dim-end', 'myastrodisplay.dim_end', dim?.end || '07:00');
    const dimBrightness = _msBrightness(`${uid}-dim-brightness`, 'myastrodisplay.dim_brightness_label', dim?.brightness_pct ?? 10);
    dimBlock.append(hint, times, dimBrightness.block);
    section.appendChild(dimBlock);

    const syncDim = () => { dimBlock.style.display = dimToggle.checked ? '' : 'none'; };
    dimToggle.addEventListener('change', syncDim);
    syncDim();

    const carousel = current.carousel || null;
    const carouselWrap = document.createElement('div');
    carouselWrap.className = 'form-check form-switch mb-2';
    const carouselToggle = document.createElement('input');
    carouselToggle.type = 'checkbox';
    carouselToggle.className = 'form-check-input';
    carouselToggle.id = `${uid}-carousel`;
    carouselToggle.checked = Boolean(carousel);
    const carouselLabel = document.createElement('label');
    carouselLabel.className = 'form-check-label small';
    carouselLabel.setAttribute('for', carouselToggle.id);
    carouselLabel.textContent = i18n.t('myastrodisplay.carousel_label');
    carouselWrap.append(carouselToggle, carouselLabel);
    section.appendChild(carouselWrap);

    const carouselBlock = document.createElement('div');
    const carouselHint = document.createElement('p');
    carouselHint.className = 'small text-muted mb-2';
    carouselHint.textContent = i18n.t('myastrodisplay.carousel_hint');
    const interval = document.createElement('input');
    interval.type = 'number';
    interval.id = `${uid}-carousel-interval`;
    interval.className = 'form-control form-control-sm mb-2';
    interval.min = String(MY_SCREENS_CAROUSEL_MIN_S);
    interval.max = String(MY_SCREENS_CAROUSEL_MAX_S);
    interval.step = '1';
    interval.value = String(carousel?.interval_s ?? MY_SCREENS_CAROUSEL_DEFAULT_S);
    carouselBlock.append(carouselHint, _msLabel(interval.id, 'myastrodisplay.carousel_interval_label'), interval);
    section.appendChild(carouselBlock);

    const syncCarousel = () => { carouselBlock.style.display = carouselToggle.checked ? '' : 'none'; };
    carouselToggle.addEventListener('change', syncCarousel);
    syncCarousel();

    /** The settings to send, or null when the dim window or the page interval is invalid. */
    const value = () => {
        const result = {
            brightness_pct: Number(brightness.input.value),
            dim: null,
            rotation: Number(rotationSelect.value),
            carousel: null,
        };
        if (carouselToggle.checked) {
            const seconds = Number(interval.value);
            if (!Number.isInteger(seconds) || seconds < MY_SCREENS_CAROUSEL_MIN_S || seconds > MY_SCREENS_CAROUSEL_MAX_S) return null;
            result.carousel = { interval_s: seconds };
        }
        if (!dimToggle.checked) return result;
        const level = Number(dimBrightness.input.value);
        if (!start.value || !end.value || start.value === end.value || level > result.brightness_pct) return null;
        result.dim = { start: start.value.slice(0, 5), end: end.value.slice(0, 5), brightness_pct: level };
        return result;
    };
    return { section, value };
}

/** One screen, as a card like the location presets: name, location choice, save / revoke. */
function _buildDeviceCard(device, locations) {
    const uid = `my-screen-${device.id}`;
    const col = document.createElement('div');
    col.className = 'col';
    const card = document.createElement('div');
    card.className = 'card h-100';

    const header = document.createElement('div');
    header.className = 'card-header d-flex align-items-center justify-content-between gap-2';
    const title = document.createElement('h5');
    title.className = 'mb-0 text-truncate';
    title.appendChild(DOMUtils.createIcon('bi bi-display text-info icon-inline'));
    title.appendChild(document.createTextNode(` ${device.name || ''}`));
    const firmware = document.createElement('span');
    firmware.className = 'badge bg-secondary-subtle text-secondary-emphasis flex-shrink-0';
    firmware.textContent = _msFirmware(device);
    header.append(title, firmware);

    const body = document.createElement('div');
    body.className = 'card-body';
    const seen = document.createElement('p');
    seen.className = 'mb-3 small text-muted';
    seen.textContent = _msLastSeen(device);
    body.appendChild(seen);

    if (device.effective_location_mode && device.effective_location_mode !== device.location_mode) {
        body.appendChild(_msAlert('warning', i18n.t('myastrodisplay.location_fallback')));
    }

    const nameInput = document.createElement('input');
    nameInput.type = 'text';
    nameInput.id = `${uid}-name`;
    nameInput.className = 'form-control form-control-sm mb-3';
    nameInput.maxLength = 40;
    nameInput.value = device.name || '';
    body.append(_msLabel(nameInput.id, 'myastrodisplay.name_label'), nameInput);

    const modeSelect = document.createElement('select');
    modeSelect.id = `${uid}-mode`;
    modeSelect.className = 'form-select form-select-sm mb-2';
    const modes = ['default', 'fixed'];
    if (locations.length >= MY_SCREENS_ROTATION_MIN) modes.push('rotation');
    modes.forEach(mode => {
        const option = document.createElement('option');
        option.value = mode;
        option.textContent = i18n.t(`myastrodisplay.mode_${mode}`);
        modeSelect.appendChild(option);
    });
    modeSelect.value = modes.includes(device.location_mode) ? device.location_mode : 'default';
    body.append(_msLabel(modeSelect.id, 'myastrodisplay.location_label'), modeSelect);

    // Fixed: one location
    const fixedSelect = document.createElement('select');
    fixedSelect.className = 'form-select form-select-sm';
    fixedSelect.setAttribute('aria-label', i18n.t('myastrodisplay.mode_fixed'));
    locations.forEach(loc => {
        const option = document.createElement('option');
        option.value = loc.id;
        option.textContent = loc.name;
        fixedSelect.appendChild(option);
    });
    if (device.location_mode === 'fixed' && device.location_ids?.length) fixedSelect.value = device.location_ids[0];
    body.appendChild(fixedSelect);

    // Rotation: 2 to 4 locations
    const rotation = document.createElement('div');
    const hint = document.createElement('div');
    hint.className = 'form-text mt-0 mb-1';
    hint.textContent = i18n.t('myastrodisplay.rotation_hint');
    rotation.appendChild(hint);
    const checks = locations.map((loc, index) => {
        const wrapper = document.createElement('div');
        wrapper.className = 'form-check';
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.className = 'form-check-input';
        input.id = `${uid}-rot-${index}`;
        input.value = loc.id;
        input.checked = device.location_mode === 'rotation' && (device.location_ids || []).includes(loc.id);
        const label = document.createElement('label');
        label.className = 'form-check-label';
        label.setAttribute('for', input.id);
        label.textContent = loc.name;
        wrapper.append(input, label);
        rotation.appendChild(wrapper);
        return input;
    });
    body.appendChild(rotation);

    const syncVisibility = () => {
        fixedSelect.style.display = modeSelect.value === 'fixed' ? '' : 'none';
        rotation.style.display = modeSelect.value === 'rotation' ? '' : 'none';
    };
    modeSelect.addEventListener('change', syncVisibility);
    syncVisibility();

    const displaySection = _msDisplaySection(uid, device.display);
    body.appendChild(displaySection.section);

    const feedback = document.createElement('div');
    feedback.className = 'small mt-2';
    feedback.setAttribute('role', 'status');
    body.appendChild(feedback);

    const footer = document.createElement('div');
    footer.className = 'card-footer d-flex gap-2';
    const saveBtn = document.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'btn btn-sm btn-outline-primary';
    saveBtn.appendChild(DOMUtils.createIcon('bi bi-save icon-inline'));
    saveBtn.appendChild(document.createTextNode(` ${i18n.t('myastrodisplay.save')}`));
    const revokeBtn = document.createElement('button');
    revokeBtn.type = 'button';
    revokeBtn.className = 'btn btn-sm btn-outline-danger ms-auto';
    revokeBtn.appendChild(DOMUtils.createIcon('bi bi-x-octagon icon-inline'));
    revokeBtn.appendChild(document.createTextNode(` ${i18n.t('myastrodisplay.revoke')}`));
    footer.append(saveBtn, revokeBtn);

    saveBtn.addEventListener('click', async () => {
        const mode = modeSelect.value;
        let ids = [];
        if (mode === 'fixed') ids = [fixedSelect.value];
        if (mode === 'rotation') ids = checks.filter(c => c.checked).map(c => c.value);
        if (mode === 'rotation' && (ids.length < MY_SCREENS_ROTATION_MIN || ids.length > MY_SCREENS_ROTATION_MAX)) {
            feedback.className = 'small mt-2 text-danger';
            feedback.textContent = i18n.t('myastrodisplay.error_invalid_location');
            return;
        }
        const display = displaySection.value();
        if (display === null) {
            feedback.className = 'small mt-2 text-danger';
            feedback.textContent = i18n.t('myastrodisplay.error_invalid_display');
            return;
        }
        saveBtn.disabled = true;
        try {
            await fetchJSONOnce(
                appUrl(`/api/myastrodisplay/devices/${encodeURIComponent(device.id)}`),
                _msJsonOptions('PATCH', { name: nameInput.value, location_mode: mode, location_ids: ids, display }),
            );
            feedback.className = 'small mt-2 text-success';
            feedback.textContent = i18n.t('myastrodisplay.saved');
            title.lastChild.textContent = ` ${nameInput.value.trim() || device.name || ''}`;
        } catch (error) {
            feedback.className = 'small mt-2 text-danger';
            feedback.textContent = _msErrorText(error);
        } finally {
            saveBtn.disabled = false;
        }
    });

    revokeBtn.addEventListener('click', async () => {
        if (!window.confirm(i18n.t('myastrodisplay.revoke_confirm'))) return;
        try {
            await fetchJSONOnce(appUrl(`/api/myastrodisplay/devices/${encodeURIComponent(device.id)}`), { method: 'DELETE' });
            loadMyScreens();
        } catch (error) {
            feedback.className = 'small mt-2 text-danger';
            feedback.textContent = _msErrorText(error);
        }
    });

    card.append(header, body, footer);
    col.appendChild(card);
    return col;
}

async function _loadAllScreens() {
    const section = document.getElementById('my-screens-admin-list');
    if (!section) return;
    let data;
    try {
        data = await fetchJSONOnce(appUrl('/api/myastrodisplay/admin/devices'));
    } catch (error) {
        DOMUtils.clear(section);
        section.appendChild(_msAlert('danger', _msErrorText(error)));
        return;
    }
    DOMUtils.clear(section);

    const panel = document.createElement('div');
    panel.className = 'bg-features p-3 rounded';
    section.appendChild(panel);
    if (!data.devices.length) {
        panel.classList.add('text-muted');
        panel.textContent = i18n.t('myastrodisplay.no_devices');
        return;
    }

    const list = document.createElement('ul');
    list.className = 'list-group list-group-flush';
    data.devices.forEach(device => {
        const item = document.createElement('li');
        item.className = 'list-group-item bg-transparent px-0 d-flex flex-wrap justify-content-between align-items-center gap-2';
        const text = document.createElement('div');
        const name = document.createElement('div');
        name.className = 'fw-semibold';
        name.appendChild(DOMUtils.createIcon('bi bi-display text-info icon-inline'));
        name.appendChild(document.createTextNode(` ${device.name || ''}`));
        const meta = document.createElement('div');
        meta.className = 'small text-muted';
        meta.textContent = `${i18n.t('myastrodisplay.owner', { name: device.owner || '' })} - ${_msMeta(device)}`;
        text.append(name, meta);
        const revoke = document.createElement('button');
        revoke.type = 'button';
        revoke.className = 'btn btn-sm btn-outline-danger';
        revoke.appendChild(DOMUtils.createIcon('bi bi-x-octagon icon-inline'));
        revoke.appendChild(document.createTextNode(` ${i18n.t('myastrodisplay.revoke')}`));
        revoke.addEventListener('click', async () => {
            if (!window.confirm(i18n.t('myastrodisplay.revoke_confirm'))) return;
            try {
                await fetchJSONOnce(
                    appUrl(`/api/myastrodisplay/admin/devices/${encodeURIComponent(device.user_id)}/${encodeURIComponent(device.id)}`),
                    { method: 'DELETE' },
                );
                loadMyScreens();
            } catch (error) {
                meta.textContent = _msErrorText(error);
            }
        });
        item.append(text, revoke);
        list.appendChild(item);
    });
    panel.appendChild(list);
}

window.addEventListener('i18nLanguageChanged', () => {
    const tab = document.getElementById('my-screens-subtab');
    if (tab && tab.classList.contains('active') && myScreensState.data) {
        _renderMyScreens(myScreensState.data);
    }
});
