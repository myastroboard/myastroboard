// Admin app settings: VAPID contact email, instance identity, public pages, privacy, log levels, reverse-proxy flags, container restart

// The proxy this page came through, as the server sees it ({ address, listed }), address null without one
let _proxySeen = null;

async function loadAppSettings() {
    try {
        const settings = await fetchJSON('/api/admin/app-settings');
        const emailEl = document.getElementById('app-setting-vapid-email');
        const trustEl = document.getElementById('app-setting-trust-proxy');
        const secureEl = document.getElementById('app-setting-session-secure');
        const indexingEl = document.getElementById('app-setting-search-indexing');
        const externalUrlEl = document.getElementById('app-setting-external-base-url');
        if (emailEl) emailEl.value = settings.vapid_contact_email || '';
        if (trustEl) trustEl.checked = !!settings.trust_proxy_headers;
        if (secureEl) secureEl.checked = !!settings.session_cookie_secure;
        if (indexingEl) indexingEl.checked = !!settings.search_engine_indexing;
        if (externalUrlEl) externalUrlEl.value = settings.external_base_url || '';
        const proxyAddressesEl = document.getElementById('app-setting-proxy-addresses');
        if (proxyAddressesEl) proxyAddressesEl.value = [].concat(settings.proxy_addresses || []).join(', ');
        _proxySeen = { address: settings.proxy_address, listed: settings.proxy_address_listed };
        _renderProxySeen();
        const privacyUrlEl = document.getElementById('app-setting-privacy-url');
        const privacyTextEl = document.getElementById('app-setting-privacy-text');
        if (privacyUrlEl) privacyUrlEl.value = settings.privacy_notice_url || '';
        if (privacyTextEl) {
            privacyTextEl.value = settings.privacy_notice_text || '';
            if (settings.privacy_notice_text_max_length) privacyTextEl.maxLength = settings.privacy_notice_text_max_length;
        }
        _fillInstanceIdentity(settings);
        _fillPublicPages(settings);
        _fillTransients(settings);
    } catch (err) {
        console.error('Failed to load app settings:', err);
    }
}

async function saveAppSettingsNotifications() {
    const email = (document.getElementById('app-setting-vapid-email')?.value || '').trim();
    await _saveAppSettings({ vapid_contact_email: email }, 'notifications');
}

async function saveAppSettingsPrivacy() {
    const indexing = document.getElementById('app-setting-search-indexing')?.checked ?? false;
    const privacyUrl = (document.getElementById('app-setting-privacy-url')?.value || '').trim();
    const privacyText = document.getElementById('app-setting-privacy-text')?.value || '';
    await _saveAppSettings(
        { search_engine_indexing: indexing, privacy_notice_url: privacyUrl, privacy_notice_text: privacyText },
        'privacy',
    );
}

// Instance identity: name, description and logo (utils/instance_identity.py)

const INSTANCE_LOGO_MAX_BYTES = 8 * 1024 * 1024;

function _fillInstanceIdentity(settings) {
    const nameEl = document.getElementById('app-setting-instance-name');
    const descriptionEl = document.getElementById('app-setting-instance-description');
    if (nameEl) {
        nameEl.value = settings.instance_name || '';
        if (settings.instance_name_max_length) nameEl.maxLength = settings.instance_name_max_length;
    }
    if (descriptionEl) {
        descriptionEl.value = settings.instance_description || '';
        if (settings.instance_description_max_length) descriptionEl.maxLength = settings.instance_description_max_length;
    }
    _showInstanceLogo(settings.instance_logo_path);
}

function _showInstanceLogo(logoPath) {
    const preview = document.getElementById('app-setting-instance-logo-preview');
    if (preview) {
        if (logoPath) preview.src = appUrl(logoPath);
        else preview.removeAttribute('src');
        preview.classList.toggle('d-none', !logoPath);
    }
    document.getElementById('btn-remove-instance-logo')?.classList.toggle('d-none', !logoPath);
}

