// ======================
// Connectors Store - Parameters → Connectors sub-tab
// ======================

async function loadConnectorsStore() {
    const container = document.getElementById('connectors-store');
    if (!container) return;

    DOMUtils.clear(container);
    const loading = document.createElement('div');
    loading.className = 'text-muted text-center py-3';
    const spinner = document.createElement('div');
    spinner.className = 'spinner-border spinner-border-sm';
    loading.appendChild(spinner);
    container.appendChild(loading);

    const connectors = await fetchJSONOnce('/api/connectors').catch(() => null);
    if (!connectors) {
        DOMUtils.clear(container);
        const col = document.createElement('div');
        col.className = 'col-12';
        const alert = document.createElement('div');
        alert.className = 'alert alert-danger';
        alert.textContent = i18n.t('connectors.load_error');
        col.appendChild(alert);
        container.appendChild(col);
        return;
    }

    // Alphabetical by the label actually shown on the card (not registration order in
    // connectors/__init__.py's REGISTRY, which is arbitrary) - localeCompare so accented
    // labels sort correctly in every language, not just byte order.
    const sorted = [...connectors].sort((a, b) =>
        i18n.t(`connectors.${a.name}_label`).localeCompare(i18n.t(`connectors.${b.name}_label`))
    );

    DOMUtils.clear(container);
    sorted.forEach(c => container.appendChild(_connectorCard(c)));
    container.appendChild(_suggestCard());
    sorted.forEach(c => _bindConnectorEvents(c));
}

// The variables AllSky's Publish Data module must send ("Extra data to export"): only those the
// Observatory sensor card shows.
//
// AllSky v2026 picks them in a list (the "..." button), grouped like below - Environment is the one
// sensor the Dew Heater and Fans modules reuse, so their own temperature / humidity are not needed.
// `optionalKey` marks a group that only exists when that AllSky module is installed.
const ALLSKY_V2026_VARIABLE_GROUPS = [
    { group: 'Image Data', variables: ['AS_DAY_OR_NIGHT', 'AS_EXPOSURE_US', 'AS_GAIN', 'AS_MEAN', 'AS_TEMPERATURE_C'] },
    { group: 'Environment', variables: ['AS_TEMP', 'AS_HUMIDITY', 'AS_DEW'] },
    { group: 'Dew Heater', variables: ['AS_DEWCONTROLHEATER'], optionalKey: 'allsky_mqtt_group_if_installed' },
    { group: 'Fan', variables: ['AS_FANS_FAN_STATE1', 'AS_FANS_TEMP_LIMIT1', 'AS_FANS_PWM_DUTY_PERCENT1'],
      optionalKey: 'allsky_mqtt_group_if_installed' },
];

// AllSky v2024.12 takes a typed, comma-separated list. No shared sensor there: the Dew Heater and
// Fans modules have their own, and the day/night flag and the version are unprefixed.
const ALLSKY_V2024_VARIABLES = [
    'DAY_OR_NIGHT', 'ALLSKY_VERSION', 'AS_TEMPERATURE_C', 'AS_GAIN', 'AS_EXPOSURE_US', 'AS_MEAN',
    'AS_DEWCONTROLAMBIENT', 'AS_DEWCONTROLHUMIDITY', 'AS_DEWCONTROLDEW', 'AS_DEWCONTROLHEATER',
    'OTH_FANS', 'OTH_TEMPERATURE', 'OTH_FANT',
].join(',');

// Per-connector presentation. Everything else about a connector comes from
// GET /api/connectors; this covers only what the card cannot infer: which icon to use,
// which i18n key labels its URL field, and the config inputs beyond the common
// label / URL / enabled / modules. Each field's `key` is the config key the backend
// accepts in POST /api/connectors/<name>/config (its CONFIG_FIELDS), so adding a field
// is one entry here and one entry there.
const _CONNECTOR_UI = {
    allsky: {
        icon: 'bi bi-camera-video me-2 text-info',
        urlLabelKey: 'url_field',
        // Sensor data arrives over MQTT (AllSky's Publish Data module): the shared connection
        // and the topic are picked inside the sensor_data module, next to its setup steps -
        // the URL above stays AllSky's web interface (images).
        connectionField: 'mqtt_connection_id',
        connectionModule: 'sensor_data',
        moduleFields: {
            sensor_data: [
                { key: 'mqtt_topic', labelKey: 'allsky_mqtt_topic_field', placeholder: 'allsky', helpKey: 'allsky_mqtt_topic_help' },
            ],
        },
        advanced: [
            { key: 'image_path',     labelKey: 'allsky_image_path',     placeholder: 'current' },
            { key: 'image_filename', labelKey: 'allsky_image_filename', placeholder: 'image.jpg' },
            { key: 'client_id',      labelKey: 'mqtt_client_id_field',  helpKey: 'mqtt_client_id_hint' },
        ],
        // Setup to do on the AllSky side, shown under the module it concerns. A step's
        // `value` (a string, or a function of the saved config) gets a read-only field with a
        // copy button - for settings to paste into the AllSky WebUI as-is.
        moduleSetup: {
            sensor_data: {
                sections: [
                    {
                        steps: [
                            { textKey: 'allsky_mqtt_setup_install' },
                            { textKey: 'allsky_mqtt_setup_broker' },
                            { textKey: 'allsky_mqtt_setup_tls' },
                            { textKey: 'allsky_mqtt_setup_topic', value: cfg => cfg.mqtt_topic || 'allsky' },
                            { textKey: 'allsky_mqtt_setup_extra_data', variableGroups: ALLSKY_V2026_VARIABLE_GROUPS },
                            { textKey: 'allsky_mqtt_setup_extra_data_v2024', value: ALLSKY_V2024_VARIABLES },
                            { textKey: 'allsky_mqtt_setup_test' },
                        ],
                    },
                ],
                noteKey: 'allsky_mqtt_setup_note',
            },
        },
    },
    myastroshine: {
        icon: 'bi bi-stars me-2 text-info',
        urlLabelKey: 'myastroshine_url_field',
        urlPlaceholder: 'http://192.168.x.x:8002',
        unreachableHintKey: 'myastroshine_test_offline_hint',
        fields: [
            { key: 'token',          labelKey: 'myastroshine_token_field',  type: 'password', secret: true },
            { key: 'signing_secret', labelKey: 'myastroshine_secret_field', type: 'password', secret: true },
        ],
        fieldsHelpKey: 'myastroshine_token_help',
        checkboxes: [
            { key: 'copy_rating', labelKey: 'myastroshine_copy_rating_field' },
        ],
        advanced: [
            { key: 'callback_url_override', labelKey: 'myastroshine_callback_override_field',
              type: 'url', helpKey: 'myastroshine_callback_override_hint' },
        ],
    },
    mqtt: {
        icon: 'bi bi-broadcast me-2 text-info',
        // The broker is a shared MQTT connection (App settings -> Network), picked here
        // in place of a URL - the backend's CONNECTION_FIELD and URL_FROM_CONNECTION.
        connectionField: 'mqtt_connection_id',
        connectionReplacesUrl: true,
        unreachableHintKey: 'mqtt_test_offline_hint',
        checkboxes: [
            { key: 'discovery_enabled', labelKey: 'mqtt_discovery_field' },
        ],
        advanced: [
            { key: 'base_topic',               labelKey: 'mqtt_base_topic_field',       placeholder: 'myastroboard' },
            { key: 'discovery_prefix',         labelKey: 'mqtt_discovery_prefix_field', placeholder: 'homeassistant' },
            { key: 'publish_interval_seconds', labelKey: 'mqtt_interval_field',         type: 'number', min: 15, step: 5, placeholder: '60' },
            { key: 'client_id',                labelKey: 'mqtt_client_id_field',        helpKey: 'mqtt_client_id_hint' },
        ],
        statusEndpoint: appUrl('/api/connectors/mqtt/status'),
        statusRenderer: _mqttStatusLine,
        actions: [
            { key: 'publish', labelKey: 'mqtt_publish_now',    icon: 'bi bi-send',  endpoint: appUrl('/api/connectors/mqtt/publish'),
              successKey: 'mqtt_publish_requested' },
            { key: 'remove',  labelKey: 'mqtt_remove_from_ha', icon: 'bi bi-trash', endpoint: appUrl('/api/connectors/mqtt/remove'),
              confirmKey: 'mqtt_remove_confirm', successKey: 'mqtt_remove_requested', danger: true },
        ],
    },
    astrodex_stream: {
        icon: 'bi bi-collection-play me-2 text-info',
        hideUrl: true,
        fields: [
            { key: 'display_seconds', labelKey: 'astrodex_stream_display_seconds_field', type: 'number', min: 5, max: 600, step: 5 },
            { key: 'aspect_ratio', labelKey: 'astrodex_stream_aspect_ratio_field', type: 'select', optionLabels: {
                '16:9': 'astrodex_stream_aspect_16_9', '9:16': 'astrodex_stream_aspect_9_16',
                '4:3': 'astrodex_stream_aspect_4_3', '3:4': 'astrodex_stream_aspect_3_4',
                '1:1': 'astrodex_stream_aspect_1_1',
            } },
        ],
        fieldsHelpKey: 'astrodex_stream_fields_help',
        actions: [
            { key: 'rotate', labelKey: 'astrodex_stream_rotate_keys', icon: 'bi bi-key',
              endpoint: appUrl('/api/connectors/astrodex_stream/rotate'),
              confirmKey: 'astrodex_stream_rotate_confirm', successKey: 'astrodex_stream_rotate_done', danger: true },
        ],
    },
    myastrodisplay: {
        icon: 'bi bi-display me-2 text-info',
        hideUrl: true,
        fields: [
            { key: 'max_devices_per_user', labelKey: 'myastrodisplay_max_devices_field', type: 'number', min: 1, max: 10, step: 1, placeholder: '3' },
            { key: 'poll_interval_s', labelKey: 'myastrodisplay_poll_interval_field', type: 'number', min: 60, max: 3600, step: 60, placeholder: '300' },
        ],
        fieldsHelpKey: 'myastrodisplay_fields_help',
    },
};

