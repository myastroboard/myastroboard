"""Tests for connectors/mqtt_client.py - real paho clients, next to a small MQTT broker of the test.

The broker accepts one client, then sends the packets the test gives it and keeps what it receives.
"""

import socket
import struct
import threading
import time
import tracemalloc

import pytest

from connectors import mqtt_client
from connectors.mqtt_client import MAX_PACKET_BYTES, create_client

CONNECT, CONNACK, PUBLISH, PUBACK, PINGREQ = 0x10, 0x20, 0x30, 0x40, 0xC0


def _packet(first_byte, body):
    """An MQTT packet: its type and flags, the length of its content, its content."""
    length, encoded = len(body), bytearray()
    while True:
        length, digit = divmod(length, 128)
        encoded.append(digit | (0x80 if length else 0))
        if not length:
            return bytes([first_byte]) + bytes(encoded) + body


def _publish(topic, payload, qos=0, number=0):
    name = topic.encode()
    return _packet(
        PUBLISH | (qos << 1),
        struct.pack("!H", len(name)) + name + (struct.pack("!H", number) if qos else b"") + payload,
    )


class _Broker:
    """Accepts one client; ``received`` holds the packets it sends after its connection."""

    def __init__(self):
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.received = []
        self.ready = threading.Event()
        self.connection = None
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        try:
            self.connection, _ = self._listener.accept()
            stream = self.connection.makefile("rb")
            while first := stream.read(1):
                length = shift = 0
                while True:
                    digit = stream.read(1)[0]
                    length |= (digit & 0x7F) << shift
                    shift += 7
                    if not digit & 0x80:
                        break
                body = stream.read(length)
                if first[0] == CONNECT:
                    self.connection.sendall(_packet(CONNACK, b"\x00\x00"))
                    self.ready.set()
                else:
                    self.received.append((first[0], body))
        except OSError:
            pass  # the test is over

    def send(self, data):
        self.connection.sendall(data)

    def close(self):
        for open_socket in (self.connection, self._listener):
            if open_socket:
                open_socket.close()


class _Listening:
    def __init__(self, broker):
        self.broker = broker
        self.messages, self.skipped, self.disconnections = [], [], []
        self.client = create_client("test")
        self.client.on_message = lambda c, u, message: self.messages.append((message.topic, bytes(message.payload)))
        self.client.on_disconnect = lambda c, u, f, rc, p=None: self.disconnections.append(rc)
        self.client.on_skipped = self.skipped.append

    def wait_for(self, count):
        deadline = time.monotonic() + 20
        while len(self.messages) < count and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(self.messages) == count


@pytest.fixture
def listening():
    broker = _Broker()
    session = _Listening(broker)
    session.client.connect("127.0.0.1", broker.port)
    session.client.loop_start()
    assert broker.ready.wait(10)
    yield session
    session.client.loop_stop()
    broker.close()


def test_a_message_that_is_too_large_is_skipped(listening):
    """The messages before and after it arrive, on the same connection."""
    large = _publish("camera", b"\xff\xd8" + b"x" * MAX_PACKET_BYTES)
    listening.broker.send(_publish("sky", b"before") + large + _publish("sky", b"after"))
    listening.wait_for(2)
    assert listening.messages == [("sky", b"before"), ("sky", b"after")]
    assert listening.skipped == [MAX_PACKET_BYTES + 2 + 2 + len("camera")]
    assert listening.disconnections == []


def test_a_message_of_the_largest_size_is_handed_over(listening):
    """The limit is for the whole packet, topic included."""
    payload = b"x" * (MAX_PACKET_BYTES - 2 - len("sky"))
    listening.broker.send(_publish("sky", payload))
    listening.wait_for(1)
    assert listening.messages == [("sky", payload)]
    assert listening.skipped == []


@pytest.mark.parametrize("topic", ["camera", "a" * 0xFFFF], ids=["short-topic", "longest-topic"])
def test_skipped_messages_are_acknowledged(listening, topic):
    """A broker only sends a few messages ahead of their acknowledgements: each one gets its own."""
    for number in range(1, 31):
        listening.broker.send(_publish(topic, b"x" * MAX_PACKET_BYTES, qos=1, number=number))
    listening.broker.send(_publish("sky", b"after", qos=1, number=31))
    listening.wait_for(1)
    deadline = time.monotonic() + 10
    while len(listening.broker.received) < 31 and time.monotonic() < deadline:
        time.sleep(0.01)
    acknowledged = [body for first, body in listening.broker.received if first == PUBACK]
    assert acknowledged == [struct.pack("!H", number) for number in range(1, 32)]
    assert len(listening.skipped) == 30
    assert listening.messages == [("sky", b"after")]


def test_a_skipped_message_is_not_kept_in_memory(listening):
    """Whatever its size, no more than its start stays in memory while it arrives."""
    size = 60 * 1024 * 1024
    start = _publish("camera", b"")[2:]
    block = b"x" * (1024 * 1024)
    tracemalloc.start()
    try:
        length = size + len(start)
        listening.broker.send(
            bytes([PUBLISH])
            + bytes([length & 0x7F | 0x80, length >> 7 & 0x7F | 0x80, length >> 14 & 0x7F | 0x80])
            + bytes([length >> 21])
            + start
        )
        for _ in range(60):
            listening.broker.send(block)
        listening.broker.send(_publish("sky", b"after"))
        listening.wait_for(1)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 5 * 1024 * 1024
    assert listening.skipped == [length]


def test_a_skipped_message_needs_no_callback(listening):
    """Without anyone to tell, it is only skipped."""
    listening.client.on_skipped = None
    listening.broker.send(_publish("camera", b"x" * MAX_PACKET_BYTES) + _publish("sky", b"after"))
    listening.wait_for(1)
    assert listening.disconnections == []


@pytest.mark.parametrize(
    "module", ["mqtt_connector.MqttConnector", "mqtt_publisher.MqttPublisher", "mqtt_subscriber.MqttSubscriber"]
)
def test_every_connector_uses_this_client(module):
    """No MQTT connection of the application keeps messages of any size."""
    import importlib

    name, class_name = module.split(".")
    factory = getattr(importlib.import_module(f"connectors.{name}"), class_name)._default_client_factory
    assert isinstance(factory("test"), mqtt_client.LimitedClient)
