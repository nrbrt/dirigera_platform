"""Stopping Home Assistant stops the hub event listener.

Home Assistant does not unload config entries when it stops, and the listener's
WebSocket loop only returns on a ping timeout or a hub close. As a non-daemon
thread without a stop hook it held up the interpreter's exit: 15 s on every
restart in a real install. Setup therefore stops the listener on
EVENT_HOMEASSISTANT_STOP, and stop() waits for the thread only a limited time.

1. The stop event stops the listener.
2. Unloading the entry afterwards (it does not happen at a real shutdown, but
   a test or a late reload can do it) stops it again without an error.
3. After a plain unload the stop event no longer reaches the listener.
4. stop() returns when the thread hangs in a connect the hub never answers, and
   the thread is a daemon, so it does not hold up the exit either.
"""
from __future__ import annotations

import logging
import threading

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from pytest_homeassistant_custom_component.common import MockConfigEntry
from test_pins import ENTRY_DATA, HUB_IP

from conftest import FIXTURES, HubEventListener
from custom_components.dirigera_platform.const import DOMAIN

FIXTURE = sorted(FIXTURES.glob("*.json"))[0].stem


@pytest.fixture
async def setup(hass, fake_hub, captured_listener, monkeypatch):
    fake_hub(FIXTURE)
    stops = []

    entry = MockConfigEntry(domain=DOMAIN, title="stop", data=dict(ENTRY_DATA), unique_id=HUB_IP)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(captured_listener) == 1
    listener = captured_listener[0]
    listener_cls = type(listener)

    real_stop = listener_cls.stop  # captured_listener's stop, which skips the join

    def counting_stop(self):
        stops.append(self)
        real_stop(self)

    monkeypatch.setattr(listener_cls, "stop", counting_stop)
    return entry, listener, stops


async def test_the_stop_event_stops_the_listener(hass, setup):
    _entry, listener, stops = setup
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert stops == [listener]
    assert listener._request_to_stop


async def test_unload_after_the_stop_event_is_clean(hass, setup, caplog):
    entry, listener, stops = setup
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    with caplog.at_level(logging.WARNING):
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert stops == [listener, listener]
    assert "Unable to remove unknown" not in caplog.text


async def test_after_unload_the_stop_event_does_not_reach_the_listener(hass, setup):
    entry, listener, stops = setup
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert stops == [listener]
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert stops == [listener]


async def test_stop_does_not_wait_for_a_hanging_thread(hass, monkeypatch, caplog):
    connecting = threading.Event()
    release = threading.Event()

    def hanging_connect(self):
        connecting.set()
        release.wait()

    monkeypatch.setattr(HubEventListener, "create_listener", hanging_connect)
    monkeypatch.setattr(HubEventListener, "STOP_JOIN_TIMEOUT", 0.1)
    listener = HubEventListener(None, hass)
    assert listener.daemon
    listener.start()
    stopper = threading.Thread(target=listener.stop, daemon=True)
    try:
        assert await hass.async_add_executor_job(connecting.wait, 5)
        stopper.start()
        await hass.async_add_executor_job(stopper.join, 5)
        assert not stopper.is_alive()
        assert listener.is_alive()
        assert "still running" in caplog.text
    finally:
        release.set()
        await hass.async_add_executor_job(listener.join, 5)
    assert not listener.is_alive()
