/* =====================================================
   Exports to other tools (v1.10) - static/js/exports.js

   One "Export" menu, built from the server's format registry (GET /api/exports/formats),
   shared by Plan My Night, the Wishlist and SkyTonight (target lists: a file to download)
   and by the Observation Log and Astrodex (acquisitions: text to copy and paste).
   Formats and their sources: docs/EXPORTS.md.
   ===================================================== */

let _exportFormatsPromise = null;

/** The registered formats per kind, fetched once per page. */
function loadExportFormats() {
    if (!_exportFormatsPromise) {
        _exportFormatsPromise = fetchJSON('/api/exports/formats')
            .then(payload => payload?.formats || {})
            .catch(error => {
                _exportFormatsPromise = null;
                console.warn('Export formats unavailable', error);
                return {};
            });
    }
    return _exportFormatsPromise;
}

/**
 * An "Export" dropdown listing the formats of `kind`; `onPick(format)` runs on a choice.
 * The items are filled once the registry is known; the menu stays hidden when it is empty.
 *
 * @param {'targets'|'acquisition'} kind
 * @param {function(object):void} onPick called with the chosen format ({key, extension, paste})
 * @param {object} [options]
 * @param {string[]} [options.exclude] format keys this place already offers otherwise
 * @param {string} [options.buttonClass] classes of the toggle button
 * @returns {HTMLElement}
 */
function buildExportMenu(kind, onPick, options = {}) {
    const wrapper = document.createElement('div');
    wrapper.className = 'dropdown export-menu';
    wrapper.hidden = true;

    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = `${options.buttonClass || 'btn btn-outline-primary btn-sm'} dropdown-toggle`;
    toggle.setAttribute('data-bs-toggle', 'dropdown');
    toggle.setAttribute('aria-expanded', 'false');
    DOMUtils.append(toggle, DOMUtils.createIcon('bi bi-box-arrow-up-right icon-inline'), i18n.t('common.actions.export'));
    wrapper.appendChild(toggle);

    const menu = document.createElement('ul');
    menu.className = 'dropdown-menu export-menu-list';
    wrapper.appendChild(menu);

    // Every direct child of a .bg-sub-container is its own layer (z-index: 1), so an open menu
    // would slide under the next block: lift the block holding it while it is open.
    wrapper.addEventListener('show.bs.dropdown', () => {
        wrapper.closest('.bg-sub-container > *')?.classList.add('export-menu-raised');
    });
    wrapper.addEventListener('hidden.bs.dropdown', () => {
        wrapper.closest('.bg-sub-container > *')?.classList.remove('export-menu-raised');
    });

    loadExportFormats().then(formats => {
        const exclude = new Set(options.exclude || []);
        const items = (formats[kind] || []).filter(format => !exclude.has(format.key));
        items.forEach(format => {
            const li = document.createElement('li');
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'dropdown-item export-menu-item';
            const label = document.createElement('span');
            label.className = 'export-menu-label';
            label.textContent = i18n.t(`exports.format_${format.key}`);
            const hint = document.createElement('span');
            hint.className = 'export-menu-hint';
            hint.textContent = i18n.t(`exports.format_${format.key}_hint`);
            DOMUtils.append(button, label, hint);
            button.addEventListener('click', () => onPick(format));
            li.appendChild(button);
            menu.appendChild(li);
        });
        wrapper.hidden = items.length === 0;
    });
    return wrapper;
}

/** The current interface language, sent so the server translates titles and captions. */
function _exportLanguage() {
    return typeof i18n?.getCurrentLanguage === 'function' ? i18n.getCurrentLanguage() : 'en';
}

/** `path` with the interface language added to its query. */
function exportUrl(path) {
    const separator = path.includes('?') ? '&' : '?';
    return `${path}${separator}lang=${encodeURIComponent(_exportLanguage())}`;
}

/**
 * Download a target-list export. `body` makes it a POST (SkyTonight posts the rows it lists).
 * A list with nothing exportable (404 "empty") is reported, not treated as a failure.
 */