/**
 * Status line of the MQTT card, from GET /api/connectors/mqtt/status (written by the
 * publisher thread): connection, last publish, published devices, last error.
 */
function _mqttStatusLine(status) {
    const frag = document.createDocumentFragment();
    const badge = document.createElement('span');
    if (!status.enabled) {
        badge.className = 'badge bg-light text-dark border me-2';
        badge.textContent = i18n.t('connectors.mqtt_status_disabled');
    } else if (status.connected) {
        badge.className = 'badge bg-success me-2';
        badge.textContent = i18n.t('connectors.mqtt_status_connected');
    } else {
        badge.className = 'badge bg-warning text-dark me-2';
        badge.textContent = i18n.t('connectors.mqtt_status_disconnected');
    }
    frag.appendChild(badge);

    const parts = [];
    if (status.last_publish_at) {
        parts.push(`${i18n.t('connectors.mqtt_status_last_publish')} ${formatDateTime(status.last_publish_at)}`);
    } else if (status.enabled) {
        parts.push(i18n.t('connectors.mqtt_status_never_published'));
    }
    if (Array.isArray(status.devices) && status.devices.length) {
        const entities = status.devices.reduce((sum, d) => sum + (d.entities || 0), 0);
        parts.push(i18n.t('connectors.mqtt_status_devices', { devices: status.devices.length, entities }));
    }
    const text = document.createElement('span');
    text.className = 'text-muted';
    text.textContent = parts.join(' - ');
    frag.appendChild(text);

    if (status.last_error) {
        const err = document.createElement('div');
        err.className = 'text-danger small mt-1';
        err.appendChild(DOMUtils.createIcon('bi bi-exclamation-circle me-1'));
        err.appendChild(document.createTextNode(status.last_error));
        frag.appendChild(err);
    }

    // User devices only exist for users who opted in themselves (Customize): say so rather
    // than leaving an admin wondering why the user modules publish nothing.
    const hasUserDevice = Array.isArray(status.devices) && status.devices.some(d => d.kind === 'user');
    if (status.enabled && status.user_modules_enabled && !hasUserDevice) {
        const hint = document.createElement('div');
        hint.className = 'text-muted small mt-1';
        hint.appendChild(DOMUtils.createIcon('bi bi-info-circle me-1'));
        hint.appendChild(document.createTextNode(i18n.t('connectors.mqtt_status_no_user_opted_in')));
        frag.appendChild(hint);
    }
    return frag;
}

function _connectorUI(name) {
    return _CONNECTOR_UI[name] || {};
}

function _fieldInputId(name, key) {
    return `connector-field-${name}-${key}`;
}

/** Render one labelled text/password/url/select input from a field spec. */
function _connectorFieldInput(c, spec) {
    if (spec.type === 'select') return _connectorFieldSelect(c, spec);
    const cfg = c.config || {};
    const frag = document.createDocumentFragment();
    const id = _fieldInputId(c.name, spec.key);

    const lbl = document.createElement('label');
    lbl.className = 'form-label fw-semibold small';
    lbl.setAttribute('for', id);
    lbl.textContent = i18n.t(`connectors.${spec.labelKey}`);
    frag.appendChild(lbl);

    const input = document.createElement('input');
    input.type = spec.type || 'text';
    input.className = 'form-control form-control-sm mb-2 connector-field-input';
    input.id = id;
    input.dataset.connector = c.name;
    input.dataset.field = spec.key;
    if (spec.type === 'number') {
        if (spec.min !== undefined) input.min = String(spec.min);
        if (spec.max !== undefined) input.max = String(spec.max);
        if (spec.step !== undefined) input.step = String(spec.step);
    }
    if (spec.secret) {
        // The value is never sent to the browser: show the masked form as a placeholder,
        // and leave the input blank so submitting it unchanged keeps the stored secret.
        input.value = '';
        input.placeholder = cfg[spec.key] || i18n.t('connectors.secret_unchanged');
        input.dataset.secret = 'true';
    } else {
        input.value = cfg[spec.key] ?? spec.placeholder ?? '';
        input.placeholder = spec.placeholder || '';
    }
    frag.appendChild(input);

    if (spec.helpKey) {
        const help = document.createElement('div');
        help.className = 'form-text small mb-2';
        help.textContent = i18n.t(`connectors.${spec.helpKey}`);
        frag.appendChild(help);
    }
    return frag;
}

/**
 * Render one labelled <select> from a field spec whose allowed values come from the
 * backend's ENUM_FIELDS (GET /api/connectors' `enum_fields`), not hardcoded here - the
 * connector's Python class stays the single source of truth for what is a valid value.
 * `spec.optionLabels` maps each value to its own i18n key (an enum value like "16:9" isn't
 * a valid key fragment on its own).
 */
