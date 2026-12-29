"""
MQTT publisher - the background thread behind the MQTT / Home Assistant connector.

Same runtime shape as the push scheduler: one daemon thread per install (a lock file under
``DATA_DIR/cache`` keeps the second gunicorn worker out), started from ``app.py``, stopped at
exit. It wakes every ``TICK_SECONDS`` and, when the connector is enabled, keeps a paho client
connected and runs a publish cycle every ``publish_interval_seconds``:

1. ``mqtt_payloads.collect`` builds the devices (locations, opted-in users, the board);
2. discovery messages are (re)published when they changed, states when their JSON changed,
   the image when the picture behind it changed - or everything on a *full* cycle (first
   connect, Home Assistant birth message, config change, "publish now", periodic refresh);
3. every topic published is recorded in a manifest; topics the previous cycle published and
   this one no longer wants (module off, user opted out, location gone) receive an empty
   retained payload, which is how a retained message is deleted and how Home Assistant drops
   a discovered device. A topic leaves the manifest once the broker confirmed its deletion;
4. a status file is written for ``GET /api/connectors/mqtt/status`` (any worker can read it).

What belongs to an account does not stay on a broker the publisher left: its topics are deleted
when the connector is switched off and before it moves to another broker (``_withdraw_users``,
``_change_broker``). The locations and the board stay there as unavailable until a ``remove``.

The routes talk to the thread through a trigger file (``publish`` / ``remove``), never
in-process: the worker that serves the request is not necessarily the one owning the thread.

Feature packages are only reached through ``mqtt_payloads`` (lazy imports) - see
``mqtt_connector.py`` for why ``connectors/`` must not import them at module level.
"""

import hashlib
import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from connectors.mqtt_connector import MqttConnector
from connectors.mqtt_payloads import Device
from utils.constants import DATA_DIR_CACHE
from utils.logging_config import get_logger
from utils.mqtt_connections import connection_for, connection_password

# Windows-compatible file locking (same split as cache_scheduler.py)
if sys.platform == "win32":
    import msvcrt
else:  # pragma: no cover - import-time platform choice; the flock calls are tested
    import fcntl

if TYPE_CHECKING:
    from paho.mqtt.client import Client, ConnectFlags, DisconnectFlags, MQTTMessage
    from paho.mqtt.properties import Properties
    from paho.mqtt.reasoncodes import ReasonCode

logger = get_logger(__name__)

TICK_SECONDS = 5
CONNECT_WAIT_SECONDS = 10  # how long a synchronous "remove" waits for the broker
CLEAR_WAIT_SECONDS = 5  # how long the broker has to confirm the topics being deleted
# Between two attempts at a broker that was away when the connector was switched off
WITHDRAW_RETRY_SECONDS = 3600
MAX_BROKERS_LEFT = 5
# How long stop() waits for a tick in progress before publishing "offline" and
# disconnecting - kept short so a container stop fits its timeout (Docker / Home
# Assistant: 10 s) alongside the other background jobs.
SHUTDOWN_JOIN_SECONDS = 3

LOCK_FILE = os.path.join(DATA_DIR_CACHE, "mqtt_publisher.lock")
TRIGGER_FILE = os.path.join(DATA_DIR_CACHE, "mqtt_publisher.trigger")
STATUS_FILE = os.path.join(DATA_DIR_CACHE, "mqtt_publisher_status.json")
MANIFEST_FILE = os.path.join(DATA_DIR_CACHE, "mqtt_publisher_manifest.json")

_ACTIONS = ("publish", "remove")

# The state and the discovery message of an account's device (MqttConnector's topic layout)
_USER_TOPIC = re.compile(r"/user/[^/]+/state$|/device/[^/]*_user_[^/]+/config$")


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def _write_json(path: str, payload: dict[str, Any]) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
        os.replace(tmp, path)
        return True
    except OSError as exc:
        logger.error(f"MQTT publisher: could not write {path}: {exc}")
        return False


def _read_json(path: str) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except OSError, ValueError:
        return None


# ---------------------------------------------------------------------------
# Cross-worker channel: trigger file (routes -> thread) and status file (thread -> routes)
# ---------------------------------------------------------------------------


