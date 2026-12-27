"""Button platform for Emerald Electricity Advisor."""
from homeassistant.components.button import ButtonEntity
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
    """Set up Emerald Electricity Advisor button entities."""
    coordinator: EmeraldDataUpdateCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities(
        [
            EmeraldPollNowButton(coordinator, config_entry),
            # EmeraldProbeHistoryButton(coordinator, config_entry),
        ]
    )


class EmeraldPollNowButton(CoordinatorEntity, ButtonEntity):
    """Button to trigger an immediate poll-and-disconnect cycle."""

    _attr_has_entity_name = True
    _attr_name = "Poll Now"
    _attr_icon = "mdi:refresh"

    def __init__(
        self,
        coordinator: EmeraldDataUpdateCoordinator,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize the Poll Now button."""
        super().__init__(coordinator)
        self.config_entry = config_entry
        self._attr_unique_id = f"{DOMAIN}_{config_entry.entry_id}_poll_now"

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.config_entry.entry_id)},
            name=self.config_entry.data.get(CONF_NAME, "Emerald Electricity Advisor"),
            manufacturer="Emerald",
            model="Electricity Advisor",
        )

    async def async_press(self) -> None:
        """Trigger an immediate poll."""
        await self.coordinator.async_poll_now()


class EmeraldProbeHistoryButton(CoordinatorEntity, ButtonEntity):
    """Temporary debug button to probe Emerald BLE history commands."""

    _attr_has_entity_name = True
    _attr_name = "Probe History"
    _attr_icon = "mdi:bug-outline"

    def __init__(
        self,
        coordinator: EmeraldDataUpdateCoordinator,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize the Probe History button."""
        super().__init__(coordinator)
        self.config_entry = config_entry
        self._attr_unique_id = f"{DOMAIN}_{config_entry.entry_id}_probe_history"

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.config_entry.entry_id)},
            name=self.config_entry.data.get(CONF_NAME, "Emerald Electricity Advisor"),
            manufacturer="Emerald",
            model="Electricity Advisor",
        )

    async def async_press(self) -> None:
        """Run the BLE history probe."""
        await self.coordinator.async_probe_history()
