"""
Issue #65: remotePressEvent raised TypeError on buttons that also have a scene.

controller_trigger_last_time_map is shared by two paths. parse_scene_update
stores the hub's lastTriggered, parsed tz-aware. parse_remote_press_event
stored a naive datetime.now(). When one physical press produced both events
for the same key, the second one subtracted naive from aware. A press after a
scene raised and was dropped; a scene after a press caught the error, skipped
the debounce and fired a second event for the same press.

The listener is loaded standalone with the stubs from test_reconnect_resync.
"""
import datetime
import json
import time
from types import SimpleNamespace

import pytest

import test_reconnect_resync as t

hel = t.hel
L = hel.hub_event_listener


@pytest.fixture
def listener():
    fired = []
    bus = SimpleNamespace(async_fire=lambda event_type, event_data: fired.append(event_data["type"]))
    entity = SimpleNamespace(registry_entry=SimpleNamespace(device_id="dev1", entity_id="sensor.bilresa"))
    saved = L.device_registry
    L.device_registry = {"hk": {"abc_1": hel.registry_entry(entity)}}
    hel.controller_trigger_last_time_map.clear()
    hel.remotes_with_press_events.clear()
    me = object.__new__(L)
    me._hub_key = "hk"
    me._request_to_stop = False
    # The hand-off to the event loop, run inline.
    me._loop = SimpleNamespace(call_soon_threadsafe=lambda f, *args: f(*args))
    me._hass = SimpleNamespace(bus=bus)
    me._apply_scene_actions = lambda msg: None
    yield me, fired
    L.device_registry = saved
    hel.controller_trigger_last_time_map.clear()
    hel.remotes_with_press_events.clear()


def _scene():
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    return json.dumps({"type": "sceneUpdated", "data": {"lastTriggered": ts, "triggers": [
        {"type": "controller", "trigger": {"controllerType": "shortcutController",
                                           "clickPattern": "singlePress", "deviceId": "abc_2"}}]}})


def _press():
    return json.dumps({"type": "remotePressEvent", "data": {"id": "abc_2", "clickPattern": "singlePress"}})


def _run(me, seq):
    for kind in seq:
        if kind == "wait":
            time.sleep(1.1)
        else:
            L.on_message(me, None, _scene() if kind == "scene" else _press())


@pytest.mark.parametrize("seq", [["scene", "press"], ["press", "scene"]])
def test_one_press_with_scene_fires_once_without_error(listener, seq, caplog):
    me, fired = listener
    _run(me, seq)
    assert fired == ["button2_single_click"]
    assert "offset-naive" not in caplog.text


def test_press_without_scene_still_fires_every_press(listener, caplog):
    me, fired = listener
    _run(me, ["press", "wait", "press"])
    assert fired == ["button2_single_click", "button2_single_click"]
    assert "offset-naive" not in caplog.text


def test_map_only_holds_aware_datetimes(listener):
    me, _ = listener
    _run(me, ["press"])
    assert hel.controller_trigger_last_time_map
    assert all(v.tzinfo is not None for v in hel.controller_trigger_last_time_map.values())


# Second part of #65: the hub sends two sceneUpdated per press. The first one
# still carries the previous lastTriggered, the per-trigger triggeredAt is
# already current in both. Messages below follow the capture in the issue.
PRESSED = "abc_1"
OTHER = "xyz_1"


@pytest.fixture
def two_remotes(listener):
    me, fired = listener
    other = SimpleNamespace(registry_entry=SimpleNamespace(device_id="dev2", entity_id="sensor.other"))
    L.device_registry["hk"]["xyz_1"] = hel.registry_entry(other)
    bus = SimpleNamespace(async_fire=lambda event_type, event_data: fired.append(
        (event_data["device_id"], event_data["type"])))
    me._hass = SimpleNamespace(bus=bus)
    return me, fired


def _ts(dt):
    return dt.isoformat().replace("+00:00", "Z")


def _scene_msg(msg_time, last_triggered, pressed_at, other_at):
    def trig(dev, at):
        return {"type": "controller", "triggeredAt": _ts(at),
                "trigger": {"controllerType": "shortcutController", "clickPattern": "singlePress",
                            "buttonIndex": 0, "deviceId": dev}}
    return json.dumps({"type": "sceneUpdated", "time": _ts(msg_time), "data": {
        "lastTriggered": _ts(last_triggered),
        "triggers": [{"type": "app"}, trig(PRESSED, pressed_at), trig(OTHER, other_at)]}})


