"""Room temperature support for Dynalite panels (home-only spike).

Everything here is built on what dynalite_devices_lib exposes:
- outbound: DynetPacket + DynaliteDevices.write_packet (0.1.50+), which
  also handles the inter-packet delay and queueing;
- inbound: the NOTIFICATION_PACKET notification, which the bridge re-fires on
  the HA bus as the `dynalite_packet` event for every packet on the bus.

Protocol (confirmed on the bus):
- request:  1C <area> 0C 49 00 00 FF <chk>
- report:   1C <area> 0C 4A <whole> <hundredths> FF <chk>  (d0 0x0D = setpoint)
  bit 7 of <whole> is the sign.
"""

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from dynalite_devices_lib import DynetPacket

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .bridge import DynaliteBridge
from .const import ATTR_HOST, ATTR_PACKET, LOGGER

SYNC_LOGICAL = 0x1C
OPCODE_REQUEST_TEMP = 0x49  # REQUEST_AREA_TEMP (73) in the library's opcodes
OPCODE_REPORT_TEMP = 0x4A
TEMP_KIND_ROOM = 0x0C
TEMP_KIND_SETPOINT = 0x0D
JOIN = 0xFF

# Polling: every polled area is asked once per POLL_PERIOD, round-robin, but never
# more than one request per MIN_REQUEST_GAP across all areas.
POLL_PERIOD = timedelta(seconds=60)
MIN_REQUEST_GAP = timedelta(seconds=3)

# How often the averaging window is re-evaluated so lone readings expire.
EXPIRY_CHECK_INTERVAL = timedelta(seconds=30)

EVENT_DYNALITE_PACKET = "dynalite_packet"


@dataclass(frozen=True)
class TemperatureReport:
    """A decoded temperature packet."""

    area: int
    kind: int  # TEMP_KIND_ROOM or TEMP_KIND_SETPOINT
    value: float


def checksum(msg: list[int]) -> int:
    """Dynet checksum: negative sum of the first 7 bytes, as a byte."""
    return -sum(msg[:7]) & 0xFF


def decode_temperature(raw: Iterable[int]) -> TemperatureReport | None:
    """Decode a raw 8-byte packet into a temperature report, or None."""
    msg = list(raw)
    if (
        len(msg) != 8
        or msg[0] != SYNC_LOGICAL
        or msg[3] != OPCODE_REPORT_TEMP
        or msg[7] != checksum(msg)
    ):
        return None
    kind = msg[2]
    if kind not in (TEMP_KIND_ROOM, TEMP_KIND_SETPOINT):
        return None
    whole = msg[4]
    value = (whole & 0x7F) + msg[5] / 100
    if whole & 0x80:
        value = -value
    return TemperatureReport(area=msg[1], kind=kind, value=round(value, 2))


def request_temperature_packet(area: int) -> DynetPacket:
    """Build the room-temperature request for an area (1C a 0C 49 00 00 FF chk)."""
    return DynetPacket(
        area=area, command=OPCODE_REQUEST_TEMP, data=[TEMP_KIND_ROOM, 0, 0]
    )


def parse_area_list(value: str) -> list[int]:
    """Parse '1, 62-66, 69' into a sorted list of area numbers."""
    areas: set[int] = set()
    for raw_part in value.replace(" ", "").split(","):
        if not raw_part:
            continue
        if "-" in raw_part:
            low, high = (int(num) for num in raw_part.split("-", 1))
            if low > high:
                raise ValueError(f"bad range {raw_part}")
            areas.update(range(low, high + 1))
        else:
            areas.add(int(raw_part))
    if any(area < 1 or area > 255 for area in areas):
        raise ValueError("areas must be 1-255")
    return sorted(areas)


