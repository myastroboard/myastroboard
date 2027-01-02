// ============================================
// Observation Log - import from FITS headers (v1.10)
// ============================================
//
// The browser reads only the header of each file (a few kilobytes, File.slice): the
// pictures never leave the machine. It sends the server one short record per file
// (object, time, exposure, filter, camera) and never the observing site: the site is
// compared here with the configured locations, and only the location the user keeps is
// saved with the session. See docs/OBSERVATION_LOG.md#import-from-fits-files.

const FITS_IMPORT_API = appUrl('/api/observation-sessions/import');
const FITS_BLOCK = 2880;
const FITS_MAX_HEADER_BLOCKS = 64;
const FITS_EXTENSIONS = ['.fit', '.fits', '.fts'];
const FITS_SITE_MATCH_KM = 2;
const FITS_OTHER_LOCATION = '__other__';

const fitsImportState = {
    frames: [],
    site: null,
    preview: null,
    combinations: [],
    filters: [],
    locations: [],
    activeLocationId: null,
};

function _fiT(key, fallback, params) {
    if (typeof i18n === 'undefined') return fallback;
    const value = i18n.t(key, params);
    return value && value !== key ? value : fallback;
}

/** Why the server refused an import, or the text of *key* when it does not say. */
function _fiRefusalText(error, key, fallback) {
    if (['too_many_files', 'import_too_large'].includes(error.data?.error)) {
        return _fiT('fits_import.too_large', 'This is too much for one import. Choose fewer files, for example one year at a time.');
    }
    return _fiT(key, fallback);
}

// --------------------------------------------
// Header reading
// --------------------------------------------

/** Parse the value part of one 80-character header card. */
function _fitsCardValue(rest) {
    const text = rest.trim();
    if (text.startsWith("'")) {
        // A quoted string; '' is an escaped quote
        let out = '';
        for (let i = 1; i < text.length; i += 1) {
            if (text[i] === "'") {
                if (text[i + 1] === "'") {
                    out += "'";
                    i += 1;
                    continue;
                }
                break;
            }
            out += text[i];
        }
        return out.trim();
    }
    const slash = text.indexOf('/');
    return (slash >= 0 ? text.slice(0, slash) : text).trim();
}

/** Read the primary header of a FITS file: {KEYWORD: value}, or null when it is not one. */
async function readFitsHeader(file) {
    const cards = {};
    for (let block = 0; block < FITS_MAX_HEADER_BLOCKS; block += 1) {
        const start = block * FITS_BLOCK;
        if (start >= file.size) break;
        const buffer = await file.slice(start, start + FITS_BLOCK).arrayBuffer();
        const text = new TextDecoder('ascii').decode(buffer);
        if (block === 0 && !text.startsWith('SIMPLE')) return null;
        for (let offset = 0; offset + 80 <= text.length; offset += 80) {
            const card = text.slice(offset, offset + 80);
            const keyword = card.slice(0, 8).trim();
            if (keyword === 'END') return cards;
            if (keyword && card.slice(8, 10) === '= ' && !(keyword in cards)) {
                cards[keyword] = _fitsCardValue(card.slice(10));
            }
        }
    }
    return Object.keys(cards).length ? cards : null;
}

/** Degrees from a decimal or sexagesimal ("48 51 24") header value, or null. */
function _fitsDegrees(value) {
    if (value === undefined || value === null || value === '') return null;
    const text = String(value).trim();
    const parts = text.split(/[\s:]+/).filter(Boolean);
    if (parts.length > 1) {
        const sign = text.startsWith('-') ? -1 : 1;
        const [d, m = 0, s = 0] = parts.map(part => Math.abs(Number(part)));
        const result = sign * (d + m / 60 + s / 3600);
        return Number.isFinite(result) ? result : null;
    }
    const number = Number(text);
    return Number.isFinite(number) ? number : null;
}

/** The short record sent to the server for one file (no site, no file name). */
function _fitsRecord(cards) {
    return {
        object: cards.OBJECT || '',
        date_obs: cards['DATE-OBS'] || cards['DATE-BEG'] || '',
        date_loc: cards['DATE-LOC'] || '',
        exposure: cards.EXPTIME ?? cards.EXPOSURE ?? null,
        filter: cards.FILTER || '',
        imagetyp: cards.IMAGETYP || cards.FRAME || cards.FRAMETYP || '',
        telescop: cards.TELESCOP || '',
        instrume: cards.INSTRUME || cards.CREATOR || '',
        eqmode: cards.EQMODE ?? '',
        stack_count: cards.STACKCNT ?? cards.NCOMBINE ?? null,
        total_exposure: cards.TOTALEXP ?? null,
    };
}

