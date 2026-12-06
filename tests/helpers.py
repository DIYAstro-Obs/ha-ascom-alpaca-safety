"""Shared helpers of the safety tests."""

import importlib
import types

from ha_stubs import Event


def loaded_entry(coordinator=None, entry_id="E", **attrs):
    """A config entry as after async_setup_entry: its runtime data holds the coordinator."""
    data = importlib.import_module("ascom_alpaca_safety.data")
    return types.SimpleNamespace(
        entry_id=entry_id,
        runtime_data=data.SafetyRuntimeData(coordinator=coordinator or types.SimpleNamespace()),
        **attrs,
    )


class Timers:
    """Collects timers requested via async_call_later so tests can fire them."""

    def __init__(self):
        self.items = []
        # actions registered with async_track_time_interval (the watchdog check)
        self.intervals = []

    def call_later(self, hass, delay, cb):
        item = {"delay": delay, "cb": cb, "cancelled": False, "fired": False}
        self.items.append(item)

        def cancel():
            item["cancelled"] = True

        return cancel

    def track_interval(self, hass, cb, interval):
        self.intervals.append({"cb": cb, "interval": interval})
        return lambda: None

    def pending(self):
        return [i for i in self.items if not i["cancelled"] and not i["fired"]]

    def fire(self, item):
        item["fired"] = True
        item["cb"](None)


def rule(eid, op, thr, delay=0, watchdog=0, attribute=None, grace=None):
    result = {
        "entity_id": eid,
        "operator": op,
        "threshold": thr,
        "unsafe_delay": delay,
        "watchdog_timeout": watchdog,
    }
    if attribute is not None:
        result["attribute"] = attribute
    if grace is not None:
        result["unavailable_delay"] = grace
    return result


def grp(name, rules, logic="OR", settle=900, gid=None):
    group = {
        "group_name": name,
        "group_logic": logic,
        "settle_time": settle,
        "rules": rules,
    }
    if gid is not None:
        group["group_id"] = gid
    return group


def push(hass, coordinator, eid, value, attributes=None):
    hass.states.set(eid, value, attributes)
    coordinator._handle_state_change(
        Event({"entity_id": eid, "new_state": hass.states.get(eid)})
    )
