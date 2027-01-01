"""Tests for the MyAstroShine integration module (observation/myastroshine_integration.py).

Covers the handoff token (mint / verify / tamper / expiry / kid rotation /
malformed ids), the webhook return signature, the source-picture payload, and the
enhanced-duplicate creation (metadata copy, enhanced_* stamps, is_main,
copy_rating, replay 409, missing item 404).
"""

import hashlib
import hmac
import json
import os
import tempfile
import threading
import time
import uuid

import pytest

from db import settings_store, users_store
from observation import astrodex
from observation import myastroshine_integration as integration
from tests.utils.picture_files import png_announcing
from utils import auth

_TOKEN = "mas_abcdef123456extrachars"
_SECRET = "s" * 64

# Handoff identifiers are validated to a strict uuid shape - use real ones.
_UID = str(uuid.uuid4())
_IID = str(uuid.uuid4())
_PID = str(uuid.uuid4())


def _cfg(**overrides):
    cfg = {
        "enabled": True,
        "url": "http://192.168.1.42:8002",
        "token": _TOKEN,
        "signing_secret": _SECRET,
        "callback_url_override": "",
        "copy_rating": False,
    }
    cfg.update(overrides)
    return cfg


def _store_account(role=auth.ROLE_USER):
    """Write the account the handoffs are for."""
    account = auth.User(username="shine", password_hash="unused", role=role, user_id=_UID)
    users_store.upsert_users([account.to_dict()])


@pytest.fixture
def temp_data_dir(monkeypatch):
    """Isolated DATA_DIR (the consumed-jti store is in the per-test database)."""
    _store_account()
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv("DATA_DIR", tmpdir)
        astrodex.ASTRODEX_DIR = os.path.join(tmpdir, "astrodex")
        astrodex.ASTRODEX_IMAGES_DIR = os.path.join(astrodex.ASTRODEX_DIR, "images")
        monkeypatch.setattr(integration, "get_integration_config", lambda config=None: _cfg())
        yield tmpdir


def _seed_item_with_picture(user_id=_UID):
    astrodex.ensure_astrodex_directories()
    item = astrodex.create_astrodex_item(
        user_id,
        {"name": "M31 - Andromeda Galaxy", "type": "Galaxy", "catalogue": "Messier", "constellation": "Andromeda"},
    )
    picture = astrodex.add_picture_to_item(
        user_id,
        item["id"],
        {
            "filename": "src.jpg",
            "date": "2026-08-14",
            "exposition_time": 120,
            "frames": 180,
            "integration_minutes": 360,
            "iso": "800",
            "device": "RC8",
            "filters": "L",
            "notes": "first light",
            "location_id": "loc-1",
            "location_name": "Col de l'Ecre",
            "latitude": 43.75,
            "longitude": 6.9,
            "elevation": 1200,
            "rating": 3.5,
        },
    )
    # Write an actual image file so resolve_source_image_path works.
    with open(os.path.join(astrodex.ASTRODEX_IMAGES_DIR, "src.jpg"), "wb") as handle:
        handle.write(b"\xff\xd8\xff\xe0 fake jpeg")
    return item, picture


def _mint(cfg=None, user_id=_UID, item_id=_IID, picture_id=_PID, callback_base="https://astro.example.com"):
    return integration.mint_handoff(
        cfg or _cfg(), user_id=user_id, item_id=item_id, picture_id=picture_id, callback_base=callback_base
    )["handoff"]


# ---------------------------------------------------------------------------
# integration_enabled
# ---------------------------------------------------------------------------


def test_integration_enabled_requires_all_fields():
    assert integration.integration_enabled(_cfg()) is True
    assert integration.integration_enabled(_cfg(enabled=False)) is False
    assert integration.integration_enabled(_cfg(url="")) is False
    assert integration.integration_enabled(_cfg(token="")) is False
    assert integration.integration_enabled(_cfg(signing_secret="")) is False


def test_integration_enabled_reads_config_when_cfg_omitted(monkeypatch):
    monkeypatch.setattr(integration, "get_integration_config", lambda config=None: _cfg())
    assert integration.integration_enabled() is True


