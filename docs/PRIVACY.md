# Privacy & GDPR

This page is for people who **run** a MyAstroBoard instance. It lists what personal data the
application stores, where it goes, how long it stays, and which built-in features help you meet
the EU General Data Protection Regulation (GDPR). It ends with a privacy notice template you can
adapt for your users.

> [!IMPORTANT]
> This is a technical description, not legal advice. MyAstroBoard is self-hosted software: the
> project never receives any of your data. **Whoever operates an instance is the data controller**
> for it and remains responsible for its compliance.

---

## Who is responsible?

| Situation | GDPR status |
|---|---|
| You run MyAstroBoard for yourself and your household | Usually covered by the *household exemption* (Art. 2(2)(c)) - the GDPR does not apply. |
| An astronomy club, association or company runs it for its members | The GDPR applies. The organisation is the controller; this page and the template below are a starting point. |
| Someone else hosts it on your behalf | They are your processor; you need a processing agreement with them (Art. 28). |

The MyAstroBoard maintainers are neither controller nor processor: the software sends no telemetry
and has no analytics, tracking or advertising code.

---

## What personal data is stored

Everything lives in the `data/` directory (the Docker volume): records in the SQLite
database `myastroboard.db` ([details](DATABASE.md)), pictures and attachments as files named
`<user_id>_...`, where `user_id` is a random UUID.

