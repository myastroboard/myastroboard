// Configuration Management

let configsData = [];

// ======================
// Timezone Management
// ======================

async function loadTimezones() {
    try {
        const timezones = await fetchJSON('/api/timezones');

        //console.log(`Loaded ${timezones.length} timezones from API`);
        
        const select = document.getElementById('timezone');
        if (!select) return; // Element doesn't exist on this page view
        
        DOMUtils.clear(select);
        
        timezones.forEach(tz => {
            const option = document.createElement('option');
            option.value = tz.name;
            option.textContent = `${tz.name} (UTC${tz.offset})`;
            select.appendChild(option);
        });
    } catch (error) {
        console.error('Error loading timezones:', error);
    }
}

// ======================
// Configuration Load/Save
// ======================

async function loadConfiguration() {
    try {
        const config = await fetchJSON('/api/config');
        currentConfig = config;

        // v1.2: location fields moved to the per-preset editor (Parameters ->
        // Locations, see locations.js) - /api/config only drives global settings.

        // Astrodex options
        const astrodexPrivate = document.getElementById('astrodex-private');
        if (astrodexPrivate) astrodexPrivate.checked = config.astrodex?.private !== false;

        const astrodexMapPrivate = document.getElementById('astrodex-map-private');
        if (astrodexMapPrivate) astrodexMapPrivate.checked = config.astrodex?.map_private === true;

        const communityEnabled = document.getElementById('community-enabled');
        if (communityEnabled) communityEnabled.checked = config.community?.enabled !== false;

        const constraints = config.skytonight?.constraints || {};

        const altMin = document.getElementById('altitude-min');
        if (altMin) altMin.value = constraints.altitude_constraint_min || 30;

        const altMax = document.getElementById('altitude-max');
        if (altMax) altMax.value = constraints.altitude_constraint_max || 80;

        const airmass = document.getElementById('airmass');
        if (airmass) airmass.value = constraints.airmass_constraint || 2;

        const sizeMin = document.getElementById('size-min');
        if (sizeMin) sizeMin.value = constraints.size_constraint_min || 10;

        const sizeMax = document.getElementById('size-max');
        if (sizeMax) sizeMax.value = constraints.size_constraint_max || 300;

        const moonSep = document.getElementById('moon-sep');
        if (moonSep) moonSep.value = constraints.moon_separation_min || 45;

        const timeThreshold = document.getElementById('time-threshold');
        if (timeThreshold) timeThreshold.value = constraints.fraction_of_time_observable_threshold || 0.5;

        const moonIllumination = document.getElementById('moon-illumination');
        if (moonIllumination) moonIllumination.checked = constraints.moon_separation_use_illumination !== false;

        const northCCW = document.getElementById('north-ccw');
        if (northCCW) northCCW.checked = constraints.north_to_east_ccw === true;

    } catch (error) {
        console.error('Error loading configuration:', error);
        showMessage('error', i18n.t('settings.failed_to_load_config'));
    }
}

async function saveConfiguration() {
    // v1.2: locations are saved through /api/locations (locations.js); this
    // payload only carries global app settings + SkyTonight constraints.
    const config = {
        astrodex: {
            private: document.getElementById('astrodex-private').checked,
            map_private: document.getElementById('astrodex-map-private').checked
        },
        community: {
            enabled: document.getElementById('community-enabled')?.checked !== false
        },
        skytonight: {
            constraints: {
                altitude_constraint_min: parseFloat(document.getElementById('altitude-min').value),
                altitude_constraint_max: parseFloat(document.getElementById('altitude-max').value),
                airmass_constraint: parseFloat(document.getElementById('airmass').value),
                size_constraint_min: parseFloat(document.getElementById('size-min').value),
                size_constraint_max: parseFloat(document.getElementById('size-max').value),
                moon_separation_min: parseFloat(document.getElementById('moon-sep').value),
                moon_separation_use_illumination: document.getElementById('moon-illumination').checked,
                fraction_of_time_observable_threshold: parseFloat(document.getElementById('time-threshold').value),
                north_to_east_ccw: document.getElementById('north-ccw').checked,
            }
        }
    };

    try {
        const result = await fetchJSON('/api/config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(config)
        });

        if (result.status === 'success') {
            showMessage('success', i18n.t('settings.config_saved'));
            currentConfig = config;
            if (typeof refreshCommunityAvailability === 'function') refreshCommunityAvailability();
        } else {
            showMessage('error', result.message || i18n.t('settings.failed_to_save_config'));
        }
    } catch (error) {
        console.error('Error saving configuration:', error);
        showMessage('error', i18n.t('settings.failed_to_save_config'));
    }
}

// ======================
// Horizon Profile Editor
// ======================

