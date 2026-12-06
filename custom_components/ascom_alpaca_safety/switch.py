"""Switch platform for ASCOM Alpaca Safety – Force Unsafe and Manual Safe."""

from __future__ import annotations

import logging

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DOMAIN,
    UNIQUE_ID_FORCE_UNSAFE,
    UNIQUE_ID_MANUAL_SAFE,
)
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
    """Set up switch entities."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        [ForceUnsafeSwitch(coordinator, entry), ManualSafeSwitch(coordinator, entry)]
    )


class ForceUnsafeSwitch(SafetyEntity, SwitchEntity):
    """Switch to force the monitor into permanent UNSAFE (Maintenance Mode)."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, coordinator: SafetyCoordinator, entry: SafetyConfigEntry
    ) -> None:
        """Initialize the force unsafe switch."""
        super().__init__(coordinator, entry, UNIQUE_ID_FORCE_UNSAFE)
        self._attr_name = "Force Unsafe (Maintenance)"
        self._attr_icon = "mdi:shield-lock"

    @property
    def is_on(self) -> bool:
        """Return True if force unsafe is active."""
        return self._coordinator.force_unsafe

    async def async_turn_on(self, **kwargs) -> None:
        """Activate force unsafe."""
        self._coordinator.set_force_unsafe(True)

    async def async_turn_off(self, **kwargs) -> None:
        """Deactivate force unsafe."""
        self._coordinator.set_force_unsafe(False)


class ManualSafeSwitch(SafetyEntity, SwitchEntity):
    """Switch for the Manual Safe override: the monitor reports SAFE whatever the rules say.

    For a failed sensor while the user watches the sky in person. It ends after the number of hours of
    "Manual Safe Duration" (0 = until it is switched off); Force Unsafe always wins.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, coordinator: SafetyCoordinator, entry: SafetyConfigEntry
    ) -> None:
        """Initialize the manual safe switch."""
        super().__init__(coordinator, entry, UNIQUE_ID_MANUAL_SAFE)
        self._attr_name = "Manual Safe (Override)"
        self._attr_icon = "mdi:shield-alert-outline"

    @property
    def is_on(self) -> bool:
        """Return True if the override is active."""
        return self._coordinator.manual_safe

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """When the override ends."""
        until = self._coordinator.manual_safe_until
        if not self._coordinator.manual_safe:
            return {}
        return {"until": until.isoformat() if until else "never"}

    async def async_turn_on(self, **kwargs) -> None:
        """Start the override; refused while Force Unsafe is on, so that the user sees why nothing happens."""
        if self._coordinator.force_unsafe:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="manual_safe_blocked"
            )
        self._coordinator.set_manual_safe(True)

    async def async_turn_off(self, **kwargs) -> None:
        """End the override."""
        self._coordinator.set_manual_safe(False)