| Data | Location in `data/` | Notes |
|---|---|---|
| Account: username, password hash, role, creation date, last login | database, `users` table | Passwords are hashed (werkzeug); never stored in clear. |
| Signed-out sessions: a random id and an expiry date each | database, `users` table | So that a cookie is refused after sign-out. No address, browser or date of use. See [Retention](#retention). |
| Two-factor secret (if enabled) | database, `users` table | TOTP seed, needed to verify codes, and the 30-second step of the last code accepted, so that it is accepted once. |
| Preferences (language, time format, default/active location...) | database, `users` table | Includes the badges already seen and the dismissed year in review (v1.9), and the saved SkyTonight filter views; badges and the year in review themselves are computed on read, never stored ([details](MY_PROGRESS.md)). |
| Profile: display name, bio, Community choices | database, `users` table | Chosen by the user. The display name and picture replace the login name where other members already saw it; the rest is shown only to signed-in members, only once the user joins the Community and only for the blocks they turn on ([details](COMMUNITY.md)). |
| Public page: address, title, text, and what the user shows on it | database, `users` table (profile) | Only once the user opens one, and the administrator allows it. **Readable by anybody, without an account**; see [Public pages](#public-pages). |
| Name given to the Transient Name Server | database, setting `app_settings` | Typed by the administrator, who can give the club's rather than their own; only administrators see it. Empty by default, and then nothing is downloaded ([details](SKYTONIGHT.md#turning-it-on)). |
| Mark of a picture kept off the public page | database, `astrodex_pictures` | Only on the pictures the user excluded. The name a picture has on the public page is computed, and stored nowhere. |
| Profile picture | `avatars/` | Optional; re-encoded as a 256 px WebP with no metadata. |
| Web Push subscriptions | database, `users` table | Browser push endpoint + keys and the id of the session it was registered from, only if the user enabled notifications. Removed at sign-out, and when another account enables notifications in the same browser ([details](NOTIFICATIONS.md#push-subscription-flow)). |
| Observing locations: name, latitude, longitude, timezone | database, configuration | A location is often the user's home: treat coordinates as personal data. |
| Astrodex: observed objects, notes, optional picture coordinates | database, `astrodex_items` / `astrodex_pictures` | See [Photo metadata](#photo-metadata) below. |
| Astrodex pictures | `astrodex/images/` | |
| Observation log: sessions, notes, conditions | database, `observation_*` tables | |
| Observation log attachments | `observation_sessions/attachments/` | |
| Equipment profiles, Plan My Night plans, wishlist | database, `equipment_*`, `plans`/`plan_entries`, `wishlist_items` | |
| Imaging projects: target, goals per filter, status, notes, saved framing | database, `imaging_projects` / `imaging_project_filter_goals` | Private to their owner; progress is computed from the log, never stored ([details](IMAGING_PROJECTS.md)). |
| FITS import: camera id (`TELESCOP`, a per-device serial on smart telescopes) -> combination, its `FILTER` values -> equipment filter, file object name -> target | database, `user_documents` kind `fits_mappings` | Private; the equipment links are deletable one by one from the FITS badge in Equipment. The pictures are never uploaded; the browser reads their headers locally and never sends the observing site written in them ([details](OBSERVATION_LOG.md#import-from-fits-files)). |
| MyAstroDisplay screens: name, firmware version, pairing date, last contact, location choice, SHA-256 of the screen's token | database, `user_documents` (kind `myastrodisplay`) | Only once the user pairs a screen. The token itself is never stored; pending 6-digit codes live 10 minutes in the `myastrodisplay_pairings` setting, with a digest of the network address the screen uses, and are never backed up ([details](MYASTRODISPLAY.md)). |
| Pictures sent to MyAstroShine: ids of the account, object and picture | database, `myastroshine_issued_handoffs` setting | 12 hours at most; never backed up ([details](MYASTROSHINE.md#handoff-token)). |
| Name, logo and description of the instance | database, `app_settings`; `instance/` | Written by the administrator, and **public**: the sign-in page shows them without an account. The logo is re-encoded without metadata ([details](CONFIGURATION.md#instance-identity)). |
| Application log | `myastroboard.log*` | Contains usernames, client IP addresses (sign-ins, refused access) and location names. Exact coordinates are masked, and long values are cut. See [Retention](#retention). |
| Pre-1.7 data archive | `backups/pre-1.7-*.zip` | Written once by the 1.7 upgrade (every 1.6 data file, secrets included); delete it from *App settings -> Backup / Restore* once you no longer need to go back to 1.6. Data of accounts deleted later remains in it until then. |

The browser keeps only two cookies and a few display settings in `localStorage`
(language, theme, time format, map style, a photo filter, a dismissed orbital-station notice, the
last seen app version, the last best night announced, the name of the instance), the ids of the accounts that enabled notifications in this browser, and a mark while a
sign-out waits for the server. None of them is used for tracking. See [Cookies](#cookies).

### Photo metadata

Camera and phone pictures usually embed EXIF metadata: the GPS position where the picture was
taken (often the observer's garden), camera serial numbers, sometimes the owner's name. Because
Astrodex pictures and session attachments can be seen by other users of the instance, MyAstroBoard
**removes this metadata when a picture is uploaded** (JPEG, PNG, WebP):

- removed: EXIF (GPS, serial numbers, owner, dates), XMP, IPTC, comments, PNG text chunks, and
  secondary images some phones append to the file (HDR gain maps, depth maps);
- kept: the pixels, byte for byte - nothing is re-encoded, astrophotos keep their full quality -,
  the ICC colour profile and the orientation;
- GIF files are stored as sent (the format carries no EXIF/GPS).

The pictures of a restored backup are cleaned the same way; one that cannot be is restored as it is,
and the administrator is told how many.

Pictures uploaded before this protection existed (before 1.6.4) may still carry their original
metadata. *App settings -> Identity & sharing -> Privacy & search engines -> Check and clean older pictures*
removes it the same lossless way: it first counts the pictures concerned and asks before changing
anything; a file is replaced only when the cleaned copy still opens as an image. From a terminal:
`docker exec -u appuser myastroboard python backend/db/manage.py strip-picture-metadata` (add
`--dry-run` to count only). Non-image attachments (PDF, Word, text) are stored as sent: remove author
metadata before uploading them if it matters.

Profile pictures go further: they are decoded and re-encoded as a small square WebP, so nothing of
the original file is kept but its pixels.

The coordinates a user types **manually** on an Astrodex picture are different: they are
deliberate data used by the photo map. On a new installation the map is private: each user only sees
their own pictures. Installations created before this default keep sharing the map with every user
whose Astrodex is shared, until an administrator enables *Identity & sharing -> Astrodex and Community -> Photo map
private* (see [Astrodex](ASTRODEX.md)).

---

## Public pages

With [public pages](PUBLIC_PAGE.md), a member can publish a part of their data on the Internet. It is the
one place where MyAstroBoard shows something about a user to people without an account, so it takes two
decisions, each off by default: the administrator's, then the member's. The application tells the member
how many pictures become public, and asks to confirm.

- **Shown, when the member turns it on**: a title and a text written for this page, the pictures of their
  Astrodex, later ones included, except those they exclude (name, type and constellation of the object,
  date, integration time), total figures, badges, names of equipment, the score of the night at one of
  their sites. Visitors can sort the pictures by the member's ratings, which are not shown.
- **Never shown**: login name, e-mail, locations, coordinates, notes, the Observation Log, original files.
- **What remains**: the score of the night follows the weather of the site, which can hint at the region;
  a picture of the whole sky shows where it was taken to whoever can read the stars.
- **Visitors**: no cookie, no script, no third party. Their network address is counted in memory for the
  request limits, and is not written in the application log.
- **Erasure**: closing the page or excluding a picture takes effect at the next request, and deleting the
  account removes both. Copies made by visitors, search engines or web archives are out of reach.

If you run the instance for others, you become the publisher of these pages: say so in your
[privacy notice](#privacy-notice-template), and serve the instance over HTTPS. In some countries a public
web site must also name its publisher (in France, the *mentions legales*): your privacy notice, linked at
the foot of every public page, is a place for it.

---

## Cookies

MyAstroBoard sets two cookies, both `HttpOnly`, `SameSite=Lax`, and `Secure` when enabled in *App
settings -> Network*:

- the Flask **session cookie**, which keeps the user signed in. It lasts until the browser closes, or
  30 days when *Remember me* is ticked;
- `myastroboard_known_browser`, set at sign-in and kept a year after the last one. It holds a random id
  and tells that the account was opened from this browser before, so that somebody else's failed
  sign-ins do not keep its user out ([details](AUTHENTICATION.md#security-notes)). It names no account,
  signs nobody in, and the server does not store it: it only counts recent failed attempts under this
  id, in memory.

Both are strictly necessary for the service and its security, so no consent banner is required
(ePrivacy Directive, Art. 5(3)).

The display settings kept in the browser's `localStorage` (listed under
[What personal data is stored](#what-personal-data-is-stored)) fall under the same rule, and under the same exemption: they
only remember a choice the user made in the interface. The French CNIL names both cases -
authentication cookies and interface customisation chosen by the user - as exempt from consent
(guidelines on cookies and other trackers, 2020). Informing users is still recommended: the
[privacy notice template](#privacy-notice-template) has a line for it.

This holds for MyAstroBoard as shipped, with one exception: the live webcast player of a launch
(Spaceflight tab, a launch's detail window while its webcast is live) is a YouTube embed in
YouTube's privacy-enhanced mode (`youtube-nocookie.com/embed`): YouTube says it sets no cookie
before the user starts the video, but playing it can set Google's own cookies. An
operator who adds an audience-measurement tool, or serves the instance with other third-party
resources that set their own cookies (web fonts, a CDN, an embedded widget), takes on the consent
obligation for them.

On a [demo instance](DEMO_MODE.md) (`DEMO_MODE=true`), the session cookie also carries the visitor's
UI preferences (theme, language, density), since every visitor shares one demo account. Nothing
else about the visitor is stored.

---

## Third parties

MyAstroBoard contacts external services to compute forecasts and display maps. None of them
receives account data, but some receive coordinates or the user's IP address, and one the name the
administrator types for it.

| Service | What it receives | Sent by | Why |
|---|---|---|---|
| [Open-Meteo](https://open-meteo.com) (Switzerland/EU) | Coordinates of each location | Server | Weather forecast |
| [7Timer!](https://www.7timer.info) (China) | Coordinates of each location | Server | Seeing / transparency forecast |
| [Nominatim - OpenStreetMap](https://nominatim.openstreetmap.org) (EU) | Coordinates + the browser's IP | Browser | Naming a location, only when the user clicks *Use my location* |
| [OpenStreetMap tile and vector tile servers](https://operations.osmfoundation.org/policies/) (United Kingdom) | The map areas viewed, from the server's IP (never the users' IP); downloaded tiles are cached on the server | Server | Background of the maps (locations, photo map, observation log, orbital stations) |
| Browser push services (Google FCM, Mozilla, Apple, Microsoft) | An opaque notification payload | Server | Web Push, only for users who enabled notifications |
| CelesTrak, The Space Devs, NOAA SWPC, JPL, Minor Planet Center, CDS Strasbourg, wheretheiss.at, tle.ivanstanojevic.me | Nothing personal | Server | Satellites, launches and their pictures, space weather, ephemerides, object images |
| DSS2 sky survey mirrors: [ESA ESASky](https://sky.esa.int) (Spain/EU), [MAST](https://archive.stsci.edu) on Amazon S3 (United States), [CSIRO CASDA](https://research.csiro.au/casda/) (Australia), [China-VO](https://nadc.china-vo.org) (China) | Sky coordinates of catalogue objects, from the server's IP; nothing about the users | Server | Object images and framing backgrounds, only while CDS hips2fits is unreachable |
| SIMBAD mirrors: [CfA Harvard](https://simbad.cfa.harvard.edu) (United States), [IDIA](https://simbad.idia.ac.za) (South Africa) | Names of the astronomical objects looked up, from the server's IP; nothing about the users | Server | Object information, only while CDS SIMBAD is unreachable |
| [Transient Name Server](https://www.wis-tns.org) (Weizmann Institute of Science, Israel) | The name the administrator typed for it, from the server's IP; nothing about the members or the locations | Server | List of new supernovae and novae, only once that name is given ([details](SKYTONIGHT.md#turning-it-on)) |
| GitHub | Nothing personal | Server | Check for new releases and download their changelog |
| MyMemory | Public spaceflight texts only | Server | On-demand translation of launch descriptions |
| [YouTube](https://www.youtube.com) (Google, United States) | The browser's IP; YouTube's cookies once the user plays the video | Browser | The live webcast player embedded in a launch's detail window, only while that launch's webcast is live |

Optional integrations send data only when an administrator enables them:

- **MQTT / Home Assistant** - to your own broker; a user's data is published only while that user's
  own switch is on, location devices carry no coordinates and pictures are sent without location
  data. The broker keeps the last messages until MyAstroBoard deletes them: when the user opts out,
  when the picture or the account is deleted, and when the connector is switched off or changes broker
  ([details](HOME_ASSISTANT.md#privacy-and-security)).
- **MyAstroShine** - the chosen picture is sent to the MyAstroShine instance configured by the
  administrator, with the object's name and how it was taken, without its location nor its notes
  ([details](MYASTROSHINE.md)).
- **Astrodex Stream** - a signed URL that exposes one user's pictures to whoever holds it
  ([details](ASTRODEX_STREAM.md)).
- **MyAstroDisplay** - a paired desk screen fetches its own user's summary (location name and timezone, scores,
  tonight's events, running plan); never coordinates nor account data ([details](MYASTRODISPLAY.md#privacy)).
- **AllSky** and other connectors - the application reads from them; it does not send user data.

Transfers outside the EU: 7Timer (China) receives location coordinates, the OpenStreetMap Foundation
(United Kingdom) receives the map areas viewed, from the server's IP, and YouTube (United States)
receives the IP of a user who opens a launch whose webcast is live. Mention them in your privacy notice.
The Transient Name Server (Israel, which the European Commission recognizes as giving adequate
protection) only receives the name you type for it: give your club's rather than your own if you prefer.

A service you put in front of the instance yourself, such as Cloudflare (United States), sees all its
traffic, pictures and passwords included. It is then your processor: name it too
([what to set](6.REVERSE_PROXY.md#behind-cloudflare)).

---

## Retention

| Data | Kept until |
|---|---|
| Account and all per-user files | The account is deleted (see below). |
| Signed-out sessions | 31 days after the sign-out, at the account's next one; all at once when its password changes. |
| Locations | An administrator deletes them. |
| Application log | 90 days by default: older lines are removed once a day (*App settings -> Logs*, 0 to 3650 days; 0 keeps only the size limit of 10 MB x 6 files). |
| Backups downloaded from *Backup / Restore* | Under your control, outside the application: they contain everything listed above. Restoring one brings back the accounts deleted since, which the page then lists: delete them again. |

---

## Data subject rights

| Right | How to fulfil it today |
|---|---|
| Access (Art. 15) | *My settings -> Security -> Your data* downloads a ZIP of everything stored about the user; an administrator can download the same archive for any user from *App settings -> Users -> Export data*. |
| Rectification (Art. 16) | Users edit their own data; an administrator edits accounts and locations. |
| Erasure (Art. 17) | An administrator deletes the account in *Users*. This removes the account **and all of its data**: profile and profile picture, Astrodex and pictures, observation sessions and attachments, equipment, plans, wishlist and paired MyAstroDisplay screens. Log lines mentioning the user remain until rotation. |
| Portability (Art. 20) | The same ZIP: account, profile (with its picture) and preferences, locations, Astrodex, observation log, equipment, plans, wishlist and paired MyAstroDisplay screens as JSON, with pictures and attachments as the original files. Password hashes, two-factor secrets and screen token hashes are left out. |
| Objection / restriction | Handled by the administrator (disable the account, remove a location). |

Accounts deleted **before** full erasure existed may have left files behind. The 1.7 upgrade moved
such leftovers (data of accounts that no longer exist) to `data/backups/orphans/`; delete that folder
once checked. Pictures and attachments of such accounts can be found by comparing the `<user_id>`
prefixes of the files in `astrodex/images/` and `observation_sessions/attachments/` with
`python backend/db/manage.py list-users`.

---

## Security measures

- Password hashing, optional two-factor authentication (TOTP), and throttled sign-in: 5 failed
  passwords per username and address, or 20 per address, within 15 minutes
  ([details](AUTHENTICATION.md#security-notes)).
- Session cookie `HttpOnly`, `SameSite=Lax`, optional `Secure` flag; serve the instance over HTTPS
  behind a reverse proxy ([guide](6.REVERSE_PROXY.md)).
- Role-based access (admin / user / read-only) and *local-only* accounts restricted to trusted
  networks ([details](AUTHENTICATION.md)).
- Private by default towards search engines: `robots.txt` disallows crawling and the login page is
  `noindex` unless you opt in (*App settings -> Identity & sharing -> Privacy & search engines*). A public
  page is listed only when its owner wants it as well.
- Connector secrets (MQTT connection passwords included) are stored apart from the configuration,
  in their own database setting (`connectors_secrets`), and never appear in backups, exports or API
  responses.
- All front-end libraries are served locally: no CDN, font or analytics request leaves the browser
  except the geocoding and the live launch webcast (YouTube) listed above (map tiles go through the
  server).

Protect the `data/` volume and your backups: they hold everything on this page.

---

## Publishing your privacy notice

Optional: an instance run for yourself and your household needs no notice (see
[Who is responsible?](#who-is-responsible)), and nothing is shown until one is set. When you run it
for others, the GDPR (Art. 13) asks you to tell them how their data is handled when it is
collected. *App settings -> Identity & sharing -> Privacy & search engines* takes either:

- the **address** of a notice you already publish (club website, association page), or
- the **text** of the notice, which the instance then serves at `/privacy`, readable without an
  account.

Either way, a **Privacy notice** link appears on the login page, in the footer and in
*My settings -> Security -> Your data*. With neither set, no link is shown. The template below is a
starting point for the text.

## Privacy notice template

Adapt the bracketed parts and publish the notice where your users can read it (club website,
sign-up email...).

```text
Privacy notice - [Instance name]

Controller: [Club / association name], [address], contact: [email].

What we collect: your username, a hashed password, your preferences, your profile if
you fill it in (display name, picture, short presentation), the observing
locations you record (name and coordinates), and the content you add (Astrodex pictures
and notes, observation logs, equipment, plans, wishlist). Our server logs record your
username and IP address when you sign in, for security.

Why: to provide the MyAstroBoard service you signed up for (Art. 6(1)(b) GDPR) and to
keep it secure (legitimate interest, Art. 6(1)(f)).

Who can see it: administrators of this instance; other members only for what you share
(shared Astrodex, photo map, and your Community profile if you join the Community - you
choose which parts). Your observation log and your notes are never shown to other members;
a shared picture shows the name you gave its location. Pictures are stripped of their GPS
metadata on upload. [If public pages are on: anyone on the Internet can see the public page
you open, if you open one, with the parts you chose and your Astrodex pictures, except those
you exclude. You can close it at any time.]

Third parties: weather providers (Open-Meteo, 7Timer! - China) receive the coordinates
of the observing locations; map tiles (OpenStreetMap - United Kingdom) are loaded by our server, and
place names (OpenStreetMap) by your browser, and a live launch webcast (YouTube - United States) by
your browser when you open it. [Add enabled integrations: MQTT, MyAstroShine...]

Retention: your data is kept while your account exists and deleted with it. Server logs
are kept for [90] days.

You can download all your data at any time from My settings -> Security -> Your data.

Your rights: access, rectification, erasure, portability, objection. Contact [email].
You may lodge a complaint with your data protection authority ([e.g. CNIL]).

Cookies: one to keep you signed in, one to recognize a browser you signed in from (sign-in
security), and your display choices (language, theme, time format) kept in your browser - all
strictly necessary, no tracking.
```
