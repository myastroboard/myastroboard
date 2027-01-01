/**
 * My settings -> Profile -> "My public page": the page anybody can read without an account.
 *
 * Only its settings are here. The page itself has no script at all (templates/public_page.html).
 * It is closed until the member opens it. Its gallery then shows all their pictures, except those
 * they exclude: in the window opened from here, on a picture of the Astrodex, or when adding one.
 */

/* global DOMUtils, i18n, fetchJSON, appUrl, localizeApiError, showMessage, copyInputToClipboard,
   createModal, openModal, formatStringToDate, _pfSwitch */

const PUBLIC_PAGE_BLOCKS = ['gallery', 'stats', 'badges', 'equipment', 'conditions'];

const publicPageState = { data: null };

function _ppText(key, params) {
    return i18n.t(`public_page.${key}`, params);
}

function _ppElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
}

function _ppButton(className, icon, text) {
    const button = _ppElement('button', `btn ${className}`);
    button.type = 'button';
    DOMUtils.append(button, DOMUtils.createIcon(`bi ${icon} icon-inline`), ` ${text}`);
    return button;
}

/** A labelled field: the input under its label, the help under the input. */
function _ppField(input, id, label, help) {
    const field = _ppElement('div', 'mb-3');
    const labelElement = _ppElement('label', 'form-label', label);
    labelElement.setAttribute('for', id);
    input.id = id;
    field.append(labelElement, input);
    if (help) {
        const helpElement = _ppElement('div', 'form-text', help);
        helpElement.id = `${id}-help`;
        field.appendChild(helpElement);
    }
    return field;
}

