"""Tests for the safety holes found in the review of 2026-12-06: a stale rule that turned safe again, stale data in
an AND group, "nan" as a value or threshold, a stopped monitor and a Server that comes up after a retry."""

import asyncio
import importlib
import types
from datetime import datetime, timedelta, timezone

import pytest

from ha_stubs import FakeHass, is_callback
from helpers import grp, push, rule

const = importlib.import_module("ascom_alpaca_safety.const")
rules = importlib.import_module("ascom_alpaca_safety.rules")
integration = importlib.import_module("ascom_alpaca_safety")


def make_stale(hass, entity_id, seconds=600):
    state = hass.states.get(entity_id)
    state.last_reported = state.last_updated = datetime.now(timezone.utc) - timedelta(seconds=seconds)


# ---- S1: an evaluation of a stale value must not make the rule safe again ----------------------------
def test_a_rule_that_went_stale_during_the_start_stays_unsafe_after_ha_started(make):
    """Rule A goes stale while rule B of the same group still waits for its entity; "HA started" evaluates
    the waiting group again, and A has to stay unsafe until it reports again."""
    hass, coordinator, _ = make(
        [grp("g", [rule("sensor.a", "<", 10, watchdog=60), rule("sensor.b", "<", 10)], settle=0)],
        {"sensor.a": "50"},
        running=False,
    )
    make_stale(hass, "sensor.a")
    coordinator._check_watchdogs()
    assert coordinator.groups[0].rules[0].watchdog_expired

    # HA has started: the waiting group is evaluated again, with the stale value of A
    [(_, on_started)] = [(e, cb) for e, cb in hass.listeners if e == "homeassistant_started"]
    on_started(None)
    assert coordinator.groups[0].rules[0].is_unsafe

    push(hass, coordinator, "sensor.b", "50")  # B reports: every entity is there now
    assert not coordinator.is_safe
    assert "watchdog expired" in coordinator.description

    push(hass, coordinator, "sensor.a", "50")  # A reports again: now the group may turn safe
    assert coordinator.is_safe


def test_an_evaluation_of_an_already_stale_rule_keeps_it_unsafe(make):
    hass, coordinator, _ = make(
        [grp("g", [rule("sensor.a", "<", 10, watchdog=60)], settle=0)], {"sensor.a": "50"}
    )
    make_stale(hass, "sensor.a")
    coordinator._check_watchdogs()
    coordinator._initial_evaluate()  # evaluates the stale value "50" again
    assert not coordinator.is_safe
    assert coordinator.groups[0].rules[0].is_unsafe


def test_the_periodic_check_keeps_a_stale_rule_unsafe(make):
    hass, coordinator, _ = make(
        [grp("g", [rule("sensor.a", "<", 10, watchdog=60)], settle=0)], {"sensor.a": "50"}
    )
    make_stale(hass, "sensor.a")
    coordinator._check_watchdogs()
    coordinator.groups[0].rules[0].is_unsafe = False  # whatever cleared it in between
    coordinator._check_watchdogs()
    assert coordinator.groups[0].rules[0].is_unsafe


# ---- S2: stale data is no value, also in an AND group ------------------------------------------------
def test_a_stale_sensor_makes_an_and_group_unsafe(make):
    """Two redundant rain sensors: one stuck on "dry" (stale), the other one "dry". Not safe."""
    hass, coordinator, _ = make(
        [
            grp(
                "rain",
                [rule("sensor.rain_a", ">", 0, watchdog=60), rule("sensor.rain_b", ">", 0, watchdog=60)],
                logic="AND",
                settle=0,
            )
        ],
        {"sensor.rain_a": "0", "sensor.rain_b": "0"},
    )
    assert coordinator.is_safe

    make_stale(hass, "sensor.rain_a")
    coordinator._check_watchdogs()
    assert not coordinator.is_safe
    assert "sensor.rain_a watchdog expired" in coordinator.description

    push(hass, coordinator, "sensor.rain_a", "0")  # reports again
    assert coordinator.is_safe


def test_force_safe_does_not_skip_a_stale_rule_in_an_and_group(make):
    hass, coordinator, _ = make(
        [
            grp(
                "rain",
                [rule("sensor.rain_a", ">", 0, watchdog=60), rule("sensor.rain_b", ">", 0)],
                logic="AND",
                settle=600,
            )
        ],
        {"sensor.rain_a": "0", "sensor.rain_b": "0"},
    )
    make_stale(hass, "sensor.rain_a")
    coordinator._check_watchdogs()
    coordinator.trigger_force_safe()
    assert not coordinator.is_safe


# ---- S3: "nan" and "inf" are no values to compare ---------------------------------------------------------
@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-inf"])
@pytest.mark.parametrize("operator", [">", "<", ">=", "<=", "==", "!="])
def test_a_value_that_is_not_a_finite_number_cannot_be_compared(value, operator):
    assert rules.rule_triggered(operator, 0, value) is None


@pytest.mark.parametrize("threshold", ["nan", "inf", "-inf"])
def test_a_threshold_that_is_not_a_finite_number_cannot_be_compared(threshold):
    assert rules.rule_triggered(">", threshold, "5") is None


@pytest.mark.parametrize("threshold", ["nan", "NaN", "inf", "-Infinity"])
def test_a_threshold_that_is_not_a_finite_number_is_refused_when_the_rule_is_saved(threshold):
    assert rules.threshold_error("sensor.rain", ">", threshold) == "threshold_not_numeric"


