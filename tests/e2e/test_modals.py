"""Browser end-to-end tests for the shared modal machinery (utils.js openModal /
closeModal / forceCleanupModals / the modal <-> history bridge).

These only show up in a real browser: Bootstrap's backdrop / body-scroll-lock
lifecycle, the hardware Back button closing a modal instead of switching tabs,
and the "close whatever is open before showing the next one" rule that keeps
Bootstrap 5.3 (which cannot stack modals) from stranding a backdrop.

Run at a phone-sized viewport - the reported problems were mobile-only. Tab
navigation is driven through switchMainTab()/switchSubTab() rather than the
navbar, which is collapsed behind a hamburger at this width.
"""

import pytest

pytestmark = pytest.mark.e2e

MOBILE_VIEWPORT = {"width": 390, "height": 844}


def _residue(page):
    """Everything modal-related that could be left hanging on the page."""
    return page.evaluate("""() => ({
            backdrops: document.querySelectorAll('.modal-backdrop').length,
            shown: document.querySelectorAll('.modal.show').length,
            bodyLocked: document.body.classList.contains('modal-open'),
            bodyOverflow: document.body.style.overflow,
        })""")


def _goto_astrodex(page):
    page.set_viewport_size(MOBILE_VIEWPORT)
    page.evaluate("switchMainTab('astrodex')")
    page.wait_for_selector('#add-astrodex-item', state="visible")


def _open_shared_modal(page, settled=True):
    page.evaluate("showAddAstrodexItemModal()")
    page.wait_for_selector('#modal_lg_close.show', state="visible")
    if settled:
        page.wait_for_selector('#modal_lg_close[data-mab-settled="true"]')


def test_close_via_header_x_leaves_no_backdrop_or_scroll_lock(logged_in_page):
    """The classic mobile bug: after closing certain modals the page stayed frozen
    (body kept `modal-open` / `overflow:hidden`) or a blur layer lingered."""
    page = logged_in_page
    _goto_astrodex(page)
    _open_shared_modal(page)

    page.click('#modal_lg_close .btn-close')
    page.wait_for_selector('#modal_lg_close.show', state="detached")
    page.wait_for_function("() => document.querySelectorAll('.modal-backdrop').length === 0")

    assert _residue(page) == {
        "backdrops": 0,
        "shown": 0,
        "bodyLocked": False,
        "bodyOverflow": "",
    }


def test_close_immediately_after_open_is_not_swallowed(logged_in_page):
    """Bootstrap's hide() is a silent no-op mid show-transition - a close fired
    right after open used to leave the modal stuck. The helper defers the hide
    until the show settles."""
    page = logged_in_page
    _goto_astrodex(page)
    _open_shared_modal(page, settled=False)

    # No settle wait - hit it while the show transition is still running.
    page.evaluate("closeModal('#modal_lg_close')")

    page.wait_for_selector('#modal_lg_close.show', state="detached", timeout=8000)
    page.wait_for_function("() => document.querySelectorAll('.modal-backdrop').length === 0")
    assert not _residue(page)["bodyLocked"]


def test_back_button_closes_the_modal_and_keeps_the_tab(logged_in_page):
    """Android Back / iOS swipe-back must dismiss the modal, not navigate the tab
    out from under it."""
    page = logged_in_page
    _goto_astrodex(page)
    _open_shared_modal(page)

    page.go_back()

    page.wait_for_selector('#modal_lg_close.show', state="detached")
    page.wait_for_function("() => document.querySelectorAll('.modal-backdrop').length === 0")
    assert page.locator('.main-tab-btn.active').get_attribute("data-tab") == "astrodex"
    residue = _residue(page)
    assert residue["backdrops"] == 0 and residue["shown"] == 0 and not residue["bodyLocked"]


def _wait_only_modal(page, modal_id):
    """One modal on screen, settled, with one backdrop and the page behind it locked."""
    page.wait_for_function(
        """(id) => {
            const shown = document.querySelectorAll('.modal.show');
            return shown.length === 1 && shown[0].id === id && shown[0].dataset.mabSettled === 'true'
                && document.querySelectorAll('.modal-backdrop').length === 1
                && document.body.classList.contains('modal-open');
        }""",
        arg=modal_id,
    )