class TemperatureManager:
    """Polls configured areas and dispatches room temperature reports."""

    def __init__(
        self,
        hass: HomeAssistant,
        bridge: DynaliteBridge,
        areas: Iterable[int],
        no_poll: Iterable[int] = (),
        average_window: timedelta = timedelta(0),
    ) -> None:
        """Initialize the manager."""
        self.hass = hass
        self.bridge = bridge
        self.areas: list[int] = sorted(set(areas))
        self.polled_areas: list[int] = self._polled(no_poll)
        self.average_window = average_window
        self.values: dict[int, float] = {}
        # number of readings currently in the averaging window, per area
        self.samples: dict[int, int] = {}
        self._readings: dict[int, deque[tuple[datetime, float]]] = {}
        self._unsub_expiry: CALLBACK_TYPE | None = None
        self._listeners: dict[int, Callable[[], None]] = {}
        self._next_index = 0
        self._unsub_event: CALLBACK_TYPE | None = None
        self._unsub_timer: CALLBACK_TYPE | None = None

    @property
    def poll_interval(self) -> timedelta:
        """Gap between two requests so each polled area is asked once per period."""
        if not self.polled_areas:
            return POLL_PERIOD
        return max(MIN_REQUEST_GAP, POLL_PERIOD / len(self.polled_areas))

    def _polled(self, no_poll: Iterable[int]) -> list[int]:
        skip = set(no_poll)
        return [area for area in self.areas if area not in skip]

    @callback
    def async_start(self) -> None:
        """Start listening for packets and polling."""
        self._unsub_event = self.hass.bus.async_listen(
            EVENT_DYNALITE_PACKET, self._handle_packet_event
        )
        self._restart_timer()
        self._restart_expiry_timer()

    @callback
    def async_stop(self) -> None:
        """Stop listening and polling."""
        if self._unsub_event:
            self._unsub_event()
            self._unsub_event = None
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None
        if self._unsub_expiry:
            self._unsub_expiry()
            self._unsub_expiry = None

    @callback
    def async_set_average_window(self, window: timedelta) -> None:
        """Change the averaging window; readings already held are re-evaluated."""
        self.average_window = window
        if self._unsub_event:  # running
            self._restart_expiry_timer()
        for area in self.areas:
            self._recompute(area)

    def _restart_expiry_timer(self) -> None:
        if self._unsub_expiry:
            self._unsub_expiry()
            self._unsub_expiry = None
        if self.average_window:
            self._unsub_expiry = async_track_time_interval(
                self.hass,
                self._async_expire,
                EXPIRY_CHECK_INTERVAL,
                name="dynalite temperature expiry",
            )

    @callback
    def _async_expire(self, _now: Any = None) -> None:
        for area in self.areas:
            self._recompute(area)

    def _recompute(self, area: int, force_notify: bool = False) -> None:
        """Drop expired readings, update mean and sample count, notify on change."""
        readings = self._readings.get(area)
        if readings is None:
            return
        if self.average_window:
            cutoff = dt_util.utcnow() - self.average_window
            while readings and readings[0][0] < cutoff:
                readings.popleft()
        else:
            while len(readings) > 1:
                readings.popleft()
        old = (self.values.get(area), self.samples.get(area))
        self.samples[area] = len(readings)
        if readings:
            self.values[area] = round(
                sum(value for _, value in readings) / len(readings), 2
            )
        # With no readings left the last value is kept (not unavailable).
        changed = (self.values.get(area), self.samples[area]) != old
        if (changed or force_notify) and (listener := self._listeners.get(area)):
            listener()

    @callback
    def async_set_areas(
        self, areas: Iterable[int], no_poll: Iterable[int] = ()
    ) -> None:
        """Change the configured and polled areas."""
        self.areas = sorted(set(areas))
        self.polled_areas = self._polled(no_poll)
        for store in (self.values, self.samples, self._readings):
            for area in list(store):
                if area not in self.areas:
                    del store[area]
        self._next_index = 0
        if self._unsub_event:  # running
            self._restart_timer()

    def _restart_timer(self) -> None:
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None
        if self.polled_areas:
            self._unsub_timer = async_track_time_interval(
                self.hass,
                self._async_poll_next,
                self.poll_interval,
                name="dynalite temperature poll",
            )

    @callback
    def async_add_listener(
        self, area: int, update: Callable[[], None]
    ) -> CALLBACK_TYPE:
        """Register the entity callback for an area."""
        self._listeners[area] = update

        @callback
        def remove() -> None:
            if self._listeners.get(area) is update:
                del self._listeners[area]

        return remove

    @callback
    def _async_poll_next(self, _now: Any = None) -> None:
        """Send one request, round-robin over the polled areas."""
        if not self.polled_areas:
            return
        if not self.bridge.dynalite_devices.connected:
            # The library queues writes while disconnected; don't build a backlog.
            return
        count = len(self.polled_areas)
        area = self.polled_areas[self._next_index % count]
        self._next_index = (self._next_index + 1) % count
        LOGGER.debug("Requesting room temperature for area %s", area)
        self.request(area)

    def request(self, area: int) -> None:
        """Write a raw temperature request through the library."""
        self.bridge.dynalite_devices.write_packet(request_temperature_packet(area))

    @callback
    def _handle_packet_event(self, event: Event) -> None:
        if event.data.get(ATTR_HOST) != self.bridge.host:
            return
        report = decode_temperature(event.data.get(ATTR_PACKET, []))
        if report is None:
            return
        if report.kind == TEMP_KIND_SETPOINT:
            LOGGER.debug("Area %s setpoint %.2f (ignored)", report.area, report.value)
            return
        if report.area not in self.areas:
            LOGGER.debug(
                "Room temperature %.2f from unconfigured area %s ignored",
                report.value,
                report.area,
            )
            return
        LOGGER.debug("Area %s room temperature %.2f", report.area, report.value)
        self._readings.setdefault(report.area, deque()).append(
            (dt_util.utcnow(), report.value)
        )
        self._recompute(report.area, force_notify=True)
