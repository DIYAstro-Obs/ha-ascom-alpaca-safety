"""Sensor platform for ASCOM Alpaca Safety – the reason for the current state."""

from __future__ import annotations

import logging

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import UNIQUE_ID_REASON
from .coordinator import SafetyCoordinator
from .data import SafetyConfigEntry
from .entity import SafetyEntity

_LOGGER = logging.getLogger(__name__)

# The entities only read the coordinator: no limit on parallel updates
PARALLEL_UPDATES = 0

# Home Assistant does not accept a state longer than this
MAX_STATE_LENGTH = 255


def state_text(text: str) -> str:
    """The text as a sensor state: cut to the length Home Assistant accepts."""
    if len(text) <= MAX_STATE_LENGTH:
        return text
    return text[: MAX_STATE_LENGTH - 1] + "…"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SafetyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensor entities."""
    async_add_entities([SafetyReasonSensor(entry.runtime_data.coordinator, entry)])


class SafetyReasonSensor(SafetyEntity, SensorEntity):
    """Why the monitor is safe or unsafe, as text (for dashboards and notifications)."""

    def __init__(
        self, coordinator: SafetyCoordinator, entry: SafetyConfigEntry
    ) -> None:
        """Initialize the reason sensor."""
        super().__init__(coordinator, entry, UNIQUE_ID_REASON)
        self._attr_name = "Reason"
        self._attr_icon = "mdi:shield-search"

    @property
    def native_value(self) -> str:
        """The master state in a few words (``UNSAFE: obs roof``): a card cuts a long state."""
        return state_text(self._coordinator.summary)

    @property
    def extra_state_attributes(self) -> dict[str, str | list[str]]:
        """The complete text (a state is limited to 255 characters, an attribute is not) and the unsafe groups."""
        return {
            "description": self._coordinator.description,
            "unsafe_groups": self._coordinator.unsafe_group_names,
        }
