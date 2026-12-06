"""Block 6 (2026-12-06): runtime data, push entities without polling, the rename hook of Home Assistant 2026.11,
translated errors for refused controls and the DeviceInfo dataclass."""

import asyncio
import importlib
import json
import pathlib
import types

import pytest

import ha_stubs
from helpers import grp, loaded_entry, rule

const = importlib.import_module("ascom_alpaca_safety.const")
integration = importlib.import_module("ascom_alpaca_safety")
entity_mod = importlib.import_module("ascom_alpaca_safety.entity")
PLATFORMS = {
    name: importlib.import_module(f"ascom_alpaca_safety.{name}")
    for name in ("binary_sensor", "sensor", "switch", "button", "number")
}
binary_sensor, sensor, switch, button, number = (
    PLATFORMS[name] for name in ("binary_sensor", "sensor", "switch", "button", "number")
)
COMPONENT = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "ascom_alpaca_safety"
GROUPS = [grp("Rain", [rule("sensor.x", ">", 5)], settle=0, gid="g1")]


def all_entities(coordinator, entry):
    return [
        binary_sensor.SafetyMasterSensor(coordinator, entry),
        binary_sensor.SafetyGroupSensor(coordinator, entry, "g1", "Rain"),
        sensor.SafetyReasonSensor(coordinator, entry),
        switch.ForceUnsafeSwitch(coordinator, entry),
        switch.ManualSafeSwitch(coordinator, entry),
        button.ForceSafeButton(coordinator, entry),
        number.ManualSafeDurationNumber(coordinator, entry),
    ]


# ---- push, not polling ----------------------------------------------------------------------------------------
def test_no_entity_is_polled(make):
    _, coordinator, _ = make(GROUPS, {"sensor.x": "1"})
    for entity in all_entities(coordinator, loaded_entry(coordinator)):
        assert entity.should_poll is False, type(entity).__name__


@pytest.mark.parametrize("name", sorted(PLATFORMS))
def test_platforms_add_their_entities_without_an_update_and_without_a_limit(make, monkeypatch, name):
    hass, coordinator, _ = make(GROUPS, {"sensor.x": "1"})
    if name == "binary_sensor":
        monkeypatch.setattr(binary_sensor, "_remove_stale_group_sensors", lambda *args: None)
    entry = loaded_entry(coordinator, options={"groups": GROUPS})
    calls = []
    asyncio.run(PLATFORMS[name].async_setup_entry(hass, entry, lambda *args: calls.append(args)))
    [(entities,)] = calls  # no update_before_add: the state is there before the entity is added
    assert entities
    assert PLATFORMS[name].PARALLEL_UPDATES == 0


def test_an_entity_follows_the_coordinator_until_it_is_removed(make):
    _, coordinator, _ = make(GROUPS, {"sensor.x": "1"})
    entity = sensor.SafetyReasonSensor(coordinator, loaded_entry(coordinator))
    asyncio.run(entity.async_added_to_hass())
    coordinator.set_force_unsafe(True)
    assert entity.state_writes >= 1

    asyncio.run(entity.async_remove())
    writes = entity.state_writes
    coordinator.set_force_unsafe(False)
    assert entity.state_writes == writes, "a removed entity must not write its state"


# ---- rename in place (Home Assistant 2026.11) -----------------------------------------------------------------
def test_every_entity_class_takes_part_in_the_rename_in_place():
    """An entity that overrides async_added_to_hass is removed and added again on a rename unless the same class
    (or a subclass) implements async_entity_id_changed."""
    for module in PLATFORMS.values():
        for value in vars(module).values():
            if isinstance(value, type) and issubclass(value, ha_stubs.Entity) and value.__module__ == module.__name__:
                assert issubclass(value, entity_mod.SafetyEntity), value.__name__
    assert "async_entity_id_changed" in vars(entity_mod.SafetyEntity)
    assert "async_added_to_hass" in vars(entity_mod.SafetyEntity)


def test_the_rename_hook_calls_the_base_class(make):
    _, coordinator, _ = make(GROUPS, {"sensor.x": "1"})
    entity = switch.ForceUnsafeSwitch(coordinator, loaded_entry(coordinator))
    entity.async_entity_id_changed("switch.old")
    assert entity.renamed_from == "switch.old"


def test_the_rename_hook_works_with_home_assistant_before_2026_11(make, monkeypatch):
    monkeypatch.delattr(ha_stubs.Entity, "async_entity_id_changed")
    _, coordinator, _ = make(GROUPS, {"sensor.x": "1"})
    switch.ForceUnsafeSwitch(coordinator, loaded_entry(coordinator)).async_entity_id_changed("switch.old")


# ---- refused controls say why ---------------------------------------------------------------------------------
def exception_messages():
    return json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))["exceptions"]


