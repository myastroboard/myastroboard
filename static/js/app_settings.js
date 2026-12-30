// Admin app settings: VAPID contact email, privacy, log levels, reverse-proxy flags, container restart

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
        if (proxyAddressesEl) proxyAddressesEl.value = [].concat(settings.trusted_proxy_addresses || []).join(', ');
        _proxySeen = { address: settings.proxy_address, listed: settings.proxy_address_listed };
        _renderProxySeen();
        const privacyUrlEl = document.getElementById('app-setting-privacy-url');
        const privacyTextEl = document.getElementById('app-setting-privacy-text');
        if (privacyUrlEl) privacyUrlEl.value = settings.privacy_notice_url || '';
        if (privacyTextEl) {
            privacyTextEl.value = settings.privacy_notice_text || '';
            if (settings.privacy_notice_text_max_length) privacyTextEl.maxLength = settings.privacy_notice_text_max_length;
        }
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
            trusted_proxy_addresses: _proxyAddresses(),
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
            privacy: 'app-settings-privacy-feedback',
            proxy: 'app-settings-proxy-feedback',
            logs: 'app-settings-logs-feedback',
        };
        _showFeedback(feedbackIds[section]);

        if (section === 'notifications' && typeof _refreshVapidWarning === 'function') {
            _refreshVapidWarning();
        }

        if (section === 'proxy') loadAppSettings(); // show the addresses as the server keeps them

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
        } else if (err.status === 400 && section === 'privacy') {
            const errorKey = err.data?.error_key;
            showMessage('error', i18n.t(errorKey && i18n.has(errorKey) ? errorKey : 'settings.privacy_notice_url_invalid'));
        }
    }
}

// Location data in older pictures: count first, ask, then clean (App settings -> Configuration)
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
