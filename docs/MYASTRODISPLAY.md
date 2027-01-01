# MyAstroDisplay

MyAstroDisplay is a small desk screen that answers "is tonight worth it?" at a glance and follows a
running Plan My Night from the house: the current verdict and score, the night hour by hour,
tonight's events with an animation when they come, and the target your telescope is on. It shows
your own MyAstroBoard data, for the location you pick, and refreshes itself every few minutes.

Its firmware and web installer live in their own repository,
[myastroboard/myastrodisplay](https://github.com/myastroboard/myastrodisplay). This page covers
everything from the box to the desk; the API the screen talks to is in
[MYASTRODISPLAY_API.md](MYASTRODISPLAY_API.md).

- [What you need](#what-you-need)
- [For the administrator: enable the connector](#for-the-administrator-enable-the-connector)
- [Install the screen](#install-the-screen)
- [Pair it with your account](#pair-it-with-your-account)
- [Screen settings](#screen-settings)
- [Which location a screen shows](#which-location-a-screen-shows)
- [What the screen shows](#what-the-screen-shows)
- [Buttons and touch](#buttons-and-touch)
- [Updates](#updates)
- [Troubleshooting](#troubleshooting)
- [Privacy](#privacy)

---

## What you need

- **The board**: a Waveshare ESP32-S3-Touch-LCD-1.54 (240x240 touch screen, three buttons, USB-C).
  Hardware details are in the firmware repository's
  [hardware notes](https://github.com/myastroboard/myastrodisplay/blob/main/docs/hardware.md).
- **Power**: the screen is meant to sit on a desk on USB-C power. A battery is optional: a 3.7 V
  single-cell LiPo on the board's MX1.25 connector (the board charges it).
- **A USB-C data cable.** A charge-only cable is the most common reason the installer finds nothing.
- **A computer with Chrome or Edge** (version 89 or later) on Windows 10/11, macOS, Linux or ChromeOS,
  for the first installation. Firefox, Safari and phones cannot install it (no Web Serial). No driver
  is needed.
- **A 2.4 GHz Wi-Fi network** (the board has no 5 GHz radio), WPA2 or WPA3 personal, or open.
  Enterprise networks (802.1X) are not supported.
- **A MyAstroBoard server the screen can reach** from that Wi-Fi, with the MyAstroDisplay connector
  enabled by an administrator (below):
  - on the same home network, a plain `http://` address works (a private address or a `.local` name);
  - anywhere else, the server must be on **HTTPS with a valid certificate** (a self-signed certificate
    is refused): see [Reverse Proxy & HTTPS](6.REVERSE_PROXY.md).

**Cloudflare Access (Zero Trust login page) is not supported yet.** A MyAstroBoard behind Cloudflare
Access answers the screen with its login page, which a screen cannot pass: it shows "Server
unreachable". The firmware can send a Cloudflare service token, but there is no way to enter one yet.
Two workarounds:

- give the screen the server's **local address** (`http://192.168.x.x:5000` or a `.local` name), if
  the screen is on the same network;
- or add a Cloudflare Access **Bypass** policy for the path `/api/myastrodisplay/v1/` only, on the
  same hostname. Those routes are built to face the Internet: a screen reads data only with its own
  device token, pairing needs a code typed by a signed-in user, and attempts are rate limited
  ([security](MYASTRODISPLAY_API.md#security)). Keep the bypass to that path: anything wider exposes
  the web interface without Cloudflare's login, and keep *Trust proxy headers* on
  ([above](#for-the-administrator-enable-the-connector)) so the rate limits see each client's address.

A 3D-printed enclosure is planned; its files will be in the firmware repository.

---

## For the administrator: enable the connector

*App settings -> Connectors -> MyAstroDisplay*. It is **off by default**: while it is off, the
screens' API does not exist on the server (every route answers 404), so an instance without screens
exposes nothing more.

| Setting | Default | Meaning |
|---|---|---|
| Screens per user (maximum) | 3 | How many screens one account may pair (1 to 10). |
| Refresh interval | 300 s | How often a screen fetches its data (60 s minimum). |

Nothing else to configure: the server generates the screens' tokens itself.

- **Behind a reverse proxy**, turn on *Trust proxy headers* ([Reverse Proxy & HTTPS](6.REVERSE_PROXY.md)).
  Otherwise every screen and browser seems to come from the proxy's address and they share one
  pairing rate limit.
- **Under Home Assistant ingress**, set *App settings -> Configuration -> External base URL* first: a
  screen cannot sign in to Home Assistant, so it needs the server's own address.

As an administrator you also see *All screens on this instance* in *My settings -> My screens*, and can
revoke any of them (a lost or sold screen).

---

## Install the screen

1. Plug the screen into the computer with the USB-C data cable.
2. Open [myastroboard.org/myastrodisplay](https://myastroboard.org/myastrodisplay) in Chrome or Edge
   and follow the page: it installs the latest firmware, gives the screen your Wi-Fi, then sends it
   your MyAstroBoard address. *My settings -> My screens* shows the address to enter ("Server address
   to enter in the screen's setup portal").
3. The screen shows "Server OK - Pairing comes next", then a 6-digit code: go on to
   [pairing](#pair-it-with-your-account).

The installer erases the board first: installing again is also a full reset.

**Without a computer** (a screen already installed, a new Wi-Fi, another server), use the screen's
own Wi-Fi portal from a phone:

1. Hold **PLUS** for 3 seconds. The portal also opens by itself at start when no known Wi-Fi works,
   and after 2 minutes without Wi-Fi.
2. The screen shows a network name (`MyAstroDisplay-xxxx`), a password and a QR code. Scan the QR code,
   or join the network with that password; the setup page usually opens by itself (otherwise open
   `http://192.168.4.1`).
3. Fill in the Wi-Fi name and password and the MyAstroBoard address, and save. The page says whether
   the screen found the server (`MyAstroBoard <version> found.`) or what went wrong
   ([Troubleshooting](#troubleshooting)).

Holding PLUS 3 s again closes the portal; opened by hand, it also closes by itself after 10 minutes
unused. A screen moved to another server pairs again with that server.

---

## Pair it with your account

1. The screen shows a 6-digit code, valid 10 minutes (it gets a new one by itself when it expires).
2. In MyAstroBoard, open *My settings -> My screens* (the sub-tab only shows while the connector is
   on), type the code and a name for the screen ("Office"), and press **Pair**.
3. The screen finishes on its own within a few seconds and shows *Now*.

Each account can pair up to the number of screens the administrator allows. A screen only ever shows
its own user's data. Changing the password of the account revokes its screens: pair them again.

---

## Screen settings

Everything is set from the screen's card in *My settings -> My screens*, nothing on the screen itself.
A change reaches the screen at its next refresh. Each card shows the firmware version and when the
screen was last seen, and lets you:

![A screen's card in My screens: name, location, orientation, brightness and night dimming](img/myastrodisplay_my_screens.png)


- **rename** the screen;
- choose the **location** it shows ([below](#which-location-a-screen-shows));
- set its **orientation** (0, 90, 180 or 270 degrees, for a screen set down or mounted another way
  round; touch follows the picture, the buttons keep their action);
- set its **brightness** (5 to 100 %) and an optional **night dimming** window: between two times, in
  the time zone of the location it shows, the screen drops to a lower brightness;
- turn on **automatic page turning** (off by default): when nobody touches the screen, it moves to its
  next page every 10 to 300 seconds (20 by default);
- **revoke** it: it stops working at once and goes back to its pairing code.

---

## Which location a screen shows

| Choice | Behaviour |
|---|---|
| Follow my default location (default) | Your default location (*My settings -> Location*), else the instance's default location. |
| A fixed location | One location among those you can see. |
| Rotate between locations | 2 to 4 locations: *Now* shows each of them in turn. |

If an administrator takes away a location the screen was set to, the screen follows your default
location instead, and its card shows a warning; your choice comes back if the location does.

The plan on the screen is always your own running plan, whatever location the screen shows.

---

## What the screen shows

| Now | Next hours | Hour by hour |
|---|---|---|
| ![Now: score 86, GO, full night, clouds 4 %, Moon 22 %](img/myastrodisplay_now.png) | ![Next hours: clouds, temperature, rain and wind hour by hour, dew risk in amber](img/myastrodisplay_weather.png) | ![Hour by hour: twelve bars from 18:00](img/myastrodisplay_hourly.png) |
| **Next nights** | **Moon** | **Targets** |
| ![Next nights: the next dark night and six bars of darkness](img/myastrodisplay_nights.png) | ![Moon: a waxing crescent, rise and set, next full and new Moon](img/myastrodisplay_moon.png) | ![Tonight's targets: M 42, M 45, M 31 with their best time](img/myastrodisplay_targets.png) |
| **Planets** | **Coming up** | **Tonight** |
| ![Planets: Saturn, Jupiter, Mars with transit and rise-set](img/myastrodisplay_planets.png) | ![Coming up: solstice, Full Moon, Quadrantids with their countdown](img/myastrodisplay_upcoming.png) | ![Tonight: the night's events by time](img/myastrodisplay_tonight.png) |
| **Plan** | **Sky alert** | |
| ![Plan: current target, progress and next target](img/myastrodisplay_plan.png) | ![Sky alert: the sky clearing, GO 86](img/myastrodisplay_alert_clearing.png) | |

The screens come in this order; PLUS and a swipe go through them.

| Screen | Content | When |
|---|---|---|
| Now | The verdict (GO, MAYBE or NO-GO) as the background colour, the score in a ring, clouds, the Moon, and where the Sun is (day, civil / nautical / astronomical twilight, full night). In rotation, each location in turn. | Always, the default screen |
| Next hours | The next 6 hours of the forecast: clouds, temperature, chance of rain, wind (metric units). A temperature within 2 deg C of the dew point shows in amber: dew risk. | When the forecast is fresh |
| Hour by hour | 12 bars from 18:00 to 06:00, coloured by verdict, night hours marked; tonight's score and best observing window. | Always |
| Next nights | The next dark night (the first with at least 2 hours of astronomical night with the Moon down) and a bar per coming night, its height the darkness, with a dot as bright as the Moon. Darkness only: the weather of the coming nights is not forecast. | When the Moon planner has run |
| Sun and Moon | The altitude of the Sun and the Moon over 24 hours from noon. | When computed |
| Moon | The Moon's phase, drawn lit on the right while waxing (as seen from the northern hemisphere), its illumination, rise and set, and the next full and new Moon with a countdown. | When the next phases are known |
| Targets | SkyTonight's best three targets tonight: type, constellation, magnitude, highest altitude and when. | After a SkyTonight run for the location |
| Planets | The planets above 10 deg tonight, by transit: altitude, transit, rise and set. | When at least one is up |
| Coming up | The next three notable events (eclipses, showers, solstices, full Moons...) within 60 days, with a countdown. | When there is one |
| Tonight | Tonight's events by time, with a countdown before the important ones. | When there is at least one event |
| Plan | The current target, progress, the next target and the end; or the start time of an upcoming plan. | While a plan is upcoming or running (the default screen while it runs) |

**Sky alerts**: with the Sun below -6 deg, the screen shows a short message (45 s, at most one an
hour) when the verdict turns GO (the sky clearing), when it drops from GO to NO-GO (clouds coming),
and when astronomical night starts on a GO night.

**Automatic page turning** (set in *My screens*): the screen moves to its next page every so many
seconds; a touch pauses it for a minute.

The figures are the ones of the web interface: the **score** is the observation score on 0 to 100
(GO from 60, MAYBE from 40), **seeing** runs from 1 (worst) to 10 (best), **transparency** from 0
(opaque) to 100. All texts come in the language you picked in MyAstroBoard (the language picker in the footer).

**Event animations**: when an event comes (ISS or Chinese station pass, transit, eclipse, aurora,
meteor shower, comet, planet, Moon, equinox...), the screen plays an animation drawn for it, with a
live countdown, until the event is over or a tap closes it. Passes and transits start 10 minutes
before, eclipses and lunar occultations 15 minutes before. A long press on *Tonight* replays the next event's animation.

| ISS pass | Moon conjunction |
|---|---|
| ![ISS pass animation, with its countdown](img/myastrodisplay_event_iss.png) | ![Moon conjunction animation](img/myastrodisplay_event_moon.png) |

The screenshots use made-up data.

---

## Buttons and touch

| Control | Short press | Long press |
|---|---|---|
| PWR | Sleep: the screen goes dark; press again to wake it | 3 s: power off on battery, sleep on USB |
| PLUS | Next screen | 3 s: open the Wi-Fi portal (again: close it) |
| BOOT (MINUS) | Previous screen | 10 s: factory reset |

Swipe left or tap for the next screen, swipe right for the previous one. After a minute without input
the default screen comes back.

**Factory reset** (BOOT held 10 s) erases everything the screen stored: Wi-Fi, server address, its
pairing, orientation, language. Not the firmware. The screen then shows "Setup - Plug me into a
computer and open myastroboard.org/myastrodisplay" and opens its Wi-Fi portal; it has to be paired
again (revoke the old entry in *My screens*).

---

## Updates

The screen updates itself over the air. It checks for a new release 30 seconds after it starts, then
once a day:

- found right after a start, the update installs at once (unplug and plug the screen back in to update
  now);
- found later, it waits until no plan is running and no event is on screen.

The screen shows "Updating", the new version and "Restarting..." for a moment, then restarts. If the
new version cannot reach your server within 2 minutes, the screen goes back to the previous one by
itself. An update is only installed when your MyAstroBoard speaks the API version it needs, so keep
the server up to date too. The firmware version shows at the bottom of the start screen ("v0.2.0")
and on the screen's card in *My screens*.

---

## Troubleshooting

| What you see | Why | What to do |
|---|---|---|
| The installer finds no device | Charge-only cable, or a browser without Web Serial | Use a data cable, Chrome or Edge on a computer. |
| "Could not connect to this Wi-Fi network" (portal page) | Wrong name or password, or a 5 GHz-only network | Check both; the network must offer 2.4 GHz. |
| "No answer at this address" (portal page) | Wrong address, or the server is not reachable from the screen's Wi-Fi | Check the address shown in *My screens*, and that the screen and MyAstroBoard are on the same network or the server is on HTTPS. |
| "No MyAstroBoard screen service at this address" (portal page) | The connector is off | An administrator enables it ([above](#for-the-administrator-enable-the-connector)). |
| "This MyAstroBoard is too old or too new for this screen" | API versions do not match | Update MyAstroBoard; the screen updates itself. |
| "Server unreachable" under the code or on *Now* | Server down, address changed, Wi-Fi lost, or an HTTPS certificate the screen refuses (self-signed, expired) | Check the server from a browser; fix the address in the portal (PLUS 3 s). |
| "Server unreachable", and the server sits behind Cloudflare Access | The screen cannot pass Cloudflare's login page (not supported yet) | Use the local address, or bypass Access for `/api/myastrodisplay/v1/` only ([how](#what-you-need)). |
| "MyAstroDisplay is turned off on this server" | An administrator turned MyAstroDisplay off | Turn it back on; the screen resumes by itself. |
| "Code expired, getting a new one..." | The code was not typed within 10 minutes | Type the new code. |
| "This code is unknown or expired" (*My screens*) | Typo, or the code changed meanwhile | Type the code the screen shows now. |
| "Too many attempts" (*My screens*) | More than 5 tries in a minute | Wait a minute. Behind a reverse proxy, see [Trust proxy headers](#for-the-administrator-enable-the-connector). |
| The screen is back on a pairing code | It was revoked, your password was changed, or the server lost its record (a backup made before the pairing was restored) | Pair it again. |
| The data does not change for a while after the server restarts | The server is recomputing; the screen keeps the last data quietly | Nothing: it refreshes on its own. |
| The version did not change after a release | The update waits for a quiet moment, or it failed and rolled back | Unplug and plug the screen back in. |

---

## Privacy

- **What the screen receives**: your data only, for the location it shows - the location's name and
  time zone, scores, tonight's events, your running plan. Never the location's coordinates, never
  account data.
- **What the server stores** per screen: its name, firmware and hardware versions, pairing date, last
  contact, location and display choices, and a fingerprint (SHA-256) of its token, never the token
  itself. Deleted with your account; in "Download my data" without the token fingerprints; in the
  administrator's backup with them, so screens keep working after a move to another host. A screen
  disconnected since the backup stays disconnected when it is restored on the same instance. Pending
  codes last 10 minutes, with a digest of the network address the screen uses, and are never backed up.
- **What the screen contacts**: your MyAstroBoard server, and once a day GitHub Pages (United States)
  to look for a firmware update, which shows GitHub the screen's public IP address.

Details: [PRIVACY.md](PRIVACY.md) for the server, and the firmware's
[PRIVACY.md](https://github.com/myastroboard/myastrodisplay/blob/main/docs/PRIVACY.md) for the screen.