def test_manual_safe_while_force_unsafe_is_refused_with_a_reason(make):
    _, coordinator, _ = make(GROUPS, {"sensor.x": "9"})
    coordinator.set_force_unsafe(True)
    entity = switch.ManualSafeSwitch(coordinator, loaded_entry(coordinator))
    with pytest.raises(ha_stubs.ServiceValidationError) as err:
        asyncio.run(entity.async_turn_on())
    assert (err.value.translation_domain, err.value.translation_key) == (const.DOMAIN, "manual_safe_blocked")
    assert "manual_safe_blocked" in exception_messages()
    assert coordinator.manual_safe is False
    assert coordinator.is_safe is False


def test_skip_settle_time_while_force_unsafe_is_refused_with_a_reason(make):
    _, coordinator, _ = make(GROUPS, {"sensor.x": "1"})
    coordinator.set_force_unsafe(True)
    entity = button.ForceSafeButton(coordinator, loaded_entry(coordinator))
    with pytest.raises(ha_stubs.ServiceValidationError) as err:
        asyncio.run(entity.async_press())
    assert err.value.translation_key == "skip_settle_blocked"
    assert "skip_settle_blocked" in exception_messages()
    assert coordinator.is_safe is False


def test_the_controls_still_work_without_force_unsafe(make):
    _, coordinator, _ = make(GROUPS, {"sensor.x": "9"})
    entry = loaded_entry(coordinator)
    asyncio.run(switch.ManualSafeSwitch(coordinator, entry).async_turn_on())
    assert coordinator.manual_safe is True
    asyncio.run(button.ForceSafeButton(coordinator, entry).async_press())


def test_the_translations_have_the_same_exception_messages():
    english = json.loads((COMPONENT / "translations" / "en.json").read_text(encoding="utf-8"))
    assert english["exceptions"] == exception_messages()


# ---- identity of entities and device -------------------------------------------------------------------------
def test_unique_ids_are_unchanged(make):
    """Published unique IDs must never change: users would lose their entities and history."""
    _, coordinator, _ = make(GROUPS, {"sensor.x": "1"})
    ids = [entity.unique_id if hasattr(entity, "unique_id") else entity._attr_unique_id
           for entity in all_entities(coordinator, loaded_entry(coordinator))]
    assert ids == [
        "E_master_safe",
        "E_group_g1",
        f"E_{const.UNIQUE_ID_REASON}",
        f"E_{const.UNIQUE_ID_FORCE_UNSAFE}",
        f"E_{const.UNIQUE_ID_MANUAL_SAFE}",
        f"E_{const.UNIQUE_ID_FORCE_SAFE}",
        f"E_{const.UNIQUE_ID_MANUAL_SAFE_DURATION}",
    ]


def test_all_entities_belong_to_one_device_with_its_details(make):
    _, coordinator, _ = make(GROUPS, {"sensor.x": "1"})
    infos = [entity.device_info for entity in all_entities(coordinator, loaded_entry(coordinator))]
    assert all(info == infos[0] for info in infos)
    assert infos[0].identifiers == {(const.DOMAIN, "E")}
    assert infos[0].sw_version == const.SAFETY_DRIVER_VERSION


# ---- runtime data ----------------------------------------------------------------------------------------------
def test_unload_stops_everything_the_entry_holds(make):
    hass, coordinator, _ = make(GROUPS, {"sensor.x": "1"})
    log = []
    entry = loaded_entry(coordinator)
    entry.runtime_data.server_unregister = lambda: log.append("unregistered")
    entry.runtime_data.server_listeners["retry"] = lambda: log.append("retry cancelled")

    async def unload_platforms(entry_, platforms):
        return True

    hass.config_entries = types.SimpleNamespace(async_unload_platforms=unload_platforms)
    assert asyncio.run(integration.async_unload_entry(hass, entry)) is True
    assert sorted(log) == ["retry cancelled", "unregistered"]
    assert entry.runtime_data.unloaded is True
    assert entry.runtime_data.server_unregister is None
    assert coordinator.is_safe is False, "a stopped monitor reports unsafe"


def test_nothing_reads_hass_data_of_the_domain():
    """The entry's data lives in entry.runtime_data; hass.data only holds the Server's interface."""
    for path in COMPONENT.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "hass.data[DOMAIN]" not in text and "hass.data.get(DOMAIN" not in text, path.name


# ---- names and icons from the translations ---------------------------------------------------------------------
def test_the_entities_take_their_names_from_the_translations(make):
    _, coordinator, _ = make(GROUPS, {"sensor.x": "1"})
    names = [entity.name for entity in all_entities(coordinator, loaded_entry(coordinator))]
    assert names == [
        "Observatory Safety",
        "Group Rain",
        "Reason",
        "Force Unsafe (Maintenance)",
        "Manual Safe (Override)",
        "Skip Settle Time",
        "Manual Safe Duration",
    ]


def test_no_entity_sets_its_name_or_icon_in_the_code():
    for path in COMPONENT.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "_attr_name" not in text and "_attr_icon" not in text, path.name


def test_every_icon_belongs_to_a_translated_entity():
    icons = json.loads((COMPONENT / "icons.json").read_text(encoding="utf-8"))["entity"]
    entities = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))["entity"]
    for platform, keys in icons.items():
        assert set(keys) <= set(entities[platform]), platform
