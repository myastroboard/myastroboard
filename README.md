# MyAstroBoard
[![GitHub Release](https://img.shields.io/github/v/release/myastroboard/myastroboard)](https://github.com/myastroboard/myastroboard/releases)
[![astropy](https://img.shields.io/badge/powered%20by-AstroPy-orange.svg?style=flat)](https://www.astropy.org/)
[![Docker Pulls](https://img.shields.io/docker/pulls/myastroboard/myastroboard)](https://hub.docker.com/r/myastroboard/myastroboard)
[![Docker Image Size](https://img.shields.io/docker/image-size/myastroboard/myastroboard/latest)](https://hub.docker.com/r/myastroboard/myastroboard)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Documentation](https://img.shields.io/badge/docs-docs.myastroboard.org-blue)](https://docs.myastroboard.org/)
[![Live demo](https://img.shields.io/badge/live%20demo-demo.myastroboard.org-brightgreen)](https://demo.myastroboard.org/)

**[Documentation](https://docs.myastroboard.org/)** |
**[Live demo](https://demo.myastroboard.org/)** |
**[Install](https://docs.myastroboard.org/1.INSTALLATION.html)** |
**[Quick start](https://docs.myastroboard.org/2.QUICKSTART.html)** |
**[Troubleshooting](https://docs.myastroboard.org/TROUBLESHOOTING.html)** |
**[Discussions](https://github.com/myastroboard/myastroboard/discussions)**

MyAstroBoard is a self-hosted astronomy dashboard with Docker-first deployment, also available as a
Home Assistant app.
It combines weather and astronomical conditions, automated SkyTonight execution,
and planning tools for observation and astrophotography sessions.

This project is inspired by `mawinkler/uptonight`. Previously this project run UpTonight in Docker CLI to generate data.
Now MyAstroBoard has removed its dependency on UpTonight to better meet its needs and gain full control over display and calculations.

![Demo MyAstroBoard](docs/img/overview.gif)

**Try it live: [demo.myastroboard.org](https://demo.myastroboard.org/)** - a public, read-only
instance with no sign-in. Everything is live (tonight's sky, the weather, SkyTonight targets), but
nothing you change is saved.

**Documentation: [docs.myastroboard.org](https://docs.myastroboard.org/)** - start with the [visual tour](https://docs.myastroboard.org/VISUAL_TOUR.html).

## Features

- SkyTonight integration with automated runs and report/log browsing
- Beginner-friendly: guided setup wizard, skill-aware "Tonight for you" recommendations, difficulty ratings, and a curated Beginner Catalog ([details](https://docs.myastroboard.org/BEGINNER_EXPERIENCE.html))
- Weather and observing-condition analysis (Open-Meteo)
- Moon, sun, eclipses, aurora, ISS passes, and astronomy event endpoints
- Astrodex: personal astrophotography catalog and image management
- Observation Log, Your Sky and Wishlist: a private observing logbook, what it adds up to, and what is still on your list ([details](https://docs.myastroboard.org/OBSERVATION_LOG.html))
- Plan My Night timeline builder with CSV/PDF export
- Equipment profiles and field-of-view calculator
- Framing simulator: what your sensor sees on a target, over a real image of the sky ([details](https://docs.myastroboard.org/SKYTONIGHT.html#framing-simulator))
- Share cards: a picture with its acquisition details, a session, tonight's sky or an event as a ready-to-post image ([details](https://docs.myastroboard.org/SHARE_CARDS.html))
- Observatory: live dashboard fed by external connectors
- Connectors: AllSky all-sky camera integration (live image, keogram, startrails, timelapse, sensor data)
- Home Assistant: publish sky conditions, weather, tonight's targets and your activity to an MQTT broker with automatic discovery ([details](https://docs.myastroboard.org/HOME_ASSISTANT.html))
- Multi-user auth system with admin, user and read-only roles, optional two-factor authentication
- Multi-location profiles: up to 5 admin-managed observing sites with per-user attribution, one-tap switching, and per-location caches ([details](https://docs.myastroboard.org/LOCATIONS.html))
- Seven interface languages: English, French, Spanish, German, Italian, Portuguese and Catalan

### A real observing logbook

Plenty of tools tell you what to shoot tonight. MyAstroBoard keeps the other half - what you
actually did, and what it adds up to over the years.

| Question | Answered by |
|---|---|
| "What do I want to shoot tonight?" | **Plan My Night** |
| "What did I actually do on the night of 12 August?" | **Observation Log** |
| "Everything I have ever captured, as a gallery" | **Astrodex** |
| "How is my observing actually going?" | **Your Sky** |
| "What do I still want to capture?" | **Wishlist** |

A **session** is a trip, not a row in a table. It has a location, an equipment combination, and one
or more **nights** - each with its own start and end times and its own measured conditions: SQM,
seeing, transparency, Moon illumination. Under it, one entry per target records the real numbers:
frame count, sub-exposure length, integration minutes, a 0-5 rating and your own notes. A
multi-night dark-sky trip stays a single session. A target you switched telescopes for halfway
through the night carries its own equipment combination.

**Your Sky** reads the whole log back: hours collected month by month, the object types and
constellations you gravitate towards, which gear actually did the work, and how your own ratings
line up against the conditions you recorded - reported honestly, with sample counts, and never
dressed up as a prediction. It also draws every object you have captured onto a sky chart, against
the Milky Way and the ecliptic, each dot sized by the integration time behind it and each reading
back as the month that object is at its best.

Your log is **permanently private**. There is no shared mode and no admin-wide view, even on an
instance where the Astrodex gallery is shared between users. Each session exports to a
print-friendly PDF, and the log, the gallery and the wishlist all travel in the admin backup
archive.

See it in the [visual tour](https://docs.myastroboard.org/VISUAL_TOUR.html#your-sky), or read the details in
the [Observation Log](https://docs.myastroboard.org/OBSERVATION_LOG.html) and [Your Sky and Wishlist](https://docs.myastroboard.org/SESSION_ANALYTICS.html) pages.

### Also for space enthusiasts

- **Spaceflight tracker**: upcoming and past rocket launches with video links (via Launch Library 2)
- **ISS and Tiangong (CSS) tracking**: live position, upcoming visible passes and solar/lunar transits for your location
- **Astronauts in space**: current ISS crew and all humans currently in orbit
- **Space events**: upcoming spacewalks, dockings, and other spaceflight milestones

## Quick Start

The full documentation is at **[docs.myastroboard.org](https://docs.myastroboard.org/)**. To get started:

- [Installation](https://docs.myastroboard.org/1.INSTALLATION.html) - Docker Compose, or as a
  [Home Assistant app](https://docs.myastroboard.org/1.INSTALLATION.html#option-2-home-assistant-app)
- [Quick Start](https://docs.myastroboard.org/2.QUICKSTART.html) - from a fresh install to your first night plan
- [Updating](https://docs.myastroboard.org/3.UPDATE.html)
- [Reverse Proxy & HTTPS](https://docs.myastroboard.org/6.REVERSE_PROXY.html)
- [Troubleshooting](https://docs.myastroboard.org/TROUBLESHOOTING.html)
- [Connectors](https://docs.myastroboard.org/CONNECTORS.html) and [Home Assistant / MQTT](https://docs.myastroboard.org/HOME_ASSISTANT.html)
- [API Endpoints](https://docs.myastroboard.org/API_ENDPOINTS.html)

The pages are written in the [`docs/`](docs/) folder of this repository; the site is rebuilt from it
each time a change is merged.

## SkyTonight Data Model

SkyTonight runs twice a day:
- 1 hour after nautical dawn
- 1 hour before nautical dusk

When the system clock or timezone cannot be trusted, it falls back to a run every 6 hours.

The generated data (target tables, altitude-vs-time charts, interactive sky map, ...) is based on
your location and observing constraints. Deep-sky data comes from the SkyTonight/PyOngc pipeline
([details](https://docs.myastroboard.org/SKYTONIGHT.html)).

## Privacy

MyAstroBoard is self-hosted and sends nothing to the project: no account, no analytics, no tracking,
no CDN. It is designed to make the GDPR easy for whoever runs an instance: private by default,
personal data export and full erasure per account, picture location data removed on upload, log
retention, and a place to publish your own privacy notice. The operator remains the data controller;
the inventory of what is stored and sent, and a notice template, are in
[docs/PRIVACY.md](https://docs.myastroboard.org/PRIVACY.html).

## Requirements

- Docker and Docker Compose
- Linux host or compatible Docker environment
- At least 1 GB of memory and 1 CPU core for the container ([system requirements](https://docs.myastroboard.org/1.INSTALLATION.html#system-requirements))

Or, without Docker: Home Assistant OS or Supervised on a 64-bit system (amd64 / aarch64), using the
[Home Assistant app](https://docs.myastroboard.org/1.INSTALLATION.html#option-2-home-assistant-app).

Python dependencies are listed in `requirements.txt`.

## Versioning

This project follows Semantic Versioning.
Current version is stored in `VERSION`.
See [CHANGELOG.md](CHANGELOG.md) for released and upcoming changes.

## Contributing

See `CONTRIBUTING.md` and `CODE_OF_CONDUCT.md`.

## License

Licensed under AGPL-3.0.
See `LICENSE` for details.

## Source Code Availability

In accordance with AGPL network-use requirements, source code for deployed versions
is available in this repository:
https://github.com/myastroboard/myastroboard

## Support

Open issues and feature requests on GitHub:
https://github.com/myastroboard/myastroboard/issues
