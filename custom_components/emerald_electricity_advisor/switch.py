"""Switch platform for Emerald Electricity Advisor."""
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_NAME, DOMAIN
from .coordinator import EmeraldDataUpdateCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Emerald Electricity Advisor switch entities."""
    coordinator: EmeraldDataUpdateCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities([EmeraldContinuousConnectionSwitch(coordinator, config_entry)])


class EmeraldContinuousConnectionSwitch(CoordinatorEntity, SwitchEntity):
    """Switch to toggle continuous 30-second BLE streaming mode."""

    _attr_has_entity_name = True
    _attr_name = "Continuous Connection"
    _attr_icon = "mdi:bluetooth-connect"

    def __init__(
        self,
        coordinator: EmeraldDataUpdateCoordinator,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator)
        self.config_entry = config_entry
        self._attr_unique_id = f"{DOMAIN}_{config_entry.entry_id}_continuous_connection"

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.config_entry.entry_id)},
            name=self.config_entry.data.get(CONF_NAME, "Emerald Electricity Advisor"),
            manufacturer="Emerald",
            model="Electricity Advisor",
        )

    @property
    def is_on(self) -> bool:
        """Return true if continuous connection mode is enabled."""
        return self.coordinator.continuous_mode

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose expiration timestamp and live BLE link status."""
        expires_at = self.coordinator.continuous_expires_at
        return {
            "ble_connected": self.coordinator.ble_client.is_connected,
            "duration_minutes": self.coordinator.continuous_duration_minutes,
            "expires_at": expires_at.isoformat() if expires_at else None,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable continuous BLE connection mode."""
        await self.coordinator.async_set_continuous_mode(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable continuous BLE connection mode and return to poll-and-disconnect."""
        await self.coordinator.async_set_continuous_mode(False)
