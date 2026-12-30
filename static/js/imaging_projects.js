/**
 * Imaging projects (v1.10) - the Projects sub-tab of the Astrodex main tab.
 *
 * A project is a commitment on one target: an integration goal, optionally one goal per
 * filter, followed night after night. Its progress is never stored: the API recomputes it
 * from the Observation Log entries linked to the project, so editing a log entry is
 * reflected at once.
 *
 * Also exports openImagingProjectForm() (the wishlist's "Make it a project" button) and
 * renderTonightImagingProjects() (the block at the top of Plan My Night).
 *
 * DOM is built with explicit element APIs and textContent only.
 */

const IMAGING_PROJECTS_API = appUrl('/api/imaging-projects');
const IMAGING_PROJECT_STATUSES = ['planning', 'active', 'paused', 'done', 'abandoned'];
// Status filter of the list -> statuses shown
const IMAGING_PROJECT_VIEWS = {
    open: ['planning', 'active', 'paused'],
    done: ['done'],
    abandoned: ['abandoned'],
    all: IMAGING_PROJECT_STATUSES,
};

const imagingProjectsState = {
    projects: [],
    night: null,
    locationName: '',
    view: 'open',
    canEdit: false,
    combinations: [],
    filters: [],
};

/**
 * Translate, falling back to the supplied English text when the key is missing.
 * @param {string} key
 * @param {string} fallback
 * @param {Object} [params]
 * @returns {string}
 */
function _ipT(key, fallback, params) {
    if (typeof i18n === 'undefined' || typeof i18n.t !== 'function') return fallback;
    const translated = i18n.t(key, params);
    return translated && translated !== key ? translated : fallback;
}

/** Minutes as "5h20" / "40 min". */
function _ipDuration(minutes) {
    const value = Math.max(0, Math.round(Number(minutes) || 0));
    const hours = Math.floor(value / 60);
    const rest = value % 60;
    if (hours <= 0) return _ipT('imaging_projects.minutes_short', `${rest} min`, { minutes: rest });
    return `${hours}h${String(rest).padStart(2, '0')}`;
}

/** Decimal hours as "6h50". */
function _ipHours(hours) {
    return _ipDuration((Number(hours) || 0) * 60);
}

/** A YYYY-MM-DD date in the user's language, read as a calendar date (no timezone shift). */
function _ipDate(isoDate) {
    if (!isoDate) return '';
    const date = new Date(`${String(isoDate).slice(0, 10)}T12:00:00Z`);
    if (Number.isNaN(date.getTime())) return String(isoDate);
    const locale = (typeof i18n !== 'undefined' && i18n.currentLanguage) || 'en';
    return new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(date);
}

function _ipStatusLabel(status) {
    const fallback = { planning: 'Preparing', active: 'In progress', paused: 'Paused', done: 'Done', abandoned: 'Abandoned' };
    return _ipT(`imaging_projects.status_${status}`, fallback[status] || status);
}

function _ipIconButton(iconClass, title, className = 'btn btn-sm btn-outline-secondary') {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = className;
    button.title = title;
    button.setAttribute('aria-label', title);
    button.appendChild(DOMUtils.createIcon(iconClass));
    return button;
}

/** A Bootstrap progress bar; the width is the documented per-instance dynamic value. */
function _ipProgressBar(percent, extraClass = '') {
    const value = Math.max(0, Math.min(100, Number(percent) || 0));
    const progress = document.createElement('div');
    progress.className = `progress imaging-project-progress ${extraClass}`.trim();
    progress.setAttribute('role', 'progressbar');
    progress.setAttribute('aria-valuemin', '0');
    progress.setAttribute('aria-valuemax', '100');
    progress.setAttribute('aria-valuenow', String(Math.round(value)));
    const bar = document.createElement('div');
    bar.className = value >= 100 ? 'progress-bar bg-success' : 'progress-bar';
    bar.style.width = `${value}%`;
    progress.appendChild(bar);
    return progress;
}

function _ipErrorText(code) {
    const known = {
        invalid_goal: 'Give an integration goal, or at least one filter goal.',
        missing_name: 'A target name is required.',
        too_many_projects: 'You have reached the maximum number of projects.',
        unknown_combination: 'This equipment combination is not available.',
    };
    if (known[code]) return _ipT(`imaging_projects.error_${code}`, known[code]);
    return _ipT('imaging_projects.save_error', 'Could not save the project.');
}

/** fetchJSON throws on an HTTP error; read the API's error key from it when there is one. */
function _ipApiErrorCode(error) {
    return error?.data?.error || error?.body?.error || error?.payload?.error || '';
}

// ============================================
// Reference data (equipment)
// ============================================