function _fitsSite(cards) {
    const lat = _fitsDegrees(cards.SITELAT ?? cards['OBSGEO-B'] ?? cards.LAT_OBS);
    const lon = _fitsDegrees(cards.SITELONG ?? cards['OBSGEO-L'] ?? cards.LONG_OBS);
    if (lat === null || lon === null || Math.abs(lat) > 90 || Math.abs(lon) > 180) return null;
    if (lat === 0 && lon === 0) return null;
    return { lat, lon };
}

function _fitsDistanceKm(a, b) {
    const rad = Math.PI / 180;
    const dLat = (b.lat - a.lat) * rad;
    const dLon = (b.lon - a.lon) * rad;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(dLon / 2) ** 2;
    return 2 * 6371 * Math.asin(Math.min(1, Math.sqrt(h)));
}

/** The configured location within 2 km of the files' site, else null. */
function _fitsMatchLocation(site) {
    if (!site) return null;
    let best = null;
    fitsImportState.locations.forEach(location => {
        const lat = Number(location.latitude);
        const lon = Number(location.longitude);
        if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
        const distance = _fitsDistanceKm(site, { lat, lon });
        if (distance <= FITS_SITE_MATCH_KM && (!best || distance < best.distance)) {
            best = { location, distance };
        }
    });
    return best ? best.location : null;
}

function _fitsIsFitsName(name) {
    const lower = String(name || '').toLowerCase();
    return FITS_EXTENSIONS.some(extension => lower.endsWith(extension));
}

async function _fitsReadFiles(files, progress) {
    const frames = [];
    const sites = [];
    let unreadable = 0;
    const list = Array.from(files).filter(file => _fitsIsFitsName(file.name));
    for (let index = 0; index < list.length; index += 1) {
        try {
            const cards = await readFitsHeader(list[index]);
            if (!cards) {
                unreadable += 1;
            } else {
                frames.push(_fitsRecord(cards));
                const site = _fitsSite(cards);
                if (site) sites.push(site);
            }
        } catch (error) {
            unreadable += 1;
        }
        if (progress && (index % 25 === 0 || index === list.length - 1)) progress(index + 1, list.length);
    }
    return { frames, site: sites[0] || null, unreadable, total: list.length };
}

// --------------------------------------------
// Modal
// --------------------------------------------

function _fiEl(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined && text !== null) element.textContent = text;
    return element;
}

function _fiIsPhone() {
    return window.matchMedia('(max-width: 767.98px)').matches;
}

async function _fiLoadReference() {
    const [combos, filters, locations] = await Promise.all([
        fetchJSON('/api/equipment/combinations').catch(() => null),
        fetchJSON('/api/equipment/filters').catch(() => null),
        typeof fetchMyLocations === 'function' ? fetchMyLocations().catch(() => null) : Promise.resolve(null),
    ]);
    fitsImportState.combinations = [...(combos?.data || []), ...(combos?.shared_from_others || [])];
    fitsImportState.filters = [...(filters?.data || []), ...(filters?.shared_from_others || [])];
    fitsImportState.locations = locations?.locations || [];
    fitsImportState.activeLocationId = locations?.active_location_id ?? null;
}

