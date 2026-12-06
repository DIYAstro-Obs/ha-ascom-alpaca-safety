"""Binary sensor platform for ASCOM Alpaca Safety."""

from __future__ import annotations

import logging

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONF_GROUPS,
    CONF_GROUP_ID,
    CONF_GROUP_NAME,
    UNIQUE_ID_GROUP_PREFIX,
    UNIQUE_ID_MASTER,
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
    """Set up binary sensor entities."""
    coordinator = entry.runtime_data.coordinator

    entities: list[BinarySensorEntity] = []

    # Master safety sensor
    entities.append(SafetyMasterSensor(coordinator, entry))

    # Per-group sensors, identified by the group's stable ID (not its position)
    groups_config = entry.options.get(CONF_GROUPS, [])
    group_ids: set[str] = set()
    for i, g_conf in enumerate(groups_config):
        group_id = str(g_conf.get(CONF_GROUP_ID) or i)
        name = g_conf.get(CONF_GROUP_NAME, f"Group {i}")
        group_ids.add(group_id)
        entities.append(SafetyGroupSensor(coordinator, entry, group_id, name))

    _remove_stale_group_sensors(hass, entry, group_ids)
    async_add_entities(entities)


@callback
def _remove_stale_group_sensors(
    hass: HomeAssistant, entry: SafetyConfigEntry, group_ids: set[str]
) -> None:
    """Remove registry entries of group sensors whose group no longer exists."""
    ent_reg = er.async_get(hass)
    prefix = f"{entry.entry_id}_{UNIQUE_ID_GROUP_PREFIX}"
    keep = {f"{prefix}{group_id}" for group_id in group_ids}
    for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if (
            ent.domain == "binary_sensor"
            and ent.unique_id.startswith(prefix)
            and ent.unique_id not in keep
        ):
            ent_reg.async_remove(ent.entity_id)


class SafetyMasterSensor(SafetyEntity, BinarySensorEntity):
    """Master safety binary sensor. ON = UNSAFE."""

    _attr_device_class = BinarySensorDeviceClass.SAFETY
    _attr_translation_key = "observatory_safety"

    def __init__(
        self, coordinator: SafetyCoordinator, entry: SafetyConfigEntry
    ) -> None:
        """Initialize the master sensor."""
        super().__init__(coordinator, entry, UNIQUE_ID_MASTER)

    @property
    def is_on(self) -> bool:
        """Return True if UNSAFE (sensor ON = danger for safety class)."""
        return not self._coordinator.is_safe

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Return additional attributes."""
        attrs: dict[str, str] = {
            "description": self._coordinator.description,
            "status": "SAFE" if self._coordinator.is_safe else "UNSAFE",
        }
        if self._coordinator.force_unsafe:
            attrs["override"] = "force_unsafe"
        elif self._coordinator.manual_safe:
            until = self._coordinator.manual_safe_until
            attrs["override"] = "manual_safe"
            attrs["override_until"] = until.isoformat() if until else "never"
        return attrs


class SafetyGroupSensor(SafetyEntity, BinarySensorEntity):
    """Per-group safety binary sensor. ON = UNSAFE."""

    _attr_device_class = BinarySensorDeviceClass.SAFETY
    _attr_translation_key = "group"

    def __init__(
        self,
        coordinator: SafetyCoordinator,
        entry: SafetyConfigEntry,
        group_id: str,
        group_name: str,
    ) -> None:
        """Initialize a group sensor."""
        super().__init__(coordinator, entry, f"{UNIQUE_ID_GROUP_PREFIX}{group_id}")
        self._group_id = group_id
        self._group_name = group_name
        self._attr_translation_placeholders = {"group_name": group_name}

    @property
    def _group_state(self):
        """Get the group state by its stable ID."""
        for group in self._coordinator.groups:
            if group.group_id == self._group_id:
                return group
        return None

    @property
    def is_on(self) -> bool:
        """Return True if group is UNSAFE."""
        gs = self._group_state
        return gs.is_unsafe if gs else True

    @property
    def available(self) -> bool:
        """Return True if group exists."""
        return self._group_state is not None

    @property
    def extra_state_attributes(self) -> dict[str, str | float | None]:
        """Return additional attributes."""
        gs = self._group_state
        if gs is None:
            return {}
        attrs: dict[str, str | float | None] = {
            "description": gs.description,
            "logic": gs.logic,
            # an end time instead of the remaining seconds: the state is only written on events,
            # so a countdown would stand still
            "settle_ends_at": (
                gs.settle_ends_at.isoformat() if gs.settle_ends_at else None
            ),
            "boot_guard_complete": str(gs.boot_guard_complete),
        }
        return attrs