async function _ipLoadEquipment() {
    try {
        const [combos, filters] = await Promise.all([
            fetchJSON('/api/equipment/combinations'),
            fetchJSON('/api/equipment/filters'),
        ]);
        imagingProjectsState.combinations = [...(combos?.data || []), ...(combos?.shared_from_others || [])];
        imagingProjectsState.filters = [...(filters?.data || []), ...(filters?.shared_from_others || [])];
    } catch (error) {
        console.warn('Imaging projects: equipment unavailable', error);
        imagingProjectsState.combinations = [];
        imagingProjectsState.filters = [];
    }
}

// ============================================
// Project card
// ============================================

function _ipOutlookLines(project) {
    const lines = [];
    const outlook = project.outlook || {};
    if (project.moving) {
        lines.push({ text: _ipT('imaging_projects.moving', 'Moves across the sky - no fixed window'), muted: true });
        return lines;
    }
    if (project.ra_deg == null || project.dec_deg == null || !project.outlook) return lines;

    if ((outlook.tonight_hours || 0) > 0) {
        lines.push({
            text: _ipT('imaging_projects.tonight_hours', 'Up {hours} tonight', { hours: _ipHours(outlook.tonight_hours) }),
            good: true,
        });
    } else if (outlook.next_window) {
        lines.push({
            text: _ipT('imaging_projects.next_window', 'Next window: {date}', { date: _ipDate(outlook.next_window) }),
        });
    } else {
        lines.push({
            text: _ipT('imaging_projects.no_window', 'Not up in the next {weeks} weeks', { weeks: outlook.outlook_weeks || 26 }),
            muted: true,
        });
    }
    if (outlook.season_end) {
        lines.push({
            text: _ipT('imaging_projects.season_end', 'Season ends in about {weeks} weeks ({date})', {
                weeks: outlook.weeks_left ?? 0,
                date: _ipDate(outlook.season_end),
            }),
            warning: (outlook.weeks_left ?? 99) <= 4,
        });
    } else if (outlook.next_window) {
        lines.push({
            text: _ipT('imaging_projects.season_long', 'Up for more than {weeks} weeks', { weeks: outlook.outlook_weeks || 26 }),
            muted: true,
        });
    }
    return lines;
}

function _ipFilterRows(progress) {
    const wrapper = document.createElement('div');
    wrapper.className = 'imaging-project-filters';
    (progress.filters || []).forEach(row => {
        const line = document.createElement('div');
        line.className = 'imaging-project-filter-row';
        const name = document.createElement('span');
        name.className = 'imaging-project-filter-name';
        name.textContent = row.filter || '';
        const figures = document.createElement('span');
        figures.className = 'imaging-project-filter-figures';
        figures.textContent = row.goal_minutes
            ? `${_ipDuration(row.done_minutes)} / ${_ipDuration(row.goal_minutes)}`
            : _ipDuration(row.done_minutes);
        line.appendChild(name);
        line.appendChild(row.goal_minutes ? _ipProgressBar(row.percent, 'imaging-project-progress-sm') : document.createElement('span'));
        line.appendChild(figures);
        wrapper.appendChild(line);
    });
    if ((progress.unfiltered_minutes || 0) > 0 && (progress.filters || []).length) {
        const note = document.createElement('div');
        note.className = 'small text-muted';
        note.textContent = _ipT('imaging_projects.unfiltered', 'Without a filter breakdown: {value}', {
            value: _ipDuration(progress.unfiltered_minutes),
        });
        wrapper.appendChild(note);
    }
    return wrapper;
}

