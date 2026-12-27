"""BLE client for Emerald Electricity Advisor."""
import asyncio
import logging
from typing import Callable, Optional

from bleak import BleakClient, BleakError
from bleak_retry_connector import establish_connection
from homeassistant.components.bluetooth import (
    async_ble_device_from_address,
    async_current_scanners,
)
from homeassistant.core import HomeAssistant

from .const import (
    READ_CHAR_UUID,
    RETURN_30S_POWER_CONSUMPTION_CMD,
    WRITE_CHAR_UUID,
    SET_AUTO_UPLOAD_STATUS_CMD,
)

BATTERY_CHAR_UUID = "00002a19-0000-1000-8000-00805f9b34fb"

_LOGGER = logging.getLogger(__name__)


class EmeraldBLEClient:
    """BLE Client for Emerald Electricity Advisor."""

    def __init__(
        self, 
        hass: HomeAssistant, 
        ble_address: str, 
        pulses_per_kwh: int, 
        on_data_callback: Optional[Callable] = None,
        on_disconnect_callback: Optional[Callable] = None,
    ):
        """Initialize the BLE client."""
        self.hass = hass
        self.ble_address = ble_address.lower()
        self.pulses_per_kwh = pulses_per_kwh
        self.on_data_callback = on_data_callback
        self.on_disconnect_callback = on_disconnect_callback
        self.client: Optional[BleakClient] = None
        self.is_connected = False
        self.probe_logging = False
        self._expected_disconnect = False

    def _handle_client_disconnect(self, client: BleakClient) -> None:
        """Handle physical disconnections from the Bleak client."""
        if not self._expected_disconnect:
            _LOGGER.warning(f"Physical BLE connection lost for {self.ble_address}.")
        # else: intentional end-of-poll disconnect (warning suppressed)
        self.is_connected = False
        
        # Fire the callback to flag the coordinator
        if self.on_disconnect_callback:
            self.on_disconnect_callback()

    async def connect(self, hass: Optional[HomeAssistant] = None) -> bool:
        """Connect to the Emerald device using Home Assistant's tracking framework."""
        try:
            _LOGGER.info(f"Attempting to connect to Emerald device at {self.ble_address}")
            
            if self.client:
                await self.disconnect()

            active_hass = hass or self.hass
            
            ble_device = async_ble_device_from_address(active_hass, self.ble_address.lower(), connectable=True)
            
            if not ble_device:
                ble_device = async_ble_device_from_address(active_hass, self.ble_address.upper(), connectable=True)
            
            if not ble_device:
                _LOGGER.debug("Device not in standard connectable cache. Attempting historical scanner lookup bypass...")
                for scanner in async_current_scanners(active_hass):
                    discovered = scanner.discovered_devices_and_advertisement_data.get(self.ble_address.upper()) or \
                                 scanner.discovered_devices_and_advertisement_data.get(self.ble_address.lower())
                    if discovered:
                        ble_device = discovered[0]
                        break

            if not ble_device:
                _LOGGER.error(f"Emerald device {self.ble_address} not discovered in HA Bluetooth cache. Signal is likely too weak.")
                self.is_connected = False
                return False
            
            # Relies on the OS-level bonding established by bluetoothctl
            self.client = await establish_connection(
                BleakClient,
                ble_device,
                name=f"Emerald_{self.ble_address}",
                disconnected_callback=self._handle_client_disconnect,
            )

            self.is_connected = True
            _LOGGER.info(f"Connected to Emerald device at {self.ble_address}")

            _LOGGER.debug("Waiting for OS to silently apply the trusted keys and complete service discovery...")
            await asyncio.sleep(2.5)

            await self._subscribe_to_notifications()
            await asyncio.sleep(1.0)
            
            await self._enable_auto_upload()

            return True
        except BleakError as err:
            _LOGGER.error(f"Failed to connect to Emerald device: {err}")
            await self.disconnect()
            return False
        except asyncio.TimeoutError:
            _LOGGER.error(f"Connection timeout to Emerald device at {self.ble_address}")
            await self.disconnect()
            return False
        except Exception as err:
            _LOGGER.error(f"Unexpected error connecting to Emerald device: {err}")
            await self.disconnect()
            return False

    async def disconnect(self) -> None:
        """Disconnect from the Emerald device and explicitly clear the backend instances."""
        if self.client:
            try:
                self._expected_disconnect = True
                if self.is_connected:
                    try:
                        await self.client.stop_notify(READ_CHAR_UUID)
                    except Exception:
                        pass
                    await self.client.disconnect()
                _LOGGER.info("Disconnected from Emerald device")
            except BleakError as err:
                _LOGGER.error(f"Error while executing Bleak disconnect: {err}")
            finally:
                self.is_connected = False
                self._expected_disconnect = False
                self.client = None

    async def send_heartbeat(self) -> bool:
        """Periodic keep-alive packet to prevent device sleep and sustain auto-upload stream."""
        if not self.is_connected or not self.client:
            _LOGGER.debug("Skipping heartbeat: BLE client not connected.")
            return False

        try:
            _LOGGER.debug("Sending heartbeat ping to Emerald Electricity Advisor...")
            # Re-asserting the auto upload command to keep the push notification stream active
            await self.client.write_gatt_char(
                WRITE_CHAR_UUID, SET_AUTO_UPLOAD_STATUS_CMD, response=False
            )
            return True
        except BleakError as err:
            _LOGGER.warning(f"Failed to send heartbeat to Emerald device over BLE: {err}")
            return False
        except Exception as err:
            _LOGGER.error(f"Unexpected error during heartbeat execution: {err}")
            return False

    async def _enable_auto_upload(self) -> None:
        """Tell the device to automatically push power data every 30 seconds."""
        if not self.client or not self.is_connected:
            return
        try:
            await self.client.write_gatt_char(
                WRITE_CHAR_UUID, SET_AUTO_UPLOAD_STATUS_CMD, response=False
            )
            _LOGGER.debug("Auto-upload enabled command written successfully.")
        except BleakError as err:
            _LOGGER.warning(f"Failed to enable auto-upload: {err}")

    async def _subscribe_to_notifications(self) -> None:
        """Subscribe to power consumption notifications."""
        if not self.client or not self.is_connected:
            return
        
        for attempt in range(1, 4):
            try:
                await self.client.start_notify(READ_CHAR_UUID, self._notification_handler)
                _LOGGER.info("Successfully subscribed to push notifications.")
                return
            except BleakError as err:
                _LOGGER.warning(f"Notification subscription attempt {attempt} failed: {err}")
                if "NotPermitted" in str(err) or "acquired" in str(err) or "0x0e" in str(err):
                    try:
                        await self.client.stop_notify(READ_CHAR_UUID)
                    except Exception:
                        pass
                    await asyncio.sleep(1.5)
                else:
                    break
        
        _LOGGER.error("Bypass failed. Completely unable to clear BlueZ notification lock structure.")

    def _notification_handler(self, sender, data: bytearray) -> None:
        """Handle synchronous callback from the Bleak background thread."""
        try:
            if self.probe_logging:
                _LOGGER.info("EMERALD_PROBE RX (%d bytes): %s", len(data), bytes(data).hex())
            parsed_data = self._parse_notification(data)
            if parsed_data and self.on_data_callback:
                self.on_data_callback(parsed_data)
        except Exception as err:
            _LOGGER.error(f"Error parsing notification: {err}")
    async def write_raw_command(self, payload: bytes, label: str) -> bool:
        """Write a raw BLE command to the write characteristic."""
        if not self.is_connected or not self.client:
            _LOGGER.warning("EMERALD_PROBE skip %s: not connected", label)
            return False
        try:
            _LOGGER.info("EMERALD_PROBE TX %s: %s", label, payload.hex())
            await self.client.write_gatt_char(WRITE_CHAR_UUID, payload, response=False)
            return True
        except BleakError as err:
            _LOGGER.warning("EMERALD_PROBE TX %s failed: %s", label, err)
            return False


    def _parse_notification(self, data: bytearray) -> Optional[dict]:
        """Parse the raw 30-second payload broadcast."""
        if len(data) < 11:
            return None

        command_header = 0
        for i in range(5):
            command_header += data[i] << (8 * (4 - i))

        command_hex = f"{command_header:010x}"

        if command_hex != RETURN_30S_POWER_CONSUMPTION_CMD:
            return None

        timestamp_bin = 0
        for i in range(5, 9):
            timestamp_bin += data[i] << (8 * (8 - i))

        year = 2000 + (timestamp_bin >> 26)
        month = (timestamp_bin >> 22) & 0xF
        day = (timestamp_bin >> 17) & 0x1F
        hour = (timestamp_bin >> 12) & 0x1F
        minute = (timestamp_bin >> 6) & 0x3F
        second = timestamp_bin & 0x3F

        pulses = (data[9] << 8) + data[10]
        power_watts = (pulses * 120000) / self.pulses_per_kwh

        return {
            "timestamp": f"{year}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d}",
            "pulses": pulses,
            "power_watts": power_watts,
            "energy_kwh": pulses / self.pulses_per_kwh,
        }

    async def get_battery(self) -> Optional[int]:
        """Read the BLE battery characteristic. Done rarely to save device battery."""
        if not self.is_connected or not self.client:
            return None

        try:
            battery_data = await self.client.read_gatt_char(BATTERY_CHAR_UUID)
            if battery_data:
                return int(battery_data[0])
            return None
        except BleakError as err:
            _LOGGER.error(f"Error getting battery level: {err}")
            return None
