"""Button platform for ASCOM Alpaca Safety – Force Safe (one-time bypass)."""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, UNIQUE_ID_FORCE_SAFE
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
    """Set up button entities."""
    async_add_entities([ForceSafeButton(entry.runtime_data.coordinator, entry)])


class ForceSafeButton(SafetyEntity, ButtonEntity):
    """Button to trigger a one-time Force Safe bypass of settle timers."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, coordinator: SafetyCoordinator, entry: SafetyConfigEntry
    ) -> None:
        """Initialize the force safe button."""
        super().__init__(coordinator, entry, UNIQUE_ID_FORCE_SAFE)
        self._attr_name = "Skip Settle Time"
        self._attr_icon = "mdi:shield-check"

    async def async_press(self) -> None:
        """Handle button press - trigger force safe; refused while Force Unsafe is on."""
        if self._coordinator.force_unsafe:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="skip_settle_blocked"
            )
        _LOGGER.warning("Force Safe triggered by user!")
        self._coordinator.trigger_force_safe()