/** Keep one picture off the page, or show it again; true once the server has done it. */
async function setPictureExcluded(itemId, pictureId, excluded) {
    try {
        const [item, picture] = [itemId, pictureId].map(encodeURIComponent);
        await fetchJSON(`/api/astrodex/items/${item}/pictures/${picture}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ public_excluded: excluded }),
        });
        return true;
    } catch (error) {
        console.error('Could not change whether a picture is on the public page:', error);
        showMessage('error', localizeApiError(error?.data || null, 'public_page.picker_error'));
        return false;
    }
}

/** A picture of the window below, with the box that keeps it off the page. */
function _ppPictureTile(picture, index, onChange) {
    const id = `public-picker-${index}`;
    const tile = _ppElement('label', 'public-picker-tile');
    tile.setAttribute('for', id);
    tile.classList.toggle('is-excluded', picture.excluded);
    const image = document.createElement('img');
    image.src = appUrl(`/api/astrodex/images/${encodeURIComponent(picture.filename)}?size=thumb`);
    image.alt = '';
    image.loading = 'lazy';
    const line = _ppElement('span', 'public-picker-line');
    const box = _ppElement('input', 'form-check-input');
    box.type = 'checkbox';
    box.id = id;
    box.checked = picture.excluded;
    box.addEventListener('change', async () => {
        // A disabled box loses the focus, and the window its Escape key with it
        const focused = document.activeElement === box;
        box.disabled = true;
        if (await setPictureExcluded(picture.item_id, picture.picture_id, box.checked)) {
            picture.excluded = box.checked;
            tile.classList.toggle('is-excluded', picture.excluded);
            onChange();
        } else {
            box.checked = picture.excluded;
        }
        box.disabled = false;
        if (focused) box.focus({ preventScroll: true });
    });
    line.append(box, _ppElement('span', null, picture.name));
    tile.append(image, line);
    if (picture.date) tile.appendChild(_ppElement('span', 'small text-muted', formatStringToDate(picture.date)));
    return tile;
}

/** All the pictures, and which ones are kept off the page. */
function _openExcludedPictures(pictures, onChange) {
    const content = document.createElement('div');
    content.appendChild(_ppElement('p', null, _ppText('picker_help')));
    if (pictures.length) {
        const only = _pfSwitch('public-picker-only', _ppText('picker_only'), null, false);
        only.wrapper.classList.add('mb-3');
        const none = _ppElement('p', 'text-muted', _ppText('picker_no_excluded'));
        const grid = _ppElement('div', 'public-picker');
        // Decided when the switch moves: a picture ticked by mistake stays there to be unticked
        const filter = () => {
            pictures.forEach((picture, index) => {
                grid.children[index].classList.toggle('d-none', only.input.checked && !picture.excluded);
            });
            none.classList.toggle('d-none', !only.input.checked || pictures.some((picture) => picture.excluded));
        };
        pictures.forEach((picture, index) => grid.appendChild(_ppPictureTile(picture, index, onChange)));
        only.input.addEventListener('change', filter);
        filter();
        content.append(only.wrapper, none, grid);
    } else {
        content.appendChild(_ppElement('p', 'text-muted', _ppText('picker_none')));
    }
    createModal(_ppText('picker_title'), content, 'lg');
    openModal('modal_lg_close');
}

/** Whether a block can be shown at all on this instance, and what to say when it cannot. */
function _ppBlockNotice(block, data) {
    if (block === 'gallery' && !data.gallery_allowed) return _ppText('gallery_private');
    return null;
}

function _ppWidgetCode(address) {
    const frame = document.createElement('iframe');
    frame.setAttribute('src', `${address}/sky`);
    frame.setAttribute('title', _ppText('tonight'));
    frame.setAttribute('width', '340');
    frame.setAttribute('height', '190');
    frame.setAttribute('loading', 'lazy');
    return new XMLSerializer().serializeToString(frame).replace(' xmlns="http://www.w3.org/1999/xhtml"', '');
}

/** A read-only text with its Copy button. */
function _ppCopyLine(id, label, help, value, copyLabel = _ppText('copy')) {
    const input = _ppElement('input', 'form-control');
    input.type = 'text';
    input.readOnly = true;
    input.value = value;
    const field = _ppField(input, id, label, help);
    const group = _ppElement('div', 'input-group');
    const copy = _ppButton('btn-outline-primary', 'bi-clipboard', copyLabel);
    copy.addEventListener('click', async () => {
        if (await copyInputToClipboard(input)) showMessage('success', _ppText('copied'));
    });
    input.replaceWith(group);
    group.append(input, copy);
    return field;
}

function renderPublicPageSettings(container, data) {
    DOMUtils.clear(container);
    const settings = data.settings;
    // Nothing to open here, and nothing left open: the section does not exist for this member
    if (!data.allowed && !settings.enabled) return;

    const panel = _ppElement('section', 'bg-features p-3 rounded mt-3');
    panel.setAttribute('aria-labelledby', 'public-page-title');
    const heading = _ppElement('h3', 'h5');
    heading.id = 'public-page-title';
    DOMUtils.append(heading, DOMUtils.createIcon('bi bi-globe2 text-info icon-inline'), ` ${_ppText('editor_title')}`);
    panel.append(heading, _ppElement('p', null, _ppText('editor_intro')));
    const promise = _ppElement('p', 'small text-muted');
    DOMUtils.append(promise, DOMUtils.createIcon('bi bi-shield-check icon-inline'), ` ${_ppText('editor_never')}`);
    panel.appendChild(promise);
    if (!data.allowed) panel.appendChild(_ppElement('div', 'alert alert-warning', _ppText('turned_off')));

    const open = _pfSwitch('public-page-open', _ppText('open'), _ppText('open_help'), settings.enabled);
    panel.appendChild(open.wrapper);

    // ── Address and texts ──────────────────────────────────────────────────
    const slug = _ppElement('input', 'form-control');
    slug.type = 'text';
    slug.maxLength = data.limits.slug;
    slug.value = settings.slug;
    slug.autocomplete = 'off';
    slug.spellcheck = false;
    slug.setAttribute('autocapitalize', 'none');
    const slugField = _ppField(slug, 'public-page-slug', _ppText('address'), _ppText('address_help'));
    const slugGroup = _ppElement('div', 'input-group');
    slug.replaceWith(slugGroup);
    slugGroup.append(_ppElement('span', 'input-group-text public-page-prefix', data.base_url || '/u/'), slug);
    panel.appendChild(slugField);
    if (data.address_notice) {
        panel.appendChild(_ppElement('div', 'alert alert-warning', _ppText(`notice_${data.address_notice}`)));
    }

    const title = _ppElement('input', 'form-control');
    title.type = 'text';
    title.maxLength = data.limits.title;
    title.value = settings.title;
    panel.appendChild(_ppField(title, 'public-page-heading', _ppText('title_label'), _ppText('title_help')));
    const about = _ppElement('textarea', 'form-control');
    about.rows = 3;
    about.maxLength = data.limits.about;
    about.value = settings.about;
    panel.appendChild(_ppField(about, 'public-page-about', _ppText('about_label'), _ppText('about_help')));

    // ── Blocks ─────────────────────────────────────────────────────────────
    const blocks = _ppElement('fieldset', 'profile-blocks mb-3');
    blocks.appendChild(_ppElement('legend', 'form-label profile-blocks-legend', _ppText('blocks_legend')));
    const blockInputs = {};
    PUBLIC_PAGE_BLOCKS.forEach((block) => {
        const notice = _ppBlockNotice(block, data);
        const help = notice || _ppText(`block_${block}_help`);
        const entry = _pfSwitch(`public-page-${block}`, _ppText(`block_${block}`), help, settings[`show_${block}`]);
        entry.input.disabled = Boolean(notice);
        blockInputs[block] = entry.input;
        blocks.appendChild(entry.wrapper);
    });
    panel.appendChild(blocks);

    // Offered while the page is still closed too: what it will show is decided before it opens
    const choose = _ppButton('btn-outline-primary btn-sm mt-2', 'bi-eye-slash', _ppText('picker_title'));
    const count = _ppElement('div', 'small text-muted mt-1');
    const shownPictures = () => data.pictures.filter((picture) => !picture.excluded).length;
    const showCount = () => {
        const shown = shownPictures();
        count.textContent = _ppText('gallery_count', { shown, excluded: data.pictures.length - shown });
    };
    showCount();
    choose.disabled = !data.gallery_allowed || !data.allowed;
    choose.addEventListener('click', () => _openExcludedPictures(data.pictures, showCount));
    blockInputs.gallery.parentElement.append(choose, count);

    const site = _ppElement('select', 'form-select');
    data.locations.forEach((location) => {
        const option = _ppElement('option', null, location.name);
        option.value = location.id;
        option.selected = location.id === settings.location_id;
        site.appendChild(option);
    });
    const siteField = _ppField(site, 'public-page-location', _ppText('conditions_location'));
    siteField.classList.add('mt-2');
    blockInputs.conditions.parentElement.appendChild(siteField);
    const syncSite = () => siteField.classList.toggle('d-none', !blockInputs.conditions.checked);
    blockInputs.conditions.addEventListener('change', syncSite);
    syncSite();

    const indexable = _pfSwitch(
        'public-page-indexable',
        _ppText('indexable'),
        _ppText(data.indexing_allowed ? 'indexable_help' : 'indexable_unavailable'),
        settings.indexable
    );
    indexable.input.disabled = !data.indexing_allowed;
    panel.appendChild(indexable.wrapper);

    // ── What to do with an open page ───────────────────────────────────────
    const address = data.base_url && settings.slug ? `${data.base_url}${settings.slug}` : null;
    if (data.allowed && settings.enabled && address) {
        panel.appendChild(_ppCopyLine('public-page-link', _ppText('address'), null, address));
        if (settings.show_conditions && settings.location_id) {
            panel.appendChild(
                _ppCopyLine(
                    'public-page-widget',
                    _ppText('widget_title'),
                    _ppText('widget_help'),
                    _ppWidgetCode(address),
                    _ppText('copy_code')
                )
            );
        }
    }

    const actions = _ppElement('div', 'button-group mt-2 profile-actions');
    const save = _ppButton('btn-primary', 'bi-save', _ppText('save'));
    actions.appendChild(save);
    if (data.allowed && settings.enabled) {
        const view = _ppElement('a', 'btn btn-outline-info');
        view.href = appUrl(`/u/${settings.slug}`);
        view.target = '_blank';
        view.rel = 'noopener';
        DOMUtils.append(view, DOMUtils.createIcon('bi bi-box-arrow-up-right icon-inline'), ` ${_ppText('view')}`);
        actions.appendChild(view);
    }
    panel.appendChild(actions);

    save.addEventListener('click', async () => {
        const showsPictures = open.input.checked && blockInputs.gallery.checked && !blockInputs.gallery.disabled;
        const showedPictures = settings.enabled && settings.show_gallery;
        if (showsPictures && !showedPictures && !confirm(_ppText('confirm_open', { count: shownPictures() }))) return;
        save.disabled = true;
        const body = {
            enabled: open.input.checked,
            slug: slug.value.trim().toLowerCase(),
            title: title.value,
            about: about.value,
            indexable: indexable.input.checked,
            location_id: blockInputs.conditions.checked ? site.value : '',
        };
        PUBLIC_PAGE_BLOCKS.forEach((block) => {
            if (!blockInputs[block].disabled) body[`show_${block}`] = blockInputs[block].checked;
        });
        try {
            const fresh = await fetchJSON('/api/profile/public-page', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            publicPageState.data = fresh;
            renderPublicPageSettings(container, fresh);
            showMessage('success', _ppText('saved'));
        } catch (error) {
            console.error('Could not save the public page:', error);
            showMessage('error', localizeApiError(error?.data || null, 'public_page.error_save'));
            save.disabled = false;
        }
    });

    container.appendChild(panel);
}

/** Load the settings into the Profile page; nothing is shown to an account that cannot have a page. */
async function loadPublicPageSettings() {
    const container = document.getElementById('public-page-editor');
    if (!container) return;
    try {
        publicPageState.data = await fetchJSON('/api/profile/public-page');
        renderPublicPageSettings(container, publicPageState.data);
    } catch (error) {
        DOMUtils.clear(container);
        // A read-only account has no page
        if (error?.status === 403) return;
        console.error('Could not load the public page settings:', error);
        container.appendChild(_ppElement('div', 'alert alert-danger mt-3', _ppText('error_load')));
    }
}

window.addEventListener('i18nLanguageChanged', () => {
    const container = document.getElementById('public-page-editor');
    if (container && publicPageState.data) renderPublicPageSettings(container, publicPageState.data);
});

window.loadPublicPageSettings = loadPublicPageSettings;
window.setPictureExcluded = setPictureExcluded;
