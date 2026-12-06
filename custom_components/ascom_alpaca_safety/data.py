"""Runtime data of a config entry (``entry.runtime_data``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from homeassistant.config_entries import ConfigEntry

from .coordinator import SafetyCoordinator


@dataclass
class SafetyRuntimeData:
    """What one loaded entry keeps: the coordinator and its registration with ASCOM Alpaca Server."""

    coordinator: SafetyCoordinator
    # Removes the SafetyMonitor from the Server; set once the registration has worked
    server_unregister: Callable[[], None] | None = None
    # Cancel callbacks of the listeners that wait for the Server, by name
    server_listeners: dict[str, Callable[[], None]] = field(default_factory=dict)
    # A registration is running (two at the same time would register the device twice)
    registering: bool = False
    # A registration failed before: the next failures are only logged at debug level
    register_failed: bool = False
    # The entry was unloaded: a registration that finishes later must not keep the device
    unloaded: bool = False


type SafetyConfigEntry = ConfigEntry[SafetyRuntimeData]