function _connectorFieldSelect(c, spec) {
    const cfg = c.config || {};
    const frag = document.createDocumentFragment();
    const id = _fieldInputId(c.name, spec.key);

    const lbl = document.createElement('label');
    lbl.className = 'form-label fw-semibold small';
    lbl.setAttribute('for', id);
    lbl.textContent = i18n.t(`connectors.${spec.labelKey}`);
    frag.appendChild(lbl);

    const select = document.createElement('select');
    select.className = 'form-select form-select-sm mb-2 connector-field-input';
    select.id = id;
    select.dataset.connector = c.name;
    select.dataset.field = spec.key;

    const options = (c.enum_fields && c.enum_fields[spec.key]) || [];
    const current = cfg[spec.key];
    options.forEach(value => {
        const opt = document.createElement('option');
        opt.value = value;
        const labelKey = spec.optionLabels && spec.optionLabels[value];
        opt.textContent = labelKey ? i18n.t(`connectors.${labelKey}`) : value;
        if (value === current) opt.selected = true;
        select.appendChild(opt);
    });
    frag.appendChild(select);

    if (spec.helpKey) {
        const help = document.createElement('div');
        help.className = 'form-text small mb-2';
        help.textContent = i18n.t(`connectors.${spec.helpKey}`);
        frag.appendChild(help);
    }
    return frag;
}

/**
 * The shared MQTT connection a connector talks through: a <select> of the saved
 * connections (names only, from GET /api/connectors' `connection_options`), the same test
 * button as a URL field, and a way to the page where connections are managed.
 */