/** Open the import window of the Observation Log. */
async function showFitsImportModal() {
    await _fiLoadReference();
    fitsImportState.frames = [];
    fitsImportState.preview = null;

    const root = _fiEl('div', 'fits-import');
    root.appendChild(_fiEl('p', 'small text-muted mb-2', _fiT('fits_import.intro',
        'Pick the files of your nights: only their headers are read, on this device. The pictures are never sent.')));
    if (_fiIsPhone()) {
        root.appendChild(_fiEl('div', 'alert alert-info small py-2', _fiT('fits_import.phone_hint',
            'On a phone you pick files one by one; the import is more comfortable on a computer, where you can pick a whole folder.')));
    }

    const drop = _fiEl('div', 'fits-import-drop rounded p-3 mb-3 text-center');
    drop.appendChild(DOMUtils.createIcon('bi bi-file-earmark-arrow-up fs-3 d-block mb-1'));
    drop.appendChild(_fiEl('div', 'small mb-2', _fiT('fits_import.drop_hint', 'Drop FITS files here, or:')));
    const buttons = _fiEl('div', 'd-flex flex-wrap gap-2 justify-content-center');
    const fileInput = document.createElement('input');
    fileInput.type = 'file';
    fileInput.multiple = true;
    fileInput.accept = FITS_EXTENSIONS.join(',');
    fileInput.className = 'd-none';
    const folderInput = document.createElement('input');
    folderInput.type = 'file';
    folderInput.multiple = true;
    folderInput.className = 'd-none';
    folderInput.setAttribute('webkitdirectory', '');
    const pickFiles = _fiEl('button', 'btn btn-outline-primary btn-sm', _fiT('fits_import.pick_files', 'Choose files'));
    pickFiles.type = 'button';
    pickFiles.addEventListener('click', () => fileInput.click());
    buttons.appendChild(pickFiles);
    if (!_fiIsPhone()) {
        const pickFolder = _fiEl('button', 'btn btn-outline-primary btn-sm', _fiT('fits_import.pick_folder', 'Choose a folder'));
        pickFolder.type = 'button';
        pickFolder.addEventListener('click', () => folderInput.click());
        buttons.appendChild(pickFolder);
    }
    drop.append(buttons, fileInput, folderInput);
    root.appendChild(drop);

    const status = _fiEl('div', 'small text-muted mb-2');
    status.id = 'fits-import-status';
    root.appendChild(status);
    const review = _fiEl('div', '');
    review.id = 'fits-import-review';
    root.appendChild(review);

    const onFiles = async (files) => {
        DOMUtils.clear(review);
        status.textContent = _fiT('fits_import.reading', 'Reading the headers...');
        const result = await _fitsReadFiles(files, (done, total) => {
            status.textContent = _fiT('fits_import.reading_progress', `Reading the headers: ${done} / ${total}`, { done, total });
        });
        if (!result.total) {
            status.textContent = _fiT('fits_import.no_fits', 'No FITS file (.fit, .fits) in this selection.');
            return;
        }
        fitsImportState.frames = result.frames;
        fitsImportState.site = result.site;
        status.textContent = result.unreadable
            ? _fiT('fits_import.read_summary_unreadable', `${result.frames.length} files read, ${result.unreadable} unreadable`,
                { count: result.frames.length, unreadable: result.unreadable })
            : _fiT('fits_import.read_summary', `${result.frames.length} files read`, { count: result.frames.length });
        if (result.frames.length) _fiRenderLocationAndPreview(review);
    };
    fileInput.addEventListener('change', () => onFiles(fileInput.files));
    folderInput.addEventListener('change', () => onFiles(folderInput.files));
    drop.addEventListener('dragover', (event) => {
        event.preventDefault();
        drop.classList.add('fits-import-drop-active');
    });
    drop.addEventListener('dragleave', () => drop.classList.remove('fits-import-drop-active'));
    drop.addEventListener('drop', (event) => {
        event.preventDefault();
        drop.classList.remove('fits-import-drop-active');
        if (event.dataTransfer?.files?.length) onFiles(event.dataTransfer.files);
    });

    createModal(_fiT('fits_import.title', 'Import from FITS files'), root, 'xl');
    openModal('#modal_xl_close', { backdrop: 'static' });
}

function _fiLocationChoice() {
    const select = document.getElementById('fits-import-location');
    if (!select) return {};
    if (select.value === FITS_OTHER_LOCATION) {
        const name = document.getElementById('fits-import-location-name')?.value.trim() || '';
        const lat = Number(document.getElementById('fits-import-location-lat')?.value);
        const lon = Number(document.getElementById('fits-import-location-lng')?.value);
        const choice = { location_id: null, location_name: name || null };
        if (Number.isFinite(lat) && Number.isFinite(lon) && document.getElementById('fits-import-location-lat')?.value !== '') {
            choice.location_latitude = lat;
            choice.location_longitude = lon;
        }
        return choice;
    }
    return { location_id: select.value || null };
}