async function saveAppSettingsInstance() {
    await _saveAppSettings(
        {
            instance_name: document.getElementById('app-setting-instance-name')?.value || '',
            instance_description: document.getElementById('app-setting-instance-description')?.value || '',
        },
        'instance',
    );
}

/**
 * Show the saved identity in the page without loading it again. Only the server writes these
 * parts (the brand, the icons, the manifest), so they are taken from a fresh copy of the page.
 */
async function _refreshInstanceIdentity() {
    try {
        const response = await fetch(appUrl('/'), { cache: 'no-store' });
        if (!response.ok || response.redirected) throw new Error(`HTTP ${response.status}`);
        const fresh = new DOMParser().parseFromString(await response.text(), 'text/html');

        document.querySelectorAll('[data-instance-part]').forEach((part) => {
            const source = fresh.querySelector(`[data-instance-part="${part.dataset.instancePart}"]`);
            if (source) part.replaceChildren(...source.childNodes);
        });
        const icons = 'head link[rel="icon"], head link[rel="apple-touch-icon"]';
        const oldIcons = [...document.querySelectorAll(icons)];
        oldIcons[0]?.before(...fresh.querySelectorAll(icons));
        oldIcons.forEach((link) => link.remove());
        ['instance-name', 'apple-mobile-web-app-title'].forEach((name) => {
            const source = fresh.querySelector(`meta[name="${name}"]`);
            if (source) document.querySelector(`meta[name="${name}"]`)?.setAttribute('content', source.content);
        });
        // The address keeps its language, the version after the "?" is the new one
        const manifest = document.getElementById('pwa-manifest');
        const manifestVersion = fresh.getElementById('pwa-manifest')?.getAttribute('href').split('?')[1];
        if (manifest && manifestVersion) {
            manifest.setAttribute('href', `${manifest.getAttribute('href').split('?')[0]}?${manifestVersion}`);
        }
        i18n.refreshInstanceName();
        window.languageSelector?.updatePageTranslations(); // the texts of the page itself, its title included
        showMessage('success', i18n.t('settings.instance_saved'));
    } catch (error) {
        console.warn('The identity of the instance is saved, but this page could not show it:', error);
        showMessage('success', i18n.t('settings.instance_reload'));
    }
}

/** Send or remove the logo. */
async function _changeInstanceLogo(options) {
    const input = document.getElementById('app-setting-instance-logo');
    if (input) input.disabled = true;
    try {
        const result = await fetchJSON('/api/admin/instance/logo', options);
        _showInstanceLogo(result.logo_path);
        await _refreshInstanceIdentity();
    } catch (err) {
        console.error('Failed to change the logo of the instance:', err);
        const errorKey = err.data?.error_key;
        showMessage('error', i18n.t(errorKey && i18n.has(errorKey) ? errorKey : 'settings.instance_logo_failed'));
    } finally {
        if (input) {
            input.value = '';
            input.disabled = false;
        }
    }
}

async function uploadInstanceLogo(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    if (file.size > INSTANCE_LOGO_MAX_BYTES) {
        event.target.value = '';
        showMessage('error', i18n.t('settings.instance_logo_too_large'));
        return;
    }
    const body = new FormData();
    body.append('file', file);
    await _changeInstanceLogo({ method: 'POST', body });
}

// Public pages: the switch for the whole instance (blueprints/public_page.py)

function _fillPublicPages(settings) {
    const pagesEl = document.getElementById('app-setting-public-pages');
    if (pagesEl) pagesEl.checked = !!settings.public_pages_enabled;
}

async function saveAppSettingsPublic() {
    await _saveAppSettings(
        { public_pages_enabled: document.getElementById('app-setting-public-pages')?.checked ?? false },
        'public',
    );
}

// New supernovae and novae: the name the Transient Name Server asks for (skytonight/tns_client.py)