function _connectionPicker(c, field) {
    const cfg = c.config || {};
    const wrap = document.createElement('div');
    wrap.className = 'mb-3';
    const id = _fieldInputId(c.name, field);

    const lbl = document.createElement('label');
    lbl.className = 'form-label fw-semibold small';
    lbl.setAttribute('for', id);
    lbl.textContent = i18n.t('connectors.mqtt_connection_field');
    wrap.appendChild(lbl);

    const group = document.createElement('div');
    group.className = 'input-group input-group-sm';
    const select = document.createElement('select');
    select.className = 'form-select connector-field-input';
    select.id = id;
    select.dataset.connector = c.name;
    select.dataset.field = field;
    const none = document.createElement('option');
    none.value = '';
    none.textContent = i18n.t('connectors.mqtt_connection_none');
    select.appendChild(none);
    (c.connection_options || []).forEach(option => {
        const opt = document.createElement('option');
        opt.value = option.id;
        opt.textContent = option.name;
        if (option.id === cfg[field]) opt.selected = true;
        select.appendChild(opt);
    });
    const testBtn = document.createElement('button');
    testBtn.type = 'button';
    testBtn.className = 'btn btn-outline-secondary connector-connection-test-btn';
    testBtn.dataset.connector = c.name;
    testBtn.title = i18n.t('mqtt_connections.test');
    testBtn.setAttribute('aria-label', i18n.t('mqtt_connections.test'));
    testBtn.appendChild(DOMUtils.createIcon('bi bi-wifi'));
    group.appendChild(select);
    group.appendChild(testBtn);
    wrap.appendChild(group);

    const help = document.createElement('div');
    help.className = 'form-text small';
    help.textContent = i18n.t((c.connection_options || []).length
        ? 'connectors.mqtt_connection_help'
        : 'connectors.mqtt_connection_empty');
    help.appendChild(document.createTextNode(' '));
    const manage = document.createElement('a');
    manage.href = '#';
    manage.textContent = i18n.t('connectors.mqtt_connection_manage');
    manage.addEventListener('click', event => {
        event.preventDefault();
        switchSubTab('parameters', 'network');
        document.getElementById('mqtt-connections-section')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    help.appendChild(manage);
    wrap.appendChild(help);

    // When the picker stands in for the URL field, its result line is the card's one (the
    // health check reports there too); otherwise it gets its own.
    const testResult = document.createElement('div');
    testResult.className = 'form-text connector-test-result';
    testResult.id = _connectorUI(c.name).connectionReplacesUrl ? `test-result-${c.name}` : `connection-test-result-${c.name}`;
    testResult.dataset.connectionResult = c.name;
    wrap.appendChild(testResult);
    return wrap;
}

/** Render one labelled checkbox from a field spec. */
function _connectorFieldCheckbox(c, spec) {
    const cfg = c.config || {};
    const wrap = document.createElement('div');
    wrap.className = 'form-check form-switch mb-3';
    const chk = document.createElement('input');
    chk.type = 'checkbox';
    chk.className = 'form-check-input connector-field-input';
    chk.id = _fieldInputId(c.name, spec.key);
    chk.dataset.connector = c.name;
    chk.dataset.field = spec.key;
    chk.dataset.checkbox = 'true';
    chk.checked = Boolean(cfg[spec.key]);
    const lbl = document.createElement('label');
    lbl.className = 'form-check-label small';
    lbl.setAttribute('for', chk.id);
    lbl.textContent = i18n.t(`connectors.${spec.labelKey}`);
    wrap.appendChild(chk);
    wrap.appendChild(lbl);
    return wrap;
}

// A connector does not necessarily feed the Observatory: AllSky does, MyAstroShine feeds
// the Astrodex, and a connector can feed nothing at all (self-contained). `target_modules`
// carries the app areas each connector surfaces in; these are navbar tabs, so their labels
// are reused from the navbar namespace rather than duplicated per connector.
const _TARGET_MODULE_I18N_KEYS = {
    observatory:      'navbar.observatory',
    astrodex:         'navbar.astrodex',
    astrophotography: 'navbar.astrophotography',
    weather:          'navbar.weather',
    skytonight:       'navbar.skytonight',
    equipment:        'navbar.equipment',
    plan_my_night:    'navbar.plan_my_night',
    observation_log:  'navbar.observation_log',
    calendar:         'navbar.calendar',
};

/**
 * "Appears in: [Observatory]" row for a connector card.
 * An empty/missing target_modules list renders a single "Standalone" badge - that is a
 * deliberate state (a self-contained connector), not missing data.
 */
function _targetModulesRow(targetModules) {
    const row = document.createElement('p');
    row.className = 'small mb-2 d-flex flex-wrap align-items-center gap-1';

    const label = document.createElement('span');
    label.className = 'text-muted';
    label.textContent = i18n.t('connectors.target_modules_title');
    row.appendChild(label);

    const slugs = Array.isArray(targetModules) ? targetModules : [];
    if (slugs.length === 0) {
        const badge = document.createElement('span');
        badge.className = 'badge bg-light text-dark border';
        badge.title = i18n.t('connectors.target_modules_standalone_hint');
        badge.textContent = i18n.t('connectors.target_modules_standalone');
        row.appendChild(badge);
        return row;
    }

    slugs.forEach(slug => {
        const badge = document.createElement('span');
        badge.className = 'badge bg-primary-subtle text-primary-emphasis border border-primary-subtle';
        const key = _TARGET_MODULE_I18N_KEYS[slug];
        badge.textContent = key ? i18n.t(key) : slug;
        row.appendChild(badge);
    });
    return row;
}

/**
 * "Requires <version>" line, or null when the connector declares no minimum version.
 */
function _minVersionRow(minVersion) {
    if (!minVersion) return null;
    const ver = document.createElement('p');
    ver.className = 'text-muted small mb-2';
    ver.appendChild(DOMUtils.createIcon('bi bi-tag me-1'));
    ver.appendChild(document.createTextNode(`${i18n.t('connectors.requires')} ${minVersion}`));
    return ver;
}

function _connectorCard(c) {
    // Laid out on the .connector-grid subgrid (bs_connectors.css): header, body and config
    // panel each sit on a track shared with the other cards of the row.
    const col = document.createElement('div');
    col.className = 'connector-col';

    const card = document.createElement('div');
    card.className = 'card connector-card';
    card.id = `connector-card-${c.name}`;

    // Header
    const header = document.createElement('div');
    header.className = 'card-header d-flex justify-content-between align-items-center';

    const headerLeft = document.createElement('span');
    headerLeft.appendChild(DOMUtils.createIcon(_connectorUI(c.name).icon || 'bi bi-plug me-2 text-info'));
    // The connector's own name, not config.label: that one is the user's display name for
    // the Observatory panel, and it ships with a default ("My AllSky Camera") that would
    // otherwise replace the connector's name on every install.
    headerLeft.appendChild(document.createTextNode(i18n.t(`connectors.${c.name}_label`)));
    if (c.homepage) {
        const link = document.createElement('a');
        link.href = c.homepage;
        link.target = '_blank';
        link.rel = 'noopener';
        link.className = 'ms-2 text-muted';
        link.title = c.homepage;
        link.appendChild(DOMUtils.createIcon('bi bi-github'));
        headerLeft.appendChild(link);
    }

    const badge = document.createElement('span');
    if (c.enabled) {
        badge.className = 'badge bg-success';
        badge.textContent = i18n.t('common.labels.enabled');
    } else if (c.installed) {
        badge.className = 'badge bg-secondary';
        badge.textContent = i18n.t('connectors.installed');
    } else {
        badge.className = 'badge bg-light text-dark border';
        badge.textContent = i18n.t('connectors.not_installed');
    }
    header.appendChild(headerLeft);
    header.appendChild(badge);

    // Body
    const body = document.createElement('div');
    body.className = 'card-body d-flex flex-column';

    const desc = document.createElement('p');
    desc.className = 'text-muted small mb-2';
    desc.textContent = i18n.t(`connectors.${c.name}_desc`);
    body.appendChild(desc);

    body.appendChild(_targetModulesRow(c.target_modules));

    const verRow = _minVersionRow(c.min_version);
    if (verRow) body.appendChild(verRow);

    const configBtn = document.createElement('button');
    // mt-auto: pinned to the bottom of the body track, level across the row
    configBtn.className = 'btn btn-sm btn-outline-primary w-100 mt-auto connector-configure-btn';
    configBtn.dataset.connector = c.name;
    configBtn.appendChild(DOMUtils.createIcon('bi bi-gear me-1'));
    configBtn.appendChild(document.createTextNode(i18n.t('connectors.configure')));
    body.appendChild(configBtn);

    // Config panel
    const panel = document.createElement('div');
    panel.className = 'connector-config-panel card-body border-top pt-3';
    panel.id = `connector-panel-${c.name}`;
    panel.style.display = 'none';
    panel.appendChild(_connectorConfigForm(c));

    card.appendChild(header);
    card.appendChild(body);
    card.appendChild(panel);
    col.appendChild(card);
    return col;
}

function _connectorConfigForm(c) {
    const cfg     = c.config || {};
    const modules = cfg.modules || {};
    const frag    = document.createDocumentFragment();

    // Label - the title of the connector's Observatory panel, the only place it is shown, so
    // a connector that does not feed the Observatory gets no such field (the save then leaves
    // any stored value alone, as it does for an absent URL).
    if ((c.target_modules || []).includes('observatory')) {
        const labelDiv = document.createElement('div');
        labelDiv.className = 'mb-3';
        const labelLbl = document.createElement('label');
        labelLbl.className = 'form-label fw-semibold small';
        labelLbl.setAttribute('for', `connector-label-${c.name}`);
        labelLbl.textContent = i18n.t('connectors.label_field');
        const labelInput = document.createElement('input');
        labelInput.type = 'text';
        labelInput.className = 'form-control form-control-sm connector-label-input';
        labelInput.id = `connector-label-${c.name}`;
        labelInput.dataset.connector = c.name;
        labelInput.value = cfg.label || '';
        labelInput.placeholder = c.label;
        labelDiv.appendChild(labelLbl);
        labelDiv.appendChild(labelInput);
        frag.appendChild(labelDiv);
    }

    // URL - omitted entirely by a connector with nothing external to point at (e.g.
    // astrodex_stream, which is self-contained like MyAstroShine's SECRET_FIELDS but without
    // even a remote host to configure), and replaced by a connection picker for a connector
    // whose broker is a shared MQTT connection.
    if (_connectorUI(c.name).connectionReplacesUrl) {
        frag.appendChild(_connectionPicker(c, _connectorUI(c.name).connectionField));
    } else if (!_connectorUI(c.name).hideUrl) {
        const urlDiv = document.createElement('div');
        urlDiv.className = 'mb-3';
        const urlLbl = document.createElement('label');
        urlLbl.className = 'form-label fw-semibold small';
        urlLbl.setAttribute('for', `connector-url-${c.name}`);
        urlLbl.textContent = i18n.t(`connectors.${_connectorUI(c.name).urlLabelKey || 'url_field'}`);
        urlDiv.appendChild(urlLbl);

        const inputGroup = document.createElement('div');
        inputGroup.className = 'input-group input-group-sm';
        const urlInput = document.createElement('input');
        urlInput.type = 'url';
        urlInput.className = 'form-control connector-url-input';
        urlInput.id = `connector-url-${c.name}`;
        urlInput.dataset.connector = c.name;
        urlInput.value = cfg.url || '';
        urlInput.placeholder = _connectorUI(c.name).urlPlaceholder || 'http://192.168.x.x';
        const testBtn = document.createElement('button');
        testBtn.className = 'btn btn-outline-secondary connector-test-btn';
        testBtn.dataset.connector = c.name;
        testBtn.appendChild(DOMUtils.createIcon('bi bi-wifi'));
        inputGroup.appendChild(urlInput);
        inputGroup.appendChild(testBtn);
        urlDiv.appendChild(inputGroup);

        const localWarn = document.createElement('div');
        localWarn.className = 'form-text text-warning connector-local-warn d-none';
        localWarn.appendChild(DOMUtils.createIcon('bi bi-exclamation-triangle me-1'));
        localWarn.appendChild(document.createTextNode(i18n.t('connectors.local_hostname_warning')));
        urlDiv.appendChild(localWarn);

        const _updateLocalWarn = () => {
            const v = urlInput.value.trim();
            localWarn.classList.toggle('d-none', !/\.local(\/|$)/i.test(v));
        };
        urlInput.addEventListener('input', _updateLocalWarn);
        _updateLocalWarn();

        if (_connectorUI(c.name).urlHelpKey) {
            const urlHelp = document.createElement('div');
            urlHelp.className = 'form-text small';
            urlHelp.textContent = i18n.t(`connectors.${_connectorUI(c.name).urlHelpKey}`);
            urlDiv.appendChild(urlHelp);
        }

        const testResult = document.createElement('div');
        testResult.className = 'form-text connector-test-result';
        testResult.id = `test-result-${c.name}`;
        urlDiv.appendChild(testResult);
        frag.appendChild(urlDiv);
    }

    // Connector-specific fields (credentials, options)
    const ui = _connectorUI(c.name);
    (ui.fields || []).forEach(spec => frag.appendChild(_connectorFieldInput(c, spec)));
    if (ui.fieldsHelpKey) {
        const help = document.createElement('div');
        help.className = 'form-text small mb-3';
        help.textContent = i18n.t(`connectors.${ui.fieldsHelpKey}`);
        frag.appendChild(help);
    }
    (ui.checkboxes || []).forEach(spec => frag.appendChild(_connectorFieldCheckbox(c, spec)));

    // Advanced (collapse) - omitted entirely by a connector that declares no advanced field,
    // same reasoning as the Modules section below (an empty toggle that opens onto nothing).
    if ((ui.advanced || []).length) {
        const advDiv = document.createElement('div');
        advDiv.className = 'mb-3 collapse';
        advDiv.id = `connector-advanced-${c.name}`;
        ui.advanced.forEach(spec => {
            advDiv.appendChild(spec.checkbox ? _connectorFieldCheckbox(c, spec) : _connectorFieldInput(c, spec));
        });
        frag.appendChild(advDiv);

        const advLink = document.createElement('a');
        advLink.className = 'small text-muted d-block mb-3';
        advLink.dataset.bsToggle = 'collapse';
        advLink.href = `#connector-advanced-${c.name}`;
        advLink.appendChild(DOMUtils.createIcon('bi bi-chevron-down me-1'));
        advLink.appendChild(document.createTextNode(i18n.t('connectors.advanced_settings')));
        frag.appendChild(advLink);
    }

    // Modules - omitted entirely by a connector that exposes none.
    const modsDiv = document.createElement('div');
    modsDiv.className = 'mb-3';
    if ((c.modules || []).length) {
        const modsTitle = document.createElement('p');
        modsTitle.className = 'fw-semibold small mb-2';
        modsTitle.textContent = i18n.t('connectors.modules_title');
        modsDiv.appendChild(modsTitle);
    }

    (c.modules || []).forEach(m => {
        const enabled = modules[m.slug]?.enabled ?? m.default_enabled;
        const row = document.createElement('div');
        row.className = 'd-flex align-items-start gap-2 mb-2';
        row.id = `connector-module-row-${c.name}-${m.slug}`;

        const switchWrap = document.createElement('div');
        switchWrap.className = 'form-check form-switch mt-1';
        const chk = document.createElement('input');
        chk.type = 'checkbox';
        chk.className = 'form-check-input connector-module-toggle';
        chk.id = `module-${c.name}-${m.slug}`;
        chk.dataset.connector = c.name;
        chk.dataset.module = m.slug;
        chk.checked = enabled;
        switchWrap.appendChild(chk);

        const info = document.createElement('div');
        info.className = 'flex-grow-1';
        const modLbl = document.createElement('label');
        modLbl.className = 'form-check-label fw-semibold small';
        modLbl.setAttribute('for', `module-${c.name}-${m.slug}`);
        modLbl.textContent = i18n.t(`connectors.module_${m.slug}_label`);
        const modDesc = document.createElement('p');
        modDesc.className = 'text-muted small mb-0';
        modDesc.textContent = i18n.t(`connectors.module_${m.slug}_desc`);
        info.appendChild(modLbl);
        info.appendChild(modDesc);
        if (ui.connectionModule === m.slug && ui.connectionField) {
            const moduleConfig = document.createElement('div');
            moduleConfig.className = 'mt-2';
            moduleConfig.appendChild(_connectionPicker(c, ui.connectionField));
            ((ui.moduleFields || {})[m.slug] || []).forEach(spec => moduleConfig.appendChild(_connectorFieldInput(c, spec)));
            info.appendChild(moduleConfig);
        }
        const setup = (ui.moduleSetup || {})[m.slug];
        if (setup) info.appendChild(_moduleSetupBlock(c, m.slug, setup));

        const healthBadge = document.createElement('span');
        healthBadge.className = 'connector-module-health badge bg-secondary small align-self-center';
        healthBadge.id = `health-${c.name}-${m.slug}`;
        healthBadge.textContent = '-';

        row.appendChild(switchWrap);
        row.appendChild(info);
        row.appendChild(healthBadge);
        modsDiv.appendChild(row);
    });
    frag.appendChild(modsDiv);

    // Actions
    const actions = document.createElement('div');
    actions.className = 'd-flex gap-2';

    const switchRow = document.createElement('div');
    switchRow.className = 'form-check form-switch me-auto align-self-center';
    const enabledChk = document.createElement('input');
    enabledChk.type = 'checkbox';
    enabledChk.className = 'form-check-input connector-enabled-toggle';
    enabledChk.id = `connector-enabled-${c.name}`;
    enabledChk.dataset.connector = c.name;
    enabledChk.checked = c.enabled;
    const enabledLbl = document.createElement('label');
    enabledLbl.className = 'form-check-label small';
    enabledLbl.setAttribute('for', `connector-enabled-${c.name}`);
    enabledLbl.textContent = i18n.t('connectors.enabled_label');
    switchRow.appendChild(enabledChk);
    switchRow.appendChild(enabledLbl);

    const saveBtn = document.createElement('button');
    saveBtn.className = 'btn btn-sm btn-primary connector-save-btn';
    saveBtn.dataset.connector = c.name;
    saveBtn.appendChild(DOMUtils.createIcon('bi bi-floppy me-1'));
    saveBtn.appendChild(document.createTextNode(i18n.t('common.actions.save')));

    actions.appendChild(switchRow);
    actions.appendChild(saveBtn);
    // Health check is meaningless for a connector with nothing external to reach
    // (hideUrl) - GET /api/connectors/<name>/health only exists for connectors that define it.
    if (!ui.hideUrl) {
        const healthBtn = document.createElement('button');
        healthBtn.className = 'btn btn-sm btn-outline-secondary connector-health-btn';
        healthBtn.dataset.connector = c.name;
        healthBtn.appendChild(DOMUtils.createIcon('bi bi-heart-pulse'));
        actions.appendChild(healthBtn);
    }
    frag.appendChild(actions);

    // Live status + connector-specific actions (a connector that runs something in the
    // background, like the MQTT publisher, reports what it is doing here).
    if (ui.statusEndpoint) {
        const statusDiv = document.createElement('div');
        statusDiv.className = 'connector-status-line small mt-3';
        statusDiv.id = `connector-status-${c.name}`;
        frag.appendChild(statusDiv);
    }
    if ((ui.actions || []).length) {
        const actionRow = document.createElement('div');
        actionRow.className = 'd-flex flex-wrap gap-2 mt-2';
        ui.actions.forEach(spec => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = `btn btn-sm ${spec.danger ? 'btn-outline-danger' : 'btn-outline-primary'} connector-action-btn`;
            btn.dataset.connector = c.name;
            btn.dataset.action = spec.key;
            btn.appendChild(DOMUtils.createIcon(`${spec.icon} me-1`));
            btn.appendChild(document.createTextNode(i18n.t(`connectors.${spec.labelKey}`)));
            actionRow.appendChild(btn);
        });
        frag.appendChild(actionRow);
    }

    return frag;
}

/**
 * Collapsible "set up on the remote side" instructions for one module (see `moduleSetup`
 * in _CONNECTOR_UI): a toggle link, then numbered steps, each optionally carrying a value
 * to copy into the remote tool.
 */
function _moduleSetupBlock(c, slug, setup) {
    const frag = document.createDocumentFragment();
    const collapseId = `connector-module-setup-${c.name}-${slug}`;

    const toggle = document.createElement('a');
    toggle.className = 'small d-inline-block mt-1';
    toggle.dataset.bsToggle = 'collapse';
    toggle.href = `#${collapseId}`;
    toggle.setAttribute('role', 'button');
    toggle.setAttribute('aria-expanded', 'false');
    toggle.setAttribute('aria-controls', collapseId);
    toggle.appendChild(DOMUtils.createIcon('bi bi-tools me-1'));
    toggle.appendChild(document.createTextNode(i18n.t(`connectors.${c.name}_setup_toggle`)));
    frag.appendChild(toggle);

    const body = document.createElement('div');
    body.className = 'collapse connector-module-setup small mt-2';
    body.id = collapseId;

    // Numbering runs on across sections, so a note can refer to "step 1" unambiguously.
    let stepNumber = 1;
    setup.sections.forEach(section => {
        if (section.headingKey) {
            const heading = document.createElement('p');
            heading.className = 'fw-semibold mb-1';
            heading.textContent = i18n.t(`connectors.${section.headingKey}`);
            body.appendChild(heading);
        }
        const list = document.createElement('ol');
        list.className = 'mb-2 ps-3';
        list.start = stepNumber;
        stepNumber += section.steps.length;
        section.steps.forEach(step => {
            const item = document.createElement('li');
            item.className = 'mb-2';
            item.appendChild(document.createTextNode(i18n.t(`connectors.${step.textKey}`)));
            if (step.value !== undefined) {
                const value = typeof step.value === 'function' ? step.value(c.config || {}) : step.value;
                item.appendChild(_copyableValue(value));
            }
            if (step.variableGroups) item.appendChild(_variableGroups(step.variableGroups));
            list.appendChild(item);
        });
        body.appendChild(list);
    });

    if (setup.noteKey) {
        const note = document.createElement('p');
        note.className = 'text-muted mb-0';
        note.appendChild(DOMUtils.createIcon('bi bi-info-circle me-1'));
        note.appendChild(document.createTextNode(i18n.t(`connectors.${setup.noteKey}`)));
        body.appendChild(note);
    }

    frag.appendChild(body);
    return frag;
}

/**
 * Variables to tick in a remote tool's picker, one block per group (named as the tool names it),
 * every name visible at once - for a picker where nothing can be pasted.
 */
function _variableGroups(groups) {
    const wrap = document.createElement('div');
    wrap.className = 'mt-1';
    groups.forEach(({ group, variables, optionalKey }) => {
        const block = document.createElement('div');
        block.className = 'mb-1';
        const title = document.createElement('div');
        title.className = 'fw-semibold';
        title.textContent = group;
        if (optionalKey) {
            const hint = document.createElement('span');
            hint.className = 'fw-normal text-muted ms-1';
            hint.textContent = i18n.t(`connectors.${optionalKey}`);
            title.appendChild(hint);
        }
        block.appendChild(title);
        const chips = document.createElement('div');
        chips.className = 'd-flex flex-wrap gap-1';
        variables.forEach(name => {
            const chip = document.createElement('span');
            chip.className = 'badge bg-light text-dark border font-monospace fw-normal';
            chip.textContent = name;
            chips.appendChild(chip);
        });
        block.appendChild(chips);
        wrap.appendChild(block);
    });
    return wrap;
}

/** Read-only monospace field + copy button, for a value to paste elsewhere as-is. */
function _copyableValue(value) {
    const group = document.createElement('div');
    group.className = 'input-group input-group-sm mt-1';
    const input = document.createElement('input');
    input.type = 'text';
    input.readOnly = true;
    input.className = 'form-control font-monospace';
    input.value = value;
    input.title = value;  // the field is narrower than most values
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-outline-secondary';
    btn.title = i18n.t('common.actions.copy');
    btn.setAttribute('aria-label', i18n.t('common.actions.copy'));
    btn.appendChild(DOMUtils.createIcon('bi bi-clipboard'));
    btn.addEventListener('click', async () => {
        const copied = await copyInputToClipboard(input);
        showMessage(copied ? 'success' : 'error', i18n.t(copied ? 'connectors.value_copied' : 'connectors.copy_failed'));
    });
    group.appendChild(input);
    group.appendChild(btn);
    return group;
}

/** Re-fetch and repaint a connector's status line, if it declares one. */
async function _refreshConnectorStatus(name) {
    const ui = _connectorUI(name);
    const statusDiv = document.getElementById(`connector-status-${name}`);
    if (!ui.statusEndpoint || !statusDiv) return;
    const status = await fetchJSONOnce(ui.statusEndpoint).catch(() => null);
    DOMUtils.clear(statusDiv);
    if (!status) {
        _setResultMessage(statusDiv, i18n.t('connectors.status_error'), 'text-danger', 'bi bi-x-circle');
        return;
    }
    if (typeof ui.statusRenderer === 'function') statusDiv.appendChild(ui.statusRenderer(status));
}

/** Run one of a connector's declared actions (POST), with an optional confirmation first. */
async function _runConnectorAction(name, actionKey) {
    const spec = (_connectorUI(name).actions || []).find(a => a.key === actionKey);
    if (!spec) return;
    if (spec.confirmKey && !window.confirm(i18n.t(`connectors.${spec.confirmKey}`))) return;

    const btn = document.querySelector(`.connector-action-btn[data-connector="${name}"][data-action="${actionKey}"]`);
    if (btn) btn.disabled = true;
    const result = await fetchJSONOnce(spec.endpoint, { method: spec.method || 'POST' }).catch(() => null);
    if (btn) btn.disabled = false;

    if (!result) {
        showMessage('error', i18n.t('connectors.action_error'));
        return;
    }
    showMessage('success', i18n.t(`connectors.${spec.successKey || 'action_done'}`));
    if (result.enabled === false) {
        const enabledChk = document.getElementById(`connector-enabled-${name}`);
        if (enabledChk) enabledChk.checked = false;
        _updateStatusBadge(name, { enabled: false, installed: true });
    }
    // The publisher reacts on its next tick - repaint now and again once it has had time to.
    _refreshConnectorStatus(name);
    setTimeout(() => _refreshConnectorStatus(name), 6000);
}

function _suggestCard() {
    const url = 'https://github.com/myastroboard/myastroboard/discussions/new?category=ideas&labels=enhancement,connector';

    const col = document.createElement('div');
    col.className = 'connector-col';

    // Same header / body / bottom-button shape as a connector card, so it sits on the
    // same subgrid tracks and its button lines up with the Configure buttons.
    const card = document.createElement('div');
    card.className = 'card connector-card connector-suggest-card';

    const header = document.createElement('div');
    header.className = 'card-header';
    header.appendChild(DOMUtils.createIcon('bi bi-plug me-2 text-info'));
    header.appendChild(document.createTextNode(i18n.t('connectors.suggest_title')));

    const body = document.createElement('div');
    body.className = 'card-body d-flex flex-column';

    const desc = document.createElement('p');
    desc.className = 'text-muted small mb-2';
    desc.textContent = i18n.t('connectors.suggest_desc');
    body.appendChild(desc);

    const examples = document.createElement('p');
    examples.className = 'text-muted small mb-3';
    examples.textContent = i18n.t('connectors.suggest_examples');
    body.appendChild(examples);

    const link = document.createElement('a');
    link.href = url;
    link.target = '_blank';
    link.rel = 'noopener';
    link.className = 'btn btn-sm btn-outline-primary w-100 mt-auto';
    link.appendChild(DOMUtils.createIcon('bi bi-lightbulb me-1'));
    link.appendChild(document.createTextNode(i18n.t('connectors.suggest_btn')));
    body.appendChild(link);

    card.appendChild(header);
    card.appendChild(body);
    col.appendChild(card);
    return col;
}

function _bindConnectorEvents(c) {
    const configureBtn = document.querySelector(`.connector-configure-btn[data-connector="${c.name}"]`);
    const panel = document.getElementById(`connector-panel-${c.name}`);
    if (configureBtn && panel) {
        configureBtn.addEventListener('click', () => {
            const open = panel.style.display === 'none';
            panel.style.display = open ? 'block' : 'none';
            // A closed card ends at its Configure button rather than spanning the panel track
            document.getElementById(`connector-card-${c.name}`)?.classList.toggle('is-open', open);
        });
    }

    const testBtn = document.querySelector(`.connector-test-btn[data-connector="${c.name}"]`);
    if (testBtn) testBtn.addEventListener('click', () => _testConnector(c.name));

    const connectionTestBtn = document.querySelector(`.connector-connection-test-btn[data-connector="${c.name}"]`);
    if (connectionTestBtn) {
        connectionTestBtn.addEventListener('click', () => _testConnectorConnection(c.name, _connectorUI(c.name).connectionField));
    }

    const healthBtn = document.querySelector(`.connector-health-btn[data-connector="${c.name}"]`);
    if (healthBtn) healthBtn.addEventListener('click', () => _runHealthCheck(c.name));

    const saveBtn = document.querySelector(`.connector-save-btn[data-connector="${c.name}"]`);
    if (saveBtn) saveBtn.addEventListener('click', () => _saveConnector(c.name));

    document.querySelectorAll(`.connector-action-btn[data-connector="${c.name}"]`).forEach(btn => {
        btn.addEventListener('click', () => _runConnectorAction(c.name, btn.dataset.action));
    });
    _refreshConnectorStatus(c.name);
}

function _setResultMessage(resultDiv, text, cssClass, iconClass) {
    DOMUtils.clear(resultDiv);
    const span = document.createElement('span');
    span.className = cssClass;
    if (iconClass) span.appendChild(DOMUtils.createIcon(`${iconClass} me-1`));
    span.appendChild(document.createTextNode(text));
    resultDiv.appendChild(span);
}

/**
 * "Unreachable", or the connector's own explanation of what that means for it.
 */
function _setUnreachable(name, resultDiv, detail) {
    const hintKey = _connectorUI(name).unreachableHintKey;
    if (hintKey) {
        _setResultMessage(resultDiv, i18n.t(`connectors.${hintKey}`), 'text-warning', 'bi bi-exclamation-triangle');
    } else {
        _setResultMessage(resultDiv, i18n.t('connectors.unreachable'), 'text-danger', 'bi bi-x-circle');
    }
    if (detail) {
        // The backend's own one-line reason (refused, timeout, TLS...), never a credential.
        const span = document.createElement('span');
        span.className = 'text-muted ms-1';
        span.textContent = `(${detail})`;
        resultDiv.appendChild(span);
    }
}

function _setResultSpinner(resultDiv, text) {
    DOMUtils.clear(resultDiv);
    const span = document.createElement('span');
    span.className = 'text-muted';
    const spinner = document.createElement('div');
    spinner.className = 'spinner-border spinner-border-sm me-1';
    span.appendChild(spinner);
    span.appendChild(document.createTextNode(text));
    resultDiv.appendChild(span);
}

async function _testConnector(name) {
    const urlInput  = document.getElementById(`connector-url-${name}`);
    const resultDiv = document.getElementById(`test-result-${name}`);
    if (!urlInput || !resultDiv) return;

    const url = urlInput.value.trim().replace(/\/+$/, '');
    if (!url) {
        _setResultMessage(resultDiv, i18n.t('connectors.url_required'), 'text-danger');
        return;
    }

    _setResultSpinner(resultDiv, i18n.t('connectors.testing'));

    // The URL plus the connector's fields as typed, so a probe can use the credentials in the
    // form. A blank secret means "use the stored one" - the backend only does so for the
    // saved URL.
    const payload = { url };
    document.querySelectorAll(`.connector-field-input[data-connector="${name}"]`).forEach(input => {
        payload[input.dataset.field] = input.dataset.checkbox ? input.checked : input.value.trim();
    });

    const result = await fetchJSONOnce(`/api/connectors/${name}/health`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    }).catch(() => null);

    if (!result) {
        _setResultMessage(resultDiv, i18n.t('connectors.health_error'), 'text-danger');
    } else if (result.reachable) {
        _setResultMessage(resultDiv, i18n.t('connectors.reachable'), 'text-success', 'bi bi-check-circle');
    } else {
        _setUnreachable(name, resultDiv, result.error);
    }
}