# ---------------------------------------------------------------------------
# Handoff token
# ---------------------------------------------------------------------------


def test_mint_and_verify_handoff_roundtrip():
    cfg = _cfg()
    result = integration.mint_handoff(
        cfg, user_id=_UID, item_id=_IID, picture_id=_PID, callback_base="https://astro.example.com/"
    )
    assert result["myastroshine_url"] == "http://192.168.1.42:8002"
    assert result["open_url"] == f"http://192.168.1.42:8002/#/?handoff={result['handoff']}"

    claims = integration.verify_handoff(cfg, result["handoff"])
    assert claims is not None
    assert claims["item_id"] == _IID
    assert claims["picture_id"] == _PID
    assert claims["user_id"] == _UID
    assert claims["callback_base"] == "https://astro.example.com"
    assert claims["kid"] == _TOKEN[:12]
    assert claims["exp"] - claims["iat"] == integration.MyAstroShineConnector.HANDOFF_TTL_SECONDS


def _forge(cfg=None, **claims):
    """A handoff signed with the shared key, as MyAstroShine could make one."""
    cfg = cfg or _cfg()
    now = int(time.time())
    body = {"kid": cfg["token"][:12], "user_id": _UID, "item_id": _IID, "picture_id": _PID, "iat": now}
    body.update({"exp": now + 600, "jti": str(uuid.uuid4()), **claims})
    return _sign_body(cfg, integration._b64url_encode(integration.canonical_json(body).encode()))


def test_verify_handoff_needs_one_issued_here():
    """The signature alone is not enough: MyAstroShine holds the key too."""
    assert integration.verify_handoff(_cfg(), _forge()) is None


@pytest.mark.parametrize("claim", ["user_id", "item_id", "picture_id", "exp"])
def test_verify_handoff_refuses_an_issued_one_whose_claims_changed(claim):
    """A handoff is worth what it was issued for: that account, that picture, until that time."""
    claims = integration.verify_handoff(_cfg(), _mint())
    changed = claims["exp"] + 86400 if claim == "exp" else str(uuid.uuid4())
    assert integration.verify_handoff(_cfg(), _forge(**claims)) is not None
    assert integration.verify_handoff(_cfg(), _forge(**{**claims, claim: changed})) is None


@pytest.mark.parametrize("stored", [None, ["junk"], {"other": "junk"}])
def test_verify_handoff_without_a_usable_record_refuses(stored):
    """A handoff opened before the board kept a record, or a damaged record: send the picture again."""
    token = _mint()
    settings_store.put_setting(integration.ISSUED_HANDOFFS_KEY, stored or {})
    assert integration.verify_handoff(_cfg(), token) is None
    assert integration.verify_handoff(_cfg(), _mint()) is not None


def test_issued_handoffs_are_bounded_for_each_account(monkeypatch):
    """One more than the limit ends the oldest of the same account, never those of another one."""
    monkeypatch.setattr(integration, "MAX_HANDOFFS_PER_ACCOUNT", 3)
    other = _mint(user_id=str(uuid.uuid4()))
    start = time.time()
    tokens = []
    for second in range(4):
        monkeypatch.setattr(integration.time, "time", lambda second=second: start + second)
        tokens.append(_mint())
    assert [integration.verify_handoff(_cfg(), token) is not None for token in tokens] == [False, True, True, True]
    assert integration.verify_handoff(_cfg(), other) is not None


def test_issued_handoffs_leave_the_record_once_expired(monkeypatch):
    """The record holds no more than what is still valid."""
    _mint()
    later = time.time() + integration.MyAstroShineConnector.HANDOFF_TTL_SECONDS + 10
    monkeypatch.setattr(integration.time, "time", lambda: later)
    _mint()
    assert len(settings_store.get_setting(integration.ISSUED_HANDOFFS_KEY)) == 1