function _fillTransients(settings) {
    const nameEl = document.getElementById('app-setting-tns-name');
    if (nameEl) {
        nameEl.value = settings.tns_contact_name || '';
        if (settings.tns_contact_name_max_length) nameEl.maxLength = settings.tns_contact_name_max_length;
    }
    const statusEl = document.getElementById('app-setting-tns-status');
    if (!statusEl) return;
    const list = settings.transients || {};
    const lines = [];
    if (list.through) lines.push(i18n.t('transients.through', { date: _transientDay(list.through) }));
    if (list.failure) lines.push(i18n.t(`settings.tns_failure_${list.failure}`));
    else if (list.state === 'pending') lines.push(i18n.t('transients.pending'));
    statusEl.textContent = lines.join(' ');
    statusEl.classList.toggle('text-warning', Boolean(list.failure));
    statusEl.classList.toggle('d-none', lines.length === 0);
}

async function saveAppSettingsTransients() {
    await _saveAppSettings({ tns_contact_name: document.getElementById('app-setting-tns-name')?.value || '' }, 'transients');
}

// Log levels and retention (Parameters -> Logs). A LOG_LEVEL / CONSOLE_LOG_LEVEL environment
// variable overrides the saved level: its select is then disabled, with a note.
const _LOG_LEVEL_FIELDS = [
    { key: 'log_level', envKey: 'log_level_env', envVar: 'LOG_LEVEL', id: 'app-setting-log-level' },
    { key: 'console_log_level', envKey: 'console_log_level_env', envVar: 'CONSOLE_LOG_LEVEL', id: 'app-setting-console-log-level' },
];

async function loadLogLevels() {
    try {
        const settings = await fetchJSON('/api/admin/app-settings');
        const retentionEl = document.getElementById('app-setting-log-retention');
        if (retentionEl) retentionEl.value = settings.log_retention_days ?? 90;
        for (const field of _LOG_LEVEL_FIELDS) {
            const select = document.getElementById(field.id);
            const note = document.getElementById(`${field.id}-env`);
            if (!select) continue;
            const envLevel = settings[field.envKey];
            select.value = envLevel || settings[field.key];
            select.disabled = !!envLevel;
            if (note) {
                note.replaceChildren();
                if (envLevel) {
                    const icon = document.createElement('i');
                    icon.className = 'bi bi-lock-fill icon-inline';
                    icon.setAttribute('aria-hidden', 'true');
                    note.append(icon, ' ', i18n.t('settings.log_level_env_override', {
                        variable: field.envVar, level: envLevel,
                    }));
                }
                note.style.display = envLevel ? '' : 'none';
            }
        }
    } catch (err) {
        console.error('Failed to load log levels:', err);
    }
}

async function saveAppSettingsLogs() {
    const partial = {};
    for (const field of _LOG_LEVEL_FIELDS) {
        const select = document.getElementById(field.id);
        if (select && !select.disabled) partial[field.key] = select.value;
    }
    const retentionEl = document.getElementById('app-setting-log-retention');
    if (retentionEl && retentionEl.value !== '') partial.log_retention_days = Number(retentionEl.value);
    await _saveAppSettings(partial, 'logs');
    if (retentionEl) loadLogLevels(); // show the value the server kept (clamped to 0-3650)
}

function _proxyAddresses() {
    const text = document.getElementById('app-setting-proxy-addresses')?.value || '';
    return text.split(/[\s,;]+/).filter(Boolean);
}

/** Say which proxy this page came through, with a button that adds it to the field when it is missing. */
function _renderProxySeen() {
    const line = document.getElementById('app-setting-proxy-seen');
    if (!line) return;
    DOMUtils.clear(line);
    if (!_proxySeen?.address) return;
    const address = _proxySeen.address;
    line.append(i18n.t('settings.app_settings_proxy_seen', { address }));
    if (_proxySeen.listed || _proxyAddresses().includes(address)) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.id = 'app-setting-proxy-use-seen';
    button.className = 'btn btn-link btn-sm p-0 ms-2 align-baseline';
    button.textContent = i18n.t('settings.app_settings_proxy_use_seen');
    button.addEventListener('click', () => {
        const field = document.getElementById('app-setting-proxy-addresses');
        if (field) field.value = [..._proxyAddresses(), address].join(', ');
        _renderProxySeen();
        field?.focus();
    });
    line.append(button);
}

