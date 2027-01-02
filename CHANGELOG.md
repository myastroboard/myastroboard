# Changelog

All notable changes to MyAstroBoard are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project aims to
adhere to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Features

- None.

### Fixes

- None.

### Breaking changes

- None.

## 1.11.0 (2027-01-02)

### Features

- Instance identity: give your instance its own name, logo and short description, shown on the sign-in page, in the
  header and for the installed app (App settings -> Identity & sharing, [CONFIGURATION.md](docs/CONFIGURATION.md#instance-identity)).
- The week ahead: the next seven nights scored and compared, with the hours and the best targets of each, an optional
  "best night of the week" notification and a `best_night` Home Assistant sensor
  (Astrophotography -> Astro weather, [ASTROPHOTOGRAPHY.md](docs/ASTROPHOTOGRAPHY.md#week-outlook-weatherweek_outlookpy)).
- Public page: each member can open a page anyone can read without an account, with their Astrodex pictures (except the
  ones they exclude), filters, seven languages and a "tonight's sky" frame for other web sites. Off until the
  administrator, then the member, turn it on
  (App settings -> Identity & sharing, My settings -> Profile, [PUBLIC_PAGE.md](docs/PUBLIC_PAGE.md)).
- Planets: a score for each planet tonight, from the forecast seeing and its height, with the best moment to look
  (Astrophotography -> Planets, [ASTROPHOTOGRAPHY.md](docs/ASTROPHOTOGRAPHY.md#the-planetary-score-astroweatherplanetary_scorepy)).
- Calendar: planets and bright stars hidden by the Moon, and close pairs with a bright star, with the local time and the
  altitude to look at, and an optional notification for the remarkable ones. Adds the event type "Lunar Occultation" for the
  Lovelace card and MyAstroDisplay ([ASTROPHOTOGRAPHY.md](docs/ASTROPHOTOGRAPHY.md#conjunctions-and-occultations-astroweatherclose_approachespy)).
- Supernovae and novae: the stars that have just exploded, where each one is tonight, and an optional notification. Off
  until the administrator types the name the source asks for (App settings -> SkyTonight, then SkyTonight -> Supernovae and
  novae, [SKYTONIGHT.md](docs/SKYTONIGHT.md#new-supernovae-and-novae)).
- App settings: the long Configuration page is now three, **SkyTonight**, **Identity & sharing** and **Network**. Old
  bookmarks still work ([CONFIGURATION.md](docs/CONFIGURATION.md#app-settings-tab-layout)).
- MyAstroDisplay (myastrodisplay firmware): each event of the summary names its planets (`bodies`), for the screen to draw
  the right one ([MYASTRODISPLAY_API.md](docs/MYASTRODISPLAY_API.md)).
- Sky map, redrawn to be readable: the best targets only, one color and shape per kind of object, a slider to move through
  the night, your horizon, and the path of the target you select (SkyTonight -> Plot,
  [SKYTONIGHT.md](docs/SKYTONIGHT.md#sky-map)).

### Fixes

- Sky map: the constellation Bootes was listed twice in the filters.
- SkyTonight: objects less than one degree south of the celestial equator (M 2, M 77 and about 120 others) were placed as
  far north of it. Their altitude, score and framing are right after the next calculation.
- Calendar: oppositions and greatest elongations are dated to their exact moment; an opposition used to read "today" for
  ten days. A conjunction only counts as visible when both objects are up in a dark sky, no longer in daylight.
- Calendar: oppositions, greatest elongations and retrograde motions are worded properly in Spanish, German, Italian and
  Portuguese.
- Calendar: a New Moon is listed once, at its exact time, and no longer on two or three nights in a row.
- Translations: buttons and common labels (Save, Delete, Location, Seeing...) read the same on every page, and wrong ones
  are corrected, such as "Ahorrar" for Save in Spanish or "Stornieren" for Cancel in German.
  Machine-translated astronomy terms are corrected in Spanish, German, Italian and Portuguese, and Spanish and German now
  always use the formal address ("usted", "Sie").
  Portuguese is now Brazilian everywhere, no longer a mix of two variants ([7.TRANSLATIONS.md](docs/7.TRANSLATIONS.md#shared-texts)).
- Events banner: it keeps the same height from one event to the next, so the page below no longer moves up and down.
- Plan My Night: the projects up tonight and the equipment buttons are readable in the light theme, the yellow one of a
  previous plan above all, and so is the yellow "Wishlist" button everywhere.
- Wishlist: the objects, captured ones included, are readable in every theme, and so are the outlined buttons of every page
  and the "Add New Object" button of the Astrodex.
- Dark hours: the best imaging window, the Moon planner and the visibility calendars now count the whole night. They
  stopped at 18:00 and 06:00, which cut long winter nights short ([SKYTONIGHT.md](docs/SKYTONIGHT.md)).
- Reverse proxy: **turn off *Cache Assets* in NGINX Proxy Manager**, which the documentation advised until now. It gives
  members' pictures to people who are not signed in. A picture no longer carries a session cookie it could keep either
  ([6.REVERSE_PROXY.md](docs/6.REVERSE_PROXY.md#leave-the-cache-of-the-proxy-off)).
- Reverse proxy: data is now marked as private to whoever asked for it, so that a CDN told to cache everything does not
  hand it to somebody else. New guide for Cloudflare ([6.REVERSE_PROXY.md](docs/6.REVERSE_PROXY.md#behind-cloudflare)).
- Framing: the frame of a short lens no longer overflows the picture, which now goes up to 120 degrees wide, and its field
  of view is exact: it used to read up to 17 % too wide ([EQUIPMENT.md](docs/EQUIPMENT.md)).
- Windows: closing the sheet of a target, or a form, opened from another window brings that window back as you left it
  (a night of the week ahead, the year heatmap, an Astrodex sheet, the framing simulator).

### Breaking changes

- None.

## 1.10.3 (2026-12-30)

### Features

- Reverse proxy: App settings -> Configuration takes the address of your proxy, and its headers are then the only ones
  trusted, without a change to the compose file ([6.REVERSE_PROXY.md](docs/6.REVERSE_PROXY.md#step-3-trust-the-proxy-only)).
- Lighter server: ten fewer Python packages and about 40 MB less memory per process at start-up. matplotlib is now
  loaded with the first PDF, which takes a moment longer than the next ones.

### Fixes

- Astrodex: a picture can only use an image file uploaded by the same account, and never deletes, exports or, in private
  mode, shows the file of another one ([ASTRODEX.md](docs/ASTRODEX.md#picture-data-model)).
- Accounts: a change that fails to save is dropped at once, and preferences are checked field by field before they are
  stored ([AUTHENTICATION.md](docs/AUTHENTICATION.md#user-preferences)).
- Notifications: background alerts keep working for everyone after a member uses "Reset Defaults", and a problem with
  one account no longer stops the alerts of the others ([NOTIFICATIONS.md](docs/NOTIFICATIONS.md#push-scheduler-utilspush_schedulerpy)).
- Sessions: changes and archive downloads are accepted from MyAstroBoard's own pages only, not from another page open in
  the same browser; scripts and devices are unaffected ([6.REVERSE_PROXY.md](docs/6.REVERSE_PROXY.md#requests-from-other-pages)).
- Sessions: a new password, 2FA turned on or a restored backup signs the account out everywhere else, screens included for
  a password. Everyone signs in once again after the update ([AUTHENTICATION.md](docs/AUTHENTICATION.md#when-sessions-end)).
- Two-factor authentication: turning it on asks for the current password
  ([AUTHENTICATION.md](docs/AUTHENTICATION.md#setup-flow-my-settings---security)).
- Reverse proxy: only a plain path is used as a sub-path, and the session cookie is then limited to it
  ([6.REVERSE_PROXY.md](docs/6.REVERSE_PROXY.md#serving-under-a-sub-path)).
- App settings: the HTTPS-only session cookie applies at once whatever the number of workers, also behind a proxy whose
  headers are not trusted ([6.REVERSE_PROXY.md](docs/6.REVERSE_PROXY.md#settings-reference)).
- Backup: one backup or restore runs at a time, and a picture deleted meanwhile no longer stops the download
  ([CONFIGURATION.md](docs/CONFIGURATION.md#download-backup)).
- Restore: a failure changes nothing, pictures included; the page lists the accounts whose access is an earlier one, and
  screens disconnected since the backup stay so ([CONFIGURATION.md](docs/CONFIGURATION.md#restore-backup)).
- Restore: pictures lose their location, files of removed accounts are deleted, and *Trust proxy headers* stays as set on
  the host ([PRIVACY.md](docs/PRIVACY.md#photo-metadata)).
- Locations: an account only sees, and can only select, the locations an administrator gave it; the SkyTonight
  calculation log is now for administrators ([LOCATIONS.md](docs/LOCATIONS.md#what-an-account-sees)).
- Locations: after a location is moved or deleted, no result computed for its previous position is shown or kept
  ([CACHE_SYSTEM.md](docs/CACHE_SYSTEM.md#automatic-location-change-detection)).
- Logs: exact coordinates are masked, in the log file, the console and the export
  ([CONFIGURATION.md](docs/CONFIGURATION.md#export-logs)).
- MyAstroShine: a picture is sent without its location and notes, which the enhanced copy still gets from the original.
  Consumer: `myastroshine`, no change needed there ([MYASTROSHINE.md](docs/MYASTROSHINE.md#the-duplicated-picture)).
- Astrodex, Equipment, Community and Astrodex Stream: one member's incomplete or odd record no longer empties the page of
  the others; the record stays, with the unusable field empty ([DATABASE.md](docs/DATABASE.md#writing-data)).
- Astrodex, Observation Log and Equipment: texts that are too long and figures no night can reach are refused or left out
  of the totals ([ASTRODEX.md](docs/ASTRODEX.md#picture-data-model), [EQUIPMENT.md](docs/EQUIPMENT.md#equipment-sharing)).
- Plan My Night: the PDF export accepts any target or equipment name, `$` included
  ([PLAN_MY_NIGHT.md](docs/PLAN_MY_NIGHT.md#exports)).
- Object cards: a name that SIMBAD, Wikipedia or the sky image service refuses no longer pauses these lookups for everyone
  ([SKYTONIGHT.md](docs/SKYTONIGHT.md#sky-image)).
- Object cards: while SIMBAD is unavailable at CDS, its IDIA mirror is asked before the CfA one, which often leaves a
  request waiting for 10 seconds ([ASTRODEX.md](docs/ASTRODEX.md#catalogue-integration)).
- External services: the server follows a redirect on the same server only
  ([EXTENDING.md](docs/EXTENDING.md#the-other-hard-rule-one-way-out-to-the-network)).
- AllSky: the web address typed on the connector card is saved again; since 1.7.2 it was dropped, so a new install could
  not turn the connector on ([CONNECTORS.md](docs/CONNECTORS.md#settings)).
- App settings: the restart notice of the reverse proxy section shows only when a restart is needed, and its button is
  readable on a phone.
- Connectors: the test button of AllSky and MyAstroShine is for administrators and uses the port you typed; an AllSky
  that redirects to another server is reported by its health check ([CONNECTORS.md](docs/CONNECTORS.md#health-check)).
- Notifications: background alerts are sent through the push services of Apple, Google, Microsoft and Mozilla only
  ([NOTIFICATIONS.md](docs/NOTIFICATIONS.md#push-services)).
- Spaceflight: every picture, those of the events included, is stored and served by the server
  ([SPACEFLIGHT.md](docs/SPACEFLIGHT.md#image-caching)).
- Pictures: showing them now takes a bounded amount of memory; an upload over 100 MB, or with more pixels than the server
  can show, is refused with the reason ([ASTRODEX.md](docs/ASTRODEX.md#picture-size-limits)).
- Requests: each one has a size limit. Behind NGINX, set `client_max_body_size` to upload pictures above 1 MB
  ([6.REVERSE_PROXY.md](docs/6.REVERSE_PROXY.md#size-of-the-requests)).
- Astrodex Stream: phone pictures are shown upright ([ASTRODEX_STREAM.md](docs/ASTRODEX_STREAM.md)).
- AllSky: only the pictures and the timelapse are shown; a sign-in or error page of the camera is reported in the log
  ([CONNECTORS.md](docs/CONNECTORS.md#proxy)).
- Observation Log: an attachment opens under the type of its own file, and a very long name keeps its extension
  ([OBSERVATION_LOG.md](docs/OBSERVATION_LOG.md#attachments)).
- Files and data opened in their own tab are never read as a page of the app
  ([EXTENDING.md](docs/EXTENDING.md#pages-data-and-links)).
- Server: slow or idle connections no longer delay the other visitors
  ([6.REVERSE_PROXY.md](docs/6.REVERSE_PROXY.md#slow-connections)).
- Observation Log: a FITS import is much faster on a long log, and one that is too large is refused with the reason
  instead of being cut ([OBSERVATION_LOG.md](docs/OBSERVATION_LOG.md#import-from-fits-files)).
- Notifications: an account keeps its 10 most recent devices, and an outage of a push service no longer removes them
  or holds the alerts of the others ([NOTIFICATIONS.md](docs/NOTIFICATIONS.md#deliveries)).
- SkyTonight and Spaceflight: the reports load faster with a large Astrodex, and a slow translation service no longer
  holds the server ([API_ENDPOINTS.md](docs/API_ENDPOINTS.md)).
- External services: an answer that is endless, too large or not the expected data counts as a failure. The last good data
  stays, and the other features go on ([EXTENDING.md](docs/EXTENDING.md#the-other-hard-rule-one-way-out-to-the-network)).
- ISS and Tiangong: orbital elements that are damaged or those of another satellite are refused, and the next source is
  asked ([SPACEFLIGHT.md](docs/SPACEFLIGHT.md#tle-data)).
- Logs: while the launch data service asks MyAstroBoard to wait, a warning is no longer written every five minutes
  ([SPACEFLIGHT.md](docs/SPACEFLIGHT.md#rate-limiting)).
- Spaceflight: when the launch data service refuses part of a refresh, the lists and crews it did not send stay as they
  were instead of being emptied for hours ([SPACEFLIGHT.md](docs/SPACEFLIGHT.md#rate-limiting)).
- Spaceflight: one incomplete record no longer empties a list, and live videos no longer use up the quota of the launch
  service ([SPACEFLIGHT.md](docs/SPACEFLIGHT.md#video-urls)).
- SkyTonight: a calculation that fails is tried again after 5 minutes, then less and less often, instead of at once
  ([SKYTONIGHT.md](docs/SKYTONIGHT.md#scheduler)).
- MQTT: a message far too large for the connectors is skipped without being loaded in memory
  ([CONNECTORS.md](docs/CONNECTORS.md#sensor-data-module)).
- MyAstroShine: a return is now bound to the picture you sent; send again those opened before the update. Consumer:
  `myastroshine`, whose current versions keep working ([MYASTROSHINE.md](docs/MYASTROSHINE.md#enhanced-upload-signature)).
- MQTT: switching the connector off, or changing its broker, removes the user devices from the previous broker, and a
  deleted picture always leaves it. Consumer: `lovelace-myastroboard-card`, no change needed there
  ([HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md#privacy-and-security)).
- MQTT connections: a password is only used for the broker it was typed for, and asked again when the address changes;
  the state of the connector is for administrators ([HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md#mqtt-connections)).
- Connectors: an address with a user name and a password is refused, and those already saved lose them
  ([CONNECTORS.md](docs/CONNECTORS.md#secrets)).
- MyAstroDisplay: one network can no longer use up every pairing code, and codes claimed together stay within the number
  of screens per user ([MYASTRODISPLAY_API.md](docs/MYASTRODISPLAY_API.md#rate-limits)).
- Astrodex and Equipment: the other members no longer get your notes, and a picture attached from the Observation Log no
  longer takes those of the log ([ASTRODEX.md](docs/ASTRODEX.md#shared-items)).
- Equipment: stop sharing an item to delete it even when other members use it; a combination or a new plan only takes
  equipment that is yours or shared with you ([EQUIPMENT.md](docs/EQUIPMENT.md#equipment-sharing)).
- Astrodex Stream: the owner of a picture appears under the display name they chose, or not at all
  ([ASTRODEX_STREAM.md](docs/ASTRODEX_STREAM.md)).
- Accounts: two members can no longer appear under names that read the same, whatever the characters used
  ([COMMUNITY.md](docs/COMMUNITY.md#the-profile-my-settings---profile)).
- Configuration: saving a part of the settings leaves the Astrodex and Community sharing switches as they are
  ([CONFIGURATION.md](docs/CONFIGURATION.md#configuration-api)).
- Two-factor authentication: a code is accepted once, and somebody else's wrong codes no longer keep you out
  ([AUTHENTICATION.md](docs/AUTHENTICATION.md#login-flow)).
- Sign-in: a browser you signed in from keeps its own attempts, an IPv6 connection counts as one client, and the default
  password is reported whatever the account is called ([AUTHENTICATION.md](docs/AUTHENTICATION.md#security-notes)).
- Home Assistant panel: remote access through a proxy, a tunnel or Home Assistant Cloud no longer counts as a trusted
  network, so it asks for the code ([AUTHENTICATION.md](docs/AUTHENTICATION.md#trusted-networks)).
- Notifications: signing out stops them in that browser until you sign in there again, and a browser used by several
  members only shows those of the one signed in ([NOTIFICATIONS.md](docs/NOTIFICATIONS.md#push-subscription-flow)).
- Logs: each event is one line, tracebacks are marked with `| `, and very long messages are cut
  ([CONFIGURATION.md](docs/CONFIGURATION.md#log-levels)).
- Exports: a spreadsheet always shows the names of a CSV target list or plan as text
  ([EXPORTS.md](docs/EXPORTS.md#csv)).
- CI: the changelog is archived only after a release of this repository
  ([4.RELEASE.md](docs/4.RELEASE.md#step-3-automated-build-and-release)).

### Breaking changes

- None.

## 1.10.2 (2026-12-26)

### Features

- i18n: add Catalan (`ca`) as a seventh interface language, with a full UI translation, localized
  webmanifest and backend translation registry, by @albcn (#328, [7.TRANSLATIONS.md](docs/7.TRANSLATIONS.md)).

### Fixes

- Docker: on a Synology NAS, `PGID` is the group the data folder's access rights let write, usually 101
  (administrators), and the startup error now gives its reason ([1.INSTALLATION.md](docs/1.INSTALLATION.md#on-a-synology-nas-dsm-over-ssh)).
- Maps: the icons are back on every map background, after OpenStreetMap moved its icon set; they now ship with the
  application, so such a change can no longer remove them ([CACHE_SYSTEM.md](docs/CACHE_SYSTEM.md#map-tile-cache)).

### Breaking changes

- None.

## 1.10.1 (2026-12-22)

### Features

- None.

### Fixes

- Equipment: the "New ..." buttons are no longer cut off on a phone, and the Edit and Delete buttons of each card
  carry a label, in every tab.
- Navigation: on a phone, the open menu no longer touches the menu button.
- Docker: `PUID` / `PGID` run the application as a host user, which a Synology NAS needs; a data folder that is
  missing or not writable is now explained instead of looping on a Python error ([1.INSTALLATION.md](docs/1.INSTALLATION.md#on-a-synology-nas-dsm-over-ssh)).
- SkyTonight: with two server workers, the first calculation after a start no longer waits 10 minutes for a cache
  update that already finished in the other worker ([CACHE_SYSTEM.md](docs/CACHE_SYSTEM.md#3-cachecache_schedulerpy---background-task-management)).

### Breaking changes

- None.

## 1.10.0 (2026-12-17)

### Features

- SkyTonight: the altitude-vs-time chart also draws the Moon, the astronomical dusk and dawn, a "Now" line, and
  an hourly strip of forecast clouds and seeing ([SKYTONIGHT.md](docs/SKYTONIGHT.md#altitude-vs-time-chart)).
- SkyTonight and Wishlist: a 52-week visibility heatmap of many targets at once, with Full Moon weeks
  marked ([SKYTONIGHT.md](docs/SKYTONIGHT.md#year-visibility-heatmap)).
- SkyTonight: save the Deep Sky Objects filters as named views kept with your account, and put them back in
  one click ([SKYTONIGHT.md](docs/SKYTONIGHT.md#saved-filter-views)).
- Moon: a "Moon tonight" panel with the formations near the terminator, the libration and the next Lunar X and V,
  with whether you can see them ([ASTROPHOTOGRAPHY.md](docs/ASTROPHOTOGRAPHY.md#the-moon-tonight-astroweathermoon_physicalpy)).
- Astrophotography: a new Planets tab, with each planet tonight (best time, height, rise and set, magnitude,
  phase, size, Saturn's rings) and Jupiter's moons and their transits ([ASTROPHOTOGRAPHY.md](docs/ASTROPHOTOGRAPHY.md#planets)).
- Planets: a planetary imaging calculator for your equipment (sampling, disc size, rotation limit per video,
  capture area, Moon mosaic) and Normal / Diagonal / Newton views of Jupiter's moons
  ([ASTROPHOTOGRAPHY.md](docs/ASTROPHOTOGRAPHY.md#planetary-imaging-equipmentplanetary_imagingpy)).
- Observation Log: a session and each target keep their equipment as it was when chosen (optics, camera,
  image scale, field); editing the equipment later no longer rewrites the log ([OBSERVATION_LOG.md](docs/OBSERVATION_LOG.md#equipment-snapshot)).
- Events: the next Lunar X and V appear in the events calendar, with the best moment to watch them; new event type
  `Lunar X` for MQTT (lovelace-myastroboard-card) and MyAstroDisplay ([ASTROPHOTOGRAPHY.md](docs/ASTROPHOTOGRAPHY.md#special-phenomena)).
- SkyTonight: the calculation log leaves the SkyTonight sub-tab bar for *App settings -> Logs*, next to the system
  logs ([CONFIGURATION.md](docs/CONFIGURATION.md)).
- Observation Log: an optional per-filter breakdown on each target (filter, frames, sub-exposure), whose totals fill
  the target's frames and integration ([OBSERVATION_LOG.md](docs/OBSERVATION_LOG.md#entry-object-one-per-target)).
- SkyTonight and Plan My Night: tonight's Moon advice (galaxy night or narrowband night, with your filters), a
  "Suits tonight's Moon" filter, and galaxy / narrowband nights in the lunar calendar
  ([SKYTONIGHT.md](docs/SKYTONIGHT.md#moon-aware-filter-advice)).
- Exports to other tools: Plan My Night, the Wishlist and SkyTonight to N.I.N.A., Stellarium or CSV; a log target or an
  Astrodex object as an AstroBin acquisition CSV or a caption ([EXPORTS.md](docs/EXPORTS.md)).
- Plan My Night moves to the SkyTonight tab, after Comets, next to the tables that fill it; old links, startup
  preferences and notifications open it there ([PLAN_MY_NIGHT.md](docs/PLAN_MY_NIGHT.md)).
- Astrodex: a new Projects sub-tab for multi-night imaging projects: hours goal per filter, progress from the linked
  log entries, nights left this season, saved framing, and the projects up tonight in Plan My Night ([IMAGING_PROJECTS.md](docs/IMAGING_PROJECTS.md)).
- Observation Log: import FITS files. Only their headers are read, in the browser; nights, targets, filters
  and frames fill the log after a review ([OBSERVATION_LOG.md](docs/OBSERVATION_LOG.md#import-from-fits-files)).
- Demo mode: the refractor now has filters, logs its nights per filter and always runs an imaging project; the
  FITS import review and the SkyTonight export work for visitors, and an upgraded demo completes its 1.9 nights
  ([DEMO_MODE.md](docs/DEMO_MODE.md)).
- MyAstroDisplay (myastrodisplay firmware): the summary adds the next hours' weather, the darkness of the coming
  nights, tonight's best targets and planets, the Moon's phase direction and next phases, the next notable events,
  and an automatic page turn set in My screens ([MYASTRODISPLAY_API.md](docs/MYASTRODISPLAY_API.md#the-summary-payload)).

### Fixes

- Cards no longer cast a heavy coloured shadow when hovered, nor do the cards in windows and the main tab buttons.
- My settings: the startup tab list offers every tab and sub-tab again (SkyTonight, Community, Observatory, the
  newer Astrodex, Equipment and settings sub-tabs), hides the ones you turned off, and moves an old choice along.
- A window that refuses to close (click outside it, in the Observation Log for example) no longer throws a
  console error when it is closed during its bounce, and the bounce is visible again.
- SkyTonight: the altitude-vs-time chart keeps a usable height on a phone (it shrank to about 140 px).
- Spaceflight: the live launch webcast now plays in YouTube's privacy-enhanced mode (`youtube-nocookie.com`), so
  no YouTube cookie is set before the video is started ([PRIVACY.md](docs/PRIVACY.md#cookies)).
- 7Timer transparency was read upside down (its 1 is the clearest air, shown as "Very Poor"): it is now flipped
  on reception to the app's 1 = worst, 8 = best scale ([WEATHER.md](docs/WEATHER.md#transparency-scale-7timer)).
- SkyTonight: the Horsehead, Cave Nebula and Stephan's Quintet were listed twice, and Flame Nebula and Cocoon
  Galaxy named the wrong objects ([SKYTONIGHT.md](docs/SKYTONIGHT.md)).
- Documentation checked against the code and corrected across the guides (cache interval, weather alerts,
  SkyTonight rules, API fields, backups, privacy); see [docs/README.md](docs/README.md).

### Breaking changes

- None.

## 1.9.4 (2026-12-12)

### Features

- MyAstroDisplay: the summary carries the Sun and Moon altitude over 24 h (`sky_track`) and its labels, for the
  screen's new "Sun and Moon" page ([API](docs/MYASTRODISPLAY_API.md)).

### Fixes

- Meteor showers: the maximum is now computed from the IMO solar longitude (Geminids 2026: December 14, not 12),
  with IMO ZHRs, radiants and activity periods, and the Leonids added ([details](docs/ASTROPHOTOGRAPHY.md)).
- MyAstroDisplay: meteor showers and comets reach the screen at dusk of their night and stay listed until
  06:00, not at midday ([API](docs/MYASTRODISPLAY_API.md)).
- Night score: no longer "good" when one factor is poor - the weakest factor weighs half, dew risk lowers it,
  and an overcast low layer counts as fully cloudy; same value on every screen and on MQTT / MyAstroDisplay
  ([formula](docs/WEATHER.md#the-observation-score-single-source-of-truth)).

### Breaking changes

- None.

## 1.9.3 (2026-12-10)

### Features

- MQTT / Home Assistant: the next Full Moon's traditional name and supermoon / micromoon / Blue Moon flags are
  published as `next_full_moon` and `next_event` attributes, for lovelace-myastroboard-card
  ([HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md)).
- Astrodex Photo Map: Leaflet.markercluster 2.0.0, with smoother cluster animations and photo bubbles reachable by
  keyboard and named for screen readers; MapLibre GL JS 6.21.0 for the map backgrounds.
- MyAstroDisplay connector (off by default): pair a desk screen with a 6-digit code in My settings -> My screens; it
  polls a pre-computed summary of tonight through the versioned API `/api/myastrodisplay/v1/`. Each screen's orientation, brightness and night dimming are
  set from its card. Setup guide: [MYASTRODISPLAY.md](docs/MYASTRODISPLAY.md); API: [MYASTRODISPLAY_API.md](docs/MYASTRODISPLAY_API.md).

### Fixes

- Upcoming events: a Full Moon (or supermoon) no longer drops out of the timeline on its own evening once
  its exact peak time has passed ([ASTROPHOTOGRAPHY.md](docs/ASTROPHOTOGRAPHY.md#full-moons-astroweatherfull_moonspy)).
- Events: "next event" (events page, MQTT `next_event` used by lovelace-myastroboard-card) no
  longer picks a comet whose brightness peak is already past while it is still listed.
- Footer: the "Install app" button is now the same height as the language and theme pickers.
- Astrophotography: the "Your astro year is ready" banner is a dismissible alert, its close button stays in the
  top-right corner on a phone (#297).
- Footer: changing the language on a phone no longer leaves a blank screen until the next touch (#298).
- Language: after login, the account's language now applies to the whole page; static titles and tabs (My settings among
  them) could stay in the browser's language.
- My settings and Community -> Members: every sub-tab follows the App settings layout (light panel for the fields, buttons below it); the
  notification rows show their "Notify before" picker on the right again, as designed.
- Community: a member's pictures open in the Astrodex slideshow instead of a bare image page; their equipment shows
  as tiles like their badges.

### Breaking changes

- None.

## 1.9.2 (2026-11-24)

### Features

- Moon: supermoons, micromoons, Blue Moons and the traditional Full Moon names ("Beaver Supermoon") are
  computed and shown in the Moon report, the phase calendar and the upcoming events
  ([ASTROPHOTOGRAPHY.md](docs/ASTROPHOTOGRAPHY.md#full-moons-astroweatherfull_moonspy)).
- Equipment presets: Vaonis Atlas Twin, Unistellar Odyssey, Odyssey Pro, eVscope 2 and eQuinox 2, DWARFLAB Draco
  and Celestron Origin Mark II smart telescopes, each with its built-in camera and mount ([EQUIPMENT.md](docs/EQUIPMENT.md#bundles-smart-telescopes)).
- Equipment presets: ZWO Seestar TC20 tripod and TH10 tripod head accessories.
- Equipment presets: 43 more common items - Celestron C6 / C9.25 / C11 and EdgeHD 9.25 / 11, William Optics
  and Sky-Watcher refractors and Newtonians, ZWO and Player One cameras, Canon, Nikon and Sony camera bodies,
  ZWO, Sky-Watcher and Celestron mounts.
- Equipment presets are now edited as one small file per gear type and manufacturer under
  `presets/equipment/`, with JSON Schemas and a checking script run in CI
  ([EQUIPMENT.md](docs/EQUIPMENT.md#adding-or-editing-a-preset)).

### Fixes

- ISS / CSS trackers: a Celestrak overload (HTTP 5xx) no longer needs an admin to clear it; Celestrak is
  asked again on its own after 6 h, 12 h, then 24 h ([SPACEFLIGHT.md](docs/SPACEFLIGHT.md#tle-data)).
- Equipment presets: a Vespera II created from its preset no longer shows a payload warning for its own
  built-in mount ([EQUIPMENT.md](docs/EQUIPMENT.md#preset-field-reference)).

### Breaking changes

- None.

## 1.9.1 (2026-11-18)

### Features

- Lighter and faster server: one process with request threads on small hosts (about 200 MB less memory),
  two from 2 CPUs and 4 GB, and pages stay quick during SkyTonight calculations
  ([docs/1.INSTALLATION.md](docs/1.INSTALLATION.md#workers-and-threads)).
- New smart telescope presets: Seestar S50 Pro and S30 Plus, Vaonis Vespera 3, Vespera Pro 2 and Atlas
  ([docs/EQUIPMENT.md](docs/EQUIPMENT.md#bundles-smart-telescopes)).
- Framing simulator: galaxies are outlined by their catalogue ellipse and orientation, and zoom buttons
  sharpen the sky image around small fields ([docs/SKYTONIGHT.md](docs/SKYTONIGHT.md#framing-simulator)).

### Fixes

- Smart telescopes added from the Equipment tab now get their built-in camera and a combination, so the
  framing simulator can show their field; Seestar frames are drawn in portrait, as the device records
  ([docs/EQUIPMENT.md](docs/EQUIPMENT.md#bundles-smart-telescopes)).
- The framing simulator lists the combinations it cannot show with what each one lacks, and a link to
  edit them ([docs/SKYTONIGHT.md](docs/SKYTONIGHT.md#framing-simulator)).
- Aurora forecast on phones: each time slot's header wraps instead of overflowing, and the Kp value fits
  in narrow columns.
- Astro weather no longer falls back to its reduced forecast for some locations: it stopped requesting
  unused upper-air variables, one of which made Open-Meteo answer with an error.
- The weather forecast decodes again on humid nights: a fractional fog percentage made the fast decoder
  fail and fall back to the slower JSON request, which drops several variables.
- SkyTonight no longer stops calculating until the next restart after a worker was killed for lack of
  memory (every run then failed with "Working outside of application context").
- Signing in at a local `http://` address works again with the HTTPS-only session cookie on: the page
  no longer reloads forever ([docs/6.REVERSE_PROXY.md](docs/6.REVERSE_PROXY.md)).
- Demo mode: `/login?signin` shows the sign-in form again in a browser already browsing the demo
  ([docs/DEMO_MODE.md](docs/DEMO_MODE.md)).
- My astro year: format, theme and signature are chosen once for the whole slideshow and apply to the
  preview, "This screen" and "All screens" alike ([docs/MY_PROGRESS.md](docs/MY_PROGRESS.md)).
- Community, Astrodex, Catalogue Collection, Observation Log and montages: pictures load as small
  previews instead of full-size astrophotos, so these pages open quickly and scroll smoothly
  ([docs/COMMUNITY.md](docs/COMMUNITY.md)).

### Breaking changes

- None.

## 1.9.0 (2026-11-17)

### Features

- My Progress: a "My astro year" review of any year, screen by screen and each one shareable, highlighted
  from 1 December to 15 January; badges earned from your log, seasonal challenges and a Messier marathon
  planner for your latitude in Astrodex -> Progress ([docs/MY_PROGRESS.md](docs/MY_PROGRESS.md)).
- Phones: each row of sub-tabs becomes one menu button showing the current sub-tab, instead of pills that
  wrapped over half the screen ([docs/MOBILE.md](docs/MOBILE.md)).
- Profiles and Community: a display name and picture shown wherever others see you, and a Community tab
  (opt-in) with a member directory, profiles, an activity feed and shared "together" totals, never a
  ranking; also a step of the first-run wizard ([docs/COMMUNITY.md](docs/COMMUNITY.md)).
- Privacy: optionally publish your own privacy notice (an address, or a text served at `/privacy`), linked from
  the login page, the footer and My settings -> Security; and clean the location data still in pictures uploaded
  before 1.6.4, in App settings -> Configuration ([docs/PRIVACY.md](docs/PRIVACY.md#publishing-your-privacy-notice)).
- A cleaner footer (logo, version, links, compact language and theme pickers, readable in every theme),
  and a language picker on the login page ([docs/USER_SETTINGS.md](docs/USER_SETTINGS.md)).
- Documentation: the guides are now a searchable website, [docs.myastroboard.org](https://docs.myastroboard.org/),
  starting with a visual tour of the application.

### Fixes

- Interface texts that still sent you to "Parameters -> Advanced" now name the current screens (App settings ->
  Configuration or Connectors), and the My settings -> Notifications messages, the meteor shower / comet lead time
  ("2 days") and the footer theme picker are translated in every language.

### Breaking changes

- None.

## 1.8.3 (2026-11-13)

### Features

- Share card: a short note under the MyAstroBoard signature option explains that keeping it helps others discover the project.

### Fixes

- Object images: the cache of DSS2 thumbnails (Astrodex Collection, object details) is now capped at 200 MiB, oldest first ([docs/ASTRODEX.md](docs/ASTRODEX.md)).
- Demo mode: logged nights older than 60 days are removed with the Astrodex items they added, so the demo no longer grows on disk ([docs/DEMO_MODE.md](docs/DEMO_MODE.md)).
- Sky images: the fallback used when CDS hips2fits is down now renders in bands, using about 110 MB instead of 1.3 GB for a large picture, so small servers no longer kill the worker mid-download.
- Observation Log: an entry's object type and constellation are now translated.
- Parameters -> Logs: the Delete logs button now asks for confirmation, and its messages are translated.
- Demo mode: Astrodex pictures that could not be downloaded are retried on later checks, and constellations are stored as full names so they are translated (Astrodex, Plan My Night, Observation Log).
- Parameters -> Users: creating an account on a slow server no longer reports a failure when the account was in fact created, and the password is hashed before the database write lock is taken.
- Low memory: the startup log records the host's CPUs, memory and container limits, and Parameters -> Metrics warns below 1 GB (and says so when the metrics cannot be collected, instead of freezing); minimum requirements are documented ([docs/1.INSTALLATION.md](docs/1.INSTALLATION.md#system-requirements)).

### Breaking changes

- None.

## 1.8.2 (2026-11-11)

### Features

- Demo mode (`DEMO_MODE=true`): a public, read-only instance that fills itself with demo data and plans
  every night from SkyTonight. Installation guide in [docs/DEMO_MODE.md](docs/DEMO_MODE.md).
- Docker image now runs Python 3.15 (up from 3.14).

### Fixes

- Maps no longer fail with HTTP 502 on every tile not already cached: the map tile proxy could not read
  OpenStreetMap's responses since niquests replaced urllib3.
- A browser still signed in to a deleted (or restored-over) account is signed out at its next request instead
  of reading install data. See [docs/AUTHENTICATION.md](docs/AUTHENTICATION.md#sessions).
- Only admins can clear the Celestrak block of the ISS / CSS trackers, as documented; the button is hidden
  from other accounts.
- The setup wizard closes as soon as Skip, Skip all, Finish or "Go to SkyTonight" is clicked, instead of
  staying on screen until its choice was saved (a second click then skipped a step or saved twice).
- The HTTPS-only session cookie can no longer be turned on from a plain-HTTP page, where the browser would
  drop it and lock the admin out. Recovery steps in [docs/6.REVERSE_PROXY.md](docs/6.REVERSE_PROXY.md).

### Breaking changes

- None.

## 1.8.1 (2026-11-11)

### Features

- None.

### Fixes

- DSS2 sky images (object thumbnails, framing backgrounds) fall back to mirrors of the survey (ESA, MAST, CSIRO,
  China-VO) when CDS hips2fits is down; cards show a placeholder when no server answers. See
  [docs/SKYTONIGHT.md](docs/SKYTONIGHT.md#sky-image).
- Object information falls back to the SIMBAD mirrors (CfA Harvard, IDIA) when CDS SIMBAD is down, and its sources
  line now says when the data comes from the local catalogue instead of SIMBAD.

### Breaking changes

- None.

## 1.8.0 (2026-11-10)

### Features

- Framing simulator: see what your sensor frames on a deep-sky target, over a real image of the sky, with rotation,
  comparison of up to three equipment combinations and PNG export - from SkyTonight, the Wishlist, Plan My Night and
  Astrodex. See [docs/SKYTONIGHT.md](docs/SKYTONIGHT.md#framing-simulator).
- Share cards: turn an Astrodex picture (with its acquisition details), a logged session, tonight's sky or an upcoming
  event into a ready-to-post image in the social-network formats (4:5, 1:1, 16:9, 9:16), made in the browser and
  never showing your location. See [docs/SHARE_CARDS.md](docs/SHARE_CARDS.md).

### Fixes

- Map tiles: a failure while reading a tile from OpenStreetMap no longer returns a server error; the
  cached tile is served instead, as for any other upstream failure.

### Breaking changes

- None.

## 1.7.4 (2026-10-23)

### Features

- None.

### Fixes

- Security: Pillow updated to 13.0.0, which fixes several image-decoding vulnerabilities (JPEG, TIFF, PDF, GIF, BMP);
  astropy, pandas, SQLAlchemy and alembic also updated to their latest releases.

### Breaking changes

- None.

## 1.7.3 (2026-10-10)

### Features

- Maps: OpenStreetMap vector maps drawn in the browser, with light, dark and night vision red styles, loaded and
  cached by the server instead of Esri tiles - see [docs/CACHE_SYSTEM.md](docs/CACHE_SYSTEM.md#map-tile-cache).

### Fixes

- Astrodex photo map: the mouse wheel scrolls the page again; it zooms the map only after a click on it.
- *What's new* window: the release just published is listed again instead of "could not be loaded" (its changelog
  entries are read from the release tag's Unreleased section, archived only after tagging).
- Screen-reader labels (close buttons, menu toggle, language and theme pickers, sky widget, photo slideshow arrows,
  location order buttons) are now translated instead of always English.
- SkyTonight deep-sky and comet lists load in well under a second again instead of timing out with "Failed to
  load SkyTonight results" on slow disks (Docker Desktop on Windows).
- SkyTonight sky map: opens about three times faster, and its filters respond at once, with a thousand or more
  targets plotted.

### Breaking changes

- None.

## 1.7.2 (2026-10-08)

### Features

- Parameters: MQTT brokers are now shared connections, managed in Configuration and picked by the MQTT / Home Assistant
  connector; an existing broker setup is migrated automatically - see [docs/HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md#mqtt-connections).
- Parameters: sub-tabs reordered (Locations, Configuration, Connectors, Logs, Users, Metrics, Backup / Restore); Log export
  now sits under Logs.
- Connectors: the "Display name" field only shows on connectors with an Observatory panel (AllSky), the only place it
  is used.
- Observatory: AllSky sensor data now arrives over MQTT from AllSky's Publish Data module (v2024.12 and v2026), on a shared
  MQTT connection; v2026's shared environment sensor is shown first - see [docs/CONNECTORS.md](docs/CONNECTORS.md#sensor-data-module).

### Fixes

- Saving the Parameters -> Configuration settings no longer resets the connector settings (AllSky URL, MQTT broker).
- Observatory: AllSky sensor card shows a dome temperature (Dew Heater ambient, else the fan's control temperature) with the fan threshold on the fan row; the camera sensor `TEMPERATURE_C` `0` placeholder is hidden - see [docs/CONNECTORS.md](docs/CONNECTORS.md).

### Breaking changes

- AllSky connector: sensor data no longer reads the Export module file (`export_json_path` is gone). Pick an MQTT
  connection in the *Sensor data* module and set up AllSky's Publish Data module as the card shows.

## 1.7.1 (2026-10-04)

### Features

- Observatory: AllSky sensor card shows the Fans module (state, PWM duty %, temperature and threshold, up to two fans).

### Fixes

- AllSky connector supports AllSky v2026.10 as well as v2024.12 (auto-detected); the card explains the Export
  module setup - see [docs/CONNECTORS.md](docs/CONNECTORS.md#allsky-versions).
- AllSky sensor data no longer stays empty forever when the first read failed (e.g. Export file not written yet):
  the cached reading now expires after 5 minutes, or 1 minute when empty.
- Connector cards: *Configure* buttons line up across a row, and an open settings panel starts right
  under its button instead of below a gap when a neighbouring card is taller.

### Breaking changes

- None.

## 1.7.0 (2026-10-02)

### Features

- Footer update notice opens a *What's new* window listing the changelog entries since the installed version,
  with breaking changes gathered on top, instead of linking straight to GitHub.
- Storage moves from JSON files to a SQLite database (`data/myastroboard.db`) with versioned schema
  migrations; existing data is imported, verified and archived automatically on first start - see
  [docs/DATABASE.md](docs/DATABASE.md).
- `backend/db/manage.py` command line for recovery (reset a password, disable 2FA) without editing files.
- Parameters -> Metrics gets a Database block: schema version, size, journal mode, integrity check.
- Parameters -> Backup / Restore shows the 1.7 upgrade archive (`data/backups/`) and deletes it once no longer needed.

### Fixes

- None.

### Breaking changes

- One-way data migration: once 1.7 has started, going back to 1.6 means restoring
  `data/backups/pre-1.7-*.zip`. Hand-editing `users.json`/`config.json` is replaced by the
  `manage.py` command line and the Admin backup/restore.

## 1.6.8 (2026-09-30)

### Features

- None.

### Fixes

- Home Assistant sidebar panel (ingress): requests from the Supervisor were refused (404 on every page)
  because gunicorn reports its IPv4 address in IPv6 form (`::ffff:172.30.32.2`).

### Breaking changes

- None.

## 1.6.7 (2026-09-30)

### Features

- Sub-path support: MyAstroBoard runs under a path prefix (Home Assistant sidebar panel via ingress,
  or `X-Forwarded-Prefix` behind a reverse proxy), with a new *External base URL* setting.

### Fixes

- Parameters: the log retention setting moved from *Privacy & search engines* to *Log export*, next to
  the log levels.

### Breaking changes

- None.

## 1.6.6 (2026-09-29)

### Features

- Logs: the log file and console levels are set in Parameters -> Log export and apply without a
  restart (e.g. in the Home Assistant app); `LOG_LEVEL` / `CONSOLE_LOG_LEVEL` still override them.

### Fixes

- Setup wizard: on a fresh install it no longer closes by itself a moment after opening, when the
  start page loads.
- Docker: stopping the container is now a clean shutdown (exit code 0, within the 10 s stop timeout)
  instead of a kill, so the Home Assistant app no longer shows "Error" after being stopped.
- Fresh install: no more "Could not attribute location ... circular import" warning at first start.
- Docker: the app now listens on IPv6 as well as IPv4, so it is reachable through names that
  resolve to IPv6, such as `homeassistant.local` in the Home Assistant app's "Open web UI" link.

### Breaking changes

- None.

## 1.6.5 (2026-09-29)

### Features

- None.

### Fixes

- Docker: the image now declares its own `HEALTHCHECK` (on `/health`), no longer only in
  `docker-compose.yml`.
- Docker (amd64): the app no longer crashes at startup on VMs with a generic CPU model (e.g.
  Proxmox `kvm64`, the Home Assistant OS VM default); NumPy is rebuilt for older CPUs.

### Breaking changes

- None.

## 1.6.4 (2026-09-28)

### Features

- Privacy: new [Privacy & GDPR](docs/PRIVACY.md) guide for instance operators, with a data inventory
  and a privacy notice template.
- Privacy: users can download all their data as a ZIP (My Settings -> Security); admins can do it
  for any user.
- Privacy: log lines are kept 90 days by default, configurable in Parameters -> Advanced.
- Security: password sign-in is throttled after repeated failures (`429` with `Retry-After`).
- Privacy: the Astrodex photo map is private by default on new installs; existing installs keep their setting.

### Fixes

- Deleting a user now removes all their files (equipment, observation sessions and attachments,
  plans, wishlist), not only the Astrodex.
- Uploaded pictures (Astrodex, session attachments, MyAstroShine returns) are stripped of EXIF/GPS
  metadata, losslessly; image uploads that are not real images are rejected.
- CI: the CHANGELOG check no longer fails when the base branch moves while the job runs.
- Docker: the entrypoint now follows `DATA_DIR` instead of assuming `/app/data` (needed by the
  Home Assistant app).

### Breaking changes

- None.

## 1.6.3 (2026-09-25)

### Features

- None.

### Fixes

- Release process: `v1.6.2`'s Docker image was built from the commit just before the `VERSION`
  bump, so the running app reported itself as `1.6.1` even though it was published under the
  `1.6.2`/`latest` tags. This release has no functional changes beyond correcting that mismatch -
  if you're on a correctly-versioned `1.6.2` already, there is nothing new for you here.

### Breaking changes

- None.

## 1.6.2 (2026-09-25)

### Features

- None.

### Fixes

- MQTT / Home Assistant `next_event` sensor: `title`/`description` were silently composed in
  English regardless of the viewer's language (the connector never had a `language` setting to
  begin with). Now hardcoded English on purpose, with the event's raw variable piece
  (`eclipse_type`, `planet`/`planet2`, `shower_name`, `comet_name`) exposed as new attributes so
  MQTT consumers (e.g. a Lovelace card) can translate client-side instead of showing mixed-language
  text.
- Machine-translation bugs found while building that client-side translation table:
  `skytonight.type_ass` (an OpenNGC catalogue code, not a word) had been translated as slang for
  "buttocks" in `de`/`es`/`it`/`pt`, `de.json`'s `skytonight.type_open_cluster` read as an
  imperative ("open the cluster!") instead of the noun phrase, `de.json`'s `eclipse_type.total`/
  `.partial` used "Gesamt" (sum/aggregate) and an adverb instead of the astronomy adjectives, and
  `it`/`pt.json`'s entire `planets.*` namespace was left as literal English words. All corrected.

### Breaking changes

- None.

## 1.6.1 (2026-09-25)

### Features

- MQTT / Home Assistant board device: the update indicator is now a native Home Assistant
  `update` entity (installed/latest version, a link to the changelog) instead of a diagnostic
  binary sensor + a separate version sensor, so it shows up in HA's own Updates list and sidebar
  badge. No remote install (MyAstroBoard is a Docker image you update yourself), so there is no
  Install button - the entity is informational only.

### Fixes

- None.

### Breaking changes

- None.

## 1.6.0 (2026-09-23)

### Features

- Two-factor authentication (TOTP) available per account, off by default: an admin enables it
  instance-wide under Parameters -> Users (requires at least one trusted network), then each user
  opts in from My Settings -> Security. Setup shows a QR code plus the raw secret as a fallback.
- Trusted networks list (Parameters -> Users): CIDR blocks or IPs that skip the 2FA prompt;
  127.0.0.1 and ::1 are always trusted. An account can be restricted to sign in only from a
  trusted network (local vs. global scope), defaulting to global for every account.
- MQTT / Home Assistant connector (Parameters -> Connectors): publishes sky conditions, weather-
  for-astro numbers, upcoming events, a user's own activity (opt-in), the latest Astrodex picture
  and diagnostics as Home Assistant devices - publish-only, no YAML required. See
  [docs/HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md).
- Astrodex Stream connector (Parameters -> Connectors): a personal, auto-refreshing photo
  slideshow URL for Home Assistant's Generic Camera integration (or any still-image viewer),
  cropped to your chosen aspect ratio with an object-name-and-date banner. Every user gets their
  own signed URL; an admin can rotate the signing key at any time. See
  [docs/ASTRODEX_STREAM.md](docs/ASTRODEX_STREAM.md).

### Fixes

- Multi-worker reliability: the log file and its rotated backups no longer lose or reorder
  lines, and concurrent account changes (password, 2FA, push subscription) no longer undo each
  other.
- Astrodex, Observation Log, Wishlist and Plan My Night saves no longer overwrite each other when
  two saves for the same user land at the same time.
- Push notification keys, the default location, and connector credential migration are now
  created/migrated exactly once instead of racing across the two server workers.
- MyAstroShine handoff links can no longer be reused twice, and a failed enhancement can be
  retried with the same link. Visibility calendars and the SkyTonight target list now refresh
  correctly right after an edit or a dataset rebuild.
- Connector cards: the test button now sends the credentials as typed (never the stored ones),
  and a failed test shows why (refused, timeout, not authorized...) instead of a bare
  "Unreachable".
- Add additional tests to improve coverage

### Breaking changes

- Connector credentials (the MQTT password, the MyAstroShine token and signing secret) are now
  stored outside `config.json` and are no longer part of backups or the config export. Existing
  installs migrate automatically; after restoring a backup on another machine, re-enter the
  connector credentials once.

## 1.5.0 (2026-09-17)

### Features

- Session Analytics: new **Your Sky** sub-tab under Astrodex (lifetime/yearly/monthly
  integration hours, objects/constellations captured, integration over time, per-combination
  hours), a sky coverage map (captured objects on an RA/Dec chart, coloured by type or capture
  year), conditions-vs-results plots (ratings against logged seeing/transparency/SQM/Moon
  illumination), and a best-months chart (dark/moonless-dark hours per month) - all computed
  from the Observation Log.
- Headline figures plate: Astrodex, Observation Log and Your Sky now share one hero-figure-plus-
  context-row layout instead of a grid of identical stat cards.
- Wishlist sub-tab: objects you want to capture, with priority, notes and a progress bar; add
  from SkyTonight, the Catalogue Collection or the Beginner Catalog. Captured state is
  recomputed live from your log and Astrodex, duplicate detection is cross-catalogue, and the
  list is sorted by upcoming visibility by default. Private per user, included in backups.

### Fixes

- A zero-duration session displayed as a bare "0" with no unit.
- DMS-to-decimal coordinate conversion mis-signed a negative-zero degrees field (e.g.
  `-0d30m00s` came back as `+0.5` instead of `-0.5`).

### Breaking changes

- None.

## 1.4.3 (2026-09-13)

### Features

- Search-engine indexing is now off by default everywhere, including the login page, for
  privacy; an opt-in setting is available if you need it.

### Fixes

- Login page style issue on small mobile screens.

### Breaking changes

- None.

## 1.4.2 (2026-09-10)

### Features

- None.

### Fixes

- Duplicate notifications: with background Web Push active, N1-N9 alerts were delivered twice
  (once by the server-side push scheduler, once by the in-app poller). The in-app poller now
  steps aside whenever a working push subscription exists.
- The astronomical-night (N6) in-app message now matches the push wording exactly, including the
  dusk time, and fixes missing accents in the FR/ES/PT strings.
- Astrodex: the equipment combination dropdown is now sorted alphabetically; adding a new object
  opens its detail view immediately; fixed a false "already in your Astrodex" match between two
  different objects sharing a catalogue common name (e.g. NGC 6992 and NGC 6995, both "Eastern
  Veil").
- SkyTonight: the sky map's minimum-AstroScore slider now updates on release instead of on every
  step of the drag.

### Breaking changes

- None.

## 1.4.1 (2026-09-09)

### Features

- MyAstroShine integration: round-trip an Astrodex photo through
  [MyAstroShine](https://github.com/myastroboard/myastroshine) for re-processing and get the
  enhanced result back as a new picture on the same object - the original is never modified. New
  connector card (Parameters -> Connectors) with URL/token/signing secret and a reachability
  test; a "Send to MyAstroShine" action on any owned photo; the Astrodex view refreshes itself
  when you switch back. Pull-and-webhook architecture using a signed, single-use, 12-hour
  handoff token. See [docs/MYASTROSHINE.md](docs/MYASTROSHINE.md).

### Fixes

- Astrodex photo card and detail view now show the linked equipment combination name
  (previously could show no equipment at all when only a combination was set).
- The photo action row now wraps cleanly on narrow cards instead of overflowing.
- Offline page styling improved for responsiveness and accessibility.

### Breaking changes

- None.

## 1.4.0 (2026-09-03)

### Features

- Target visibility calendar: a 12-month heatmap of dark, observable and moonless-observable
  hours for a deep-sky object, opened from SkyTonight or an Astrodex item
  (`GET /api/skytonight/visibility-calendar`).
- Advanced SkyTonight filters: angular size, surface brightness, best altitude window, "fits my
  sensor" for a chosen equipment combination, and a maximum estimated integration time - all
  server-side, catalogue-wide (see [docs/EXPOSURE_CALC.md](docs/EXPOSURE_CALC.md)).
- Meridian flip estimator: mount profiles gain flip-required/tracking-allowance/duration fields;
  Plan My Night's timeline, optimizer preview and PDF export show a coloured flip indicator.
- Flip-aware schedule optimizer: when several targets become observable close together, the one
  whose meridian flip comes soonest is scheduled first.
- Lunar phase calendar: a full month calendar under "Moon next days" with a phase icon per day
  and near-new-moon nights shaded (`GET /api/moon/phase-calendar`).
- Plan My Night cleanup: removed the moon-calendar strip and seeing-forecast week (now covered
  by the Moon and Seeing Forecast tabs) and the now-unused `GET /api/moon/month-calendar`
  endpoint.

### Fixes

- Celestrak reliability: the ISS/CSS TLE is now downloaded once per cycle instead of once per
  location in multi-location setups, logging is more detailed when Celestrak is struggling, and
  the ISS/CSS fallback now actually falls back to mirror TLE sources.
- Mobile modals: the Back button / swipe-back now closes the open popup instead of switching
  tabs; fixed popups getting stuck open, frozen page scrolling, or a stray blur layer left
  behind; close buttons stay reachable on small screens; the equipment-set picker is now a
  proper trapped-focus dialog.
- Unified night score: the navbar widget, location switcher, Weather tab and "Score de la Nuit"
  cards now all show the same jet-stream-aware score (previously the switcher and Weather tab
  used a simpler score that could disagree by several points); fixed a 0-1 vs 0-100 scale bug in
  the transparency component that suppressed its contribution to the score.

### Breaking changes

- None.

## 1.3.2 (2026-08-29)

### Features

- UI: premium polish pass across cards, tabs, badges and modal/card composition.
- Maps: replaced CARTO tiles with no-key providers, with a persistent light/dark basemap switch
  on key maps.

### Fixes

- SkyTonight recommendation-panel thumbnail cards render as proper card image tops again.
- Mobile navbar: faster collapse/dropdown close by reducing/disabling costly animations.

### Breaking changes

- None.

## 1.3.1 (2026-08-29)

### Features

- Docker image now runs Python 3.14 (up from 3.13); the build no longer needs a C/Rust compiler
  toolchain, since every dependency ships a prebuilt wheel for it.

### Fixes

- Eclipse forecasts no longer show a finished eclipse as "next" for up to a day afterwards (the
  cache now expires when the eclipse ends), and an eclipse in progress no longer disappears at
  its midpoint.
- Solar/lunar eclipse dates now show a year whenever the eclipse isn't in the current year,
  instead of an ambiguous day/month-only date.
- Eclipse push notifications (N4/N5, "eclipse peak in X minutes") now actually fire - they were
  reading a cache key that no longer existed and silently skipped every cycle.

### Breaking changes

- None.

## 1.3.0 (2026-08-04)

### Features

- Observation Log: new sub-tab (Astrodex, next to Plan My Night) - a private, per-night record
  of what you actually captured. A session holds the date, real start/end times, location,
  equipment combination and sky conditions; each entry records frame count, sub-exposure,
  integration minutes, a 0-5 rating and notes, with the shared altitude-vs-time chart. An entry
  with a frame count auto-registers its target in Astrodex; attaching the photo stays a manual
  step. Plan My Night gains a "Log this session" button. Sessions are private and included in
  the admin backup ZIP. See [docs/OBSERVATION_LOG.md](docs/OBSERVATION_LOG.md).
- Observation Log, since shipping: night start/end carried over from imported plans, a
  redesigned "Add target" search, auto-filling frame count/sub-exposure/integration fields,
  photo thumbnails on entries, average rating as the 4th header stat, PDF export (single session
  or the whole log), a "Logged on <date>" backlink from Astrodex, multi-night sessions with
  per-night conditions, and generic session attachments (guiding graphs, subframe logs...).
- Astrodex: picture exposure fields (Frames / Exposure time / Integration) are now structured
  and auto-fill each other; new "Milky Way", "Nightscape / Wide-field" and "Star Trail" types.

### Fixes

- Admin-created or reset passwords now enforce the same 6-character minimum as self-service
  password changes.
- Input validation audit: SkyTonight observability constraints, equipment profile numeric
  fields, the AllSky connector's date parameter, and notification lead-time/Kp-threshold
  preferences are now range/format-checked server-side (some previously accepted values the UI
  would never send).
- Equipment combinations can no longer be deleted while referenced by an Observation Log
  session.
- Comet peak calculation switched from perihelion peak to brightness peak; notable comet events
  now flag (instead of silently disappearing) when a target never clears the site's
  altitude/airmass constraint.

### Breaking changes

- None.

## 1.2.1 (2026-07-30)

### Features

- External aliases support for SIMBAD-resolved stars in Astrodex.

### Fixes

- Moon glow animation dimensions.

### Breaking changes

- None.

## 1.2.0 (2026-07-22)

### Features

- Multi-location profiles: admins create up to 5 location presets (coordinates, timezone,
  Bortle/SQM, custom horizon profile) and attribute them to users; each user picks a default and
  switches the active location instantly from the sky status widget - forecasts, SkyTonight,
  ISS/CSS passes, events and notifications all follow, with per-location warm caches. See
  [docs/LOCATIONS.md](docs/LOCATIONS.md) and [docs/CACHE_SYSTEM.md](docs/CACHE_SYSTEM.md).
- Equipment combinations replace "telescope-only" as the core planning unit: SkyTonight and Plan
  My Night now compute against the full combination (telescope, camera, mount, guide...), and a
  combination can be linked to a photo. Combination-aware SkyTonight recommendations
  (`/api/skytonight/combination-recommendations`, renamed from `telescope-recommendations`)
  score camera-only rigs too.
- Astrodex: photos link to location, combination and your own rating; a new World Photo Map
  shows your capture spots (manual GPS override supported), and a new Catalogue Collection
  sub-tab shows a full catalogue (Messier, Caldwell, Herschel 400, Sharpless, NGC, Solar System)
  as a wall of cards - captured objects in colour, the rest behind a DSS2 preview - with
  search/filter/sort and a difficulty badge computed for every object.
- Plan My Night: new plan optimizer service; plans are now keyed by equipment combination
  instead of telescope alone.
- Notification for meteor showers; precipitation now factors into AstroScore.
- Backend folder fully reorganized into per-domain packages.

### Fixes

- The "notable comets" list is now derived live from the SkyTonight/MPC dataset instead of a
  hardcoded, year-stamped list that silently went empty after its year passed.
- Zodiacal light windows work again (the visibility check compared the Sun's own below-horizon
  altitude, a condition that could never pass).
- Sunrise/sunset now use the standard -0.833 degree horizon with sub-minute interpolation
  (previously a few minutes off); civil/nautical/astronomical twilight were unaffected.
- Equinox/solstice instants corrected (were off by about 9 hours from using the J2000 equator
  instead of the equinox of date).
- Meteor shower, conjunction/appulse and general event timing accuracy improved (correct night
  window, finer sampling, consistent ordering across daylight-saving changes).
- Silenced two spurious warning floods (a zodiacal-light frame mismatch, ERFA/IERS eclipse-
  lookup warnings) without changing any computed values.
- Sidereal time is now nutation-aware; the "circumpolar" flag is actually computed instead of
  always false.
- Caching/concurrency hardening: atomic cache writes, locked metrics reads, per-timezone "today"
  validity, shared ephemeris reuse, serialized TLE/aurora fetches, safe spaceflight image
  pruning.
- ISS/CSS solar/lunar transit detection vectorised (about 30x faster).

### Breaking changes

- None.

## 1.1.1 (2026-07-03)

### Features

- None.

### Fixes

- Stop `.gitignore` from excluding the vendored Leaflet dist assets.

### Breaking changes

- None.

## 1.1.0 (2026-07-03)

### Features

- Beginner experience: guided setup wizard, difficulty ratings, personalized "Tonight for you"
  recommendations, and a curated Beginner Catalog for newcomers. See
  [docs/BEGINNER_EXPERIENCE.md](docs/BEGINNER_EXPERIENCE.md).
- "Start from a preset" picker in the Equipment tab's New Telescope/Camera/Mount/Filter/
  Accessory forms, sharing the wizard's preset catalog. See
  [docs/EQUIPMENT.md#presets](docs/EQUIPMENT.md#presets).
- Moon conjunction events added to astronomical events.
- Sky status widget showing the current situation at the active location (groundwork for the
  multi-location selector).

### Fixes

- None.

### Breaking changes

- None.

## 1.0.1 (2026-06-24)

### Features

- CSS (China Space Station) pass tracking alongside ISS.
- Civil, nautical and astronomical twilight lines and badges on the horizon graph.
- RASA, APO Refractor and EdgeHD telescope types; removed the aperture limit and allowed 2
  decimal places on reducer/barlow and camera sensor dimensions.
- Server-side numeric validation for telescope and camera equipment.

### Fixes

- Log display on mobile view.
- Notification showing NaN minutes when there is no astronomical night.

### Breaking changes

- None.

## 1.0.0 (2026-06-14)

### Features

- Connectors & Observatory: new Observatory tab shows live data from enabled connectors (hidden
  until at least one is active); AllSky connector integrates an
  [AllSky](https://github.com/AllskyTeam/allsky) all-sky camera (v2024.12+) - live image with
  30s auto-refresh, sensor data, keogram/startrails/timelapse, all proxied through the backend
  so it works behind HTTPS reverse proxies. Extensible `BaseConnector` framework for future
  integrations.
- Development now follows a standard release cycle based on the Roadmap.

### Fixes

- Aurora notifications: better localization and a cooldown period.
- Forecast night with a quick-glance score; improved AstroScore hero cards and weather/moon/
  aurora cards.

### Breaking changes

- None.

## 0.9.0 (2026-06-04)

### Features

- Credits and acknowledgements section on About.

### Fixes

- Notification language now follows the user's saved preference instead of browser storage.
- Date calculation fixed for the UTC timezone default introduced with the previous release.
- Improved offline detection and retry.

### Breaking changes

- Project migrated to the `myastroboard/myastroboard` GitHub organization; old `WorldOfGZ`
  packages were removed, and only v0.9+ images are published under the new organization.

## 0.8.4 (2026-06-03)

### Features

- First-run setup modal for zero-config installs.
- Parameters -> Advanced: new Notifications (VAPID contact email) and Reverse proxy (trust
  headers / HTTPS-only cookies) sections, with a one-click restart when proxy settings change.
- Notifications are now translated into the user's language.

### Fixes

- None.

### Breaking changes

- ENV variables removed: `docker compose up` now works with zero manual configuration.
  `SECRET_KEY` is auto-generated and stored in `data/secret_key.txt` (reconnect required after
  the first build). `VAPID_CONTACT_EMAIL`, `TRUST_PROXY_HEADERS` and `SESSION_COOKIE_SECURE`
  moved to the admin UI (Parameters -> Advanced). `TZ` default changed from `Europe/Paris` to
  `UTC`.

## 0.8.3 (2026-06-02)

### Features

- None.

### Fixes

- Improved error handling in the push notification test endpoint.
- File-based locking for the push scheduler so only one worker runs it across multiple server
  processes.

### Breaking changes

- None.

## 0.8.2 (2026-06-01)

### Features

- None.

### Fixes

- More logging in the notification service; encoding fix for Google notifications; added log
  search to help find specific errors.

### Breaking changes

- None.

## 0.8.1 (2026-05-31)

### Features

- New telescope selector UI in Plan My Night.

### Fixes

- Normalized CSV export for compatibility with other software.

### Breaking changes

- Push notifications now require a valid contact email (`VAPID_CONTACT_EMAIL`) on some systems,
  or notifications are silently dropped. See [docs/1.INSTALLATION.md](docs/1.INSTALLATION.md).

## 0.8.0 (2026-05-30)

### Features

- Shared equipment: any gear can be shared instance-wide with a toggle; shared items show
  "Shared" / "Shared by [name]" badges and feed into combinations, the Field of View Calculator,
  Plan My Night's telescope picker, SkyTonight recommendations and Astrodex.
- SkyTonight: Bortle/SQM light-pollution integration weights AstroScore by sky darkness; solar
  elongation in reports; the alt/time graph accounts for nautical and astronomical night; a new
  "DSO not found?" sub-tab explains why a target was filtered out; filter by catalogue; new
  catalogues (Abell PNe, Abell Clusters, Arp, Barnard, GaryImm, Sharpless, vdB).
- Plan My Night: an altitude-time summary graph replaces the progress bars; a richer PDF export.
- Notifications: 7 configurable event triggers (session start, next target, ISS/CSS transit,
  lunar/solar eclipse, astronomical darkness, aurora Kp threshold), in-app and background Web
  Push modes, smart polling, and per-user settings with a test button.
- Moon calendar in Plan My Night; multi-catalogue search in Astrodex.

### Fixes

- Date calculation issue when there is no dark night.

### Breaking changes

- None.

## 0.1.0 to 0.7.9 - Early development (2026-02-04 to 2026-05-24)

This project's changelog only starts tracking notable changes release by release from 0.8.0
onward. The releases before that were not documented individually; the highlights below cover
the period as a whole. The full commit history and the original GitHub Release notes for every
tag remain available under
[github.com/myastroboard/myastroboard/releases](https://github.com/myastroboard/myastroboard/releases).

- First public releases: Dockerized deployment, built-in configuration UI, initial astronomy
  calculations.
- SkyTonight introduced (0.6.0), replacing the earlier Docker-in-Docker UpTonight integration -
  the start of the in-process observability engine the project is now built around.
- Internationalization (i18n) rolled out across the app (0.5.x).
- Multiple telescope management and calendar events (e.g. Milky Way visibility) added to
  SkyTonight (0.7.0).
- Early reliability fixes for running multiple server workers (cache correctness, 0.2.7).