/** Probe the connection picked on the card (the saved connection, with its stored credentials). */
async function _testConnectorConnection(name, field) {
    const select    = document.getElementById(_fieldInputId(name, field));
    const resultDiv = document.querySelector(`[data-connection-result="${name}"]`);
    if (!select || !resultDiv) return;
    if (!select.value) {
        _setResultMessage(resultDiv, i18n.t('connectors.mqtt_connection_required'), 'text-danger');
        return;
    }
    _setResultSpinner(resultDiv, i18n.t('connectors.testing'));
    const result = await fetchJSONOnce(appUrl('/api/mqtt-connections/health'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: select.value }),
    }).catch(() => null);

    if (!result) {
        _setResultMessage(resultDiv, i18n.t('connectors.health_error'), 'text-danger');
    } else if (result.reachable) {
        _setResultMessage(resultDiv, i18n.t('connectors.reachable'), 'text-success', 'bi bi-check-circle');
    } else {
        _setResultMessage(resultDiv, i18n.t('connectors.mqtt_test_offline_hint'), 'text-warning', 'bi bi-exclamation-triangle');
        if (result.error) {
            const span = document.createElement('span');
            span.className = 'text-muted ms-1';
            span.textContent = `(${result.error})`;
            resultDiv.appendChild(span);
        }
    }
}