def _wait_no_modal(page):
    page.wait_for_function("""() => !document.querySelector('.modal.show, .modal[data-mab-settled="false"]')
            && !document.querySelector('.modal-backdrop') && !document.body.classList.contains('modal-open')""")
    assert _residue(page)["bodyOverflow"] == ""


def _history_level(page):
    return page.evaluate("() => history.state?.mabModal || 0")


def _open_detail_over_the_form(page):
    """The add-target form, filled in and scrolled, with the sheet of a target opened over it."""
    page.set_viewport_size({"width": 390, "height": 420})
    page.evaluate("switchMainTab('astrodex')")
    _open_shared_modal(page)
    left = page.evaluate("""() => {
            const form = document.getElementById('modal_lg_close');
            form.querySelector('input[type="text"]').value = 'typed before';
            const scrolled = [form, form.querySelector('.modal-body')].find(node =>
                node.scrollHeight > node.clientHeight + 60 && getComputedStyle(node).overflowY !== 'visible');
            scrolled.scrollTop = 60;
            return { scroll: scrolled.scrollTop, inModal: scrolled === form };
        }""")
    page.evaluate("showObjectInfoModal('M42')")
    _wait_only_modal(page, 'object-info-modal')
    return left


def _form_as_left(page):
    return page.evaluate("""() => {
            const form = document.getElementById('modal_lg_close');
            return {
                typed: form.querySelector('input[type="text"]').value,
                scrolls: [form.scrollTop, form.querySelector('.modal-body').scrollTop],
            };
        }""")


def test_opening_a_second_modal_replaces_the_first_no_stacked_backdrops(logged_in_page):
    """Without `returnToPrevious`, openModal() fully closes whatever is on screen first:
    exactly one modal and one backdrop at a time, and closing it shows the page again."""
    page = logged_in_page
    _goto_astrodex(page)
    _open_shared_modal(page)

    page.evaluate("openModal('object-info-modal')")
    _wait_only_modal(page, 'object-info-modal')
    assert _history_level(page) == 1

    page.click('#object-info-modal .btn-close')
    _wait_no_modal(page)
    page.wait_for_timeout(400)
    _wait_no_modal(page)
    assert _history_level(page) == 0


@pytest.mark.parametrize("close", ["cross", "escape", "back"])
def test_closing_a_detail_brings_back_the_modal_it_was_opened_over(logged_in_page, close):
    """The sheet of a target opened from another modal is one level above it: closing it,
    whatever the way, shows that modal again as it was left, and closing that one too
    leaves the page clean and the history where it was."""
    page = logged_in_page
    left = _open_detail_over_the_form(page)
    assert _history_level(page) == 2

    if close == "cross":
        page.click('#object-info-modal .btn-close')
    elif close == "escape":
        page.keyboard.press("Escape")
    else:
        page.evaluate("history.back()")
    _wait_only_modal(page, 'modal_lg_close')
    page.wait_for_function("() => history.state?.mabModal === 1")

    form = _form_as_left(page)
    assert form["typed"] == "typed before"
    assert form["scrolls"][0 if left["inModal"] else 1] == left["scroll"] == 60

    page.evaluate("history.back()")
    _wait_no_modal(page)
    assert _history_level(page) == 0
    assert page.evaluate("() => document.querySelector('#astrodex-tab').classList.contains('active')")


def test_closing_everything_does_not_bring_the_waiting_modal_back(logged_in_page):
    """closeModal() without an argument and a tab change close every level, the modal
    waiting underneath included, and run its onHidden once."""
    page = logged_in_page
    page.set_viewport_size(MOBILE_VIEWPORT)
    for closing in ("closeModal()", "switchMainTab('spaceflight')"):
        page.evaluate("switchMainTab('astrodex')")
        page.evaluate("""() => {
                window.__hidden = 0;
                openModal('modal_lg_close', { onHidden: () => { window.__hidden += 1; } });
            }""")
        _wait_only_modal(page, 'modal_lg_close')
        page.evaluate("openModal('object-info-modal', { returnToPrevious: true })")
        _wait_only_modal(page, 'object-info-modal')
        assert page.evaluate("window.__hidden") == 0, "waiting is not closed"

        page.evaluate(closing)
        _wait_no_modal(page)
        page.wait_for_timeout(400)
        _wait_no_modal(page)
        assert page.evaluate("window.__hidden") == 1
        page.wait_for_function("() => !history.state?.mabModal")


