"""Number platform for ASCOM Alpaca Safety – how long the Manual Safe override lasts."""

from __future__ import annotations

import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import MAX_MANUAL_SAFE_HOURS, UNIQUE_ID_MANUAL_SAFE_DURATION
from .coordinator import SafetyCoordinator
from .data import SafetyConfigEntry
from .entity import SafetyEntity

_LOGGER = logging.getLogger(__name__)

# The entities only read the coordinator: no limit on parallel updates
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SafetyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up number entities."""
    async_add_entities([ManualSafeDurationNumber(entry.runtime_data.coordinator, entry)])


class ManualSafeDurationNumber(SafetyEntity, NumberEntity):
    """Hours the next Manual Safe override lasts (0 = until it is switched off)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = MAX_MANUAL_SAFE_HOURS
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.HOURS

    def __init__(
        self, coordinator: SafetyCoordinator, entry: SafetyConfigEntry
    ) -> None:
        """Initialize the duration number."""
        super().__init__(coordinator, entry, UNIQUE_ID_MANUAL_SAFE_DURATION)
        self._attr_name = "Manual Safe Duration"
        self._attr_icon = "mdi:timer-outline"

    @property
    def native_value(self) -> float:
        """The hours of the next override."""
        return self._coordinator.manual_safe_hours

    async def async_set_native_value(self, value: float) -> None:
        """Set the hours of the next override (a running one keeps its end)."""
        self._coordinator.set_manual_safe_hours(value)