async function downloadTargetExport(path, body = null) {
    try {
        const response = await fetch(resolveEndpoint(exportUrl(path)), {
            method: body ? 'POST' : 'GET',
            credentials: 'same-origin',
            headers: body ? { 'Content-Type': 'application/json' } : {},
            body: body ? JSON.stringify(body) : undefined,
        });
        if (response.status === 404) {
            showMessage('warning', i18n.t('exports.empty_targets'));
            return;
        }
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const blob = await response.blob();
        const disposition = response.headers.get('Content-Disposition') || '';
        const match = disposition.match(/filename[^;=\n]*=(['"]?)([^'";\n]+)\1/);
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = match ? match[2].trim() : 'export';
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(link.href);
    } catch (error) {
        console.error('Export download failed:', error);
        showMessage('error', i18n.t('exports.failed'));
    }
}

/** Save `content` as a file named `filename` (the paste dialog's Download button). */
function _exportSaveText(content, filename) {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([content], { type: 'text/plain;charset=utf-8' }));
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
}

/**
 * Fetch an acquisition export and show it in a dialog to copy (AstroBin CSV, caption).
 *
 * @param {string} path the export route, e.g. /api/astrodex/items/<id>/export/astrobin
 * @param {object} format the registry entry chosen in the menu
 * @param {string} targetName shown in the dialog title
 * @param {object} [options]
 * @param {HTMLElement} [options.container] show it there instead of a dialog (inside a
 *        dialog already open: Bootstrap modals cannot be stacked)
 */
async function openAcquisitionExport(path, format, targetName, options = {}) {
    let payload;
    try {
        payload = await fetchJSON(exportUrl(path));
    } catch (error) {
        if (error?.status === 404 && error?.data?.reason === 'empty') {
            showMessage('warning', i18n.t('exports.empty_acquisition'));
        } else {
            console.error('Acquisition export failed:', error);
            showMessage('error', i18n.t('exports.failed'));
        }
        return;
    }

    const body = document.createElement('div');
    const hint = document.createElement('p');
    hint.className = 'text-muted small mb-2';
    hint.textContent = i18n.t(`exports.format_${format.key}_howto`);
    body.appendChild(hint);

    const textarea = document.createElement('textarea');
    textarea.className = 'form-control export-paste-text';
    textarea.id = 'export-paste-text';
    textarea.readOnly = true;
    textarea.rows = format.key === 'caption' ? 3 : 8;
    textarea.value = payload.content || '';
    textarea.setAttribute('aria-label', i18n.t(`exports.format_${format.key}`));
    body.appendChild(textarea);

    const actions = document.createElement('div');
    actions.className = 'd-flex gap-2 justify-content-end mt-3';
    const copyButton = document.createElement('button');
    copyButton.type = 'button';
    copyButton.className = 'btn btn-primary btn-sm';
    DOMUtils.append(copyButton, DOMUtils.createIcon('bi bi-clipboard icon-inline'), i18n.t('common.actions.copy'));
    copyButton.addEventListener('click', async () => {
        const copied = await copyInputToClipboard(textarea);
        showMessage(copied ? 'success' : 'error', i18n.t(copied ? 'exports.copied' : 'exports.copy_failed'));
    });
    const downloadButton = document.createElement('button');
    downloadButton.type = 'button';
    downloadButton.className = 'btn btn-outline-primary btn-sm';
    DOMUtils.append(downloadButton, DOMUtils.createIcon('bi bi-download icon-inline'), i18n.t('common.actions.download'));
    downloadButton.addEventListener('click', () => _exportSaveText(textarea.value, payload.filename || 'export.txt'));
    DOMUtils.append(actions, downloadButton, copyButton);
    body.appendChild(actions);

    const title = i18n.t('exports.paste_title', { format: i18n.t(`exports.format_${format.key}`), target: targetName || '' });
    if (options.container) {
        DOMUtils.clear(options.container);
        const heading = document.createElement('h4');
        heading.className = 'h6 mt-2';
        heading.textContent = title;
        DOMUtils.append(options.container, heading, body);
        textarea.select();
        return;
    }
    createModal(title, body, 'lg');
    openModal('modal_lg_close', { onShown: () => textarea.select() });
}