def _press_once(me, t0, previous, include_press=True):
    ms = datetime.timedelta(milliseconds=1)
    other_at = t0 - datetime.timedelta(days=3)
    if include_press:
        L.on_message(me, None, json.dumps({"type": "remotePressEvent", "time": _ts(t0),
                                           "data": {"id": PRESSED, "clickPattern": "singlePress"}}))
    L.on_message(me, None, _scene_msg(t0 + 85 * ms, previous, t0 + 54 * ms, other_at))
    L.on_message(me, None, _scene_msg(t0 + 496 * ms, t0 + 79 * ms, t0 + 54 * ms, other_at))


def test_two_scene_updates_fire_once_for_the_pressed_remote_only(two_remotes):
    me, fired = two_remotes
    t0 = datetime.datetime.now(datetime.timezone.utc)
    _press_once(me, t0, t0 - datetime.timedelta(minutes=4), include_press=False)
    assert fired == [("dev1", "button1_single_click")]


def test_press_event_plus_two_scene_updates_fire_once(two_remotes):
    me, fired = two_remotes
    t0 = datetime.datetime.now(datetime.timezone.utc)
    _press_once(me, t0, t0 - datetime.timedelta(minutes=4))
    assert fired == [("dev1", "button1_single_click")]


def test_next_press_after_a_second_fires_again(two_remotes):
    me, fired = two_remotes
    t0 = datetime.datetime.now(datetime.timezone.utc)
    _press_once(me, t0, t0 - datetime.timedelta(minutes=4), include_press=False)
    t1 = t0 + datetime.timedelta(seconds=3)
    _press_once(me, t1, t0 + datetime.timedelta(milliseconds=79), include_press=False)
    assert fired == [("dev1", "button1_single_click"), ("dev1", "button1_single_click")]


def test_scene_actions_applied_once_the_scene_ran(two_remotes):
    # The first sceneUpdated still carries the previous lastTriggered, the
    # second one is current: only the second describes what just ran. It is
    # also the debounced one, so actions must not depend on the press firing.
    me, fired = two_remotes
    applied = []
    me._apply_scene_actions = lambda msg: applied.append(json.loads(msg) if isinstance(msg, str) else msg)
    t0 = datetime.datetime.now(datetime.timezone.utc)
    _press_once(me, t0, t0 - datetime.timedelta(minutes=4), include_press=False)
    assert len(applied) == 1
    assert applied[0]["data"]["lastTriggered"] == _ts(t0 + datetime.timedelta(milliseconds=79))


def test_scene_actions_not_applied_when_the_scene_was_only_edited(two_remotes):
    me, fired = two_remotes
    applied = []
    me._apply_scene_actions = lambda msg: applied.append(msg)
    t0 = datetime.datetime.now(datetime.timezone.utc)
    L.on_message(me, None, json.dumps({"type": "sceneUpdated", "time": _ts(t0), "data": {
        "lastTriggered": _ts(t0 - datetime.timedelta(hours=2)), "triggers": [{"type": "app"}]}}))
    assert applied == []


# #79: a scene that never ran has no lastTriggered. Creating or editing it
# sends a sceneUpdated, and its actions were applied as state: HA showed its
# lights on while they were off, until the safety net turned them back. When
# the message does not show that the scene ran for it, nothing is applied.
ABSENT = "absent"


def _scene_actions_applied(me, last_triggered, with_time):
    """Send one sceneUpdated with actions; return what was applied.

    last_triggered is ABSENT, None, or an offset from the message time."""
    applied = []
    me._apply_scene_actions = lambda msg: applied.append(msg)
    t0 = datetime.datetime.now(datetime.timezone.utc)
    data = {"triggers": [{"type": "app"}],
            "actions": [{"type": "device", "deviceId": "abc_1", "attributes": {"isOn": True}}]}
    if last_triggered is None:
        data["lastTriggered"] = None
    elif last_triggered != ABSENT:
        data["lastTriggered"] = _ts(t0 + last_triggered)
    msg = {"type": "sceneUpdated", "data": data}
    if with_time:
        msg["time"] = _ts(t0)
    L.on_message(me, None, json.dumps(msg))
    return applied


@pytest.mark.parametrize("last_triggered, with_time", [
    (ABSENT, True),
    (None, True),
    (datetime.timedelta(0), False),
], ids=["never-ran", "lastTriggered-null", "message-without-time"])
def test_scene_actions_not_applied_without_proof_the_scene_ran(two_remotes, last_triggered, with_time):
    me, fired = two_remotes
    assert _scene_actions_applied(me, last_triggered, with_time) == []


def test_scene_actions_applied_when_the_hub_clock_runs_slightly_ahead(two_remotes):
    # lastTriggered a little after the message time is clock skew, not an old run.
    me, fired = two_remotes
    assert len(_scene_actions_applied(me, datetime.timedelta(milliseconds=200), True)) == 1