let _horizonExplicitlyCleared = false;

function _updateHorizonTableVisibility() {
    const wrapper = document.getElementById('horizon-profile-table-wrapper');
    const tbody   = document.getElementById('horizon-profile-tbody');
    if (!wrapper || !tbody) return;
    wrapper.style.display = tbody.children.length > 0 ? '' : 'none';
}

function loadHorizonProfileTable(profile) {
    const tbody = document.getElementById('horizon-profile-tbody');
    if (!tbody) return;
    DOMUtils.clear(tbody);
    _horizonExplicitlyCleared = false;
    (profile || []).forEach(pt => addHorizonRow(pt.az, pt.alt));
    _updateHorizonTableVisibility();
}

function addHorizonRow(az = '', alt = '') {
    const tbody = document.getElementById('horizon-profile-tbody');
    if (!tbody) return;
    const tr = document.createElement('tr');

    const tdAz = document.createElement('td');
    const inputAz = document.createElement('input');
    inputAz.type = 'number';
    inputAz.className = 'form-control form-control-sm horizon-az';
    inputAz.value = az;
    inputAz.min = '0';
    inputAz.max = '360';
    inputAz.step = '1';
    inputAz.setAttribute('inputmode', 'numeric');
    inputAz.placeholder = '0-360';
    tdAz.appendChild(inputAz);

    const tdAlt = document.createElement('td');
    const inputAlt = document.createElement('input');
    inputAlt.type = 'number';
    inputAlt.className = 'form-control form-control-sm horizon-alt';
    inputAlt.value = alt;
    inputAlt.min = '0';
    inputAlt.max = '90';
    inputAlt.step = '1';
    inputAlt.setAttribute('inputmode', 'numeric');
    inputAlt.placeholder = '0-90';
    tdAlt.appendChild(inputAlt);

    const tdDel = document.createElement('td');
    const btnDel = document.createElement('button');
    btnDel.type = 'button';
    btnDel.className = 'btn btn-sm btn-danger';
    btnDel.setAttribute('data-action', 'delete-horizon-row');
    btnDel.appendChild(DOMUtils.createIcon('bi bi-trash icon-inline'));
    tdDel.appendChild(btnDel);

    tr.appendChild(tdAz);
    tr.appendChild(tdAlt);
    tr.appendChild(tdDel);
    tbody.appendChild(tr);
    _updateHorizonTableVisibility();
}

function clearHorizonProfile() {
    const tbody = document.getElementById('horizon-profile-tbody');
    if (tbody) DOMUtils.clear(tbody);
    _horizonExplicitlyCleared = true;
    _updateHorizonTableVisibility();
}

function readHorizonProfile() {
    const rows = document.querySelectorAll('#horizon-profile-tbody tr');
    const profile = [];
    rows.forEach(row => {
        const az = parseFloat(row.querySelector('.horizon-az')?.value);
        const alt = parseFloat(row.querySelector('.horizon-alt')?.value);
        if (!isNaN(az) && !isNaN(alt) && az >= 0 && az <= 360 && alt >= 0 && alt <= 90) {
            profile.push({ az, alt });
        }
    });
    return profile;
}

/**
 * Validate horizon profile rows before saving.
 * Returns { errors: string[], warnings: string[], valid: boolean }
 * - errors:   blocking issues (must be fixed before saving)
 * - warnings: non-blocking notices (row skipped, too few points)
 */
function validateHorizonProfile() {
    const rows = document.querySelectorAll('#horizon-profile-tbody tr');
    let invalidCount = 0;
    const validPoints = [];

    rows.forEach(row => {
        const azRaw  = row.querySelector('.horizon-az')?.value  ?? '';
        const altRaw = row.querySelector('.horizon-alt')?.value ?? '';
        // Completely empty rows are ignored silently
        if (azRaw === '' && altRaw === '') return;
        const az  = parseFloat(azRaw);
        const alt = parseFloat(altRaw);
        if (isNaN(az) || isNaN(alt) || az < 0 || az > 360 || alt < 0 || alt > 90) {
            invalidCount++;
        } else {
            validPoints.push({ az, alt });
        }
    });

    const errors   = [];
    const warnings = [];

    if (invalidCount > 0) {
        warnings.push(i18n.t('settings.horizon_profile_warn_invalid_rows', { count: invalidCount }));
    }

    // Detect duplicate azimuth values (0° and 360° are allowed to coexist as loop-close convention)
    const azCounts = {};
    validPoints.forEach(p => { azCounts[p.az] = (azCounts[p.az] || 0) + 1; });
    const dupAz = Object.entries(azCounts)
        .filter(([, n]) => n > 1)
        .map(([az]) => parseFloat(az))
        .sort((a, b) => a - b);
    if (dupAz.length > 0) {
        errors.push(i18n.t('settings.horizon_profile_err_duplicate_az', { list: dupAz.join(', ') }));
    }

    if (validPoints.length === 1) {
        warnings.push(i18n.t('settings.horizon_profile_warn_too_few'));
    }

    return { errors, warnings, valid: errors.length === 0 };
}