async function _runHealthCheck(name) {
    const resultDiv = document.getElementById(`test-result-${name}`);
    if (resultDiv) _setResultSpinner(resultDiv, i18n.t('connectors.checking_health'));

    const health = await fetchJSONOnce(`/api/connectors/${name}/health?fresh=1`).catch(() => null);
    if (!health) {
        if (resultDiv) _setResultMessage(resultDiv, i18n.t('connectors.health_error'), 'text-danger');
        return;
    }

    if (!health.reachable) {
        if (resultDiv) _setUnreachable(name, resultDiv, health.error);
    } else {
        if (resultDiv) _setResultMessage(resultDiv, i18n.t('connectors.reachable'), 'text-success', 'bi bi-check-circle');
    }
    _refreshConnectorStatus(name);

    for (const [slug, result] of Object.entries(health.modules || {})) {
        const badge = document.getElementById(`health-${name}-${slug}`);
        if (!badge) continue;
        badge.textContent = result.ok ? '✓' : '✗';
        badge.className = `connector-module-health badge small align-self-center ${result.ok ? 'bg-success' : 'bg-danger'}`;
        const titleParts = [result.detail || ''];
        if (result.url) titleParts.push(result.url);
        badge.title = titleParts.join('\n');
    }
}

async function _saveConnector(name) {
    const urlInput   = document.getElementById(`connector-url-${name}`);
    const labelInput = document.getElementById(`connector-label-${name}`);
    const enabledChk = document.getElementById(`connector-enabled-${name}`);
    const saveBtn    = document.querySelector(`.connector-save-btn[data-connector="${name}"]`);

    const modules = {};
    document.querySelectorAll(`.connector-module-toggle[data-connector="${name}"]`).forEach(chk => {
        modules[chk.dataset.module] = { enabled: chk.checked };
    });

    const payload = {
        enabled: enabledChk ? enabledChk.checked : undefined,
        modules,
    };
    // A connector with hideUrl (no urlInput) simply omits `url` - the backend only touches
    // that field when the key is present in the payload, so its stored value (always '') is
    // left alone.
    if (urlInput) payload.url = urlInput.value.trim().replace(/\/+$/, '');
    if (labelInput) payload.label = labelInput.value.trim();

    // Only fields the connector declared, collected by their config key. A blank secret is
    // sent as an empty string and the backend reads that as "keep the stored value".
    document.querySelectorAll(`.connector-field-input[data-connector="${name}"]`).forEach(input => {
        payload[input.dataset.field] = input.dataset.checkbox ? input.checked : input.value.trim();
    });

    if (saveBtn) {
        saveBtn.disabled = true;
        DOMUtils.clear(saveBtn);
        const spinner = document.createElement('span');
        spinner.className = 'spinner-border spinner-border-sm';
        saveBtn.appendChild(spinner);
    }

    // Plain fetch rather than fetchJSONOnce: a refused save (400) carries its reason.
    const response = await fetch(resolveEndpoint(`/api/connectors/${name}/config`), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    }).catch(() => null);
    const body = response ? await response.json().catch(() => null) : null;
    const result = response && response.ok ? body : null;

    if (saveBtn) {
        saveBtn.disabled = false;
        DOMUtils.clear(saveBtn);
        saveBtn.appendChild(DOMUtils.createIcon('bi bi-floppy me-1'));
        saveBtn.appendChild(document.createTextNode(i18n.t('common.actions.save')));
    }

    if (!result) {
        const reasonKeys = {
            'client id already used on this connection': 'client_id_conflict',
            'unknown connection': 'mqtt_connection_unknown',
            'url is not a valid address': 'url_invalid',
            'url must not contain a user name or a password': 'url_with_credentials',
        };
        showMessage('error', i18n.t(`connectors.${reasonKeys[body && body.error] || 'save_error'}`));
        return;
    }

    showMessage('success', i18n.t('connectors.saved'));
    _updateStatusBadge(name, result);
    if (typeof updateObservatoryNavVisibility === 'function') updateObservatoryNavVisibility();
    if (typeof updateMqttPublishOptionVisibility === 'function') updateMqttPublishOptionVisibility();
    if (!_connectorUI(name).hideUrl) _runHealthCheck(name);
}