def test_map_never_moves_back_in_time(two_remotes):
    me, fired = two_remotes
    t0 = datetime.datetime.now(datetime.timezone.utc)
    _press_once(me, t0, t0 - datetime.timedelta(minutes=4))
    stored = hel.controller_trigger_last_time_map["dev1_button1_single_click"]
    assert stored >= t0


@pytest.mark.parametrize("triggered_at", ["absent", None])
def test_scene_without_any_trigger_time_still_fires(two_remotes, triggered_at):
    me, fired = two_remotes
    trig = {"type": "controller", "trigger": {"controllerType": "shortcutController",
                                              "clickPattern": "singlePress", "deviceId": PRESSED}}
    if triggered_at != "absent":
        trig["triggeredAt"] = triggered_at
    L.on_message(me, None, json.dumps({"type": "sceneUpdated", "data": {"triggers": [trig]}}))
    assert fired == [("dev1", "button1_single_click")]


# Third part of #65, from a full press matrix on two BILRESA remotes sharing
# scenes. (1) The hub leaves triggeredAt out for a button or pattern never
# used; falling back to the scene-level lastTriggered made such a trigger fire
# for a remote nobody pressed. (2) For a long press the scene fires when the
# hold is recognised and remotePressEvent comes on release, seconds later, so
# no time window can merge the two.

def _trig(dev, pattern, at=None):
    t = {"type": "controller", "trigger": {"controllerType": "shortcutController",
                                           "clickPattern": pattern, "buttonIndex": 0, "deviceId": dev}}
    if at is not None:
        t["triggeredAt"] = _ts(at)
    return t


def _scene_with(msg_time, last_triggered, *triggers):
    return json.dumps({"type": "sceneUpdated", "time": _ts(msg_time), "data": {
        "lastTriggered": _ts(last_triggered), "triggers": [{"type": "app"}, *triggers]}})


def _press_msg(at, dev, pattern):
    return json.dumps({"type": "remotePressEvent", "time": _ts(at),
                       "data": {"id": dev, "clickPattern": pattern}})


def test_trigger_never_used_does_not_fire(two_remotes):
    # Row 5: A single pressed; B's double has no triggeredAt yet. The second
    # sceneUpdated has a current lastTriggered.
    me, fired = two_remotes
    ms = datetime.timedelta(milliseconds=1)
    t0 = datetime.datetime.now(datetime.timezone.utc)
    L.on_message(me, None, _scene_with(t0 + 348 * ms, t0 + 62 * ms,
                                       _trig(OTHER, "doublePress"), _trig(PRESSED, "singlePress", t0 + 42 * ms)))
    assert fired == [("dev1", "button1_single_click")]


def test_unused_pattern_of_the_pressed_remote_does_not_fire(two_remotes):
    # Row 13: B single pressed, B's own never-used double came along.
    me, fired = two_remotes
    ms = datetime.timedelta(milliseconds=1)
    t0 = datetime.datetime.now(datetime.timezone.utc)
    L.on_message(me, None, _scene_with(t0 + 300 * ms, t0 + 60 * ms,
                                       _trig(PRESSED, "singlePress", t0 + 40 * ms), _trig(PRESSED, "doublePress")))
    assert fired == [("dev1", "button1_single_click")]


def test_long_hold_fires_once_for_a_remote_that_sends_press_events(two_remotes):
    # Row 4: scene at hold recognition, remotePressEvent 5.4 s later on release.
    me, fired = two_remotes
    t0 = datetime.datetime.now(datetime.timezone.utc)
    L.on_message(me, None, _press_msg(t0 - datetime.timedelta(minutes=1), PRESSED, "singlePress"))
    fired.clear()
    L.on_message(me, None, _scene_with(t0 + datetime.timedelta(milliseconds=80), t0,
                                       _trig(PRESSED, "longPress", t0)))
    L.on_message(me, None, _press_msg(t0 + datetime.timedelta(seconds=5.4), PRESSED, "longPress"))
    assert fired == [("dev1", "button1_long_press")]


def test_scene_path_stays_for_a_remote_without_press_events(two_remotes):
    me, fired = two_remotes
    t0 = datetime.datetime.now(datetime.timezone.utc)
    L.on_message(me, None, _press_msg(t0 - datetime.timedelta(minutes=1), PRESSED, "singlePress"))
    fired.clear()
    L.on_message(me, None, _scene_with(t0 + datetime.timedelta(milliseconds=80), t0,
                                       _trig(PRESSED, "singlePress", t0), _trig(OTHER, "singlePress", t0)))
    assert fired == [("dev2", "button1_single_click")]
