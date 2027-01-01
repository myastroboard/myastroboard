# Public page

A page each member can open to people who have no account: the pictures of their Astrodex, their figures,
tonight's sky over their site. It lives at `/u/<address>` on the instance, for example
`https://astro.example.org/u/deep-sky-garden`.

Nothing is public until two people have said yes, and both answers are no to begin with:

1. the administrator lets members open a page;
2. the member opens theirs. The application then says how many pictures become visible, and asks to confirm.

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
| My pictures | On | All the pictures of your Astrodex, **including the ones you add later**, except those you exclude. Each comes with the name, type and constellation of the object, its date and its integration time |
| My figures | Off | Objects, integration time, nights, constellations, progress per catalogue |
| My badges | Off | The highest badge of each kind, without dates |
| My equipment | Off | The names of your combinations, telescopes and cameras, no settings |
| Tonight's conditions | Off | A score out of 10, a few words and the Moon, for the site you choose |

### Keeping a picture off the page

Once your page is open, there are three places to do it:

- **When you add or edit a picture**, in the Astrodex or from the Observation Log: the box *Keep off my
  public page*.
- **On a picture of the Astrodex**: the button with a globe. A crossed-out eye marks the pictures that
  are kept off.
- **In the panel of the page**: *Excluded pictures* lists all your pictures. A tick applies at once, and a
  switch shows only the excluded ones, to check them or put them back.

An excluded picture is no longer given from the next request on. The browser of somebody who already saw
it may keep it for ten minutes, and nothing can take back a copy they saved.

A picture that comes back from [MyAstroShine](MYASTROSHINE.md) is excluded when its source is. In private
Astrodex mode (App settings -> Identity & sharing) the gallery is hidden altogether.

### What visitors can do

- **Filter** the gallery by type of object and by constellation, and **sort** it: newest, oldest, longest
  integration, best rated, by name. The filters only offer what the gallery holds, and show up from two
  choices on. Your ratings are used to sort, and are never shown.
- **Turn the pages**: 24 pictures each. A page shows the 1,000 most recent pictures at most.
- **Choose the language**, at the top of the page, among the seven of the application. The page opens in
  the one of the visitor's browser.
- **Share what they see**: the filters, the order and the language are in the address.

Light or dark follows the visitor's device.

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

Two things are worth knowing before you show more:

- **Tonight's conditions follow the weather of your site.** The page gives no time at all, because the
  hour at which a site gets dark gives its position away, and it only changes every six hours. But
  somebody who compares the score with weather maps for weeks could guess your region.
- **A picture of the whole sky tells where it was taken.** The stars are enough, and some cameras print
  their coordinates on the picture. Exclude yours if the place is a secret.

---

## For the admin

**App settings -> Identity & sharing -> Public pages**

| Setting | Default | Description |
|---|---|---|
| Let members open a public page | Off | While it is off, every page answers as if it did not exist, and no member can open one |

- The switch is refused while an administrator still has the default password: a public address also
  brings visitors to the sign-in page.
- **Serve the instance over HTTPS** before you turn it on, and follow
  [Reverse Proxy & HTTPS](6.REVERSE_PROXY.md): declare your proxy, or all the visitors count as one in
  the limits below, and leave its picture cache off, or a picture stays visible after it is excluded.
- To open only these pages to the Internet and keep the rest for your network, let your proxy pass their
  paths and nothing else ([example](6.REVERSE_PROXY.md#only-the-public-pages-on-the-internet)).
- **App settings -> Users** shows a link to the page of each member who opened one. **Reset profile**
  closes it and erases its address and texts.
- Restoring a backup turns public pages off until you turn them on again: it could bring back a page that
  was closed or a picture that was excluded since.
- A new login name may not read like the address of a public page, which would give it away.
- A member who becomes read-only, and an account that is deleted, have no page anymore.
- You publish on the web on behalf of your members: see [PRIVACY.md](PRIVACY.md#public-pages).

### Limits

For each network address: 600 requests a minute, and 300 pictures to draw in ten minutes (600 for everybody
together). A picture is drawn once, then kept in memory. Past the limit, the answer is `429`.

---

## For developers

| Piece | Where |
|---|---|
| What a page may show | `backend/community/public_page.py` - `find_page()` is the only way in |
| Pictures: which ones, filters, order, pages | `backend/community/public_gallery.py` |
| Pages, pictures and widget for visitors | `backend/blueprints/public_page.py` - reads no session, sets no cookie |
| Settings, for the member | `backend/blueprints/public_page_settings.py` |
| Record and its validation | `profile.public_page`, `backend/utils/user_identity.py`; address checks in `UserManager.update_public_page()` |
| Excluded picture | `public_excluded` of the picture, only there when it is true |
| A picture's public name | Made from its record with the secret key of the instance (`public_gallery.py`), stored nowhere. It changes with the file |
| Content Security Policy | `PUBLIC_PAGE_POLICIES` in `backend/utils/response_headers.py` - no script at all |
| Templates and style | `templates/public_*.html`, `templates/_public_*.html`, `static/css/public_page.css`, with the colors of `bs_variables.css` |
| Editor | `static/js/public_page.js` |

Rules to keep when you change it:

- build what is shown field by field; never take a record and remove fields from it;
- no script, no session, no time of the night, no name used inside the instance;
- one answer for a page that does not exist, that is closed, or that is not allowed;
- what a visitor asks for is compared with the values the gallery holds, and dropped when it is not one
  of them: nothing typed in an address is ever shown;
- nothing a visitor does may call another service, or cost more when there are more of them;
- a theme color changed in `bs_variables.css` is repeated in the dark block of `public_page.css`, which
  has no script to choose the theme (a test compares them);
- a new block is off by default, and `tests/blueprints/test_public_page.py` checks that it gives nothing away.

Routes: [API_ENDPOINTS.md](API_ENDPOINTS.md#public-pages-see-docspublic_pagemd).
