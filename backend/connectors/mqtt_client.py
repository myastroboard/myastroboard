"""The MQTT client of the connectors: paho's, with a limit on what it keeps of a message.

paho gathers a whole message in memory before it hands it over, and MQTT allows 256 MB. What the
connectors read is a few kilobytes, so the content of a message announced as larger is dropped while
it arrives. The connection goes on, and the message is acknowledged like any other: a broker stops
sending when too many messages wait for that.
"""

from collections.abc import Callable

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

MAX_PACKET_BYTES = 256 * 1024
# The start of a message, always kept: the topic (64 KB at most), then the number to acknowledge
_START_BYTES = 2 + 0xFFFF + 2


class LimitedClient(mqtt.Client):
    """paho's client, which does not hand over the messages larger than ``MAX_PACKET_BYTES``.

    *on_skipped* is called with the size of each of them instead, from the network thread.
    """

    on_skipped: Callable[[int], None] | None = None
    _too_large = False

    def _sock_recv(self, bufsize: int) -> bytes:
        """What paho reads next of the packet being received, up to *bufsize* bytes.

        Once the announced length is known, what paho already has of a packet that is too large is
        cut back to its start before each read.
        """
        packet = self._in_packet
        self._too_large = bool(packet['have_remaining']) and packet['remaining_length'] > MAX_PACKET_BYTES
        if self._too_large:
            del packet['packet'][_START_BYTES:]
            bufsize = min(bufsize, _START_BYTES)
        return super()._sock_recv(bufsize)

    def _handle_on_message(self, message: mqtt.MQTTMessage) -> None:
        if not self._too_large:
            super()._handle_on_message(message)
        elif self.on_skipped:
            self.on_skipped(self._in_packet['remaining_length'])


def create_client(client_id: str) -> LimitedClient:
    """A client as the connectors use it: MQTT 3.1.1, which every broker speaks."""
    return LimitedClient(CallbackAPIVersion.VERSION2, client_id=client_id, protocol=mqtt.MQTTv311)