def test_a_sensor_that_reports_nan_makes_the_monitor_unsafe(make):
    hass, coordinator, _ = make([grp("g", [rule("sensor.rain", ">", 0)], settle=0)], {"sensor.rain": "0"})
    assert coordinator.is_safe
    push(hass, coordinator, "sensor.rain", "nan")
    assert not coordinator.is_safe


def test_an_attribute_that_is_nan_makes_the_rule_unsafe(make):
    hass, coordinator, _ = make(
        [grp("g", [rule("weather.home", ">", 40, attribute="wind_speed")], settle=0)],
        {"weather.home": ("cloudy", {"wind_speed": 10})},
    )
    assert coordinator.is_safe
    push(hass, coordinator, "weather.home", "cloudy", {"wind_speed": float("nan")})
    assert not coordinator.is_safe


# ---- S4: a stopped monitor never answers safe ----------------------------------------------------------
def test_a_stopped_monitor_is_unsafe(make):
    hass, coordinator, timers = make([grp("g", [rule("sensor.x", ">", 5)], settle=0)], {"sensor.x": "1"})
    assert coordinator.is_safe
    asyncio.run(coordinator.async_stop())
    assert not coordinator.is_safe
    assert integration._dispatch_alpaca_action(coordinator, "IsSafe") == {"Value": False}


def test_a_callback_after_the_stop_does_not_make_it_safe_again(make):
    hass, coordinator, _ = make([grp("g", [rule("sensor.x", ">", 5)], settle=0)], {"sensor.x": "1"})
    asyncio.run(coordinator.async_stop())
    coordinator.set_manual_safe(True)  # anything that recalculates
    coordinator._recalculate()
    assert not coordinator.is_safe


# ---- S6: Safety registers with a Server that comes up after a retry of its setup ---------------------------
ENTRY = types.SimpleNamespace(entry_id="E")


def listen(monkeypatch, hass):
    intervals = []
    tasks = []
    monkeypatch.setattr(integration, "async_create", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        integration,
        "async_track_time_interval",
        lambda hass, cb, interval: intervals.append((cb, interval)) or (lambda: intervals.clear()),
    )
    hass.async_create_task = lambda coro: tasks.append(coro)
    integration._listen_for_server(hass, types.SimpleNamespace(), ENTRY)
    return intervals, tasks


def run(tasks):
    while tasks:
        asyncio.run(tasks.pop(0))


def test_the_server_that_publishes_its_api_after_a_retry_is_found(monkeypatch):
    log = []

    async def register(device_type, device_name, handler):
        log.append("registered")
        return lambda: None

    hass = FakeHass()
    hass.is_running = False
    hass.data = {const.DOMAIN: {"E": {}}}
    intervals, tasks = listen(monkeypatch, hass)

    # "component_loaded" of the Server: its setup failed (port busy), no API yet
    [component_cb] = [cb for event, cb in hass.listeners if event == "component_loaded"]
    component_cb(types.SimpleNamespace(data={"component": "ascom_alpaca_server"}))
    run(tasks)
    assert log == []
    assert intervals, "Safety has to keep looking for the Server"

    # the retry of the Server's setup works: the next periodic try registers
    hass.data[const.ALPACA_SERVER_API_KEY] = {"async_register_device": register}
    [(retry_cb, interval)] = intervals
    assert is_callback(retry_cb)
    assert interval == integration.SERVER_RETRY_INTERVAL
    retry_cb(None)
    run(tasks)
    assert log == ["registered"]
    assert const.DATA_SERVER_UNREGISTER in hass.data[const.DOMAIN]["E"]
    assert intervals == [], "after the registration the retry stops"


def test_a_failed_registration_is_tried_again(monkeypatch):
    attempts = []

    async def register(device_type, device_name, handler):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("server not ready")
        return lambda: None

    hass = FakeHass()
    hass.data = {const.DOMAIN: {"E": {}}, const.ALPACA_SERVER_API_KEY: {"async_register_device": register}}
    intervals, tasks = listen(monkeypatch, hass)
    [(retry_cb, _)] = intervals

    retry_cb(None)
    run(tasks)
    assert const.DATA_SERVER_UNREGISTER not in hass.data[const.DOMAIN]["E"]
    retry_cb(None)
    run(tasks)
    assert len(attempts) == 2
    assert const.DATA_SERVER_UNREGISTER in hass.data[const.DOMAIN]["E"]


def test_two_attempts_at_the_same_time_register_once(monkeypatch):
    log = []
    hass = FakeHass()

    async def register(device_type, device_name, handler):
        # a second attempt starts while this one waits for the Server
        assert await integration._try_register_with_server(hass, types.SimpleNamespace(), ENTRY) is False
        log.append("registered")
        return lambda: None

    hass.data = {const.DOMAIN: {"E": {}}, const.ALPACA_SERVER_API_KEY: {"async_register_device": register}}
    assert asyncio.run(integration._try_register_with_server(hass, types.SimpleNamespace(), ENTRY)) is True
    assert log == ["registered"]


def test_unload_stops_the_retry(monkeypatch):
    hass = FakeHass()
    hass.data = {const.DOMAIN: {"E": {}}}
    intervals, _ = listen(monkeypatch, hass)
    assert intervals
    integration._cancel_server_listeners(hass, ENTRY)
    assert intervals == []