/** Repaint a card's Enabled / Installed / Not installed badge after a save. */
function _updateStatusBadge(name, state) {
    const badge = document.querySelector(`#connector-card-${name} .card-header .badge`);
    if (!badge) return;
    if (state.enabled) {
        badge.className = 'badge bg-success';
        badge.textContent = i18n.t('common.labels.enabled');
    } else if (state.installed) {
        badge.className = 'badge bg-secondary';
        badge.textContent = i18n.t('connectors.installed');
    } else {
        badge.className = 'badge bg-light text-dark border';
        badge.textContent = i18n.t('connectors.not_installed');
    }
}


// ── Observatory dispatcher ────────────────────────────────────────────────────

const _CONNECTOR_SCRIPTS = {
    allsky: appUrl('/static/js/connectors/allsky.js'),
};

const _CONNECTOR_LOADERS = {
    allsky: 'loadAllSkyObservatory',
};

const _CONNECTOR_CONTAINERS = {
    allsky: 'allsky-observatory',
};

const _CONNECTOR_ICONS = {
    allsky: 'bi-camera-video',
};

/** Enabled connectors whose data lands in the Observatory tab (declared via target_modules). */
function _feedsObservatory(c) {
    return Boolean(c && c.enabled && Array.isArray(c.target_modules) && c.target_modules.includes('observatory'));
}