function _fiRenderLocationAndPreview(review) {
    DOMUtils.clear(review);
    const matched = _fitsMatchLocation(fitsImportState.site);
    const row = _fiEl('div', 'row g-2 align-items-end mb-3');

    const selectCol = _fiEl('div', 'col-md-4');
    const label = _fiEl('label', 'form-label small mb-1', _fiT('common.labels.location', 'Location'));
    label.htmlFor = 'fits-import-location';
    const select = document.createElement('select');
    select.id = 'fits-import-location';
    select.className = 'form-select form-select-sm';
    const none = new Option(_fiT('observation_log.no_location', 'No location'), '');
    select.add(none);
    fitsImportState.locations.forEach(location => select.add(new Option(location.name || '?', location.id)));
    select.add(new Option(_fiT('observation_log.other_location', 'Somewhere else'), FITS_OTHER_LOCATION));
    if (matched) {
        select.value = matched.id;
    } else if (fitsImportState.site) {
        select.value = FITS_OTHER_LOCATION;
    } else {
        select.value = fitsImportState.activeLocationId || '';
    }
    selectCol.append(label, select);
    row.appendChild(selectCol);

    const other = _fiEl('div', 'col-md-8 row g-2 m-0 p-0');
    const field = (id, labelKey, labelFallback, value, type, cls) => {
        const col = _fiEl('div', cls);
        const fieldLabel = _fiEl('label', 'form-label small mb-1', _fiT(labelKey, labelFallback));
        fieldLabel.htmlFor = id;
        const input = document.createElement('input');
        input.id = id;
        input.type = type;
        input.className = 'form-control form-control-sm';
        if (type === 'number') input.step = 'any';
        input.value = value;
        col.append(fieldLabel, input);
        return col;
    };
    const site = fitsImportState.site;
    other.append(
        field('fits-import-location-name', 'observation_log.custom_location_name', 'Place name', '', 'text', 'col-md-6'),
        field('fits-import-location-lat', 'observation_log.custom_location_lat', 'Latitude',
            site ? site.lat.toFixed(4) : '', 'number', 'col-6 col-md-3'),
        field('fits-import-location-lng', 'observation_log.custom_location_lng', 'Longitude',
            site ? site.lon.toFixed(4) : '', 'number', 'col-6 col-md-3'),
    );
    row.appendChild(other);
    review.appendChild(row);

    const hint = _fiEl('div', 'small text-muted mb-3', matched
        ? _fiT('fits_import.location_matched', 'The files were taken at this location.')
        : (site ? _fiT('fits_import.location_other', 'The files were taken away from your locations: name the place, or pick another one.')
            : _fiT('fits_import.location_unknown', 'The files carry no position: pick where you were.')));
    review.appendChild(hint);

    const body = _fiEl('div', '');
    body.id = 'fits-import-preview';
    review.appendChild(body);

    const toggleOther = () => {
        other.style.display = select.value === FITS_OTHER_LOCATION ? '' : 'none';
    };
    toggleOther();
    select.addEventListener('change', () => {
        toggleOther();
        _fiLoadPreview(body);
    });
    // The place name decides which logged nights the import completes: read it again
    other.querySelector('#fits-import-location-name').addEventListener('change', () => _fiLoadPreview(body));
    _fiLoadPreview(body);
}

async function _fiLoadPreview(body) {
    DOMUtils.clear(body);
    body.appendChild(_fiEl('div', 'small text-muted', _fiT('common.loading', 'Loading...')));
    const choice = _fiLocationChoice();
    try {
        const preview = await fetchJSON(`${FITS_IMPORT_API}/preview`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                frames: fitsImportState.frames,
                location_id: choice.location_id || null,
                location_name: choice.location_name || null,
                timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
            }),
        });
        fitsImportState.preview = preview;
        _fiRenderPreview(body, preview);
    } catch (error) {
        DOMUtils.clear(body);
        body.appendChild(_fiEl('div', 'alert alert-danger small', _fiRefusalText(error, 'fits_import.preview_failed', 'The files could not be read.')));
    }
}

function _fiTimeRange(start, end) {
    return start === end ? start : `${start} - ${end}`;
}

function _fiDeviceText(group) {
    const name = group.instrume || group.telescop || _fiT('fits_import.unknown_camera', 'Unknown camera');
    if (group.eqmode === '1') return `${name} - ${_fiT('fits_import.mode_eq', 'equatorial')}`;
    if (group.eqmode === '0') return `${name} - ${_fiT('fits_import.mode_altaz', 'alt-az')}`;
    return name;
}