def request_action(action: str) -> bool:
    """Ask the owning thread for a ``publish`` (full republish) or ``remove`` (purge)."""
    if action not in _ACTIONS:
        return False
    return _write_json(TRIGGER_FILE, {"action": action, "requested_at": _iso(_now())})


def _consume_trigger() -> str | None:
    data = _read_json(TRIGGER_FILE)
    if data is None and not os.path.exists(TRIGGER_FILE):
        return None
    try:
        os.remove(TRIGGER_FILE)
    except OSError:
        pass
    action = (data or {}).get("action")
    return action if action in _ACTIONS else None


def default_status() -> dict[str, Any]:
    return {
        "enabled": False,
        "configured": False,
        "connected": False,
        "broker": None,
        "client_id": None,
        "discovery_enabled": True,
        "user_modules_enabled": False,
        "last_publish_at": None,
        "last_error": None,
        "last_error_at": None,
        "devices": [],
        "messages_total": 0,
        "updated_at": None,
    }


def read_status() -> dict[str, Any]:
    """The last status the publisher thread wrote, or an idle default."""
    status = default_status()
    stored = _read_json(STATUS_FILE)
    if stored:
        status.update({k: v for k, v in stored.items() if k in status})
    return status


# ---------------------------------------------------------------------------
# Publisher
# ---------------------------------------------------------------------------


