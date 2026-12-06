"""Integration setup for ASCOM Alpaca Safety."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.components.persistent_notification import (
    async_create,
    async_dismiss,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from .const import (
    ALPACA_SERVER_API_KEY,
    ALPACA_SERVER_COMPONENT,
    CONF_GROUP_ID,
    CONF_GROUPS,
    DOMAIN,
    PLATFORMS,
    SAFETY_DEVICE_NAME,
    SAFETY_DEVICE_TYPE,
    SAFETY_DRIVER_VERSION,
    STORAGE_VERSION,
    storage_key,
)
from .coordinator import SafetyCoordinator, delete_missing_entity_issues
from .data import SafetyConfigEntry, SafetyRuntimeData

_LOGGER = logging.getLogger(__name__)

# Names of the listeners that wait for the Server (SafetyRuntimeData.server_listeners)
_LISTENER_COMPONENT = "component_loaded"
_LISTENER_STARTED = "started"
_LISTENER_RETRY = "retry"

# How often Safety tries again while it is not registered with the Server. No event announces a Server whose
# setup is retried (port busy at start): "component_loaded" has already fired by then.
SERVER_RETRY_INTERVAL = timedelta(seconds=30)


async def async_setup_entry(hass: HomeAssistant, entry: SafetyConfigEntry) -> bool:
    """Set up ASCOM Alpaca Safety from a config entry."""
    # Must run before the update listener below is registered, so it doesn't reload
    _async_migrate_group_ids(hass, entry)

    # Create and start the safety coordinator
    coordinator = SafetyCoordinator(hass, entry)
    await coordinator.async_start()

    entry.runtime_data = SafetyRuntimeData(coordinator=coordinator)

    # Try to register with ASCOM Alpaca Server (handles race condition)
    if not await _try_register_with_server(hass, coordinator, entry):
        # Server not ready yet — listen for it to appear
        _listen_for_server(hass, coordinator, entry)

    # Forward platform setup
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Listen for options changes
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    _LOGGER.info("ASCOM Alpaca Safety integration loaded successfully")
    return True


@callback
def _async_migrate_group_ids(hass: HomeAssistant, entry: SafetyConfigEntry) -> None:
    """Give groups without a stable ID one.

    Group entity unique_ids used to be built from the group's list position.
    Using that position as the ID of existing groups keeps their entities
    unchanged; groups created later get a random ID in the options flow.
    """
    groups = [dict(group) for group in entry.options.get(CONF_GROUPS, [])]
    changed = False
    for index, group in enumerate(groups):
        if not group.get(CONF_GROUP_ID):
            group[CONF_GROUP_ID] = str(index)
            changed = True

    if changed:
        _LOGGER.info("Assigned stable IDs to existing safety groups")
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_GROUPS: groups}
        )


async def async_unload_entry(hass: HomeAssistant, entry: SafetyConfigEntry) -> bool:
    """Unload ASCOM Alpaca Safety config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        runtime = entry.runtime_data
        runtime.unloaded = True
        _cancel_server_listeners(hass, entry)

        # Unregister from the Server
        unregister, runtime.server_unregister = runtime.server_unregister, None
        if unregister is not None:
            try:
                unregister()
                _LOGGER.info("Unregistered Safety from ASCOM Alpaca Server")
            except Exception:
                _LOGGER.exception("Error unregistering from ASCOM Alpaca Server")

        await runtime.coordinator.async_stop()

    _LOGGER.info("ASCOM Alpaca Safety integration unloaded")
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: SafetyConfigEntry) -> None:
    """Delete the stored state (Force Unsafe) and the repair issues when the integration is removed."""
    await Store(hass, STORAGE_VERSION, storage_key(entry.entry_id)).async_remove()
    delete_missing_entity_issues(hass)


async def _async_update_listener(
    hass: HomeAssistant, entry: SafetyConfigEntry
) -> None:
    """Handle options update — reload the integration."""
    _LOGGER.info("Options changed, reloading ASCOM Alpaca Safety")
    await hass.config_entries.async_reload(entry.entry_id)


# ---------------------------------------------------------------------------
# ASCOM Alpaca Server registration (with deferred retry)
# ---------------------------------------------------------------------------

