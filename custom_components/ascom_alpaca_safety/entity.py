"""Base class of the Safety entities: one device, state pushed by the coordinator."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, INTEGRATION_NAME, SAFETY_DRIVER_VERSION
from .coordinator import SafetyCoordinator
from .data import SafetyConfigEntry


class SafetyEntity(Entity):
    """An entity of the Safety device that writes its state whenever the coordinator reports a change."""

    _attr_has_entity_name = True
    # The coordinator pushes every change; polling would only write the same state again
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: SafetyCoordinator,
        entry: SafetyConfigEntry,
        unique_id_suffix: str,
    ) -> None:
        """Initialize the entity; the unique ID is ``<entry_id>_<suffix>`` and must never change."""
        self._coordinator = coordinator
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{unique_id_suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=INTEGRATION_NAME,
            manufacturer="ASCOM Alpaca Safety",
            model="Safety Monitor",
            sw_version=SAFETY_DRIVER_VERSION,
        )

    async def async_added_to_hass(self) -> None:
        """Follow the coordinator until the entity is removed."""
        await super().async_added_to_hass()
        self.async_on_remove(self._coordinator.async_add_listener(self._handle_update))

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Let Home Assistant (2026.11 and later) rename the entity in place.

        Without this method an entity that overrides ``async_added_to_hass`` is removed and added again on a
        rename. Nothing here depends on the entity ID. Home Assistant before 2026.11 has no such hook in the
        base class and never calls it.
        """
        parent = getattr(super(), "async_entity_id_changed", None)
        if parent is not None:
            parent(old_entity_id)

    @callback
    def _handle_update(self) -> None:
        """The coordinator reported a change."""
        self.async_write_ha_state()
