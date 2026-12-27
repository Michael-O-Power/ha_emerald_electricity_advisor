"""Data update coordinator for Emerald Electricity Advisor."""
import asyncio
from datetime import datetime, timedelta
import logging
from typing import Any, Dict, Optional

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .ble_client import EmeraldBLEClient
from .const import (
    BATTERY_SCAN_INTERVAL,
    CONF_BLE_ADDRESS,
    CONF_PULSES_PER_KWH,
    DEFAULT_CONTINUOUS_DURATION_MINUTES,
    DEFAULT_POLL_INTERVAL_MINUTES,
    DOMAIN,
    HEARTBEAT_INTERVAL,
    POLL_DATA_TIMEOUT_SECONDS,
    WATCHDOG_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)


class EmeraldDataUpdateCoordinator(DataUpdateCoordinator):
    """Manage poll-and-disconnect and optional continuous BLE streaming."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=None,
        )

        self.last_data_received: Optional[datetime] = None
        self.last_battery_read: Optional[datetime] = None
        self.entry = entry

        self.ble_client = EmeraldBLEClient(
            hass=hass,
            ble_address=entry.data[CONF_BLE_ADDRESS],
            pulses_per_kwh=entry.data[CONF_PULSES_PER_KWH],
            on_data_callback=self._on_device_data,
            on_disconnect_callback=self._on_disconnect,
        )

        self._ble_lock = asyncio.Lock()
        self._packet_event = asyncio.Event()
        self._intentional_disconnect = False
        self._consecutive_failures = 0

        # Mode & parameter state (overridden by restored Number entities on setup)
        self.continuous_mode: bool = False
        self.continuous_duration_minutes: int = DEFAULT_CONTINUOUS_DURATION_MINUTES
        self.poll_interval_minutes: int = DEFAULT_POLL_INTERVAL_MINUTES
        self.continuous_expires_at: Optional[datetime] = None

        # Scheduled task unsubscribers
        self._unsub_poll = None
        self._unsub_watchdog = None
        self._unsub_heartbeat = None
        self._unsub_battery = None
        self._unsub_continuous_timer = None

        self.total_pulses = 0
        self.total_energy_kwh = 0.0

        self.data: Dict[str, Any] = {
            "power_watts": 0,
            "energy_kwh": 0.0,
            "pulses": 0,
            "battery_level": None,
            "timestamp": None,
        }

    async def _async_update_data(self) -> Dict[str, Any]:
        """Perform an initial or manual poll-and-disconnect cycle."""
        await self._async_poll_once(raise_on_fail=True)
        if not self.continuous_mode:
            self._schedule_poll_timer()
        return self.data

    async def async_poll_now(self) -> None:
        """Trigger an immediate poll (called by Poll Now button)."""
        if self.continuous_mode:
            if self.ble_client.is_connected:
                await self._async_read_battery_if_due(force=True)
            else:
                await self._async_start_continuous_connection()
            return

        await self._async_poll_once(raise_on_fail=False)

    async def async_probe_history(self) -> None:
        """Probe Emerald history BLE commands with auto-upload off and alt formats."""
        def _encode_ts(dt: datetime, endian: str = "big") -> bytes:
            val = (
                ((dt.year - 2000) << 26)
                | (dt.month << 22)
                | (dt.day << 17)
                | (dt.hour << 12)
                | (dt.minute << 6)
                | dt.second
            )
            return val.to_bytes(4, endian)

        async with self._ble_lock:
            self.ble_client.probe_logging = True
            try:
                if not self.ble_client.is_connected:
                    if not await self.ble_client.connect(self.hass):
                        _LOGGER.error("EMERALD_PROBE failed to connect")
                        return

                now_local = dt_util.now()
                midnight_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
                two_h_ago = now_local - timedelta(hours=2)
                end_local = now_local + timedelta(hours=1)

                # Disable auto-upload first
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001020b0100"), "disableAutoUpload"
                )
                await asyncio.sleep(1.5)

                # 1. 0001021308: 2h ago .. now+1h (big-endian)
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001021308") + _encode_ts(two_h_ago) + _encode_ts(end_local),
                    "withinHours_2h_BE",
                )
                await asyncio.sleep(3.0)

                # 2. 0001021308: midnight .. now+1h (big-endian)
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001021308") + _encode_ts(midnight_local) + _encode_ts(end_local),
                    "withinHours_midnight_BE",
                )
                await asyncio.sleep(3.0)

                # 3. 0001021308: 2h ago .. now+1h (little-endian)
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001021308")
                    + _encode_ts(two_h_ago, "little")
                    + _encode_ts(end_local, "little"),
                    "withinHours_2h_LE",
                )
                await asyncio.sleep(3.0)

                # 4. 0001020306: midnight + 0018 (24h)
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001020306") + _encode_ts(midnight_local) + bytes.fromhex("0018"),
                    "every30s_midnight_0018",
                )
                await asyncio.sleep(3.0)

                # 5. 0001020306: 2h ago + 0002 (2h)
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001020306") + _encode_ts(two_h_ago) + bytes.fromhex("0002"),
                    "every30s_2h_0002",
                )
                await asyncio.sleep(3.0)

                # 6. 0001020306: raw 6-byte YMDHMS
                raw_ymdhms = bytes([
                    midnight_local.year - 2000,
                    midnight_local.month,
                    midnight_local.day,
                    0,
                    0,
                    0,
                ])
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001020306") + raw_ymdhms,
                    "every30s_raw_ymdhms",
                )
                await asyncio.sleep(3.0)
            finally:
                self.ble_client.probe_logging = False
                if not self.continuous_mode and self.ble_client.is_connected:
                    await self._async_safe_disconnect()

    async def _async_scheduled_poll(self, now: Any) -> None:
        """Run a scheduled poll-and-disconnect cycle."""
        if self.continuous_mode:
            return
        await self._async_poll_once(raise_on_fail=False)

    async def async_probe_history(self) -> None:
        """Probe Emerald history BLE commands with auto-upload off and alt formats."""
        def _encode_ts(dt: datetime, endian: str = "big") -> bytes:
            val = (
                ((dt.year - 2000) << 26)
                | (dt.month << 22)
                | (dt.day << 17)
                | (dt.hour << 12)
                | (dt.minute << 6)
                | dt.second
            )
            return val.to_bytes(4, endian)

        async with self._ble_lock:
            self.ble_client.probe_logging = True
            try:
                if not self.ble_client.is_connected:
                    if not await self.ble_client.connect(self.hass):
                        _LOGGER.error("EMERALD_PROBE failed to connect")
                        return

                now_local = dt_util.now()
                midnight_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
                two_h_ago = now_local - timedelta(hours=2)
                end_local = now_local + timedelta(hours=1)

                # Disable auto-upload first
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001020b0100"), "disableAutoUpload"
                )
                await asyncio.sleep(1.5)

                # 1. 0001021308: 2h ago .. now+1h (big-endian)
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001021308") + _encode_ts(two_h_ago) + _encode_ts(end_local),
                    "withinHours_2h_BE",
                )
                await asyncio.sleep(3.0)

                # 2. 0001021308: midnight .. now+1h (big-endian)
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001021308") + _encode_ts(midnight_local) + _encode_ts(end_local),
                    "withinHours_midnight_BE",
                )
                await asyncio.sleep(3.0)

                # 3. 0001021308: 2h ago .. now+1h (little-endian)
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001021308")
                    + _encode_ts(two_h_ago, "little")
                    + _encode_ts(end_local, "little"),
                    "withinHours_2h_LE",
                )
                await asyncio.sleep(3.0)

                # 4. 0001020306: midnight + 0018 (24h)
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001020306") + _encode_ts(midnight_local) + bytes.fromhex("0018"),
                    "every30s_midnight_0018",
                )
                await asyncio.sleep(3.0)

                # 5. 0001020306: 2h ago + 0002 (2h)
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001020306") + _encode_ts(two_h_ago) + bytes.fromhex("0002"),
                    "every30s_2h_0002",
                )
                await asyncio.sleep(3.0)

                # 6. 0001020306: raw 6-byte YMDHMS
                raw_ymdhms = bytes([
                    midnight_local.year - 2000,
                    midnight_local.month,
                    midnight_local.day,
                    0,
                    0,
                    0,
                ])
                await self.ble_client.write_raw_command(
                    bytes.fromhex("0001020306") + raw_ymdhms,
                    "every30s_raw_ymdhms",
                )
                await asyncio.sleep(3.0)
            finally:
                self.ble_client.probe_logging = False
                if not self.continuous_mode and self.ble_client.is_connected:
                    await self._async_safe_disconnect()

    async def _async_poll_once(self, raise_on_fail: bool = False) -> None:
        """Connect, capture one reading + battery if due, then disconnect."""
        async with self._ble_lock:
            if self.continuous_mode:
                return

            self._packet_event.clear()
            connected = False
            try:
                if not self.ble_client.is_connected:
                    connected = await self.ble_client.connect(self.hass)
                else:
                    connected = True

                if not connected:
                    self._consecutive_failures += 1
                    msg = "Failed to connect to Emerald device during poll"
                    if raise_on_fail or self._consecutive_failures >= 3:
                        raise UpdateFailed(msg)
                    _LOGGER.warning("%s (attempt %s/3)", msg, self._consecutive_failures)
                    return

                self._consecutive_failures = 0

                # Wait for one 30s push packet so power/energy/pulses update
                try:
                    await asyncio.wait_for(
                        self._packet_event.wait(), timeout=POLL_DATA_TIMEOUT_SECONDS
                    )
                except asyncio.TimeoutError:
                    _LOGGER.warning(
                        "Timed out waiting %ss for Emerald data packet during poll",
                        POLL_DATA_TIMEOUT_SECONDS,
                    )

                await self._async_read_battery_if_due(force=self.data.get("battery_level") is None)
                self.last_update_success = True
            except UpdateFailed:
                raise
            except Exception as err:
                self._consecutive_failures += 1
                if raise_on_fail or self._consecutive_failures >= 3:
                    raise UpdateFailed(f"Error communicating with Emerald device: {err}") from err
                _LOGGER.warning("Poll error (attempt %s/3): %s", self._consecutive_failures, err)
            finally:
                if not self.continuous_mode and self.ble_client.is_connected:
                    await self._async_safe_disconnect()

    async def _async_read_battery_if_due(self, force: bool = False) -> None:
        """Read battery characteristic at most once per BATTERY_SCAN_INTERVAL unless forced."""
        if not self.ble_client.is_connected:
            return
        now = dt_util.utcnow()
        if (
            not force
            and self.last_battery_read is not None
            and (now - self.last_battery_read).total_seconds() < BATTERY_SCAN_INTERVAL
        ):
            return

        battery = await self.ble_client.get_battery()
        if battery is not None:
            self.last_battery_read = now
            new_data = dict(self.data)
            new_data["battery_level"] = battery
            self.async_set_updated_data(new_data)

    async def _async_safe_disconnect(self) -> None:
        """Disconnect cleanly without marking sensors unavailable."""
        self._intentional_disconnect = True
        try:
            await self.ble_client.disconnect()
        finally:
            self._intentional_disconnect = False

    def _schedule_poll_timer(self) -> None:
        """Schedule or reschedule the periodic poll timer."""
        if self._unsub_poll:
            self._unsub_poll()
            self._unsub_poll = None
        if not self.continuous_mode:
            self._unsub_poll = async_track_time_interval(
                self.hass,
                self._async_scheduled_poll,
                timedelta(minutes=self.poll_interval_minutes),
            )

    def _start_continuous_monitors(self) -> None:
        """Start watchdog, heartbeat, and battery listeners for continuous mode."""
        if not self._unsub_watchdog:
            self._unsub_watchdog = async_track_time_interval(
                self.hass, self._async_watchdog_check, timedelta(seconds=WATCHDOG_INTERVAL)
            )
        if not self._unsub_heartbeat:
            self._unsub_heartbeat = async_track_time_interval(
                self.hass, self._async_send_heartbeat, timedelta(seconds=HEARTBEAT_INTERVAL)
            )
        if not self._unsub_battery:
            self._unsub_battery = async_track_time_interval(
                self.hass, self._async_update_battery, timedelta(seconds=BATTERY_SCAN_INTERVAL)
            )

    def _stop_continuous_monitors(self) -> None:
        """Stop watchdog, heartbeat, and battery listeners."""
        if self._unsub_watchdog:
            self._unsub_watchdog()
            self._unsub_watchdog = None
        if self._unsub_heartbeat:
            self._unsub_heartbeat()
            self._unsub_heartbeat = None
        if self._unsub_battery:
            self._unsub_battery()
            self._unsub_battery = None

    def _cancel_continuous_timer(self) -> None:
        """Cancel any active continuous-mode auto-off timer."""
        if self._unsub_continuous_timer:
            self._unsub_continuous_timer()
            self._unsub_continuous_timer = None
        self.continuous_expires_at = None

    def _arm_continuous_timer(self) -> None:
        """Arm the auto-off timer if continuous_duration_minutes > 0."""
        self._cancel_continuous_timer()
        if self.continuous_mode and self.continuous_duration_minutes > 0:
            duration_s = self.continuous_duration_minutes * 60
            self.continuous_expires_at = dt_util.utcnow() + timedelta(seconds=duration_s)
            self._unsub_continuous_timer = async_call_later(
                self.hass, duration_s, self._async_continuous_timeout
            )

    async def _async_continuous_timeout(self, now: Any) -> None:
        """Handle expiration of the continuous connection timer."""
        _LOGGER.info(
            "Continuous connection duration (%s min) elapsed; returning to poll-and-disconnect mode.",
            self.continuous_duration_minutes,
        )
        await self.async_set_continuous_mode(False)

    async def _async_start_continuous_connection(self) -> None:
        """Establish BLE connection and start continuous monitors."""
        async with self._ble_lock:
            if not self.continuous_mode:
                return
            if not self.ble_client.is_connected:
                if not await self.ble_client.connect(self.hass):
                    _LOGGER.warning("Failed to connect when enabling continuous mode; watchdog will retry.")
                    if self.last_data_received is None:
                        self.last_data_received = dt_util.utcnow()
                    self._start_continuous_monitors()
                    return
            self._start_continuous_monitors()
            await self._async_read_battery_if_due(force=self.data.get("battery_level") is None)
            self.last_update_success = True

    async def async_set_continuous_mode(self, enabled: bool) -> None:
        """Enable or disable continuous BLE connection mode."""
        if enabled:
            self.continuous_mode = True
            if self._unsub_poll:
                self._unsub_poll()
                self._unsub_poll = None
            self._arm_continuous_timer()
            self.async_update_listeners()
            await self._async_start_continuous_connection()
        else:
            self.continuous_mode = False
            self._cancel_continuous_timer()
            self._stop_continuous_monitors()
            async with self._ble_lock:
                if self.ble_client.is_connected:
                    await self._async_safe_disconnect()
            self._schedule_poll_timer()
            self.last_update_success = True
            self.async_update_listeners()

    @callback
    def set_continuous_duration(self, minutes: int) -> None:
        """Update continuous connection duration (0 = until toggled off)."""
        self.continuous_duration_minutes = max(0, int(minutes))
        if self.continuous_mode:
            self._arm_continuous_timer()
        self.async_update_listeners()

    @callback
    def set_poll_interval(self, minutes: int) -> None:
        """Update poll interval in minutes."""
        self.poll_interval_minutes = max(1, int(minutes))
        if not self.continuous_mode:
            self._schedule_poll_timer()
        self.async_update_listeners()

    async def _async_send_heartbeat(self, now: Any) -> None:
        """Periodic keep-alive ping to prevent device sleep in continuous mode."""
        if self.continuous_mode and self.ble_client.is_connected:
            await self.ble_client.send_heartbeat()

    async def _async_watchdog_check(self, now: Any) -> None:
        """Verify the push stream hasn't died silently during continuous mode."""
        if not self.continuous_mode:
            return
        if self.last_data_received is not None:
            time_since_last = (dt_util.utcnow() - self.last_data_received).total_seconds()
            if time_since_last > 120:
                _LOGGER.error(
                    "Watchdog tripped: No data from Emerald for %.1f seconds. Forcing reconnect.",
                    time_since_last,
                )
                if self.ble_client.is_connected:
                    await self.ble_client.disconnect()
                self.last_data_received = None
                self._on_disconnect()
                self.hass.async_create_task(self._async_start_continuous_connection())

    async def _async_update_battery(self, now: Any) -> None:
        """Infrequent battery poll during continuous mode."""
        if self.continuous_mode and self.ble_client.is_connected:
            await self._async_read_battery_if_due(force=True)

    def _on_device_data(self, data: Dict[str, Any]) -> None:
        """Handle pushed data from the Bleak background thread."""
        self.hass.loop.call_soon_threadsafe(self._async_process_device_data, data)

    @callback
    def _async_process_device_data(self, data: Dict[str, Any]) -> None:
        """Process data safely on the Home Assistant main event loop with deduplication."""
        if data.get("timestamp") == self.data.get("timestamp"):
            _LOGGER.debug(
                "Dropped duplicate Emerald BLE packet for timestamp: %s",
                data.get("timestamp"),
            )
            self._packet_event.set()
            return

        self.last_data_received = dt_util.utcnow()
        new_data = dict(self.data)

        if "pulses" in data:
            self.total_pulses += data["pulses"]
            new_data["pulses"] = self.total_pulses

        if "energy_kwh" in data:
            self.total_energy_kwh += data["energy_kwh"]
            new_data["energy_kwh"] = self.total_energy_kwh

        if "power_watts" in data:
            new_data["power_watts"] = data["power_watts"]

        if "timestamp" in data:
            new_data["timestamp"] = data["timestamp"]

        self.async_set_updated_data(new_data)
        self._packet_event.set()

    def _on_disconnect(self) -> None:
        """Handle physical BLE disconnection safely."""
        if self._intentional_disconnect or not self.continuous_mode:
            return
        self.last_update_success = False
        self.hass.loop.call_soon_threadsafe(self.async_update_listeners)

    async def async_shutdown(self) -> None:
        """Clean up tasks and connection on integration unload."""
        if self._unsub_poll:
            self._unsub_poll()
            self._unsub_poll = None
        self._cancel_continuous_timer()
        self._stop_continuous_monitors()

        if self.ble_client.is_connected:
            await self._async_safe_disconnect()