async def _try_register_with_server(
    hass: HomeAssistant,
    coordinator: SafetyCoordinator,
    entry: SafetyConfigEntry,
) -> bool:
    """Try to register with the Server. Returns True if successful."""
    server_api = hass.data.get(ALPACA_SERVER_API_KEY)
    if server_api is None or "async_register_device" not in server_api:
        return False

    runtime: SafetyRuntimeData | None = getattr(entry, "runtime_data", None)
    if runtime is None or runtime.unloaded:
        return False  # the entry was unloaded in the meantime
    if runtime.server_unregister is not None:
        return True  # already registered
    if runtime.registering:
        return False  # another attempt is running; it stops the listeners when it succeeds

    # Build the request handler callback
    async def handle_alpaca_request(
        action: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return _dispatch_alpaca_action(coordinator, action, params)

    runtime.registering = True
    try:
        register_fn = server_api["async_register_device"]
        unregister = await register_fn(
            device_type=SAFETY_DEVICE_TYPE,
            device_name=SAFETY_DEVICE_NAME,
            handler=handle_alpaca_request,
        )
        if runtime.unloaded:
            # unloaded while the registration ran: do not leave the device behind without an owner
            unregister()
            return False
        runtime.server_unregister = unregister
        _LOGGER.info("Registered SafetyMonitor with ASCOM Alpaca Server")

        # Dismiss any previous "server missing" notification
        async_dismiss(hass, f"{DOMAIN}_server_missing")
        return True
    except Exception:
        # Retried every SERVER_RETRY_INTERVAL: the traceback once, then quietly
        if runtime.register_failed:
            _LOGGER.debug("Failed to register with ASCOM Alpaca Server", exc_info=True)
        else:
            runtime.register_failed = True
            _LOGGER.exception("Failed to register with ASCOM Alpaca Server")
        return False
    finally:
        runtime.registering = False


async def _register_and_stop_listening(
    hass: HomeAssistant,
    coordinator: SafetyCoordinator,
    entry: SafetyConfigEntry,
) -> None:
    """Register with the Server; stop looking for it only once that has worked."""
    if await _try_register_with_server(hass, coordinator, entry):
        _cancel_server_listeners(hass, entry)


def _server_api_ready(hass: HomeAssistant) -> bool:
    """The Server has published its registration function."""
    server_api = hass.data.get(ALPACA_SERVER_API_KEY)
    return server_api is not None and "async_register_device" in server_api


def _listen_for_server(
    hass: HomeAssistant,
    coordinator: SafetyCoordinator,
    entry: SafetyConfigEntry,
) -> None:
    """Set up listeners to detect when the Server integration loads."""
    _LOGGER.info(
        "ASCOM Alpaca Server not yet available — waiting for it to load..."
    )

    @callback
    def _on_component_loaded(event: Event) -> None:
        """Called when any HA integration finishes loading."""
        component = event.data.get("component", "")
        if component != ALPACA_SERVER_COMPONENT:
            return

        _LOGGER.info("ASCOM Alpaca Server detected — attempting registration")
        # The listeners stay until the registration has worked: the Server may only publish its
        # registration function after a retry of its setup
        hass.async_create_task(
            _register_and_stop_listening(hass, coordinator, entry)
        )

    @callback
    def _on_ha_started(event: Event) -> None:
        """Called when HA has fully started."""
        # This listener removes itself; the others stay until the registration has worked
        entry.runtime_data.server_listeners.pop(_LISTENER_STARTED, None)

        # Try one more time — Server may have loaded during startup
        if _server_api_ready(hass):
            _LOGGER.info("ASCOM Alpaca Server found at HA startup — registering now")
            hass.async_create_task(
                _register_and_stop_listening(hass, coordinator, entry)
            )
        else:
            _notify_server_missing(hass)

    @callback
    def _on_retry(_now: Any) -> None:
        """Try again: the Server may have come up after a retry of its setup."""
        if _server_api_ready(hass):
            hass.async_create_task(
                _register_and_stop_listening(hass, coordinator, entry)
            )

    # Listen for the Server to load (also when it is added later)
    listeners = entry.runtime_data.server_listeners
    listeners[_LISTENER_COMPONENT] = hass.bus.async_listen(
        "component_loaded", _on_component_loaded
    )
    listeners[_LISTENER_RETRY] = async_track_time_interval(
        hass, _on_retry, SERVER_RETRY_INTERVAL
    )
    if hass.is_running:
        # HA started long ago (Safety was added or reloaded now) and the Server is not there: say so
        # at once, the "started" event does not fire again
        _notify_server_missing(hass)
    else:
        listeners[_LISTENER_STARTED] = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STARTED, _on_ha_started
        )


def _notify_server_missing(hass: HomeAssistant) -> None:
    """Tell the user that Safety runs without the Server (no Alpaca SafetyMonitor)."""
    _LOGGER.warning("ASCOM Alpaca Server not found. Safety runs in standalone mode.")
    async_create(
        hass,
        (
            "ASCOM Alpaca Safety is running in **standalone mode**. "
            "All Home Assistant entities work normally.\n\n"
            "To expose the Safety Monitor via the ASCOM/Alpaca API, "
            "install and configure the **ASCOM Alpaca Server** integration."
        ),
        title="ASCOM Alpaca Safety — Server Not Found",
        notification_id=f"{DOMAIN}_server_missing",
    )


@callback
def _cancel_server_listeners(hass: HomeAssistant, entry: SafetyConfigEntry) -> None:
    """Cancel the Server-detection event listeners."""
    listeners = entry.runtime_data.server_listeners
    while listeners:
        _, cancel = listeners.popitem()
        cancel()


# ---------------------------------------------------------------------------
# Alpaca action dispatcher
# ---------------------------------------------------------------------------

def _dispatch_alpaca_action(
    coordinator: SafetyCoordinator, action: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Map an Alpaca action string to a coordinator response."""
    action_lower = action.lower()

    # "Connected" is kept per client by the ASCOM Alpaca Server, it never gets here. IsSafe answers
    # whether or not the client has connected: after a reload (saving the options) the clients are
    # still there and must not be cut off.
    if action_lower == "issafe":
        return {"Value": coordinator.is_safe}

    if action_lower == "name":
        return {"Value": SAFETY_DEVICE_NAME}

    if action_lower == "description":
        return {"Value": "Home Assistant ASCOM Alpaca Safety Monitor — monitors HA sensor entities and groups to report observatory safety status."}

    if action_lower == "driverinfo":
        return {"Value": "Home Assistant ASCOM Alpaca Safety Monitor"}

    if action_lower == "driverversion":
        return {"Value": SAFETY_DRIVER_VERSION}

    if action_lower == "interfaceversion":
        return {"Value": 1}

    if action_lower == "supportedactions":
        return {"Value": []}

    return {
        "Value": None,
        "ErrorNumber": 0x400,
        "ErrorMessage": f"Action '{action}' is not supported",
        "HttpStatus": 400,
    }