def test_closing_a_static_modal_during_its_bounce_raises_no_error(logged_in_page):
    """A click outside a `backdrop: 'static'` modal bounces it; closing it during the
    bounce used to throw from Bootstrap's queued callbacks (the instance was already
    disposed) and leave `modal-static` stuck on the shared shell."""
    page = logged_in_page
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _goto_astrodex(page)

    bounce = page.evaluate("""async () => {
            const el = document.getElementById('modal_lg_close');
            openModal(el, { backdrop: 'static' });
            await new Promise(resolve => el.addEventListener('shown.bs.modal', resolve, { once: true }));
            el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
            el.dispatchEvent(new MouseEvent('click', { bubbles: true }));
            const bounced = el.classList.contains('modal-static');
            const stayedOpen = el.classList.contains('show');
            closeModal(el);
            return { bounced, stayedOpen };
        }""")
    page.wait_for_selector('#modal_lg_close.show', state="detached")
    page.wait_for_timeout(900)

    assert bounce == {"bounced": True, "stayedOpen": True}
    assert errors == []
    assert page.evaluate("document.getElementById('modal_lg_close').classList.contains('modal-static')") is False


def test_switching_tab_with_a_modal_open_closes_it_cleanly(logged_in_page):
    """A modal left open across a tab change would float over the wrong tab or
    strand its backdrop - switchMainTab() now closes it first."""
    page = logged_in_page
    _goto_astrodex(page)
    _open_shared_modal(page)

    page.evaluate("switchMainTab('spaceflight')")

    page.wait_for_selector('#modal_lg_close.show', state="detached")
    page.wait_for_function("() => document.querySelectorAll('.modal-backdrop').length === 0")
    assert page.locator('.main-tab-btn.active').get_attribute("data-tab") == "spaceflight"
    residue = _residue(page)
    assert not residue["bodyLocked"] and residue["bodyOverflow"] == ""


def test_modal_open_does_not_change_the_url_hash(logged_in_page):
    """The synthetic history entry must carry the current URL so Back/Forward over
    it never fires `hashchange` (which would move tabs)."""
    page = logged_in_page
    _goto_astrodex(page)
    url_before = page.url

    _open_shared_modal(page)

    assert page.url == url_before


def _open_first_visit(page, live_server_url, hash_fragment=""):
    """Log in with the Guided Setup Wizard still pending (a fresh install) and load the app."""
    assert page.request.post(f"{live_server_url}/api/auth/login", data={"username": "admin", "password": "admin"}).ok
    assert page.request.put(
        f"{live_server_url}/api/auth/preferences",
        data={"preferences": {"wizard": {"completed": False, "skipped": False}}},
    ).ok
    page.goto(f"{live_server_url}/" + (f"#{hash_fragment}" if hash_fragment else ""))
    page.wait_for_function("window.__myastroboardStartupApplied === true", timeout=30000)


@pytest.mark.parametrize("hash_fragment", ["", "astrodex"])
def test_wizard_stays_open_when_the_startup_tab_is_applied(page, live_server_url, hash_fragment):
    """On a first visit the wizard opens, then initializeApp() switches to the startup
    tab (or the URL's tab); that tab change used to close the wizard a moment after
    it appeared. It is persistent: only its own buttons close it."""
    try:
        _open_first_visit(page, live_server_url, hash_fragment)

        page.wait_for_selector('#wizard-modal.show', state="visible")
        page.wait_for_timeout(1000)  # past every startup tab switch and cleanup timer
        assert page.locator('#wizard-modal').evaluate("el => el.classList.contains('show')")
        assert _residue(page)["backdrops"] == 1

        # A later navigation leaves it open too
        page.evaluate("switchMainTab('spaceflight')")
        page.wait_for_timeout(600)
        assert page.locator('#wizard-modal').evaluate("el => el.classList.contains('show')")

        # ...while its own close path still works and leaves nothing behind
        page.evaluate("closeModal('#wizard-modal')")
        page.wait_for_selector('#wizard-modal.show', state="detached")
        page.wait_for_function("() => document.querySelectorAll('.modal-backdrop').length === 0")
        residue = _residue(page)
        assert not residue["bodyLocked"] and residue["bodyOverflow"] == ""
    finally:
        page.request.put(
            f"{live_server_url}/api/auth/preferences",
            data={"preferences": {"wizard": {"completed": True, "skipped": False}}},
        )
