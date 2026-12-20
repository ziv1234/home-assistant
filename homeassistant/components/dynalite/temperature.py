"""Panel temperature support for Dynalite (home-only spike).

Everything here is built on what dynalite_devices_lib exposes:
- outbound: DynetPacket + DynaliteDevices.write_packet (0.1.50+), which
  also handles the inter-packet delay and queueing;
- inbound: the NOTIFICATION_PACKET notification, which the bridge re-fires on
  the HA bus as the `dynalite_packet` event for every packet on the bus.

Per panel (DyNet 1 physical "Request Physical State", confirmed on Antumbra
panels, device code 0xFD):
- request:  5C FD <box> B7 12 00 00 <chk>
- reply:    5C FD <box> B8 12 <whole> <hundredths> <chk>
  bit 7 of <whole> is the sign; hundredths over 99 is invalid.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from dynalite_devices_lib import DynetPacket

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval

from .bridge import DynaliteBridge
from .const import ATTR_HOST, ATTR_PACKET, LOGGER

SYNC_DEVICE = 0x5C
PANEL_DEVICE_CODE = 0xFD  # Antumbra panels
OPCODE_REQUEST_PHYSICAL_STATE = 0xB7
OPCODE_REPLY_PHYSICAL_STATE = 0xB8
PHYSICAL_STATE_TEMPERATURE = 0x12

# Each panel is asked at most once per POLL_PERIOD, round-robin, and never more
# than one request per MIN_REQUEST_GAP (with many panels the cycle stretches
# past POLL_PERIOD).
POLL_PERIOD = timedelta(seconds=60)
MIN_REQUEST_GAP = timedelta(seconds=3)

EVENT_DYNALITE_PACKET = "dynalite_packet"


@dataclass(frozen=True)
class PanelTemperatureReport:
    """A decoded panel (physical state) temperature reply."""

    box: int
    value: float


def checksum(msg: list[int]) -> int:
    """Dynet checksum: negative sum of the first 7 bytes, as a byte."""
    return -sum(msg[:7]) & 0xFF


def decode_panel_temperature(raw: Iterable[int]) -> PanelTemperatureReport | None:
    """Decode a raw 8-byte panel physical-state reply, or None."""
    msg = list(raw)
    if (
        len(msg) != 8
        or msg[0] != SYNC_DEVICE
        or msg[1] != PANEL_DEVICE_CODE
        or msg[3] != OPCODE_REPLY_PHYSICAL_STATE
        or msg[4] != PHYSICAL_STATE_TEMPERATURE
        or msg[7] != checksum(msg)
    ):
        return None
    whole, hundredths = msg[5], msg[6]
    if hundredths > 99:
        return None
    value = (whole & 0x7F) + hundredths / 100
    if whole & 0x80:
        value = -value
    return PanelTemperatureReport(box=msg[2], value=round(value, 2))


def request_panel_temperature_packet(box: int) -> DynetPacket:
    """Build the panel temperature request (5C FD <box> B7 12 00 00 chk)."""
    msg = [
        SYNC_DEVICE,
        PANEL_DEVICE_CODE,
        box,
        OPCODE_REQUEST_PHYSICAL_STATE,
        PHYSICAL_STATE_TEMPERATURE,
        0,
        0,
    ]
    return DynetPacket(msg=[*msg, checksum(msg)])


def parse_box_list(value: str) -> list[int]:
    """Parse '1-6, 10-19, 25' into a sorted list of box numbers."""
    boxes: set[int] = set()
    for raw_part in value.replace(" ", "").split(","):
        if not raw_part:
            continue
        if "-" in raw_part:
            low, high = (int(num) for num in raw_part.split("-", 1))
            if low > high:
                raise ValueError(f"bad range {raw_part}")
            boxes.update(range(low, high + 1))
        else:
            boxes.add(int(raw_part))
    if any(box < 1 or box > 255 for box in boxes):
        raise ValueError("boxes must be 1-255")
    return sorted(boxes)


class TemperatureManager:
    """Polls configured panels and dispatches their temperature replies."""

    def __init__(
        self, hass: HomeAssistant, bridge: DynaliteBridge, panels: Iterable[int]
    ) -> None:
        """Initialize the manager."""
        self.hass = hass
        self.bridge = bridge
        self.panels: list[int] = sorted(set(panels))
        # latest reading per panel box
        self.panel_values: dict[int, float] = {}
        self._panel_listeners: dict[int, Callable[[], None]] = {}
        self._next_index = 0
        self._unsub_event: CALLBACK_TYPE | None = None
        self._unsub_timer: CALLBACK_TYPE | None = None

    @property
    def poll_interval(self) -> timedelta:
        """Gap between two requests so each panel is asked once per period."""
        if not self.panels:
            return POLL_PERIOD
        return max(MIN_REQUEST_GAP, POLL_PERIOD / len(self.panels))

    @callback
    def async_start(self) -> None:
        """Start listening for packets and polling."""
        self._unsub_event = self.hass.bus.async_listen(
            EVENT_DYNALITE_PACKET, self._handle_packet_event
        )
        self._restart_timer()

    @callback
    def async_stop(self) -> None:
        """Stop listening and polling."""
        if self._unsub_event:
            self._unsub_event()
            self._unsub_event = None
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None

    @callback
    def async_set_panels(self, panels: Iterable[int]) -> None:
        """Change the configured (and polled) panel boxes."""
        self.panels = sorted(set(panels))
        for box in list(self.panel_values):
            if box not in self.panels:
                del self.panel_values[box]
        self._next_index = 0
        if self._unsub_event:  # running
            self._restart_timer()

    def _restart_timer(self) -> None:
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None
        if self.panels:
            self._unsub_timer = async_track_time_interval(
                self.hass,
                self._async_poll_next,
                self.poll_interval,
                name="dynalite temperature poll",
            )

    @callback
    def async_add_panel_listener(
        self, box: int, update: Callable[[], None]
    ) -> CALLBACK_TYPE:
        """Register the entity callback for a panel box."""
        self._panel_listeners[box] = update

        @callback
        def remove() -> None:
            if self._panel_listeners.get(box) is update:
                del self._panel_listeners[box]

        return remove

    @callback
    def _async_poll_next(self, _now: Any = None) -> None:
        """Send one request, round-robin over the panels."""
        if not self.panels:
            return
        if not self.bridge.dynalite_devices.connected:
            # The library queues writes while disconnected; don't build a backlog.
            return
        count = len(self.panels)
        box = self.panels[self._next_index % count]
        self._next_index = (self._next_index + 1) % count
        LOGGER.debug("Requesting temperature from panel box %s", box)
        self.request_panel(box)

    def request_panel(self, box: int) -> None:
        """Write a raw panel temperature request through the library."""
        self.bridge.dynalite_devices.write_packet(request_panel_temperature_packet(box))

    @callback
    def _handle_packet_event(self, event: Event) -> None:
        if event.data.get(ATTR_HOST) != self.bridge.host:
            return
        report = decode_panel_temperature(event.data.get(ATTR_PACKET, []))
        if report is None:
            return
        if report.box not in self.panels:
            LOGGER.debug(
                "Temperature %.2f from unconfigured panel box %s ignored",
                report.value,
                report.box,
            )
            return
        LOGGER.debug("Panel box %s temperature %.2f", report.box, report.value)
        self.panel_values[report.box] = report.value
        if listener := self._panel_listeners.get(report.box):
            listener()