// ======================
// Coordinate Conversion
// ======================

async function convertCoordinate(type) {

    const inputId = `${type}-input`;
    const convertedId = `${type}-converted`;
    const errorId = `${type}-error`;
    
    const input = document.getElementById(inputId);
    const value = input.value.trim();
    
    const convertedEl = document.getElementById(convertedId);
    const errorEl = document.getElementById(errorId);
    
    // Clear previous messages
    convertedEl.textContent = '';
    errorEl.textContent = '';
    
    if (!value) return;
    
    // Check if it's already decimal
    if (!isNaN(value)) {
        convertedEl.textContent = `${i18n.t('settings.decimal')}${parseFloat(value).toFixed(6)}`;
        input.classList.add('is-valid');
        input.classList.remove('is-invalid');
        return;
    }
    
    // Try to convert DMS
    try {
        const data = await fetchJSON('/api/convert-coordinates', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ dms: value })
        });
        
        if (data.status === 'success') {
            convertedEl.textContent = `${i18n.t('settings.decimal')}${data.decimal}`;
            input.value = data.decimal;
            input.classList.add('is-valid');
            input.classList.remove('is-invalid');
        } else {
            errorEl.textContent = data.message;
            input.classList.add('is-invalid');
            input.classList.remove('is-valid');
        }
    } catch (error) {
        errorEl.textContent = i18n.t('settings.invalid_format');
        input.classList.add('is-invalid');
        input.classList.remove('is-valid');
    }
}

// ======================
// Configuration View/Export
// ======================

//Export general configuration
async function exportConfiguration() {
    try {
        window.location.href = `${API_BASE}/api/config/export`;
        showMessage('success', 'Configuration exported');
    } catch (error) {
        console.error('Error exporting configuration:', error);
        showMessage('error', i18n.t('settings.failed_export_config'));
    }
}

// ======================
// Backup / Restore
// ======================

function downloadBackup() {
    // A download link, not a navigation: an error answer (another backup being prepared) shows up in
    // the browser's downloads instead of replacing the app
    const link = document.createElement('a');
    link.href = `${API_BASE}/api/backup/download`;
    link.download = '';
    document.body.appendChild(link);
    link.click();
    link.remove();
    showMessage('success', i18n.t('settings.backup_started'));
}

async function restoreBackup() {
    const fileInput = document.getElementById('restore-file-input');
    const msgEl = document.getElementById('backup-restore-message');

    if (!fileInput || !fileInput.files.length) {
        _showInlineMessage(msgEl, 'warning', i18n.t('settings.restore_no_file'));
        return;
    }

    const confirmed = window.confirm(i18n.t('settings.restore_confirm'));
    if (!confirmed) return;

    const btn = document.getElementById('backup-restore-btn');
    if (btn) btn.disabled = true;

    const formData = new FormData();
    formData.append('file', fileInput.files[0]);

    try {
        const resp = await fetch(`${API_BASE}/api/backup/restore`, {
            method: 'POST',
            body: formData
        });
        const data = await resp.json();

        const notices = resp.ok ? _restoreNotices(data) : [];
        if (resp.ok && data.status === 'success' && notices.length) {
            _showRestoreNotices(msgEl, notices);
        } else if (resp.ok && data.status === 'success') {
            _showInlineMessage(msgEl, 'success', (data.message || i18n.t('settings.restore_success')) + ' ' + i18n.t('settings.restore_reloading'));
            setTimeout(() => window.location.reload(), 2000);
        } else {
            _showInlineMessage(msgEl, 'danger', data.error || i18n.t('settings.restore_failed'));
            if (btn) btn.disabled = false;
        }
    } catch (error) {
        console.error('Error restoring backup:', error);
        _showInlineMessage(msgEl, 'danger', i18n.t('settings.restore_failed'));
        if (btn) btn.disabled = false;
    }
}