class MqttPublisher:
    """One instance per process; ``start()`` only wins in the worker that gets the lock."""

    def __init__(
        self,
        client_factory: Callable[[str], Any] | None = None,
        config_loader: Callable[[], dict[str, Any]] | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self._client_factory = client_factory or self._default_client_factory
        self._config_loader = config_loader or self._default_config_loader
        self._clock = clock or _now

        self._stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="mqtt-publisher")
        self._lock_file = None
        self._has_lock = False

        self._client: Any = None
        self._connected = False
        self._force_full = False
        self._connector: MqttConnector | None = None
        # Kept off the connector object on purpose (see _refresh_connector): the connector's
        # own config is used for non-secret reads (host, client id, topics) throughout this
        # class, and mixing the password into that same dict makes every one of those reads
        # indistinguishable from a credential to a static data-flow analysis.
        self._password: str = ""
        self._config: dict[str, Any] = {}
        self._source_signature: Any = None
        self._next_due: float = 0.0
        self._last_full: float = 0.0
        self._published: dict[str, str] = {}
        self._image_ids: dict[str, str] = {}
        self._manifest: dict[str, list[str]] = _empty_manifest()
        self._broker: str | None = None  # where the topics of the manifest are
        self._brokers_left: dict[str, dict[str, list[str]]] = {}  # what stayed on the previous ones
        self._next_withdrawal: float = 0.0
        self._generated_client_id: str | None = None
        self._messages_total = 0
        self._last_publish: datetime | None = None
        self._last_error: str | None = None
        self._last_error_at: datetime | None = None
        self._devices_summary: list[dict[str, Any]] = []
        self._last_status_json: str | None = None
        self._load_manifest()

    # ------------------------------------------------------------------
    # Defaults (overridable for tests)
    # ------------------------------------------------------------------

    @staticmethod
    def _default_client_factory(client_id: str):
        from connectors.mqtt_client import create_client  # lazy: loads paho

        return create_client(client_id)

    @staticmethod
    def _default_config_loader() -> dict[str, Any]:
        from utils.repo_config import load_config

        return load_config()

    @staticmethod
    def _current_source_signature() -> Any:
        """Cheap change detector for the config and the connector secrets (store revisions)."""
        from utils import connector_secrets, repo_config

        try:
            return (repo_config.config_revision(), connector_secrets.secrets_revision())
        except Exception:
            return (None, None)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> bool:
        if not self._acquire_lock():
            logger.debug("MQTT publisher already running in another process")
            return False
        self.thread.start()
        logger.info("MQTT publisher started (tick %ss)", TICK_SECONDS)
        return True

    def stop(self) -> None:
        self._stop_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=SHUTDOWN_JOIN_SECONDS)
        self._disconnect(publish_offline=True)
        self._release_lock()
        logger.info("MQTT publisher stopped")

    def _acquire_lock(self) -> bool:
        try:
            os.makedirs(DATA_DIR_CACHE, exist_ok=True)
            self._lock_file = open(LOCK_FILE, "w")
            if sys.platform == "win32":
                try:
                    msvcrt.locking(self._lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    self._lock_file.close()
                    self._lock_file = None
                    return False
            else:
                fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._lock_file.write(str(os.getpid()))
            self._lock_file.flush()
            self._has_lock = True
            return True
        except OSError:
            if self._lock_file:
                self._lock_file.close()
                self._lock_file = None
            return False

    def _release_lock(self) -> None:
        if self._lock_file and self._has_lock:
            try:
                if sys.platform == "win32":
                    self._lock_file.seek(0)
                    msvcrt.locking(self._lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_UN)
                self._lock_file.close()
                if os.path.exists(LOCK_FILE):
                    os.unlink(LOCK_FILE)
            except Exception as exc:
                try:
                    logger.error(f"Error releasing MQTT publisher lock: {exc}")
                except ValueError, OSError:
                    pass  # log stream already closed during shutdown
            finally:
                self._lock_file = None
                self._has_lock = False

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception as exc:
                logger.error(f"MQTT publisher tick failed: {exc}", exc_info=True)
                self._note_error(str(exc))
            if self._stop_event.wait(TICK_SECONDS):
                break

    # ------------------------------------------------------------------
    # One tick
    # ------------------------------------------------------------------

    def _tick(self) -> None:
        action = _consume_trigger()
        changed = self._refresh_connector()
        connector = self._connector
        now_mono = time.monotonic()

        if action == "remove":
            self._remove_all(connector)

        if connector is None or not connector.is_enabled():
            if changed:
                self._next_withdrawal = 0.0
            self._withdraw_users(connector)
            if self._client is not None:
                self._disconnect(publish_offline=True)
            self._write_status()
            return

        if self._client is None or changed:
            self._connect(connector)
            self._write_status()
            return  # the first cycle runs once on_connect has flagged a full publish

        if not self._connected:
            self._write_status()
            return

        force = self._force_full or action == "publish"
        interval = connector.publish_interval_seconds()
        if not force and self._last_full and now_mono - self._last_full >= connector.FULL_REFRESH_MINUTES * 60:
            force = True
        if force or now_mono >= self._next_due:
            self._force_full = False
            self._publish_cycle(force_full=force)
            self._next_due = time.monotonic() + interval
            if force:
                self._last_full = time.monotonic()
        self._write_status()

    def _refresh_connector(self) -> bool:
        """Reload the connector when the config or the secrets store changed. True on change."""
        signature = self._current_source_signature()
        if self._connector is not None and signature == self._source_signature:
            return False
        self._source_signature = signature
        try:
            config = self._config_loader() or {}
        except Exception as exc:
            logger.error(f"MQTT publisher: could not load config: {exc}")
            return False
        block = (config.get("connectors") or {}).get("mqtt") or {}
        # The broker comes from the shared connection the block picks (utils/mqtt_connections.py);
        # an edit to that connection bumps the same two revisions, so it is picked up here too.
        connection = connection_for(MqttConnector, block, config)
        connector = MqttConnector(block, connection=connection)
        password = connection_password(connection)
        previous, previous_password = self._connector, self._password
        self._config = config
        self._connector = connector
        self._password = password
        if previous is None:
            return True
        # Only a change that matters to the connection or the payloads counts as a change;
        # an unrelated config save must not bounce the broker connection.
        return _relevant_config(previous, previous_password) != _relevant_config(connector, password)

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    def _effective_client_id(self, connector: MqttConnector) -> str:
        configured = connector.mqtt_client_id()
        if configured:
            return configured
        if not self._generated_client_id:
            self._generated_client_id = MqttConnector.generate_client_id()
            self._save_manifest()
        return self._generated_client_id

    def _connect(self, connector: MqttConnector) -> None:
        try:
            host, port, tls = connector.broker()
        except ValueError as exc:
            self._disconnect(publish_offline=True)
            self._note_error(str(exc))
            return
        self._change_broker(_broker_name(host, port))  # still connected to the previous one
        self._disconnect(publish_offline=True)
        client_id = self._effective_client_id(connector)
        try:
            client = self._client_factory(client_id)
            client.on_connect = self._on_connect
            client.on_disconnect = self._on_disconnect
            client.on_message = self._on_message
            username = connector.username()
            if username:
                client.username_pw_set(username, self._password or None)
            if tls:
                client.tls_set()
                if connector.tls_insecure():
                    client.tls_insecure_set(True)
            client.will_set(connector.availability_topic(), payload="offline", qos=1, retain=True)
            client.reconnect_delay_set(min_delay=1, max_delay=60)
            client.connect_timeout = float(connector.CONNECT_TIMEOUT_SECONDS)
            client.connect_async(host, port, keepalive=60)
            client.loop_start()
        except Exception as exc:
            # Only the exception type, never its message: this try block also hands the broker
            # credentials to paho via username_pw_set, and some libraries echo a failing
            # argument's value back in their exception text.
            logger.warning("MQTT publisher: connection to %s:%s failed to start: %s", host, port, type(exc).__name__)
            self._note_error(f"connect: {type(exc).__name__}")
            return
        self._client = client
        self._connected = False
        # Nothing published on this connection yet: change detection starts from scratch.
        self._published = {}
        logger.info("MQTT publisher: connecting to %s:%s as %s", host, port, client_id)

    def _wait_connected(self) -> bool:
        deadline = time.monotonic() + CONNECT_WAIT_SECONDS
        while not self._connected and time.monotonic() < deadline and self._client is not None:
            if self._stop_event.wait(0.2):
                break
        return self._connected

    def _change_broker(self, broker: str) -> None:
        """Follow the connector to *broker*: take the accounts' data off the previous one, and
        remember what stays there in case the connector comes back."""
        if self._broker != broker and self._broker is not None:
            self._clear(self._user_topics())
            if self._user_topics():
                logger.warning(
                    "MQTT publisher: %s could not be reached before leaving it, delete the retained "
                    "messages of the user devices there",
                    self._broker,
                )
            self._brokers_left.pop(self._broker, None)
            if any(self._manifest.values()):
                self._brokers_left[self._broker] = self._manifest
            self._manifest = self._brokers_left.pop(broker, _empty_manifest())
            self._brokers_left = dict(list(self._brokers_left.items())[-MAX_BROKERS_LEFT:])
            self._image_ids = {}
        if self._broker != broker:
            self._broker = broker  # also the first start on a manifest that did not name its broker
            self._save_manifest()

    def _disconnect(self, publish_offline: bool) -> None:
        client, self._client = self._client, None
        if client is None:
            return
        try:
            if publish_offline and self._connected and self._connector is not None:
                info = client.publish(self._connector.availability_topic(), payload="offline", qos=1, retain=True)
                try:
                    info.wait_for_publish(timeout=2)
                except Exception:
                    pass  # best effort: the will message covers an unclean exit
            # In this order: the loop does not stop on its own while a message waits for the
            # broker's confirmation, which may never come
            client.disconnect()
            client.loop_stop()
        except Exception as exc:
            logger.debug("MQTT publisher: disconnect error ignored: %s", exc)
        self._connected = False

    # paho callbacks - run on paho's network thread
    def _on_connect(
        self,
        client: Client,
        _userdata: Any,
        _flags: ConnectFlags,
        reason_code: ReasonCode,
        _properties: Properties | None = None,
    ) -> None:
        failed = getattr(reason_code, "is_failure", False) or (isinstance(reason_code, int) and reason_code != 0)
        if failed:
            self._connected = False
            self._note_error(f"broker refused the connection: {reason_code}")
            return
        connector = self._connector
        if connector is None:
            return
        try:
            if connector.is_enabled():  # not when switched off, and only here to delete topics
                client.publish(connector.availability_topic(), payload="online", qos=1, retain=True)
            client.subscribe(connector.ha_status_topic(), qos=0)
        except Exception as exc:
            logger.debug("MQTT publisher: on_connect publish/subscribe failed: %s", exc)
        self._connected = True
        self._force_full = True
        self._last_error = None
        logger.info("MQTT publisher: connected to the broker")

    def _on_disconnect(
        self,
        _client: Client,
        _userdata: Any,
        _flags: DisconnectFlags,
        reason_code: ReasonCode,
        _properties: Properties | None = None,
    ) -> None:
        self._connected = False
        logger.info("MQTT publisher: disconnected from the broker (%s)", reason_code)

    def _on_message(self, _client: Client, _userdata: Any, message: MQTTMessage) -> None:
        connector = self._connector
        if connector is None:
            return
        try:
            if message.topic == connector.ha_status_topic() and message.payload == b"online":
                # Home Assistant just (re)started: replay discovery + every state.
                self._force_full = True
                logger.info("MQTT publisher: Home Assistant is online, replaying discovery")
        except Exception as exc:
            logger.debug("MQTT publisher: message handling failed: %s", exc)

    # ------------------------------------------------------------------
    # Publishing
    # ------------------------------------------------------------------

    def _publish(self, topic: str, payload: Any, qos: int, retain: bool) -> bool:
        return self._send(topic, payload, qos, retain) is not None

    def _send(self, topic: str, payload: Any, qos: int, retain: bool) -> Any:
        """Hand a message to the client; paho's handle on it, or None when it was refused."""
        client = self._client
        if client is None:
            return None
        try:
            info = client.publish(topic, payload=payload, qos=qos, retain=retain)
            rc = getattr(info, "rc", 0)
            if rc not in (0, None):
                self._note_error(f"publish {topic}: rc={rc}")
                return None
        except Exception as exc:
            self._note_error(f"publish {topic}: {exc}")
            return None
        self._messages_total += 1
        return info

    def _publish_if_changed(self, topic: str, payload: str, qos: int, retain: bool, force: bool) -> bool:
        digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()
        if not force and self._published.get(topic) == digest:
            return False
        if self._publish(topic, payload, qos, retain):
            self._published[topic] = digest
            return True
        return False

    def _publish_cycle(self, force_full: bool) -> None:
        from connectors import mqtt_payloads  # lazy: it reaches feature packages

        connector = self._connector
        if connector is None or self._client is None:
            return
        now = self._clock()
        info = {"last_publish": now}
        devices = mqtt_payloads.collect(connector, self._config, info, now)

        desired: dict[str, set[Any]] = {"discovery": set(), "state": set(), "image": set()}
        discovery_on = connector.discovery_enabled()
        summary: list[dict[str, Any]] = []
        for device in devices:
            if discovery_on:
                payload = json.dumps(device.discovery, sort_keys=True, separators=(",", ":"))
                self._publish_if_changed(device.discovery_topic, payload, qos=1, retain=True, force=force_full)
                desired["discovery"].add(device.discovery_topic)
            state_json = json.dumps(device.state, sort_keys=True, separators=(",", ":"), default=str)
            self._publish_if_changed(device.state_topic, state_json, qos=0, retain=True, force=force_full)
            desired["state"].add(device.state_topic)
            if device.image_topic:
                self._publish_image(device, desired, force_full)
            summary.append(
                {"kind": device.kind, "id": device.object_id, "name": device.name, "entities": device.entity_count}
            )

        self._cleanup(desired)
        # What the cleanup left in the manifest is still on the broker: the next cycle tries again
        self._manifest = {kind: sorted(topics.union(self._manifest[kind])) for kind, topics in desired.items()}
        self._save_manifest()
        self._devices_summary = summary
        self._last_publish = now
        logger.debug("MQTT publisher: cycle done, %d device(s), full=%s", len(devices), force_full)

    def _publish_image(self, device: Device, desired: dict[str, set[Any]], force_full: bool) -> None:
        topic = device.image_topic
        if topic is None or not device.image_id or device.image_loader is None:
            return  # no picture: the topic is not desired, cleanup clears a previous one
        previously = self._image_ids.get(topic)
        if not force_full and previously == device.image_id:
            desired["image"].add(topic)
            return
        data = device.image_loader()
        if data:
            if self._publish(topic, data, qos=1, retain=True):
                self._image_ids[topic] = device.image_id
                desired["image"].add(topic)
        elif previously in device.image_ids:
            desired["image"].add(topic)  # keep the last good picture, unless its owner deleted it

    def _cleanup(self, desired: dict[str, set[Any]]) -> None:
        self._clear(
            [topic for kind, topics in self._manifest.items() for topic in topics if topic not in desired[kind]]
        )

    def _clear(self, topics: Iterable[str]) -> None:
        """Delete retained topics from the broker. One it did not confirm stays in the manifest."""
        sent = {topic: self._send(topic, None, qos=1, retain=True) for topic in topics}
        deadline = time.monotonic() + CLEAR_WAIT_SECONDS
        cleared: set[str] = set()
        for topic, info in sent.items():
            self._published.pop(topic, None)
            try:
                info.wait_for_publish(timeout=max(0.0, deadline - time.monotonic()))
                confirmed = info.is_published()
            except Exception:  # refused, or the connection ended
                confirmed = False
            if confirmed:
                cleared.add(topic)
                self._image_ids.pop(topic, None)
                logger.info("MQTT publisher: cleared retained topic %s", topic)
        self._manifest = {kind: [t for t in known if t not in cleared] for kind, known in self._manifest.items()}

    def _user_topics(self) -> list[str]:
        """The topics of the manifest that carry the data of an account."""
        named = [t for kind in ("discovery", "state") for t in self._manifest[kind] if _USER_TOPIC.search(t)]
        return named + self._manifest["image"]

    def _withdraw_users(self, connector: MqttConnector | None) -> None:
        """Take the accounts' data off the broker once the connector is switched off.

        Whoever opts out or deletes their account later has nothing left there, whatever becomes of
        the connector. A broker that is away is tried again every ``WITHDRAW_RETRY_SECONDS``.
        """
        if not self._user_topics():
            return
        if not self._connected:
            if connector is None or time.monotonic() < self._next_withdrawal:
                return
            try:
                host, port, _tls = connector.broker()
            except ValueError:
                return
            if self._broker not in (None, _broker_name(host, port)):
                return  # the address changed since: no way back to that broker
            self._next_withdrawal = time.monotonic() + WITHDRAW_RETRY_SECONDS
            self._connect(connector)
            self._wait_connected()
        if self._connected:
            self._clear(self._user_topics())
            self._save_manifest()
        if self._user_topics():
            self._note_error("switched off, but the broker still holds messages of the user devices")
        else:
            self._devices_summary = [device for device in self._devices_summary if device["kind"] != "user"]
            logger.info("MQTT publisher: switched off, user devices removed from the broker")

    def _remove_all(self, connector: MqttConnector | None) -> None:
        """Purge every topic the manifest knows about, connecting first if needed."""
        if connector is None:
            return
        if self._client is None or not self._connected:
            if not self._client:
                self._connect(connector)
            self._wait_connected()
        if not self._connected:
            self._note_error("remove: broker not reachable, retained topics not cleared")
            return
        self._cleanup({"discovery": set(), "state": set(), "image": set()})
        self._published = {}
        self._devices_summary = []
        self._save_manifest()
        self._force_full = True  # if the connector stays enabled, the next cycle republishes
        if any(self._manifest.values()):
            self._note_error("remove: the broker did not confirm every deletion, try again")
        else:
            logger.info("MQTT publisher: all retained topics removed from the broker")

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------

    def _load_manifest(self) -> None:
        data = _read_json(MANIFEST_FILE) or {}
        self._manifest = _manifest_from(data)
        broker = data.get("broker")
        self._broker = broker if isinstance(broker, str) and broker else None
        left = data.get("brokers_left")
        self._brokers_left = {str(k): _manifest_from(v) for k, v in left.items()} if isinstance(left, dict) else {}
        ids = data.get("image_ids")
        self._image_ids = {str(k): str(v) for k, v in ids.items()} if isinstance(ids, dict) else {}
        cid = data.get("client_id")
        self._generated_client_id = str(cid) if isinstance(cid, str) and cid else None

    def _save_manifest(self) -> None:
        payload: dict[str, Any] = dict(self._manifest)
        payload["broker"] = self._broker
        payload["brokers_left"] = self._brokers_left
        payload["image_ids"] = dict(self._image_ids)
        payload["client_id"] = self._generated_client_id
        payload["updated_at"] = _iso(self._clock())
        _write_json(MANIFEST_FILE, payload)

    def _note_error(self, message: str) -> None:
        self._last_error = message[:300]
        self._last_error_at = self._clock()
        logger.warning("MQTT publisher: %s", message)

    def status(self) -> dict[str, Any]:
        connector = self._connector
        status = default_status()
        if connector is not None:
            broker = None
            try:
                host, port, tls = connector.broker()
                broker = f"{'mqtts' if tls else 'mqtt'}://{host}:{port}"
            except ValueError:
                pass
            status.update(
                {
                    "enabled": connector.is_enabled(),
                    "configured": connector.is_configured(),
                    "broker": broker,
                    "client_id": connector.mqtt_client_id() or self._generated_client_id,
                    "discovery_enabled": connector.discovery_enabled(),
                    # Lets the card say "no user has opted in yet" instead of a silent absence
                    "user_modules_enabled": connector.is_module_enabled("user_activity")
                    or connector.is_module_enabled("astrodex_image"),
                }
            )
        status.update(
            {
                "connected": bool(self._connected and self._client is not None),
                "last_publish_at": _iso(self._last_publish),
                "last_error": self._last_error,
                "last_error_at": _iso(self._last_error_at),
                "devices": list(self._devices_summary),
                "messages_total": self._messages_total,
                "updated_at": _iso(self._clock()),
            }
        )
        return status

    def _write_status(self) -> None:
        status = self.status()
        comparable = json.dumps({k: v for k, v in status.items() if k != "updated_at"}, sort_keys=True)
        if comparable == self._last_status_json:
            return
        self._last_status_json = comparable
        _write_json(STATUS_FILE, status)


def _broker_name(host: str, port: int) -> str:
    return f"{host.lower()}:{port}"


def _empty_manifest() -> dict[str, list[str]]:
    return {"discovery": [], "state": [], "image": []}


def _manifest_from(data: Any) -> dict[str, list[str]]:
    """The topics of a stored manifest, by kind."""
    manifest = _empty_manifest()
    for kind in manifest:
        values = data.get(kind) if isinstance(data, dict) else None
        if isinstance(values, list):
            manifest[kind] = [topic for topic in values if isinstance(topic, str)]
    return manifest


def _relevant_config(connector: MqttConnector, password: str) -> str:
    """The part of the connector config whose change warrants a reconnect / full republish."""
    relevant = {
        "url": connector.base_url,
        "enabled": connector.is_enabled(),
        "username": connector.username(),
        "password": password,
        "base_topic": connector.base_topic(),
        "discovery_enabled": connector.discovery_enabled(),
        "discovery_prefix": connector.discovery_prefix(),
        "client_id": connector.mqtt_client_id(),
        "tls_insecure": connector.tls_insecure(),
        "modules": {m["slug"]: connector.is_module_enabled(m["slug"]) for m in connector.MODULES},
    }
    return json.dumps(relevant, sort_keys=True, default=str)


# ---------------------------------------------------------------------------
# Module-level singleton, like push_scheduler
# ---------------------------------------------------------------------------

_publisher: MqttPublisher | None = None
_publisher_lock = threading.Lock()


def start() -> bool:
    """Start the publisher in this process if no other process owns it."""
    global _publisher
    with _publisher_lock:
        if _publisher is not None and _publisher.thread.is_alive():
            return True
        publisher = MqttPublisher()
        if not publisher.start():
            return False
        _publisher = publisher
        return True


def stop() -> None:
    global _publisher
    with _publisher_lock:
        publisher, _publisher = _publisher, None
    if publisher is not None:
        publisher.stop()