/** One breakdown row of a group: "LP 1197 x 10 s" and the equipment filter it links to. */
function _fiFilterRow(row, index) {
    const line = _fiEl('div', 'fits-import-filter-row');
    line.dataset.index = String(index);
    const name = row.filter || _fiT('fits_import.no_filter', 'No filter');
    const sub = row.sub_exposure_seconds ? ` x ${row.sub_exposure_seconds} s` : '';
    line.appendChild(_fiEl('span', 'fits-import-filter-label', `${name} ${row.frame_count}${sub}`));
    if (!row.filter || !fitsImportState.filters.length) return line;
    const select = document.createElement('select');
    select.className = 'form-select form-select-sm fits-import-filter-select';
    select.setAttribute('aria-label', _fiT('fits_import.equipment_filter', 'Equipment filter for {name}', { name }));
    select.add(new Option(_fiT('fits_import.no_equipment_filter', 'Not linked'), ''));
    fitsImportState.filters.forEach(item => select.add(new Option(item.name || '?', item.id)));
    select.value = row.filter_id || '';
    line.appendChild(select);
    if (row.filter_remembered) {
        const remembered = _fiEl('span', 'text-success small');
        remembered.title = _fiT('fits_import.filter_remembered', 'Remembered for this camera');
        remembered.setAttribute('aria-label', remembered.title);
        remembered.appendChild(DOMUtils.createIcon('bi bi-bookmark-check'));
        line.appendChild(remembered);
    }
    return line;
}

function _fiComboSelect(group) {
    const select = document.createElement('select');
    select.className = 'form-select form-select-sm fits-import-combo';
    select.add(new Option(_fiT('common.labels.no_combination', 'No combination'), ''));
    fitsImportState.combinations.forEach(combo => select.add(new Option(combo.name || '?', combo.id)));
    select.value = group.combination_id || '';
    select.setAttribute('aria-label', _fiT('common.labels.equipment', 'Equipment'));
    return select;
}

