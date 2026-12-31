"""tests_ha/make_fixture.py: what a shared diagnostics file may leave behind in a fixture."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).parent.parent / "tests_ha" / "make_fixture.py"
_spec = importlib.util.spec_from_file_location("make_fixture", _SCRIPT)
make_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_fixture)

REDACTED = "**REDACTED**"


def _device(device_id: str, model: str, **fields) -> dict:
    return {"id": device_id, "attributes": {"model": model, "customName": REDACTED}, **fields}


def _fixture(devices: list[dict], models: list[str], per_model: int = 1) -> list[dict]:
    raw = make_fixture.raw_from_diagnostics({"data": {"devices": devices}}, models, per_model)
    return make_fixture.build_fixture(raw)["devices"]


def test_only_the_chosen_models_with_all_their_parts():
    devices = [
        _device("device-01_1", "lamp"),
        _device("device-02_1", "sensor", relationId="device-02"),
        _device("device-02_2", "sensor", relationId="device-02"),
        _device("device-03_1", "sensor", relationId="device-03"),
        _device("device-04_1", "sensor", relationId="device-04"),
    ]
    result = _fixture(devices, ["sensor"], per_model=2)
    assert [(d["id"], d["relationId"], d["attributes"]["customName"]) for d in result] == [
        ("device-01_1", "device-01", "Device 1"),
        ("device-01_2", "device-01", "Device 1"),
        ("device-02_1", "device-02", "Device 2"),
    ]


@pytest.mark.parametrize("timestamp", [
    "2026-12-31T13:37:35.000Z", "2026-12-31T13:37:35+01:00", "2026-12-31 13:37:35", "2026-12-31"])
def test_timestamps_are_replaced_in_any_iso_format(timestamp):
    result = _fixture([_device("device-01_1", "lamp", lastSeen=timestamp, nested=[{"at": timestamp}])], ["lamp"])
    assert timestamp not in json.dumps(result)


@pytest.mark.parametrize("value", ["00:00", "1.9.15", "P2.0", "ikea-of-sweden", ""])
def test_other_strings_stay(value):
    assert _fixture([_device("device-01_1", "lamp", other=value)], ["lamp"])[0]["other"] == value


def test_rooms_and_sets_stay_apart_and_lose_their_look():
    def lamp(n: int) -> dict:
        return _device(
            f"device-0{n}_1", "lamp",
            room={"id": f"room-0{n}", "name": REDACTED, "icon": "rooms_bed", "color": "ikea_red_no_1"},
            deviceSet=[{"id": f"set-0{n}", "name": REDACTED, "icon": "lighting_chandelier"}])

    result = _fixture([lamp(1), lamp(2)], ["lamp"], per_model=2)
    assert [d["room"]["name"] for d in result] == ["Room 1", "Room 2"]
    assert [d["deviceSet"][0]["name"] for d in result] == ["Set 1", "Set 2"]
    assert "rooms_bed" not in json.dumps(result) and "chandelier" not in json.dumps(result)


def test_links_to_devices_that_are_not_picked_are_left_out():
    devices = [
        _device("device-01_1", "remote", remoteLinks=["device-02_1", "device-03_1"]),
        _device("device-02_1", "lamp"),
        _device("device-03_1", "blind"),
    ]
    remote, lamp = _fixture(devices, ["remote", "lamp"])
    assert remote["remoteLinks"] == [lamp["id"]]


def test_an_unknown_model_names_the_models_in_the_file():
    with pytest.raises(ValueError, match="not in this file: lmap. It has: lamp"):
        _fixture([_device("device-01_1", "lamp")], ["lmap"])
