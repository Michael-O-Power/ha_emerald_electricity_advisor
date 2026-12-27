"""Number platform for Emerald Electricity Advisor."""
from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_NAME,
    DEFAULT_CONTINUOUS_DURATION_MINUTES,
    DEFAULT_POLL_INTERVAL_MINUTES,
    DOMAIN,
)
from .coordinator import EmeraldDataUpdateCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Emerald Electricity Advisor number entities."""
    coordinator: EmeraldDataUpdateCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    async_add_entities(
        [
            EmeraldContinuousDurationNumber(coordinator, config_entry),
            EmeraldPollIntervalNumber(coordinator, config_entry),
        ]
    )


class EmeraldContinuousDurationNumber(CoordinatorEntity, RestoreNumber):
    """Duration (minutes) for continuous connection mode; 0 = until toggled off."""

    _attr_has_entity_name = True
    _attr_name = "Continuous Connection Duration"
    _attr_icon = "mdi:timer-outline"
    _attr_native_min_value = 0
    _attr_native_max_value = 1440
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: EmeraldDataUpdateCoordinator,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize the duration number entity."""
        super().__init__(coordinator)
        self.config_entry = config_entry
        self._attr_unique_id = f"{DOMAIN}_{config_entry.entry_id}_continuous_duration"
        self._attr_native_value = float(DEFAULT_CONTINUOUS_DURATION_MINUTES)

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.config_entry.entry_id)},
            name=self.config_entry.data.get(CONF_NAME, "Emerald Electricity Advisor"),
            manufacturer="Emerald",
            model="Electricity Advisor",
        )

    async def async_added_to_hass(self) -> None:
        """Restore saved duration on startup."""
        await super().async_added_to_hass()
        if (last_data := await self.async_get_last_number_data()) is not None:
            if last_data.native_value is not None:
                val = max(0, int(last_data.native_value))
                self._attr_native_value = float(val)
                self.coordinator.set_continuous_duration(val)

    async def async_set_native_value(self, value: float) -> None:
        """Update continuous connection duration."""
        val = max(0, int(value))
        self._attr_native_value = float(val)
        self.coordinator.set_continuous_duration(val)
        self.async_write_ha_state()


class EmeraldPollIntervalNumber(CoordinatorEntity, RestoreNumber):
    """Polling interval (minutes) used in poll-and-disconnect mode."""

    _attr_has_entity_name = True
    _attr_name = "Poll Interval"
    _attr_icon = "mdi:clock-outline"
    _attr_native_min_value = 1
    _attr_native_max_value = 1440
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: EmeraldDataUpdateCoordinator,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize the poll interval number entity."""
        super().__init__(coordinator)
        self.config_entry = config_entry
        self._attr_unique_id = f"{DOMAIN}_{config_entry.entry_id}_poll_interval"
        self._attr_native_value = float(DEFAULT_POLL_INTERVAL_MINUTES)

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.config_entry.entry_id)},
            name=self.config_entry.data.get(CONF_NAME, "Emerald Electricity Advisor"),
            manufacturer="Emerald",
            model="Electricity Advisor",
        )

    async def async_added_to_hass(self) -> None:
        """Restore saved poll interval on startup."""
        await super().async_added_to_hass()
        if (last_data := await self.async_get_last_number_data()) is not None:
            if last_data.native_value is not None:
                val = max(1, int(last_data.native_value))
                self._attr_native_value = float(val)
                self.coordinator.set_poll_interval(val)

    async def async_set_native_value(self, value: float) -> None:
        """Update poll interval."""
        val = max(1, int(value))
        self._attr_native_value = float(val)
        self.coordinator.set_poll_interval(val)
        self.async_write_ha_state()