function _fiRenderPreview(body, preview) {
    DOMUtils.clear(body);
    const nights = preview.nights || [];
    const skipped = preview.skipped || {};
    const skippedCount = (skipped.calibration || 0) + (skipped.no_object || 0) + (skipped.no_date || 0) + (skipped.invalid || 0);
    if (skippedCount) {
        body.appendChild(_fiEl('div', 'small text-muted mb-2', _fiT('fits_import.skipped',
            `Left out: ${skipped.calibration || 0} calibration, ${(skipped.no_object || 0) + (skipped.invalid || 0)} without object, ${skipped.no_date || 0} without date`,
            { calibration: skipped.calibration || 0, no_object: (skipped.no_object || 0) + (skipped.invalid || 0), no_date: skipped.no_date || 0 })));
    }
    if (!nights.length) {
        body.appendChild(_fiEl('div', 'alert alert-warning small', _fiT('fits_import.nothing', 'No light frame to import.')));
        return;
    }

    nights.forEach(night => {
        const card = _fiEl('div', 'card fits-import-night mb-2');
        const cardBody = _fiEl('div', 'card-body py-2');
        const head = _fiEl('div', 'd-flex flex-wrap align-items-center gap-2 mb-2');
        head.appendChild(_fiEl('strong', '', night.date));
        head.appendChild(_fiEl('span', 'small text-muted', _fiTimeRange(night.start_time, night.end_time)));
        if (night.existing_session_id) {
            head.appendChild(_fiEl('span', 'badge text-bg-info', _fiT('fits_import.night_merged', 'Already logged: completed')));
        }
        cardBody.appendChild(head);

        night.groups.forEach(group => {
            const row = _fiEl('div', 'fits-import-group');
            row.dataset.key = group.key;
            const include = document.createElement('input');
            include.type = 'checkbox';
            include.className = 'form-check-input fits-import-include';
            include.checked = true;
            include.setAttribute('aria-label', _fiT('fits_import.include', 'Import'));

            const targetCol = _fiEl('div', 'fits-import-target');
            const targetInput = document.createElement('input');
            targetInput.type = 'text';
            targetInput.className = 'form-control form-control-sm fits-import-target-input';
            targetInput.value = group.target?.name || group.object;
            targetInput.setAttribute('aria-label', _fiT('common.labels.target', 'Target'));
            targetCol.appendChild(targetInput);
            const meta = _fiEl('div', 'small text-muted');
            if (group.target) {
                const label = group.target.common_name ? `${group.target.common_name}` : '';
                meta.textContent = group.target_remembered
                    ? _fiT('fits_import.target_remembered', `Remembered: "${group.object}"`, { object: group.object })
                    : label;
            } else {
                meta.textContent = _fiT('fits_import.target_unknown', `"${group.object}" is not in the catalogue: type the target`, { object: group.object });
                meta.className = 'small text-warning-emphasis';
            }
            targetCol.appendChild(meta);

            const detail = _fiEl('div', 'fits-import-detail small');
            (group.filters || []).forEach((row, index) => detail.appendChild(_fiFilterRow(row, index)));
            const extra = [];
            if (typeof _obsFormatIntegration === 'function') {
                const integration = _obsFormatIntegration(group.integration_minutes);
                if (integration) extra.push(integration);
            }
            if (group.panels > 1) extra.push(_fiT('fits_import.panels', `${group.panels} panels`, { count: group.panels }));
            if (group.stacked) extra.push(_fiT('fits_import.stacked', 'from the stacked image'));
            extra.push(_fiTimeRange(group.start_time, group.end_time));
            detail.appendChild(_fiEl('div', 'text-muted', extra.join(' - ')));
            if (group.existing_entry) {
                detail.appendChild(_fiEl('div', 'text-info-emphasis', _fiT('fits_import.entry_completed',
                    `Already logged with ${group.existing_entry.frame_count || 0} frames: completed`,
                    { count: group.existing_entry.frame_count || 0 })));
            }

            const deviceCol = _fiEl('div', 'fits-import-device');
            deviceCol.appendChild(_fiEl('div', 'small text-muted', _fiDeviceText(group)));
            deviceCol.appendChild(_fiComboSelect(group));
            if (group.equipment_remembered) {
                const remembered = _fiEl('div', 'small text-success');
                remembered.appendChild(DOMUtils.createIcon('bi bi-bookmark-check icon-inline'));
                remembered.appendChild(document.createTextNode(
                    _fiT('fits_import.equipment_remembered', 'Remembered for this camera')));
                deviceCol.appendChild(remembered);
            }

            row.append(include, targetCol, detail, deviceCol);
            cardBody.appendChild(row);
        });
        card.appendChild(cardBody);
        body.appendChild(card);
    });

    const actions = _fiEl('div', 'd-flex justify-content-end gap-2 mt-3');
    const submit = _fiEl('button', 'btn btn-primary', _fiT('fits_import.import', 'Import into the log'));
    submit.type = 'button';
    submit.addEventListener('click', () => _fiSubmit(submit));
    actions.appendChild(submit);
    body.appendChild(actions);
}

function _fiReviewedNights() {
    const preview = fitsImportState.preview || {};
    return (preview.nights || []).map(night => ({
        date: night.date,
        start_time: night.start_time,
        end_time: night.end_time,
        existing_session_id: night.existing_session_id,
        existing_night_id: night.existing_night_id,
        groups: night.groups.map(group => {
            const row = document.querySelector(`.fits-import-group[data-key="${CSS.escape(group.key)}"]`);
            return {
                object: group.object,
                telescop: group.telescop,
                instrume: group.instrume,
                eqmode: group.eqmode,
                panels: group.panels,
                filters: (group.filters || []).map((filterRow, index) => {
                    const select = row?.querySelector(`.fits-import-filter-row[data-index="${index}"] select`);
                    return { ...filterRow, filter_id: select ? select.value || null : filterRow.filter_id || null };
                }),
                frame_count: group.frame_count,
                integration_minutes: group.integration_minutes,
                include: row ? row.querySelector('.fits-import-include').checked : true,
                target_name: row ? row.querySelector('.fits-import-target-input').value.trim() : (group.target?.name || group.object),
                combination_id: row ? row.querySelector('.fits-import-combo').value || null : group.combination_id,
            };
        }),
    }));
}