async function saveAppSettingsProxy() {
    const trust = document.getElementById('app-setting-trust-proxy')?.checked ?? false;
    const secure = document.getElementById('app-setting-session-secure')?.checked ?? false;
    const externalBaseUrl = (document.getElementById('app-setting-external-base-url')?.value || '').trim();
    await _saveAppSettings(
        {
            trust_proxy_headers: trust,
            proxy_addresses: _proxyAddresses(),
            session_cookie_secure: secure,
            external_base_url: externalBaseUrl,
        },
        'proxy',
    );
}

async function _saveAppSettings(partial, section) {
    try {
        const current = await fetchJSON('/api/admin/app-settings');
        const payload = { ...current, ...partial };
        const result = await fetchJSON('/api/admin/app-settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });

        const feedbackIds = {
            notifications: 'app-settings-notifications-feedback',
            instance: 'app-settings-instance-feedback',
            public: 'app-settings-public-feedback',
            transients: 'app-settings-transients-feedback',
            privacy: 'app-settings-privacy-feedback',
            proxy: 'app-settings-proxy-feedback',
            logs: 'app-settings-logs-feedback',
        };
        _showFeedback(feedbackIds[section]);

        if (section === 'notifications' && typeof _refreshVapidWarning === 'function') {
            _refreshVapidWarning();
        }

        // Show the addresses, and the names, as the server keeps them
        if (['proxy', 'instance', 'transients'].includes(section)) loadAppSettings();
        // The SkyTonight sub-tab and the N12 notification follow without loading the page again
        if (section === 'transients') setTransientsEnabled(Boolean(partial.tns_contact_name.trim()));
        if (section === 'instance') await _refreshInstanceIdentity();

        if (result.requires_restart) {
            showRestartBanner();
        }
    } catch (err) {
        console.error('Failed to save app settings:', err);
        if (err.status === 400 && section === 'proxy') {
            const errorKey = err.data?.error_key;
            showMessage('error', i18n.t(errorKey && i18n.has(errorKey)
                ? errorKey
                : 'settings.app_settings_external_base_url_invalid'));
            // A refused HTTPS-only cookie switch: show the setting as it really is (still off)
            if (errorKey === 'settings.app_settings_session_secure_needs_https') loadAppSettings();
        } else if (err.status === 400 && section === 'instance') {
            const errorKey = err.data?.error_key;
            showMessage('error', i18n.t(errorKey && i18n.has(errorKey) ? errorKey : 'settings.instance_name_invalid'));
        } else if (section === 'transients') {
            const errorKey = err.data?.error_key;
            showMessage('error', i18n.t(errorKey && i18n.has(errorKey) ? errorKey : 'common.error'));
        } else if (section === 'public') {
            const errorKey = err.data?.error_key;
            showMessage('error', i18n.t(errorKey && i18n.has(errorKey) ? errorKey : 'common.error'));
            loadAppSettings();
        } else if (err.status === 400 && section === 'privacy') {
            const errorKey = err.data?.error_key;
            showMessage('error', i18n.t(errorKey && i18n.has(errorKey) ? errorKey : 'settings.privacy_notice_url_invalid'));
        }
    }
}

// Location data in older pictures: count first, ask, then clean (App settings -> Identity & sharing)
// Shows where the cleanup stands: a spinner while it runs, then the outcome in an alert.
function _showPictureMetadataStatus(variant, text, busy = false) {
    const result = document.getElementById('picture-metadata-result');
    if (!result) return;
    result.className = `alert alert-${variant} mt-3 mb-0 d-flex align-items-center gap-2`;
    result.replaceChildren();
    if (busy) {
        const spinner = document.createElement('span');
        spinner.className = 'spinner-border spinner-border-sm flex-shrink-0';
        spinner.setAttribute('aria-hidden', 'true');
        result.appendChild(spinner);
    }
    const message = document.createElement('span');
    message.textContent = text;
    result.appendChild(message);
}

async function stripPictureMetadata() {
    const button = document.getElementById('btn-strip-picture-metadata');
    // One attempt (never re-run a write), with time for a large picture library
    const run = (dryRun) => fetchJSONWithRetry('/api/admin/privacy/strip-picture-metadata', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dry_run: dryRun }),
    }, { maxAttempts: 1, timeoutMs: 600000 });
    if (button) button.disabled = true;
    try {
        _showPictureMetadataStatus('info', i18n.t('settings.picture_metadata_checking'), true);
        const check = await run(true);
        if (!check.cleaned) {
            _showPictureMetadataStatus('success', i18n.t('settings.picture_metadata_none', { count: check.scanned }));
            return;
        }
        if (!confirm(i18n.t('settings.picture_metadata_confirm', { count: check.cleaned }))) {
            _showPictureMetadataStatus('secondary', i18n.t('settings.picture_metadata_cancelled', { count: check.cleaned }));
            return;
        }
        _showPictureMetadataStatus('info', i18n.t('settings.picture_metadata_cleaning'), true);
        const done = await run(false);
        _showPictureMetadataStatus(done.failed ? 'warning' : 'success', i18n.t('settings.picture_metadata_done', {
            count: done.cleaned, failed: done.failed,
        }));
    } catch (err) {
        console.error('Picture metadata cleanup failed:', err);
        _showPictureMetadataStatus('danger', i18n.t('settings.picture_metadata_error'));
    } finally {
        if (button) button.disabled = false;
    }
}