def test_concurrent_handoffs_are_all_recorded():
    """Several members sending a picture at once: none of the handoffs is lost."""
    barrier = threading.Barrier(6)
    tokens = []

    def _send():
        barrier.wait()
        tokens.append(_mint())

    threads = [threading.Thread(target=_send) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(tokens) == 6
    assert all(integration.verify_handoff(_cfg(), token) for token in tokens)


def test_verify_handoff_rejects_tampered_signature():
    token = _mint()
    body, _, sig = token.partition(".")
    assert integration.verify_handoff(_cfg(), f"{body}.{sig[:-2]}xx") is None


def test_verify_handoff_rejects_tampered_payload():
    token = _mint()
    _, _, sig = token.partition(".")
    forged_payload = integration._b64url_encode(json.dumps({"user_id": "attacker"}).encode())
    assert integration.verify_handoff(_cfg(), f"{forged_payload}.{sig}") is None


def test_verify_handoff_rejects_malformed_identifiers():
    # Valid signature, but an id that would escape the per-user Astrodex path.
    token = _mint(user_id="../../etc/passwd")
    assert integration.verify_handoff(_cfg(), token) is None


def test_verify_handoff_rejects_expired(monkeypatch):
    token = _mint()
    real_time = time.time
    far_future = real_time() + integration.MyAstroShineConnector.HANDOFF_TTL_SECONDS + 10
    monkeypatch.setattr(integration.time, "time", lambda: far_future)
    assert integration.verify_handoff(_cfg(), token) is None


def test_verify_handoff_rejects_kid_mismatch_after_token_rotation():
    minted = _mint()
    assert integration.verify_handoff(_cfg(token="mas_zzzzzzzzzzzznew"), minted) is None


def test_verify_handoff_rejects_when_not_configured():
    assert integration.verify_handoff(_cfg(signing_secret=""), "a.b") is None
    assert integration.verify_handoff(_cfg(), "not-a-token") is None


# ---------------------------------------------------------------------------
# canonical_json + webhook signature
# ---------------------------------------------------------------------------


def test_canonical_json_is_sorted_and_compact():
    assert integration.canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'


def test_verify_return_signature_ok_and_tampered():
    cfg = _cfg()
    payload = {"parameters": {"denoise": 0.4}, "myastroshine_version": "0.3.0"}
    image = b"processed-jpeg-bytes"
    signing_input = f"{integration.canonical_json(payload)}\n{hashlib.sha256(image).hexdigest()}".encode()
    good = "sha256=" + hmac.new(_SECRET.encode(), signing_input, hashlib.sha256).hexdigest()

    assert integration.verify_return_signature(cfg, "TOK", payload, image, good) is True
    assert integration.verify_return_signature(cfg, "TOK", payload, b"other-bytes", good) is False
    assert integration.verify_return_signature(cfg, "TOK", {"parameters": {}}, image, good) is False
    assert integration.verify_return_signature(cfg, "TOK", payload, image, "sha256=deadbeef") is False
    assert integration.verify_return_signature(cfg, "TOK", payload, image, "sha256=\u00e9") is False
    assert integration.verify_return_signature(cfg, "TOK", payload, image, "") is False
    assert integration.verify_return_signature(_cfg(signing_secret=""), "TOK", payload, image, good) is False


def _return_signature(handoff, payload, image, version):
    signed = f"{integration.canonical_json(payload)}\n{hashlib.sha256(image).hexdigest()}"
    if version == 2:
        signed = f"v2\n{hashlib.sha256(handoff.encode()).hexdigest()}\n{signed}"
    digest = hmac.new(_SECRET.encode(), signed.encode(), hashlib.sha256).hexdigest()
    return f"{'v2' if version == 2 else 'sha256'}={digest}"


def test_return_signature_of_one_exchange_is_refused_for_another():
    """The second version covers the handoff: what was signed for one is worth nothing with another."""
    payload, image = {"parameters": {}}, b"processed"
    signature = _return_signature("FIRST", payload, image, 2)
    assert integration.verify_return_signature(_cfg(), "SECOND", payload, image, signature) is False
    assert integration.verify_return_signature(_cfg(), "FIRST", payload, b"other", signature) is False
    assert integration.verify_return_signature(_cfg(), "FIRST", payload, image, signature) is True


def test_first_version_is_refused_once_the_second_was_used():
    """An updated MyAstroShine signs the second way: from then on, only that one is accepted."""
    payload, image = {"parameters": {}}, b"processed"
    former = _return_signature("TOK", payload, image, 1)
    assert integration.verify_return_signature(_cfg(), "TOK", payload, image, former) is True

    # A second version that does not match says nothing about MyAstroShine
    wrong = _return_signature("OTHER", payload, image, 2)
    assert integration.verify_return_signature(_cfg(), "TOK", payload, image, wrong) is False
    assert integration.verify_return_signature(_cfg(), "TOK", payload, image, former) is True

    current = _return_signature("TOK", payload, image, 2)
    assert integration.verify_return_signature(_cfg(), "TOK", payload, image, current) is True
    assert integration.verify_return_signature(_cfg(), "TOK", payload, image, former) is False
    assert integration.verify_return_signature(_cfg(), "TOK", payload, image, current) is True

    # A new token may come from another MyAstroShine, not updated yet
    renewed = _cfg(token="mas_another-token")
    assert integration.verify_return_signature(renewed, "TOK", payload, image, former) is True


def test_a_handoff_says_which_signature_is_understood():
    """MyAstroShine signs the second way only for a board that announces it."""
    assert integration.verify_handoff(_cfg(), _mint())["sig"] == 2


# ---------------------------------------------------------------------------
# build_source_payload
# ---------------------------------------------------------------------------


def test_build_source_payload_shape(temp_data_dir):
    item, picture = _seed_item_with_picture()
    claims = {"user_id": _UID, "item_id": item["id"], "picture_id": picture["id"]}
    payload = integration.build_source_payload(claims, token="TOK")

    assert payload["object"] == {
        "item_id": item["id"],
        "name": "M31 - Andromeda Galaxy",
        "type": "Galaxy",
        "catalogue": "Messier",
        "constellation": "Andromeda",
    }
    assert payload["picture"]["source_picture_id"] == picture["id"]
    assert payload["picture"]["exposition_time"] == 120
    assert payload["image"]["url"] == "/api/astrodex/integration/source/image?handoff=TOK"
    assert payload["image"]["filename"] == "src.jpg"
    assert payload["image"]["content_type"] == "image/jpeg"


def test_build_source_payload_leaves_out_the_place_and_the_notes(temp_data_dir):
    """The payload says how the picture was taken, never where, nor what its owner wrote about it."""
    item, picture = _seed_item_with_picture()
    claims = {"user_id": _UID, "item_id": item["id"], "picture_id": picture["id"]}

    payload = integration.build_source_payload(claims, token="TOK")

    assert payload is not None
    private_fields = {"location_id", "location_name", "latitude", "longitude", "elevation", "notes"}
    assert private_fields.isdisjoint(payload["picture"])
    serialized = json.dumps(payload)
    for value in ("Col de l'Ecre", "43.75", "6.9", "1200", "loc-1", "first light"):
        assert value not in serialized


def test_build_source_payload_missing_returns_none(temp_data_dir):
    _seed_item_with_picture()
    claims = {"user_id": _UID, "item_id": str(uuid.uuid4()), "picture_id": str(uuid.uuid4())}
    assert integration.build_source_payload(claims) is None


def test_build_source_payload_rejects_bad_user_id(temp_data_dir):
    _seed_item_with_picture()
    claims = {"user_id": "../../etc", "item_id": str(uuid.uuid4()), "picture_id": str(uuid.uuid4())}
    assert integration.build_source_payload(claims) is None


def test_resolve_source_image_path(temp_data_dir):
    item, picture = _seed_item_with_picture()
    claims = {"user_id": _UID, "item_id": item["id"], "picture_id": picture["id"]}
    path = integration.resolve_source_image_path(claims)
    assert path and os.path.isfile(path)


# ---------------------------------------------------------------------------
# create_enhanced_duplicate
# ---------------------------------------------------------------------------


def _claims_for(item, picture, user_id=_UID, jti=None):
    return {
        "user_id": user_id,
        "item_id": item["id"],
        "picture_id": picture["id"],
        "jti": jti or str(uuid.uuid4()),
        "exp": time.time() + 600,
    }


def test_create_enhanced_duplicate_copies_metadata_and_stamps(temp_data_dir):
    item, source = _seed_item_with_picture()
    payload = {"parameters": {"sharpen": 0.2}, "myastroshine_version": "0.3.0"}

    result = integration.create_enhanced_duplicate(_claims_for(item, source), b"enhanced-jpeg", payload)
    assert result["status"] == "created"

    stored = astrodex.get_astrodex_item(_UID, item["id"])
    assert len(stored["pictures"]) == 2
    dup = stored["pictures"][1]
    assert dup["is_main"] is False
    assert dup["exposition_time"] == 120
    assert dup["device"] == "RC8"
    assert dup["location_name"] == "Col de l'Ecre"
    assert dup["rating"] is None  # copy_rating defaults to False
    assert dup["enhanced_by"] == "myastroshine"
    assert dup["enhanced_from_picture_id"] == source["id"]
    assert dup["enhanced_parameters"] == {"sharpen": 0.2}
    assert dup["enhanced_source_version"] == "0.3.0"
    assert dup["filename"] != source["filename"]
    assert os.path.isfile(os.path.join(astrodex.ASTRODEX_IMAGES_DIR, dup["filename"]))


@pytest.mark.parametrize("excluded", [True, False])
def test_what_is_made_from_a_picture_kept_off_the_public_page_is_kept_off_it_too(temp_data_dir, excluded):
    item, source = _seed_item_with_picture()
    astrodex.update_picture(_UID, item["id"], source["id"], {"public_excluded": excluded})

    integration.create_enhanced_duplicate(_claims_for(item, source), b"enhanced-jpeg", {})

    duplicate = astrodex.get_astrodex_item(_UID, item["id"])["pictures"][1]
    assert duplicate.get("public_excluded", False) is excluded


def test_create_enhanced_duplicate_copy_rating(temp_data_dir, monkeypatch):
    monkeypatch.setattr(integration, "get_integration_config", lambda config=None: _cfg(copy_rating=True))
    item, source = _seed_item_with_picture()
    integration.create_enhanced_duplicate(_claims_for(item, source), b"jpeg", {"parameters": {}})
    dup = astrodex.get_astrodex_item(_UID, item["id"])["pictures"][1]
    assert dup["rating"] == 3.5


def test_create_enhanced_duplicate_replay_is_409(temp_data_dir):
    item, source = _seed_item_with_picture()
    claims = _claims_for(item, source)
    integration.create_enhanced_duplicate(claims, b"jpeg", {"parameters": {}})
    with pytest.raises(integration.EnhancedDuplicateError) as excinfo:
        integration.create_enhanced_duplicate(claims, b"jpeg", {"parameters": {}})
    assert excinfo.value.status == 409


def test_create_enhanced_duplicate_unknown_item_is_404(temp_data_dir):
    _seed_item_with_picture()
    bad = {
        "user_id": _UID,
        "item_id": str(uuid.uuid4()),
        "picture_id": str(uuid.uuid4()),
        "jti": str(uuid.uuid4()),
        "exp": time.time() + 60,
    }
    with pytest.raises(integration.EnhancedDuplicateError) as excinfo:
        integration.create_enhanced_duplicate(bad, b"jpeg", {"parameters": {}})
    assert excinfo.value.status == 404


@pytest.mark.parametrize("became", ["read-only", "deleted"])
def test_create_enhanced_duplicate_needs_an_account_that_may_write(temp_data_dir, became):
    """The handoff lasts for hours: an account made read-only or deleted meanwhile adds no picture."""
    item, source = _seed_item_with_picture()
    if became == "deleted":
        users_store.delete_user(_UID)
    else:
        _store_account(role=auth.ROLE_READ_ONLY)

    with pytest.raises(integration.EnhancedDuplicateError) as exc:
        integration.create_enhanced_duplicate(_claims_for(item, source), b"jpeg", {"parameters": {}})

    assert exc.value.status == 403
    assert os.listdir(astrodex.ASTRODEX_IMAGES_DIR) == ["src.jpg"]


def test_create_enhanced_duplicate_rejects_bad_ids(temp_data_dir):
    item, source = _seed_item_with_picture()
    bad = _claims_for(item, source, user_id="../../etc/passwd")
    with pytest.raises(integration.EnhancedDuplicateError) as excinfo:
        integration.create_enhanced_duplicate(bad, b"jpeg", {"parameters": {}})
    assert excinfo.value.status == 401


def test_consumed_jti_is_stored(temp_data_dir):
    integration.mark_handoff_consumed("jti-persist", time.time() + 300)
    assert "jti-persist" in _stored_jtis()
    assert integration.is_handoff_consumed("jti-persist") is True


# ---------------------------------------------------------------------------
# get_integration_config (the real one - other tests monkeypatch it away)
# ---------------------------------------------------------------------------


def test_get_integration_config_from_explicit_config():
    cfg = integration.get_integration_config({"connectors": {"myastroshine": {"url": "http://x:1"}}})
    assert cfg == {"url": "http://x:1"}


def test_get_integration_config_handles_missing_and_none_block():
    assert integration.get_integration_config({"connectors": {"myastroshine": None}}) == {}
    assert integration.get_integration_config({}) == {}


def test_get_integration_config_loads_config_when_omitted(monkeypatch):
    monkeypatch.setattr(integration, "load_config", lambda: {"connectors": {"myastroshine": {"enabled": True}}})
    assert integration.get_integration_config() == {"enabled": True}


# ---------------------------------------------------------------------------
# verify_handoff - forged-but-signed payloads exercise the decode / shape guards
# ---------------------------------------------------------------------------


def _sign_body(cfg, body: str) -> str:
    sig = integration._b64url_encode(
        hmac.new(cfg["signing_secret"].encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    )
    return f"{body}.{sig}"


def test_verify_handoff_rejects_undecodable_json_payload():
    cfg = _cfg()
    token = _sign_body(cfg, integration._b64url_encode(b"this is not json{"))
    assert integration.verify_handoff(cfg, token) is None


def test_verify_handoff_rejects_non_dict_claims():
    cfg = _cfg()
    token = _sign_body(cfg, integration._b64url_encode(b"123"))
    assert integration.verify_handoff(cfg, token) is None


def test_verify_handoff_rejects_non_numeric_exp():
    cfg = _cfg()
    body = integration._b64url_encode(
        integration.canonical_json({"kid": _TOKEN[:12], "exp": "not-a-number"}).encode("utf-8")
    )
    assert integration.verify_handoff(cfg, _sign_body(cfg, body)) is None


# ---------------------------------------------------------------------------
# consumed-jti store: resilience + expiry pruning + sharing between workers
# ---------------------------------------------------------------------------


def _stored_jtis():
    return settings_store.get_setting(integration.CONSUMED_HANDOFFS_KEY) or {}


def _store_jtis(value):
    """Write the store directly, as another gunicorn worker would."""
    settings_store.put_setting(integration.CONSUMED_HANDOFFS_KEY, value)


def test_malformed_store_reads_as_nothing_consumed(temp_data_dir):
    _store_jtis(["not", "a", "dict"])
    assert integration.is_handoff_consumed("anything") is False
    assert integration.claim_handoff("anything", time.time() + 300) is True


def test_bad_and_expired_entries_are_ignored(temp_data_dir):
    _store_jtis({"good": time.time() + 300, "unparseable": "xxx", "expired": 1.0})
    assert integration.is_handoff_consumed("good") is True
    assert integration.is_handoff_consumed("unparseable") is False
    assert integration.is_handoff_consumed("expired") is False


def test_mark_handoff_consumed_default_expiry_and_prunes_expired(temp_data_dir):
    _store_jtis({"already-expired": time.time() - 10})
    integration.mark_handoff_consumed("fresh")  # no explicit expiry -> TTL default
    stored = _stored_jtis()
    assert stored["fresh"] > time.time()
    assert "already-expired" not in stored


def test_jti_spent_by_another_worker_is_seen_as_consumed(temp_data_dir):
    _store_jtis({"jti-other-worker": time.time() + 300})
    assert integration.is_handoff_consumed("jti-other-worker") is True
    assert integration.claim_handoff("jti-other-worker") is False


def test_mark_keeps_jtis_stored_by_another_worker(temp_data_dir):
    _store_jtis({"jti-from-a": time.time() + 300})
    integration.mark_handoff_consumed("jti-from-b", time.time() + 300)
    assert {"jti-from-a", "jti-from-b"} <= set(_stored_jtis())


def test_claim_handoff_is_single_use(temp_data_dir):
    assert integration.claim_handoff("jti-once", time.time() + 300) is True
    assert integration.claim_handoff("jti-once", time.time() + 300) is False


def test_claim_handoff_reclaims_expired_jti_with_default_expiry(temp_data_dir):
    _store_jtis({"jti-expired": time.time() - 5})
    assert integration.claim_handoff("jti-expired") is True
    assert _stored_jtis()["jti-expired"] > time.time()


def test_release_handoff_removes_jti(temp_data_dir):
    integration.claim_handoff("jti-release", time.time() + 300)
    integration.release_handoff("jti-release")
    assert "jti-release" not in _stored_jtis()
    assert integration.is_handoff_consumed("jti-release") is False


def test_concurrent_claims_of_one_jti_let_exactly_one_through(temp_data_dir):
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(integration.claim_handoff("jti-race", time.time() + 300)))
        for _ in range(6)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [False] * 5 + [True]


def test_create_enhanced_duplicate_replay_rejected_across_workers(temp_data_dir):
    item, source = _seed_item_with_picture()
    claims = _claims_for(item, source)
    integration.create_enhanced_duplicate(claims, b"jpeg", {"parameters": {}})
    with pytest.raises(integration.EnhancedDuplicateError) as excinfo:
        integration.create_enhanced_duplicate(claims, b"jpeg", {"parameters": {}})
    assert excinfo.value.status == 409


def test_failed_enhanced_duplicate_releases_jti_for_retry(temp_data_dir):
    item, source = _seed_item_with_picture()
    claims = dict(_claims_for(item, source), item_id=str(uuid.uuid4()))  # item does not exist
    with pytest.raises(integration.EnhancedDuplicateError) as excinfo:
        integration.create_enhanced_duplicate(claims, b"jpeg", {"parameters": {}})
    assert excinfo.value.status == 404
    assert integration.is_handoff_consumed(claims["jti"]) is False


# ---------------------------------------------------------------------------
# _find_item_and_picture / build_source_payload / resolve_source_image_path
# ---------------------------------------------------------------------------


def test_find_item_and_picture_scans_past_non_matching_pictures(temp_data_dir):
    item, _ = _seed_item_with_picture()
    second = astrodex.add_picture_to_item(_UID, item["id"], {"filename": "b.jpg"})
    found_item, found_picture = integration._find_item_and_picture(_UID, item["id"], second["id"])
    assert found_item["id"] == item["id"]
    assert found_picture["id"] == second["id"]


def test_find_item_and_picture_known_item_unknown_picture(temp_data_dir):
    item, _ = _seed_item_with_picture()
    found_item, found_picture = integration._find_item_and_picture(_UID, item["id"], str(uuid.uuid4()))
    assert found_item["id"] == item["id"]
    assert found_picture is None


def test_resolve_source_image_path_missing_picture(temp_data_dir):
    _seed_item_with_picture()
    claims = {"user_id": _UID, "item_id": str(uuid.uuid4()), "picture_id": str(uuid.uuid4())}
    assert integration.resolve_source_image_path(claims) is None


def test_resolve_source_image_path_picture_without_filename(temp_data_dir):
    item = astrodex.create_astrodex_item(_UID, {"name": "M42", "type": "Nebula"})
    picture = astrodex.add_picture_to_item(_UID, item["id"], {"filename": ""})
    claims = {"user_id": _UID, "item_id": item["id"], "picture_id": picture["id"]}
    assert integration.resolve_source_image_path(claims) is None


def test_resolve_source_image_path_file_absent_on_disk(temp_data_dir):
    item = astrodex.create_astrodex_item(_UID, {"name": "M42", "type": "Nebula"})
    picture = astrodex.add_picture_to_item(_UID, item["id"], {"filename": "ghost.jpg"})
    claims = {"user_id": _UID, "item_id": item["id"], "picture_id": picture["id"]}
    assert integration.resolve_source_image_path(claims) is None


# ---------------------------------------------------------------------------
# _save_enhanced_image guard + create_enhanced_duplicate secondary failures
# ---------------------------------------------------------------------------


def test_save_enhanced_image_rejects_bad_user_id(temp_data_dir):
    assert integration._save_enhanced_image("../../etc/passwd", b"jpeg") is None


def test_create_enhanced_duplicate_appends_note(temp_data_dir):
    item, source = _seed_item_with_picture()  # source already has notes="first light"
    integration.create_enhanced_duplicate(
        _claims_for(item, source), b"jpeg", {"parameters": {}, "note": "  denoised x3  "}
    )
    dup = astrodex.get_astrodex_item(_UID, item["id"])["pictures"][1]
    assert dup["notes"] == "first light\ndenoised x3"


def test_create_enhanced_duplicate_note_without_base_notes(temp_data_dir):
    item = astrodex.create_astrodex_item(_UID, {"name": "M13", "type": "Cluster"})
    source = astrodex.add_picture_to_item(_UID, item["id"], {"filename": "s.jpg"})
    astrodex.ensure_astrodex_directories()
    with open(os.path.join(astrodex.ASTRODEX_IMAGES_DIR, "s.jpg"), "wb") as handle:
        handle.write(b"\xff\xd8\xff")
    integration.create_enhanced_duplicate(
        _claims_for(item, source), b"jpeg", {"parameters": {}, "note": "stand-alone note"}
    )
    dup = astrodex.get_astrodex_item(_UID, item["id"])["pictures"][1]
    assert dup["notes"] == "stand-alone note"


def test_create_enhanced_duplicate_image_store_failure_is_500(temp_data_dir, monkeypatch):
    item, source = _seed_item_with_picture()
    monkeypatch.setattr(integration, "_save_enhanced_image", lambda *a, **k: None)
    with pytest.raises(integration.EnhancedDuplicateError) as excinfo:
        integration.create_enhanced_duplicate(_claims_for(item, source), b"jpeg", {"parameters": {}})
    assert excinfo.value.status == 500


def test_create_enhanced_duplicate_item_vanishes_on_save_is_404(temp_data_dir, monkeypatch):
    item, source = _seed_item_with_picture()
    monkeypatch.setattr(integration.astrodex, "add_picture_to_item", lambda *a, **k: None)
    with pytest.raises(integration.EnhancedDuplicateError) as excinfo:
        integration.create_enhanced_duplicate(_claims_for(item, source), b"jpeg", {"parameters": {}})
    assert excinfo.value.status == 404


def test_save_enhanced_image_refuses_a_path_resolving_outside_the_images_folder(temp_data_dir, symlink_escape):
    """A symlink planted in the images folder must not redirect the enhanced picture elsewhere."""
    astrodex.ensure_astrodex_directories()
    outside = symlink_escape(astrodex.ASTRODEX_IMAGES_DIR)

    assert integration._save_enhanced_image(_UID, b"jpeg") is None
    assert list(outside.iterdir()) == []
    assert os.listdir(astrodex.ASTRODEX_IMAGES_DIR) == []


def test_create_enhanced_duplicate_refuses_a_picture_it_could_never_show(temp_data_dir):
    """The answer is 413, no file is written, and the handoff can be used again."""
    item, source = _seed_item_with_picture()
    claims = _claims_for(item, source)
    images_before = os.listdir(astrodex.ASTRODEX_IMAGES_DIR)
    with pytest.raises(integration.EnhancedDuplicateError) as raised:
        integration.create_enhanced_duplicate(claims, png_announcing(20_000, 20_000), {"parameters": {}})
    assert raised.value.status == 413
    assert os.listdir(astrodex.ASTRODEX_IMAGES_DIR) == images_before
    result = integration.create_enhanced_duplicate(claims, b"enhanced-jpeg", {"parameters": {}})
    assert result["status"] == "created"