async function _fiSubmit(button) {
    button.disabled = true;
    try {
        const result = await fetchJSON(FITS_IMPORT_API, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ nights: _fiReviewedNights(), ..._fiLocationChoice() }),
        });
        closeModal('#modal_xl_close');
        const done = _fiT('fits_import.done',
            `${result.created_entries} entries added, ${result.updated_entries} completed`,
            { created: result.created_entries, updated: result.updated_entries });
        if (result.frames_without_exposure) {
            // One message: two would be drawn on top of each other
            showMessage('warning', `${done}. ${_fiT('fits_import.frames_without_exposure',
                `${result.frames_without_exposure} frames without an exposure time were not added to an existing per-filter breakdown.`,
                { count: result.frames_without_exposure })}`);
        } else {
            showMessage('success', done);
        }
        if (typeof loadObservationSessions === 'function') loadObservationSessions();
        // New links show as "FITS n" badges on the equipment cards
        await loadFitsMappings();
        if (typeof renderAllEquipmentTabs === 'function') renderAllEquipmentTabs();
    } catch (error) {
        button.disabled = false;
        showMessage('error', _fiRefusalText(error, 'fits_import.failed', 'The import failed.'));
    }
}

// --------------------------------------------
// Equipment cards: "FITS n" badge on a combination or a filter the import links to
// --------------------------------------------

let fitsImportMappings = { equipment: [], filters: [], objects: [] };

/** Load the user's remembered links once per Equipment load. */
async function loadFitsMappings() {
    try {
        const data = await fetchJSON('/api/fits-mappings');
        fitsImportMappings = {
            equipment: data.equipment || [],
            filters: data.filters || [],
            objects: data.objects || [],
        };
    } catch (error) {
        fitsImportMappings = { equipment: [], filters: [], objects: [] };
    }
}

function _fiMappingsFor(kind, itemId) {
    const field = kind === 'equipment' ? 'combination_id' : 'filter_id';
    return (fitsImportMappings[kind] || []).filter(row => row[field] === itemId);
}

function _fiMappingText(kind, row) {
    if (kind === 'equipment') return _fiDeviceText({ instrume: row.instrume, telescop: row.telescop, eqmode: row.eqmode }) + ` (${row.telescop})`;
    return _fiT('fits_import.filter_mapping', `${row.telescop}: FILTER "${row.filter}"`, { camera: row.telescop, value: row.filter });
}

/** Append a "FITS n" badge to an equipment card when the import links files to it. */
function appendFitsBadge(titleRow, kind, itemId, itemName) {
    const rows = _fiMappingsFor(kind, itemId);
    if (!rows.length) return;
    const badge = _fiEl('button', 'badge bg-secondary border-0 fits-import-badge');
    badge.type = 'button';
    badge.title = _fiT('fits_import.badge_hint', 'FITS files linked to this equipment by the import');
    DOMUtils.append(badge, DOMUtils.createIcon('bi bi-file-earmark-arrow-up'), ` FITS ${rows.length}`);
    badge.addEventListener('click', () => showFitsMappingsModal(kind, itemId, itemName));
    titleRow.appendChild(badge);
}

/** The links of one combination or filter, each with a Forget button. */
function showFitsMappingsModal(kind, itemId, itemName) {
    const root = _fiEl('div', '');
    root.appendChild(_fiEl('p', 'small text-muted', kind === 'equipment'
        ? _fiT('fits_import.badge_intro_equipment', 'The FITS import puts the files of these cameras on this combination. Forget one and the next import asks again.')
        : _fiT('fits_import.badge_intro_filter', 'The FITS import links these FILTER values to this filter. Forget one and the next import asks again.')));
    const list = _fiEl('ul', 'list-group list-group-flush');
    _fiMappingsFor(kind, itemId).forEach(row => {
        const item = _fiEl('li', 'list-group-item d-flex align-items-center justify-content-between gap-2 px-0');
        item.appendChild(_fiEl('span', 'small', _fiMappingText(kind, row)));
        const forget = _fiEl('button', 'btn btn-sm btn-outline-danger', _fiT('fits_import.mapping_forget', 'Forget'));
        forget.type = 'button';
        forget.addEventListener('click', async () => {
            try {
                await fetchJSON(`/api/fits-mappings/${encodeURIComponent(kind)}/${encodeURIComponent(row.id)}`, { method: 'DELETE' });
                item.remove();
                await loadFitsMappings();
                if (typeof renderAllEquipmentTabs === 'function') renderAllEquipmentTabs();
                if (!_fiMappingsFor(kind, itemId).length) closeModal('#modal_lg_close');
            } catch (error) {
                showMessage('error', _fiT('fits_import.failed', 'The import failed.'));
            }
        });
        item.appendChild(forget);
        list.appendChild(item);
    });
    root.appendChild(list);
    createModal(`FITS - ${itemName || ''}`, root, 'lg');
    openModal('#modal_lg_close');
}
