# Public page

A page each member can open to people who have no account: their best pictures, their figures, tonight's
sky over their site. It lives at `/u/<address>` on the instance, for example
`https://astro.example.org/u/deep-sky-garden`.

Nothing is public until three things are on, and each is off to begin with:

1. the administrator lets members open a page;
2. the member opens theirs;
3. for a picture, the member marks that picture.

---

## Opening a page (My settings -> Profile -> My public page)

| Setting | What it does |
|---|---|
| Open my page | Anyone who has the address can see it. Closing it works at once, even after the administrator turned public pages off. |
| Address of the page | 3 to 40 lower-case letters, digits and dashes. It may not be your login name, nor read like somebody else's. |
| Title, Text | Written for this page only (60 and 600 characters, plain text). Your display name and the *About me* of your Community profile are never copied here. Without a title, the page shows its address. |
| What visitors see | One switch per block, see below. |
| Let search engines list this page | Off by default, and only possible when the administrator allows search engines for the instance. |

The panel warns when the address cannot be shared yet: an address of your own network, or plain HTTP.

### The blocks

| Block | At first | What it shows |
|---|---|---|
| My pictures | On, and empty | The pictures you mark as public, 60 at most, newest first, each with the name of the object, its date and its integration time |
| My figures | Off | Objects, integration time, nights, constellations, progress per catalogue |
| My badges | Off | The highest badge of each kind, without dates |
| My equipment | Off | The names of your combinations, telescopes and cameras, no settings |
| Tonight's conditions | Off | A score out of 10, a few words and the Moon, for the site you choose |
| Live AllSky picture | Off | The picture of the instance's [AllSky camera](OBSERVATORY.md), a minute old at most. The administrator has to allow it too |

### Choosing the pictures

- **Choose the pictures** in the same panel lists all your Astrodex pictures: a tick applies at once.
- In the Astrodex, the globe button of a picture does the same once your page is open. A globe marks the
  pictures that are public.

A picture that is withdrawn is no longer given from the next request on. The browser of somebody who
already saw it may keep it for ten minutes, and nothing can take back a copy they saved. Marking it
again gives it a new address: the old one never works again.

In private Astrodex mode (App settings -> Configuration) the gallery is hidden, whatever is marked.

### Tonight's sky on another web site

The panel gives a piece of HTML for the site of a club, a blog or a school: a small frame with tonight's
score and the Moon. Add `?theme=dark` or `?theme=light` to choose the colors, `?lang=fr` to choose the
language.

---

## What is never on it

- your login name, your account, your e-mail or any setting of the instance;
- any location: no name, no coordinates, no time zone;
- your notes, and the Observation Log itself (only the figures drawn from it, when you show them);
- an original file: pictures are drawn again at a reduced size (400 and 1080 pixels), without the data
  written by the camera.

Two things are worth knowing before you turn a block on:

- **Tonight's conditions follow the weather of your site.** The page gives no time at all, because the
  hour at which a site gets dark gives its position away, and it only changes every six hours. But
  somebody who compares the score with weather maps for weeks could guess your region.
- **A picture of the whole sky tells where it was taken.** The stars are enough, and some cameras print
  their coordinates on the picture. Show the AllSky picture only if the place is no secret.

---

## For the admin

**App settings -> Configuration -> Public pages**

| Setting | Default | Description |
|---|---|---|
| Let members open a public page | Off | While it is off, every page answers as if it did not exist, and no member can open one |
| Let these pages show the live AllSky picture | Off | Needs the [AllSky connector](CONNECTORS.md) |

- The switch is refused while an administrator still has the default password: a public address also
  brings visitors to the sign-in page.
- **Serve the instance over HTTPS** before you turn it on, and follow
  [Reverse Proxy & HTTPS](6.REVERSE_PROXY.md): declare your proxy, or all the visitors count as one in
  the limits below, and leave its picture cache off, or a withdrawn picture stays visible.
- To open only these pages to the Internet and keep the rest for your network, let your proxy pass their
  paths and nothing else ([example](6.REVERSE_PROXY.md#only-the-public-pages-on-the-internet)).
- **App settings -> Users** shows a link to the page of each member who opened one. **Reset profile**
  closes it and erases its address and texts.
- Restoring a backup turns public pages off until you turn them on again: it could bring back a page that
  was closed or a picture that was withdrawn since.
- A new login name may not read like the address of a public page, which would give it away.
- A member who becomes read-only, and an account that is deleted, have no page anymore.
- You publish on the web on behalf of your members: see [PRIVACY.md](PRIVACY.md#public-pages).

### Limits

For each network address: 600 requests a minute, and 150 pictures to draw in ten minutes (600 for everybody
together). A picture is drawn once, then kept in memory. Past the limit, the answer is `429`.

---

## For developers

| Piece | Where |
|---|---|
| What a page may show | `backend/community/public_page.py` - `find_page()` is the only way in |
| Pages, pictures and widget for visitors | `backend/blueprints/public_page.py` - reads no session, sets no cookie |
| Settings, for the member | `backend/blueprints/public_page_settings.py` |
| Record and its validation | `profile.public_page`, `backend/utils/user_identity.py`; address checks in `UserManager.update_public_page()` |
| A picture's public name | `public_id` of the picture, 16 random characters, `astrodex.set_picture_public()` only |
| AllSky picture | `backend/connectors/allsky_snapshot.py` - one request to the camera a minute, whoever asks |
| Content Security Policy | `PUBLIC_PAGE_POLICIES` in `backend/utils/response_headers.py` - no script at all |
| Templates and style | `templates/public_*.html`, `templates/_public_*.html`, `static/css/public_page.css` |
| Editor | `static/js/public_page.js` |

Rules to keep when you change it:

- build what is shown field by field; never take a record and remove fields from it;
- no script, no session, no time of the night, no name used inside the instance;
- one answer for a page that does not exist, that is closed, or that is not allowed;
- nothing a visitor does may call another service, or cost more when there are more of them;
- a new block is off by default, and `tests/blueprints/test_public_page.py` checks that it gives nothing away.

Routes: [API_ENDPOINTS.md](API_ENDPOINTS.md#public-pages-see-docspublic_pagemd).
