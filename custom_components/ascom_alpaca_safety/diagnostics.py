"""Diagnostics for ASCOM Alpaca Safety (Settings -> Devices & services -> ... -> Download diagnostics)."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .data import SafetyConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SafetyConfigEntry
) -> dict[str, Any]:
    """The configuration and the current state of every group and rule."""
    coordinator = entry.runtime_data.coordinator
    return {
        "options": dict(entry.options),
        "state": coordinator.diagnostics(),
    }