function _ipStatusSelect(project) {
    const select = document.createElement('select');
    select.className = 'form-select form-select-sm w-auto';
    select.setAttribute('aria-label', _ipT('imaging_projects.status_label', 'Status'));
    IMAGING_PROJECT_STATUSES.forEach(status => {
        const option = document.createElement('option');
        option.value = status;
        option.textContent = _ipStatusLabel(status);
        if (status === project.status) option.selected = true;
        select.appendChild(option);
    });
    select.addEventListener('change', async () => {
        select.disabled = true;
        try {
            await fetchJSON(`${IMAGING_PROJECTS_API}/${encodeURIComponent(project.id)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ status: select.value }),
            });
            await loadImagingProjects();
        } catch (error) {
            console.error('Error updating project status:', error);
            select.value = project.status;
            select.disabled = false;
            showMessage('error', _ipT('imaging_projects.save_error', 'Could not save the project.'));
        }
    });
    return select;
}

async function _ipShowNights(project, container, button) {
    if (!container.classList.contains('d-none')) {
        container.classList.add('d-none');
        button.setAttribute('aria-expanded', 'false');
        return;
    }
    button.setAttribute('aria-expanded', 'true');
    container.classList.remove('d-none');
    DOMUtils.setLoading(container, _ipT('common.loading', 'Loading...'));
    try {
        const detail = await fetchJSON(`${IMAGING_PROJECTS_API}/${encodeURIComponent(project.id)}`);
        DOMUtils.clear(container);
        const entries = detail?.entries || [];
        if (!entries.length) {
            container.textContent = _ipT('imaging_projects.no_entries', 'Nothing logged for this project yet.');
            return;
        }
        const list = document.createElement('ul');
        list.className = 'list-unstyled small mb-0';
        entries.forEach(row => {
            const item = document.createElement('li');
            const parts = [_ipDate(row.date), _ipDuration(row.integration_minutes)];
            if ((row.filters || []).length) parts.push(row.filters.join(', '));
            if (row.combination_name) parts.push(row.combination_name);
            item.textContent = parts.filter(Boolean).join(' - ');
            list.appendChild(item);
        });
        container.appendChild(list);
    } catch (error) {
        console.error('Error loading project nights:', error);
        container.textContent = _ipT('imaging_projects.load_error', 'Could not load your projects.');
    }
}

/** A done project: attach its final picture to Astrodex through the log's own flow. */
async function _ipAddFinalPhoto(project) {
    try {
        const detail = await fetchJSON(`${IMAGING_PROJECTS_API}/${encodeURIComponent(project.id)}`);
        const entries = detail?.entries || [];
        const last = entries[entries.length - 1];
        if (!last || typeof showObservationAttachPictureModal !== 'function') {
            showMessage('info', _ipT('imaging_projects.final_photo_no_entry', 'Log a night for this project first: the picture is attached through its last log entry.'));
            return;
        }
        showObservationAttachPictureModal(last.session_id, last.entry_id);
    } catch (error) {
        console.error('Error preparing the final photo:', error);
        showMessage('error', _ipT('imaging_projects.load_error', 'Could not load your projects.'));
    }
}

async function _ipDelete(project, button) {
    if (!confirm(_ipT('imaging_projects.confirm_delete', 'Delete this project? Its log entries stay in your log.'))) return;
    button.disabled = true;
    try {
        await fetchJSON(`${IMAGING_PROJECTS_API}/${encodeURIComponent(project.id)}`, { method: 'DELETE' });
        await loadImagingProjects();
    } catch (error) {
        console.error('Error deleting project:', error);
        button.disabled = false;
        showMessage('error', _ipT('imaging_projects.delete_error', 'Could not delete the project.'));
    }
}

function _ipBuildCard(project) {
    const progress = project.progress || {};
    const card = document.createElement('div');
    card.className = `card imaging-project-card imaging-project-status-${project.status}`;

    const top = document.createElement('div');
    top.className = 'd-flex flex-wrap align-items-center gap-2';
    const name = document.createElement('span');
    name.className = 'imaging-project-name';
    name.textContent = project.name || '';
    top.appendChild(name);

    const status = document.createElement('span');
    status.className = `badge imaging-project-badge-${project.status}`;
    status.textContent = _ipStatusLabel(project.status);
    top.appendChild(status);

    if (project.combination_name) {
        const combo = document.createElement('span');
        combo.className = 'badge bg-info text-dark';
        DOMUtils.append(combo, DOMUtils.createIcon('bi bi-camera icon-inline'), project.combination_name);
        top.appendChild(combo);
    }
    if (project.framing) {
        const framed = document.createElement('span');
        framed.className = 'badge bg-light text-dark border';
        DOMUtils.append(framed, DOMUtils.createIcon('bi bi-pin-angle icon-inline'), _ipT('imaging_projects.framing_saved_badge', 'Framing saved'));
        top.appendChild(framed);
    }

    const spacer = document.createElement('span');
    spacer.className = 'flex-grow-1';
    top.appendChild(spacer);

    if (imagingProjectsState.canEdit) top.appendChild(_ipStatusSelect(project));

    const placed = project.ra_deg != null && project.dec_deg != null && !project.moving;
    if (placed && typeof openFraming === 'function') {
        const framingBtn = _ipIconButton('bi bi-aspect-ratio', _ipT('imaging_projects.framing_open', 'Framing'), 'btn btn-sm btn-outline-info');
        framingBtn.addEventListener('click', () => openFraming(project.name, {
            project: imagingProjectsState.canEdit ? project : null,
            combinationId: project.combination_id || undefined,
            onFramingSaved: () => loadImagingProjects(),
        }));
        top.appendChild(framingBtn);
    }
    if (placed && typeof openVisibilityCalendar === 'function') {
        const calendarBtn = _ipIconButton('bi bi-calendar3', _ipT('wishlist.open_calendar', 'Visibility calendar'), 'btn btn-sm btn-outline-info');
        calendarBtn.addEventListener('click', () => openVisibilityCalendar(project.name));
        top.appendChild(calendarBtn);
    }
    if (imagingProjectsState.canEdit) {
        const editBtn = _ipIconButton('bi bi-pencil', _ipT('imaging_projects.edit', 'Edit'));
        editBtn.addEventListener('click', () => openImagingProjectForm(null, project));
        top.appendChild(editBtn);
        const deleteBtn = _ipIconButton('bi bi-trash', _ipT('imaging_projects.delete', 'Delete'), 'btn btn-sm btn-outline-danger');
        deleteBtn.addEventListener('click', () => _ipDelete(project, deleteBtn));
        top.appendChild(deleteBtn);
    }
    card.appendChild(top);

    // Overall progress
    const total = document.createElement('div');
    total.className = 'imaging-project-total mt-2';
    const totalLabel = document.createElement('div');
    totalLabel.className = 'small mb-1';
    totalLabel.textContent = _ipT('imaging_projects.progress_total', '{done} of {goal} ({percent}%)', {
        done: _ipDuration(progress.done_minutes),
        goal: _ipDuration(progress.goal_minutes),
        percent: Math.round(progress.percent || 0),
    });
    total.appendChild(totalLabel);
    total.appendChild(_ipProgressBar(progress.percent));
    card.appendChild(total);

    if ((progress.filters || []).length) card.appendChild(_ipFilterRows(progress));

    const meta = document.createElement('div');
    meta.className = 'imaging-project-meta d-flex flex-wrap align-items-center gap-3 mt-2';
    const logged = document.createElement('span');
    logged.textContent = progress.night_count
        ? _ipT('imaging_projects.nights', '{count} nights, last on {date}', {
            count: progress.night_count,
            date: _ipDate(progress.last_night),
        })
        : _ipT('imaging_projects.no_entries', 'Nothing logged for this project yet.');
    meta.appendChild(logged);
    _ipOutlookLines(project).forEach(line => {
        const span = document.createElement('span');
        if (line.good) span.className = 'text-success';
        else if (line.warning) span.className = 'text-warning-emphasis fw-semibold';
        else if (line.muted) span.className = 'text-muted';
        span.textContent = line.text;
        meta.appendChild(span);
    });
    card.appendChild(meta);

    if (project.notes) {
        const notes = document.createElement('div');
        notes.className = 'imaging-project-meta mt-1';
        notes.textContent = project.notes;
        card.appendChild(notes);
    }

    const actions = document.createElement('div');
    actions.className = 'd-flex flex-wrap gap-2 mt-2';
    const nights = document.createElement('div');
    nights.className = 'imaging-project-nights d-none mt-2';
    if (progress.entry_count) {
        const nightsBtn = document.createElement('button');
        nightsBtn.type = 'button';
        nightsBtn.className = 'btn btn-sm btn-outline-secondary';
        nightsBtn.setAttribute('aria-expanded', 'false');
        DOMUtils.append(nightsBtn, DOMUtils.createIcon('bi bi-list-ul icon-inline'), ` ${_ipT('imaging_projects.show_nights', 'Logged nights')}`);
        nightsBtn.addEventListener('click', () => _ipShowNights(project, nights, nightsBtn));
        actions.appendChild(nightsBtn);
    }
    if (project.status === 'done' && imagingProjectsState.canEdit && progress.entry_count) {
        const photoBtn = document.createElement('button');
        photoBtn.type = 'button';
        photoBtn.className = 'btn btn-sm btn-success';
        DOMUtils.append(photoBtn, DOMUtils.createIcon('bi bi-image icon-inline'), ` ${_ipT('imaging_projects.add_final_photo', 'Add the final picture to Astrodex')}`);
        photoBtn.addEventListener('click', () => _ipAddFinalPhoto(project));
        actions.appendChild(photoBtn);
    }
    if (actions.childNodes.length) card.appendChild(actions);
    card.appendChild(nights);
    return card;
}

// ============================================
// List
// ============================================

function _ipRenderHeader(container) {
    const header = document.createElement('div');
    header.className = 'd-flex flex-wrap align-items-center gap-2 mb-3';

    if (imagingProjectsState.canEdit) {
        const newBtn = document.createElement('button');
        newBtn.type = 'button';
        newBtn.className = 'btn btn-sm btn-primary';
        newBtn.id = 'imaging-project-new';
        DOMUtils.append(newBtn, DOMUtils.createIcon('bi bi-plus-lg icon-inline'), ` ${_ipT('imaging_projects.new', 'New project')}`);
        newBtn.addEventListener('click', () => openImagingProjectForm());
        header.appendChild(newBtn);
    }

    const viewSelect = document.createElement('select');
    viewSelect.className = 'form-select form-select-sm w-auto';
    viewSelect.id = 'imaging-project-view';
    viewSelect.setAttribute('aria-label', _ipT('imaging_projects.status_label', 'Status'));
    [
        ['open', _ipT('imaging_projects.view_open', 'Open projects')],
        ['done', _ipT('imaging_projects.status_done', 'Done')],
        ['abandoned', _ipT('imaging_projects.status_abandoned', 'Abandoned')],
        ['all', _ipT('imaging_projects.view_all', 'All projects')],
    ].forEach(([value, label]) => {
        const option = document.createElement('option');
        option.value = value;
        option.textContent = label;
        if (value === imagingProjectsState.view) option.selected = true;
        viewSelect.appendChild(option);
    });
    viewSelect.addEventListener('change', () => {
        imagingProjectsState.view = viewSelect.value;
        _ipRenderList();
    });
    header.appendChild(viewSelect);
    container.appendChild(header);
}

function _ipRenderList() {
    const list = document.getElementById('imaging-projects-list');
    if (!list) return;
    DOMUtils.clear(list);
    const shown = imagingProjectsState.projects.filter(project =>
        (IMAGING_PROJECT_VIEWS[imagingProjectsState.view] || IMAGING_PROJECT_STATUSES).includes(project.status)
    );
    if (!shown.length) {
        const empty = document.createElement('div');
        empty.className = 'text-muted small';
        empty.textContent = _ipT('imaging_projects.view_empty', 'No project here.');
        list.appendChild(empty);
        return;
    }
    // Most advanced first among the projects in progress, then by name
    const order = { active: 0, planning: 1, paused: 2, done: 3, abandoned: 4 };
    shown
        .slice()
        .sort((a, b) => (order[a.status] ?? 5) - (order[b.status] ?? 5)
            || String(a.name || '').localeCompare(String(b.name || '')))
        .forEach(project => list.appendChild(_ipBuildCard(project)));
}

function _ipRenderEmpty(container) {
    const wrapper = document.createElement('div');
    wrapper.className = 'session-analytics-empty';
    const icon = document.createElement('i');
    icon.className = 'bi bi-flag session-analytics-empty-icon';
    icon.setAttribute('aria-hidden', 'true');
    const text = document.createElement('div');
    text.textContent = _ipT(
        'imaging_projects.empty',
        'No project yet. Start one here, or from an object of your wishlist.'
    );
    wrapper.appendChild(icon);
    wrapper.appendChild(text);
    container.appendChild(wrapper);
}

/**
 * Load and render the Projects sub-tab.
 * @returns {Promise<void>}
 */
async function loadImagingProjects() {
    const container = document.getElementById('imaging-projects-display');
    if (!container) return;
    DOMUtils.setLoading(container, _ipT('common.loading', 'Loading...'));

    const role = typeof currentUser !== 'undefined' && currentUser ? currentUser.role : 'user';
    imagingProjectsState.canEdit = role === 'user' || role === 'admin';

    let payload = null;
    try {
        payload = await fetchJSON(IMAGING_PROJECTS_API);
    } catch (error) {
        console.error('Error loading imaging projects:', error);
    }
    DOMUtils.clear(container);
    if (!payload) {
        const failed = document.createElement('div');
        failed.className = 'alert alert-warning';
        failed.textContent = _ipT('imaging_projects.load_error', 'Could not load your projects.');
        container.appendChild(failed);
        return;
    }

    imagingProjectsState.projects = Array.isArray(payload.projects) ? payload.projects : [];
    imagingProjectsState.night = payload.night || null;
    imagingProjectsState.locationName = payload.location_name || '';

    if (!imagingProjectsState.projects.length) {
        if (imagingProjectsState.canEdit) _ipRenderHeader(container);
        _ipRenderEmpty(container);
        return;
    }
    _ipRenderHeader(container);
    const list = document.createElement('div');
    list.id = 'imaging-projects-list';
    container.appendChild(list);
    _ipRenderList();

    if (imagingProjectsState.locationName) {
        const note = document.createElement('div');
        note.className = 'text-muted small mt-2';
        note.textContent = _ipT('imaging_projects.outlook_note', 'Visibility is computed for {location}.', {
            location: imagingProjectsState.locationName,
        });
        container.appendChild(note);
    }
}

// ============================================
// Form (create and edit)
// ============================================

function _ipField(colClass, labelText, control) {
    const col = document.createElement('div');
    col.className = colClass;
    const label = document.createElement('label');
    label.className = 'form-label';
    label.htmlFor = control.id;
    label.textContent = labelText;
    col.appendChild(label);
    col.appendChild(control);
    return col;
}

function _ipFilterGoalRow(row, datalistId) {
    const line = document.createElement('div');
    line.className = 'input-group input-group-sm mb-2 imaging-project-goal-row';
    const name = document.createElement('input');
    name.type = 'text';
    name.className = 'form-control imaging-project-goal-filter';
    name.maxLength = 64;
    name.placeholder = _ipT('imaging_projects.filter_name', 'Filter (Ha, OIII, L...)');
    name.setAttribute('aria-label', name.placeholder);
    name.setAttribute('list', datalistId);
    name.value = row?.filter || '';
    const hours = document.createElement('input');
    hours.type = 'number';
    hours.className = 'form-control imaging-project-goal-hours';
    hours.min = '0';
    hours.step = 'any';
    hours.placeholder = _ipT('imaging_projects.filter_hours', 'Hours');
    hours.setAttribute('aria-label', hours.placeholder);
    if (row?.goal_minutes) hours.value = String(Math.round((row.goal_minutes / 60) * 100) / 100);
    const remove = _ipIconButton('bi bi-x-lg', _ipT('imaging_projects.remove_filter', 'Remove this filter'), 'btn btn-outline-danger');
    remove.addEventListener('click', () => line.remove());
    DOMUtils.append(line, name, hours, remove);
    return line;
}

function _ipReadFilterGoals(form) {
    const goals = [];
    form.querySelectorAll('.imaging-project-goal-row').forEach(line => {
        const name = line.querySelector('.imaging-project-goal-filter')?.value.trim() || '';
        const hours = Number(line.querySelector('.imaging-project-goal-hours')?.value);
        if (!name || !Number.isFinite(hours) || hours <= 0) return;
        const match = imagingProjectsState.filters.find(item => String(item.name || '').trim().toLowerCase() === name.toLowerCase());
        goals.push({ filter: name, filter_id: match?.id || null, goal_minutes: Math.round(hours * 60 * 10) / 10 });
    });
    return goals;
}

/**
 * Open the project form: a new project (optionally prefilled from a wishlist item or a
 * catalogue object), or an existing one to edit.
 * @param {Object} [prefill] - target identity: name, catalogue, type, constellation,
 *   catalogue_group_id, catalogue_aliases, wishlist_item_id
 * @param {Object} [project] - the project to edit
 */
async function openImagingProjectForm(prefill = null, project = null) {
    await _ipLoadEquipment();
    const editing = Boolean(project);
    const source = project || prefill || {};

    const form = document.createElement('form');
    form.className = 'form row g-3';
    form.id = 'imaging-project-form';

    const nameInput = document.createElement('input');
    nameInput.type = 'text';
    nameInput.className = 'form-control';
    nameInput.id = 'imaging-project-name';
    nameInput.required = true;
    nameInput.maxLength = 200;
    nameInput.autocomplete = 'off';
    nameInput.placeholder = _ipT('imaging_projects.field_target_placeholder', 'M 42, NGC 7000...');
    nameInput.value = source.name || '';
    // The target is frozen once the project exists: its progress follows that target.
    if (editing) nameInput.readOnly = true;
    form.appendChild(_ipField('col-md-6', `${_ipT('imaging_projects.field_target', 'Target')} *`, nameInput));

    const comboSelect = document.createElement('select');
    comboSelect.className = 'form-select';
    comboSelect.id = 'imaging-project-combination';
    const noneOption = document.createElement('option');
    noneOption.value = '';
    noneOption.textContent = _ipT('imaging_projects.combination_none', 'No combination');
    comboSelect.appendChild(noneOption);
    imagingProjectsState.combinations.forEach(combo => {
        const option = document.createElement('option');
        option.value = combo.id;
        option.textContent = combo.name || '';
        if (combo.id === source.combination_id) option.selected = true;
        comboSelect.appendChild(option);
    });
    form.appendChild(_ipField('col-md-6', _ipT('imaging_projects.field_combination', 'Equipment'), comboSelect));

    const goalInput = document.createElement('input');
    goalInput.type = 'number';
    goalInput.className = 'form-control';
    goalInput.id = 'imaging-project-goal';
    goalInput.min = '0';
    goalInput.step = 'any';
    if (source.goal_minutes) goalInput.value = String(Math.round((source.goal_minutes / 60) * 100) / 100);
    const goalField = _ipField('col-md-6', _ipT('imaging_projects.field_goal_hours', 'Integration goal (hours)'), goalInput);
    const goalHint = document.createElement('div');
    goalHint.className = 'form-text';
    goalHint.textContent = _ipT('imaging_projects.goal_hint', 'Left empty, the sum of the filter goals.');
    goalField.appendChild(goalHint);
    form.appendChild(goalField);

    // Per-filter goals
    const goalsCol = document.createElement('div');
    goalsCol.className = 'col-12';
    const goalsLabel = document.createElement('div');
    goalsLabel.className = 'form-label';
    goalsLabel.textContent = _ipT('imaging_projects.filter_goals', 'Goals per filter (optional)');
    goalsCol.appendChild(goalsLabel);
    const datalist = document.createElement('datalist');
    datalist.id = 'imaging-project-filter-names';
    imagingProjectsState.filters.forEach(item => {
        const option = document.createElement('option');
        option.value = item.name || '';
        datalist.appendChild(option);
    });
    goalsCol.appendChild(datalist);
    const goalsList = document.createElement('div');
    goalsList.id = 'imaging-project-goals';
    (source.filter_goals || []).forEach(row => goalsList.appendChild(_ipFilterGoalRow(row, datalist.id)));
    goalsCol.appendChild(goalsList);
    const addGoalBtn = document.createElement('button');
    addGoalBtn.type = 'button';
    addGoalBtn.className = 'btn btn-sm btn-outline-secondary';
    addGoalBtn.id = 'imaging-project-add-goal';
    DOMUtils.append(addGoalBtn, DOMUtils.createIcon('bi bi-plus-lg icon-inline'), ` ${_ipT('imaging_projects.add_filter', 'Add a filter')}`);
    addGoalBtn.addEventListener('click', () => goalsList.appendChild(_ipFilterGoalRow(null, datalist.id)));
    goalsCol.appendChild(addGoalBtn);
    form.appendChild(goalsCol);

    const notes = document.createElement('textarea');
    notes.className = 'form-control';
    notes.id = 'imaging-project-notes';
    notes.rows = 2;
    notes.maxLength = 2000;
    notes.value = editing ? (project.notes || '') : '';
    form.appendChild(_ipField('col-12', _ipT('imaging_projects.field_notes', 'Notes'), notes));

    if (!editing) {
        const checkCol = document.createElement('div');
        checkCol.className = 'col-12';
        const check = document.createElement('div');
        check.className = 'form-check';
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.className = 'form-check-input';
        input.id = 'imaging-project-link-existing';
        input.checked = true;
        const label = document.createElement('label');
        label.className = 'form-check-label';
        label.htmlFor = input.id;
        label.textContent = _ipT('imaging_projects.link_existing', 'Count my log entries already on this target');
        DOMUtils.append(check, input, label);
        checkCol.appendChild(check);
        form.appendChild(checkCol);
    }

    const actions = document.createElement('div');
    actions.className = 'col-12 text-end';
    const submit = document.createElement('button');
    submit.type = 'submit';
    submit.className = 'btn btn-primary';
    submit.textContent = editing ? _ipT('imaging_projects.save', 'Save') : _ipT('imaging_projects.create', 'Create the project');
    actions.appendChild(submit);
    form.appendChild(actions);

    createModal(
        editing ? _ipT('imaging_projects.form_title_edit', 'Edit the project') : _ipT('imaging_projects.form_title_new', 'New imaging project'),
        form,
        'lg'
    );
    openModal('#modal_lg_close', { backdrop: 'static' });

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const goalHours = Number(goalInput.value);
        const body = {
            combination_id: comboSelect.value || null,
            goal_minutes: Number.isFinite(goalHours) && goalHours > 0 ? Math.round(goalHours * 60 * 10) / 10 : null,
            filter_goals: _ipReadFilterGoals(form),
            notes: notes.value,
        };
        if (!editing) {
            Object.assign(body, {
                name: nameInput.value.trim(),
                catalogue: source.catalogue || '',
                type: source.type || '',
                constellation: source.constellation || '',
                catalogue_group_id: source.catalogue_group_id || '',
                catalogue_aliases: source.catalogue_aliases || {},
                wishlist_item_id: source.wishlist_item_id || null,
                link_existing: Boolean(document.getElementById('imaging-project-link-existing')?.checked),
            });
            if (!body.name) {
                showMessage('error', _ipErrorText('missing_name'));
                return;
            }
        }
        if (!body.goal_minutes && !body.filter_goals.length) {
            showMessage('error', _ipErrorText('invalid_goal'));
            return;
        }

        submit.disabled = true;
        try {
            const url = editing ? `${IMAGING_PROJECTS_API}/${encodeURIComponent(project.id)}` : IMAGING_PROJECTS_API;
            const response = await fetchJSON(url, {
                method: editing ? 'PATCH' : 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            closeModal();
            if (!editing) {
                const linked = Number(response?.linked_entries || 0);
                showMessage('success', linked
                    ? _ipT('imaging_projects.created_linked', 'Project created; {count} earlier log entries count towards it.', { count: linked })
                    : _ipT('imaging_projects.created', 'Project created.'));
            }
            const tab = document.getElementById('projects-subtab');
            if (tab && tab.classList.contains('active')) await loadImagingProjects();
        } catch (error) {
            console.error('Error saving imaging project:', error);
            submit.disabled = false;
            showMessage('error', _ipErrorText(_ipApiErrorCode(error)));
        }
    });
}

// ============================================
// Plan My Night: projects up tonight
// ============================================

function _ipAdviceText(advice) {
    if (!advice) return '';
    if (advice.reason === 'wait_dark') {
        return _ipT('imaging_projects.advice_wait_dark', 'Bright Moon and only broadband filters left: a darker night will do better.');
    }
    const texts = {
        moon_line: ['imaging_projects.advice_moon_line', 'Moon up: shoot {filter}'],
        dark_broadband: ['imaging_projects.advice_dark_broadband', 'Dark sky: shoot {filter}'],
        most_remaining: ['imaging_projects.advice_most_remaining', 'Next filter: {filter}'],
    };
    const [key, fallback] = texts[advice.reason] || texts.most_remaining;
    return _ipT(key, fallback, { filter: advice.filter || '' });
}

async function _ipAddProjectToPlan(project, combinationId, button) {
    button.disabled = true;
    try {
        const combination = combinationId || project.combination_id || null;
        await fetchJSON('/api/plan-my-night/targets', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                item: {
                    name: project.name,
                    catalogue: project.catalogue || project.name,
                    type: project.type || '',
                    constellation: (project.constellation || '').toLowerCase(),
                    ra: project.ra_deg != null ? project.ra_deg / 15 : null,
                    dec: project.dec_deg,
                    catalogue_group_id: project.catalogue_group_id || '',
                },
                catalogue: project.catalogue || project.name,
                combination_id: combination,
                combination_name: combination === project.combination_id ? project.combination_name : null,
            }),
        });
        showMessage('success', _ipT('plan_my_night.target_added', 'Target added to your plan.'));
        if (typeof loadPlanMyNight === 'function') loadPlanMyNight({ preserveViewport: true });
    } catch (error) {
        console.error('Error adding a project to the plan:', error);
        button.disabled = false;
        showMessage('error', _ipT('imaging_projects.add_to_plan_error', 'Could not add this project to your plan.'));
    }
}

/**
 * Render the projects in progress that are up tonight (most urgent first) into a container.
 * Renders nothing when there is none, so Plan My Night stays unchanged for a user without
 * projects.
 * @param {string} containerId
 * @param {string|null} combinationId - the plan's combination, used when adding to the plan
 * @param {boolean} canEdit
 */
async function renderTonightImagingProjects(containerId, combinationId = null, canEdit = true) {
    const container = document.getElementById(containerId);
    if (!container) return;
    let payload = null;
    try {
        payload = await fetchJSON(`${IMAGING_PROJECTS_API}/tonight`);
    } catch (error) {
        console.warn('Imaging projects for tonight unavailable:', error);
    }
    DOMUtils.clear(container);
    const projects = payload?.projects || [];
    if (!projects.length) return;

    const box = document.createElement('div');
    box.className = 'imaging-projects-tonight mb-3';
    const title = document.createElement('div');
    title.className = 'fw-semibold mb-2';
    DOMUtils.append(title, DOMUtils.createIcon('bi bi-flag-fill text-success icon-inline'), ` ${_ipT('imaging_projects.tonight_title', 'Your projects up tonight')}`);
    box.appendChild(title);

    projects.forEach(project => {
        const progress = project.progress || {};
        const row = document.createElement('div');
        row.className = 'imaging-projects-tonight-row d-flex flex-wrap align-items-center gap-2';
        const name = document.createElement('span');
        name.className = 'fw-semibold';
        name.textContent = project.name || '';
        row.appendChild(name);
        const figures = document.createElement('span');
        figures.className = 'small text-muted';
        const parts = [
            _ipT('imaging_projects.tonight_hours', 'Up {hours} tonight', { hours: _ipHours(project.outlook?.tonight_hours) }),
            _ipT('imaging_projects.remaining', '{value} left', { value: _ipDuration(progress.remaining_minutes) }),
        ];
        if (project.outlook?.weeks_left != null) {
            parts.push(_ipT('imaging_projects.weeks_left', '{weeks} weeks of season left', { weeks: project.outlook.weeks_left }));
        }
        figures.textContent = parts.join(' - ');
        row.appendChild(figures);
        const advice = _ipAdviceText(project.advice);
        if (advice) {
            const badge = document.createElement('span');
            badge.className = 'badge bg-info text-dark';
            DOMUtils.append(badge, DOMUtils.createIcon('bi bi-funnel icon-inline'), advice);
            row.appendChild(badge);
        }
        const spacer = document.createElement('span');
        spacer.className = 'flex-grow-1';
        row.appendChild(spacer);
        if (canEdit && project.ra_deg != null) {
            const addBtn = document.createElement('button');
            addBtn.type = 'button';
            addBtn.className = 'btn btn-sm btn-outline-primary';
            DOMUtils.append(addBtn, DOMUtils.createIcon('bi bi-plus-lg icon-inline'), ` ${_ipT('imaging_projects.add_to_plan', 'Add to the plan')}`);
            addBtn.addEventListener('click', () => _ipAddProjectToPlan(project, combinationId, addBtn));
            row.appendChild(addBtn);
        }
        box.appendChild(row);
    });
    container.appendChild(box);
}