// What the administrator should look at after a restore, one sentence each
function _restoreNotices(data) {
    const notices = (data.accounts || []).map(account => i18n.t('settings.restore_notice_account', {
        username: account.username,
        changes: account.changes.map(change => i18n.t(`settings.restore_change_${change}`)).join(', ')
    }));
    if (data.screens_left_out) {
        notices.push(i18n.t('settings.restore_notice_screens', { count: data.screens_left_out }));
    }
    if (data.pictures_not_cleaned) {
        notices.push(i18n.t('settings.restore_notice_pictures', { count: data.pictures_not_cleaned }));
    }
    if (data.proxy_trust_left_out) {
        notices.push(i18n.t('settings.restore_notice_proxy', { setting: i18n.t('settings.app_settings_trust_proxy_label') }));
    }
    if (data.public_pages_closed) {
        notices.push(i18n.t('settings.restore_notice_public_pages', { setting: i18n.t('settings.public_pages_enable') }));
    }
    return notices;
}

// The page stays until the administrator has read them
function _showRestoreNotices(el, notices) {
    if (!el) return;
    _showInlineMessage(el, 'warning', `${i18n.t('settings.restore_success')} ${i18n.t('settings.restore_check')}`);
    const list = document.createElement('ul');
    list.className = 'my-2';
    notices.forEach(text => {
        const item = document.createElement('li');
        item.textContent = text;
        list.appendChild(item);
    });
    const reload = document.createElement('button');
    reload.type = 'button';
    reload.className = 'btn btn-sm btn-warning';
    reload.textContent = i18n.t('settings.restore_reload');
    reload.addEventListener('click', () => window.location.reload());
    el.append(list, reload);
}

function _showInlineMessage(el, type, text) {
    if (!el) return;
    el.className = `alert alert-${type}`;
    el.textContent = text;
    el.style.display = '';
}

// ======================
// Log Export
// ======================

function downloadLogExport() {
    window.location.href = `${API_BASE}/api/logs/export`;
    showMessage('success', i18n.t('settings.log_export_started'));
}

// ======================
// 1.7 upgrade archive (data/backups/)
// ======================

async function loadMigrationBackups() {
    const section = document.getElementById('migration-backups-section');
    const details = document.getElementById('migration-backups-details');
    if (!section || !details) return;

    try {
        const resp = await fetch(`${API_BASE}/api/admin/migration-backups`);
        if (!resp.ok) {
            section.classList.add('d-none');
            return;
        }
        const data = await resp.json();
        if (!data.exists) {
            section.classList.add('d-none');
            return;
        }

        details.replaceChildren();
        const addLine = (icon, text) => {
            const li = document.createElement('li');
            const i = document.createElement('i');
            i.className = `bi ${icon} text-muted icon-inline`;
            i.setAttribute('aria-hidden', 'true');
            li.appendChild(i);
            li.appendChild(document.createTextNode(` ${text}`));
            details.appendChild(li);
        };
        (data.archives || []).forEach(archive => {
            addLine('bi-file-zip', i18n.t('settings.migration_backups_archive', {
                name: archive.name,
                date: formatDateTime(archive.created_at),
                size: formatBytes(archive.size)
            }));
        });
        if (data.orphans || data.unreadable) {
            addLine('bi-folder', i18n.t('settings.migration_backups_set_aside', {
                orphans: data.orphans || 0,
                unreadable: data.unreadable || 0
            }));
        }
        addLine('bi-hdd', i18n.t('settings.migration_backups_total', { size: formatBytes(data.total_size) }));

        const reportBtn = document.getElementById('migration-backups-report-btn');
        if (reportBtn) reportBtn.classList.toggle('d-none', !(data.reports || []).length);
        section.classList.remove('d-none');
    } catch (error) {
        console.error('Error loading migration backups:', error);
        section.classList.add('d-none');
    }
}

function downloadMigrationReport() {
    window.location.href = `${API_BASE}/api/admin/migration-backups/report`;
}

async function deleteMigrationBackups() {
    const msgEl = document.getElementById('migration-backups-message');
    if (!window.confirm(i18n.t('settings.migration_backups_delete_confirm'))) return;

    const btn = document.getElementById('migration-backups-delete-btn');
    if (btn) btn.disabled = true;
    try {
        const resp = await fetch(`${API_BASE}/api/admin/migration-backups`, { method: 'DELETE' });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        showMessage('success', i18n.t('settings.migration_backups_deleted'));
        await loadMigrationBackups();
    } catch (error) {
        console.error('Error deleting migration backups:', error);
        if (msgEl) {
            msgEl.className = 'alert alert-danger';
            msgEl.textContent = i18n.t('settings.migration_backups_delete_failed');
        }
    } finally {
        if (btn) btn.disabled = false;
    }
}

// Enable/disable the restore button based on file selection
function initRestoreFileInput() {
    const fileInput = document.getElementById('restore-file-input');
    const btn = document.getElementById('backup-restore-btn');
    if (!fileInput || !btn) return;
    fileInput.addEventListener('change', () => {
        btn.disabled = !fileInput.files.length;
    });
}