function _ensureScript(src) {
    const version = document.querySelector('meta[name="app-version"]')?.content || '';
    const fullSrc = `${src}?v=${version}`;
    return new Promise((resolve, reject) => {
        if (document.querySelector(`script[src="${fullSrc}"]`)) { resolve(); return; }
        const s = document.createElement('script');
        s.src = fullSrc;
        s.onload = resolve;
        s.onerror = reject;
        document.head.appendChild(s);
    });
}

function _createConnectorContainer(parent, connector) {
    const id    = _CONNECTOR_CONTAINERS[connector.name] || `${connector.name}-observatory`;
    const label = connector.config?.label || connector.label;
    const icon  = _CONNECTOR_ICONS[connector.name] || 'bi-plug';

    DOMUtils.clear(parent);

    const wrapper = document.createElement('div');
    wrapper.className = 'shadow p-2 mb-3 rounded bg-sub-container sub-tab-content active';

    const h2 = document.createElement('h2');
    h2.appendChild(DOMUtils.createIcon(`bi ${icon} icon-inline text-info`));
    h2.appendChild(document.createTextNode(` ${label}`));
    wrapper.appendChild(h2);

    const inner = document.createElement('div');
    inner.id = id;
    const spinner = document.createElement('div');
    spinner.className = 'text-muted text-center py-4';
    const spinnerIcon = document.createElement('div');
    spinnerIcon.className = 'spinner-border spinner-border-sm';
    spinner.appendChild(spinnerIcon);
    inner.appendChild(spinner);
    wrapper.appendChild(inner);

    parent.appendChild(wrapper);
}

async function _loadConnectorScript(connector) {
    const src    = _CONNECTOR_SCRIPTS[connector.name];
    const loader = _CONNECTOR_LOADERS[connector.name];
    if (!src || !loader) return;
    await _ensureScript(src);
    if (typeof window[loader] === 'function') window[loader]();
}

async function _switchConnectorPanel(connector) {
    if (typeof stopAllSkyPolling === 'function') stopAllSkyPolling();
    const panel = document.getElementById('observatory-connector-panel');
    if (panel) _createConnectorContainer(panel, connector);
    await _loadConnectorScript(connector);
}

async function loadObservatory() {
    const container = document.getElementById('observatory-content');
    if (!container) return;

    const connectors = await fetchJSONOnce('/api/connectors').catch(() => []);
    // Only connectors that declare the Observatory as a target have a panel here: an enabled
    // MyAstroShine (Astrodex) or MQTT (standalone) connector must not get an empty sub-tab.
    const enabled = (connectors || []).filter(_feedsObservatory);

    if (enabled.length === 0) {
        DOMUtils.clear(container);
        const wrapper = document.createElement('div');
        wrapper.className = 'shadow p-2 mb-3 rounded bg-sub-container';
        const inner = document.createElement('div');
        inner.className = 'text-center py-4';
        inner.appendChild(DOMUtils.createIcon('bi bi-plug fs-2 d-block mb-2 opacity-50'));
        const msg = document.createElement('span');
        msg.className = 'text-muted';
        msg.textContent = i18n.t('observatory.not_configured');
        inner.appendChild(msg);
        wrapper.appendChild(inner);
        container.appendChild(wrapper);
        return;
    }

    if (enabled.length === 1) {
        _createConnectorContainer(container, enabled[0]);
        await _loadConnectorScript(enabled[0]);
        return;
    }

    // Multiple connectors - populate sub-tabs nav + render first connector
    const subtabsContainer = document.getElementById('observatory-subtabs-container');
    const subtabsEl        = document.getElementById('observatory-subtabs');
    if (subtabsContainer) subtabsContainer.style.display = '';
    if (subtabsEl) {
        DOMUtils.clear(subtabsEl);
        enabled.forEach((c, i) => {
            const li = document.createElement('li');
            li.className = 'nav-item';
            const link = document.createElement('a');
            link.className = `nav-link sub-tab-btn${i === 0 ? ' active' : ''}`;
            link.href = '#';
            link.dataset.observatoryConnector = c.name;
            link.appendChild(DOMUtils.createIcon(`bi ${_CONNECTOR_ICONS[c.name] || 'bi-plug'} icon-inline text-info`));
            link.appendChild(document.createTextNode(` ${i18n.t(`connectors.${c.name}_label`)}`));
            li.appendChild(link);
            subtabsEl.appendChild(li);
        });

        subtabsEl.querySelectorAll('[data-observatory-connector]').forEach(link => {
            link.addEventListener('click', async (e) => {
                e.preventDefault();
                subtabsEl.querySelectorAll('[data-observatory-connector]').forEach(l => l.classList.remove('active'));
                link.classList.add('active');
                const c = enabled.find(x => x.name === link.dataset.observatoryConnector);
                if (c) await _switchConnectorPanel(c);
            });
        });
    }

    DOMUtils.clear(container);
    const panel = document.createElement('div');
    panel.id = 'observatory-connector-panel';
    container.appendChild(panel);
    await _switchConnectorPanel(enabled[0]);
}

function updateObservatoryNavVisibility() {
    fetchJSONOnce('/api/connectors').then(connectors => {
        const hasEnabled = (connectors || []).some(_feedsObservatory);
        const navItem = document.getElementById('observatory-nav-item');
        if (navItem) navItem.style.display = hasEnabled ? '' : 'none';
    }).catch(() => {});
}