function showRestartBanner() {
    document.getElementById('restart-required-banner')?.classList.replace('d-none', 'd-flex');
}

function _showFeedback(elementId) {
    const el = document.getElementById(elementId);
    if (!el) return;
    el.style.display = 'inline';
    setTimeout(() => { el.style.display = 'none'; }, 3000);
}

async function restartApp() {
    const overlay = document.getElementById('restarting-overlay');
    if (overlay) overlay.style.setProperty('display', 'flex', 'important');

    try {
        await fetch('/api/admin/restart', { method: 'POST' });
    } catch (_) {
        // expected - server may drop the connection immediately
    }

    // Poll /health every 2s until the app is back up, then reload
    const poll = setInterval(async () => {
        try {
            const r = await fetch('/health', { cache: 'no-store' });
            if (r.ok) {
                clearInterval(poll);
                window.location.reload();
            }
        } catch (_) {
            // still restarting - keep polling
        }
    }, 2000);
}

// Wire up event listeners once DOM is ready
document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('save-app-settings-notifications')
        ?.addEventListener('click', saveAppSettingsNotifications);

    document.getElementById('save-app-settings-instance')
        ?.addEventListener('click', saveAppSettingsInstance);

    document.getElementById('app-setting-instance-logo')
        ?.addEventListener('change', uploadInstanceLogo);

    document.getElementById('btn-remove-instance-logo')
        ?.addEventListener('click', () => _changeInstanceLogo({ method: 'DELETE' }));

    document.getElementById('save-app-settings-public')
        ?.addEventListener('click', saveAppSettingsPublic);
    document.getElementById('save-app-settings-transients')
        ?.addEventListener('click', saveAppSettingsTransients);

    document.getElementById('save-app-settings-privacy')
        ?.addEventListener('click', saveAppSettingsPrivacy);

    document.getElementById('btn-strip-picture-metadata')
        ?.addEventListener('click', stripPictureMetadata);

    document.getElementById('save-app-settings-proxy')
        ?.addEventListener('click', saveAppSettingsProxy);

    document.getElementById('app-setting-proxy-addresses')
        ?.addEventListener('input', _renderProxySeen);

    document.getElementById('save-app-settings-logs')
        ?.addEventListener('click', saveAppSettingsLogs);

    document.getElementById('btn-restart-app')
        ?.addEventListener('click', restartApp);
});

window.addEventListener('i18nLanguageChanged', _renderProxySeen);
