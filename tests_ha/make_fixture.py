"""Turn a raw hub dump into a pintest fixture.

Input: JSON {"devices": [...], "scenes": [...]} as the hub returns /devices and
/scenes. Output: the same, anonymised with the integration's own anonymiser,
but with names, rooms and set names replaced by neutral placeholders that keep
which devices share a name, a room or a set. The anonymiser alone redacts every
name to the same string, and then the pintest could not see a name moving
between devices.

    python tests_ha/make_fixture.py raw.json > tests_ha/fixtures/<name>.json

A diagnostics file a user shared works too. Name the models to take from it;
nothing else in the file ends up in the fixture:

    python tests_ha/make_fixture.py diagnostics.json --model "TIMMERFLOTTE temp/hmd sensor" --per-model 2

Check the output before committing it: the anonymiser decides what leaves the
house, name_slots() below only decides which redacted names get a placeholder.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

_ANONYMISE = Path(__file__).parent.parent / "custom_components" / "dirigera_platform" / "anonymise.py"
_spec = importlib.util.spec_from_file_location("anonymise", _ANONYMISE)
anonymise = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(anonymise)


def name_slots(item: dict) -> Iterator[tuple[dict, str, str]]:
    """Every place a user-given name sits in a hub device or scene: (container, key, kind).

    The one place that knows where names are. A raw item and its anonymised
    copy have the same shape, so walking both gives the slots in the same order.
    """
    attributes = item.get("attributes")
    if isinstance(attributes, dict) and "customName" in attributes:
        yield attributes, "customName", "Device"
    room = item.get("room")
    if isinstance(room, dict) and "name" in room:
        yield room, "name", "Room"
    for device_set in item.get("deviceSet") or []:
        if "name" in device_set:
            yield device_set, "name", "Set"
    info = item.get("info")
    if isinstance(info, dict) and "name" in info:
        yield info, "name", "Scene"


def build_fixture(raw: dict) -> dict:
    devices, scenes = raw["devices"], raw.get("scenes", [])
    # One call, so one id mapping: a scene's actions keep pointing at the same
    # devices, and a scene id can never equal a device's id.
    anonymised = anonymise.anonymise_devices(devices + scenes)

    placeholders: dict[tuple[str, str], str] = {}
    counters: dict[str, int] = {}
    for raw_item, anon_item in zip(devices + scenes, anonymised, strict=True):
        for (raw_slot, key, kind), (anon_slot, _, _) in zip(
                name_slots(raw_item), name_slots(anon_item), strict=True):
            value = raw_slot[key]
            if not value:
                continue
            if (kind, value) not in placeholders:
                counters[kind] = counters.get(kind, 0) + 1
                placeholders[(kind, value)] = f"{kind} {counters[kind]}"
            anon_slot[key] = placeholders[(kind, value)]
    return {"devices": anonymised[:len(devices)], "scenes": anonymised[len(devices):]}


# --- diagnostics files ------------------------------------------------------

NEUTRAL_TIMESTAMP = "2026-01-01T00:00:00.000Z"
# The icon and colour a user picked say what kind of room or set it is.
NEUTRAL_ROOM_LOOK = {"color": "ikea_green_no_65", "icon": "rooms_sofa"}
NEUTRAL_SET_LOOK = {"icon": "lighting_nightstand_light"}


def _physical_id(device: dict) -> str:
    return device.get("relationId") or device["id"]


def _is_timestamp(value: str) -> bool:
    """A date with or without a time. Not a bare time like otaScheduleStart, nor a version number."""
    if "-" not in value:
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _neutral_timestamps(value: Any) -> Any:
    """A copy of the value with every timestamp in it replaced by the same one."""
    if isinstance(value, dict):
        return {key: _neutral_timestamps(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_neutral_timestamps(item) for item in value]
    if isinstance(value, str) and _is_timestamp(value):
        return NEUTRAL_TIMESTAMP
    return value


def pick_devices(devices: list[dict], models: list[str], per_model: int) -> list[dict]:
    """All parts of the first ``per_model`` physical devices of each model."""
    ids_per_model: dict[str, list[str]] = {}
    for device in devices:
        ids = ids_per_model.setdefault(device.get("attributes", {}).get("model"), [])
        if _physical_id(device) not in ids:
            ids.append(_physical_id(device))

    if missing := [model for model in models if model not in ids_per_model]:
        available = sorted(model for model in ids_per_model if model)
        raise ValueError(f"not in this file: {', '.join(missing)}. It has: {', '.join(available)}")
    wanted = {physical_id for model in models for physical_id in ids_per_model[model][:per_model]}
    return [device for device in devices if _physical_id(device) in wanted]


def raw_from_diagnostics(diagnostics: dict, models: list[str], per_model: int) -> dict:
    """A diagnostics file as input for build_fixture.

    Every name in it is redacted to the same string, so which devices share a
    name is lost. Each physical device gets one name for all its parts, as on
    our own hub (hub_norbert.json); rooms and sets keep their own id and get a
    name from that. Links to devices that are not picked are left out.
    """
    devices = _neutral_timestamps(pick_devices(diagnostics["data"]["devices"], models, per_model))
    picked_ids = {device["id"] for device in devices}
    for device in devices:
        device["attributes"]["customName"] = _physical_id(device)
        if room := device.get("room"):
            room.update(NEUTRAL_ROOM_LOOK, name=room["id"])
        for device_set in device.get("deviceSet") or []:
            device_set.update(NEUTRAL_SET_LOOK, name=device_set["id"])
        device["remoteLinks"] = [link for link in device.get("remoteLinks") or [] if link in picked_ids]
    return {"devices": devices, "scenes": []}


def main() -> None:
    parser = argparse.ArgumentParser(description="Turn a hub dump or a diagnostics file into a pintest fixture.")
    parser.add_argument("file", type=Path, help="raw hub dump, or a diagnostics file with --model")
    parser.add_argument("--model", action="append", help="take this model from a diagnostics file (repeatable)")
    parser.add_argument("--per-model", type=int, default=1, help="physical devices per model (default 1)")
    args = parser.parse_args()

    raw = json.loads(args.file.read_text(encoding="utf-8"))
    is_diagnostics = "data" in raw
    if is_diagnostics != bool(args.model):
        parser.error("--model goes with a diagnostics file, and a diagnostics file needs it")
    if args.per_model < 1:
        parser.error("--per-model must be at least 1")
    if is_diagnostics:
        try:
            raw = raw_from_diagnostics(raw, args.model, args.per_model)
        except ValueError as err:
            parser.error(str(err))
    json.dump(build_fixture(raw), sys.stdout, indent=1, sort_keys=True, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
