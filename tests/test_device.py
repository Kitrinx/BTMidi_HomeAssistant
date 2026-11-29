"""Playback regressions with real HA imports and mocked BLE transport."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.murobox_midi import device
from custom_components.murobox_midi.midi_spec import TimedMidiMessage

MESSAGES = [TimedMidiMessage(bytes.fromhex("90 48 64")), TimedMidiMessage(bytes.fromhex("80 48 00"))]


@pytest.fixture
def player():
    hass = SimpleNamespace(
        async_create_background_task=lambda coro, name: asyncio.create_task(coro, name=name)
    )
    return device.MuroBoxClient(hass, "AA:BB:CC:DD:EE:FF", "Music box", disconnect_mode="never")


def ble_client():
    client = Mock(is_connected=True)
    client.write_gatt_char = AsyncMock()
    client.disconnect = AsyncMock()
    return client


async def test_first_write_failure_reconnects_once(player):
    stale, fresh = ble_client(), ble_client()
    stale.write_gatt_char.side_effect = OSError("stale connection")
    player._async_ensure_connected = AsyncMock(side_effect=[stale, fresh])
    player.async_disconnect = AsyncMock()

    await player.async_play_messages(MESSAGES)

    assert player._async_ensure_connected.await_count == 2
    assert [call.args[1][2:] for call in fresh.write_gatt_char.await_args_list[:2]] == [m.data for m in MESSAGES]
    assert player.async_disconnect.await_count == 1


async def test_mid_sequence_failure_attempts_cleanup_without_replay(player):
    client = ble_client()
    client.write_gatt_char.side_effect = [None, OSError("lost write")] + [None] * 16
    player._async_ensure_connected = AsyncMock(return_value=client)
    player.async_disconnect = AsyncMock()

    with pytest.raises(HomeAssistantError):
        await player.async_play_messages(MESSAGES)

    assert player._async_ensure_connected.await_count == 1
    assert client.write_gatt_char.await_count == 18
    player.async_disconnect.assert_awaited_once()


async def test_cancelled_playback_cleans_up_and_disconnects(player):
    client = ble_client()
    wrote = asyncio.Event()

    async def write(*args, **kwargs):
        wrote.set()

    client.write_gatt_char.side_effect = write
    player._async_ensure_connected = AsyncMock(return_value=client)
    player.async_disconnect = AsyncMock()
    task = asyncio.create_task(player.async_play_messages([TimedMidiMessage(MESSAGES[0].data, 60000)]))
    await wrote.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert client.write_gatt_char.await_count == 17
    player.async_disconnect.assert_awaited_once()


@pytest.fixture
def connector(monkeypatch):
    lookup = Mock(return_value=SimpleNamespace(address="AA:BB:CC:DD:EE:FF"))
    establish = AsyncMock(return_value=ble_client())
    monkeypatch.setattr(device.bluetooth, "async_ble_device_from_address", lookup)
    monkeypatch.setattr(device.bluetooth, "async_last_service_info", Mock(return_value=None))
    monkeypatch.setattr(device, "establish_connection", establish)
    return lookup, establish


async def test_connection_uses_retry_connector_and_fresh_lookup(player, connector):
    lookup, establish = connector
    first = await player._async_ensure_connected()
    establish.assert_awaited_once_with(
        device.BleakClientWithServiceCache, lookup.return_value, player.name,
        disconnected_callback=player._disconnected, max_attempts=3,
    )
    assert await player._async_ensure_connected() is first
    assert lookup.call_count == 1
    await player.async_disconnect()
    lookup.return_value = SimpleNamespace(address=player.address, name="rediscovered")
    await player._async_ensure_connected()
    assert lookup.call_count == 2
    assert establish.await_args.args[1] is lookup.return_value


async def test_missing_device_warns_and_does_not_connect(player, connector, caplog):
    lookup, establish = connector
    lookup.return_value = None
    with pytest.raises(HomeAssistantError, match="not available"):
        await player.async_play_messages(MESSAGES)
    assert "not available from Home Assistant Bluetooth" in caplog.text
    establish.assert_not_awaited()


async def test_connect_failure_warns_and_preserves_cause(player, connector, caplog):
    _, establish = connector
    failure = OSError("adapter offline")
    establish.side_effect = failure
    with pytest.raises(HomeAssistantError, match="Unable to connect") as raised:
        await player.async_play_messages(MESSAGES)
    assert raised.value.__cause__ is failure
    assert "connection failed after retry connector attempts" in caplog.text
    assert player._client is None


async def test_disconnect_callback_does_not_clear_replacement(player, connector):
    _, establish = connector
    old = await player._async_ensure_connected()
    player._disconnected(old)
    assert player._client is None
    fresh = establish.return_value = ble_client()
    await player._async_ensure_connected()
    player._disconnected(old)
    assert player._client is fresh


async def test_second_first_write_failure_stops_retrying(player, connector):
    _, establish = connector
    first, second = ble_client(), ble_client()
    first.write_gatt_char.side_effect = OSError("first link failed")
    second.write_gatt_char.side_effect = OSError("second link failed")
    establish.side_effect = [first, second]
    with pytest.raises(HomeAssistantError) as raised:
        await player.async_play_messages(MESSAGES)
    assert str(raised.value.__cause__) == "second link failed"
    assert establish.await_count == 2
    first.disconnect.assert_awaited_once()
    second.disconnect.assert_awaited_once()
    assert player._client is None


async def test_reconnect_failure_surfaces_without_third_attempt(player, connector):
    _, establish = connector
    first = ble_client()
    first.write_gatt_char.side_effect = OSError("stale")
    establish.side_effect = [first, OSError("not advertising")]
    with pytest.raises(HomeAssistantError, match="Unable to connect"):
        await player.async_play_messages(MESSAGES)
    assert establish.await_count == 2
    first.disconnect.assert_awaited_once()


@pytest.mark.parametrize("mode", ["immediate", "delayed", "never"])
async def test_success_preserves_disconnect_modes(player, connector, mode):
    _, establish = connector
    client = establish.return_value
    player.disconnect_mode = mode
    await player.async_play_messages(MESSAGES)
    packets = [call.args[1][2:] for call in client.write_gatt_char.await_args_list]
    assert packets == [m.data for m in MESSAGES] + list(device._cleanup_messages())
    assert client.disconnect.await_count == (mode == "immediate")
    assert (player._idle_disconnect_task is not None) == (mode == "delayed")
    timer = player._idle_disconnect_task
    await player.async_disconnect()
    if timer:
        await asyncio.gather(timer, return_exceptions=True)


async def test_cleanup_failure_forces_disconnect_even_in_never_mode(player, connector, caplog):
    _, establish = connector
    client = establish.return_value
    client.write_gatt_char.side_effect = [None, None, OSError("cleanup lost")]
    await player.async_play_messages(MESSAGES)
    client.disconnect.assert_awaited_once()
    assert "note cleanup failed" in caplog.text
    assert player._idle_disconnect_task is None


async def test_cancellation_during_cleanup_still_disconnects(player, connector):
    _, establish = connector
    client = establish.return_value
    cleaning = asyncio.Event()

    async def write(characteristic, packet, **kwargs):
        if packet[2] == 0xB0:
            cleaning.set()
            await asyncio.Future()

    client.write_gatt_char.side_effect = write
    task = asyncio.create_task(player.async_play_messages(MESSAGES))
    await cleaning.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    client.disconnect.assert_awaited_once()
    assert player._client is None


async def test_disconnect_failure_does_not_mask_original_write_error(player, connector, caplog):
    _, establish = connector
    client = establish.return_value
    client.write_gatt_char.side_effect = [None, OSError("write error"), OSError("cleanup error")]
    client.disconnect.side_effect = OSError("disconnect error")
    with pytest.raises(HomeAssistantError) as raised:
        await player.async_play_messages(MESSAGES)
    assert str(raised.value.__cause__) == "write error"
    assert "disconnect failed" in caplog.text
    assert player._client is None


async def test_new_playback_replaces_idle_timer(player, connector, caplog):
    caplog.set_level("DEBUG", logger=device.__name__)
    player.disconnect_mode = "delayed"
    player.idle_disconnect_seconds = 30
    await player.async_play_messages(MESSAGES)
    first_timer = player._idle_disconnect_task
    await player.async_play_messages(MESSAGES)
    second_timer = player._idle_disconnect_task
    await asyncio.gather(first_timer, return_exceptions=True)
    assert first_timer.cancelled()
    assert second_timer is not first_timer
    assert "starting idle disconnect timer (30s)" in caplog.text
    assert "cancelling idle disconnect timer" in caplog.text
    assert connector[1].await_count == 1
    await player.async_disconnect()
    await asyncio.gather(second_timer, return_exceptions=True)


async def test_idle_timeout_disconnects_without_cancelling_itself(player, connector):
    await player._async_ensure_connected()
    player.idle_disconnect_seconds = 0
    player._schedule_idle_disconnect()
    timer = player._idle_disconnect_task
    await timer
    connector[1].return_value.disconnect.assert_awaited_once()
    assert not timer.cancelled()
    assert player._idle_disconnect_task is None
    assert player._client is None


async def test_remote_disconnect_cancels_idle_timer(player, connector):
    client = await player._async_ensure_connected()
    player._schedule_idle_disconnect()
    timer = player._idle_disconnect_task
    player._disconnected(client)
    await asyncio.gather(timer, return_exceptions=True)
    assert player._idle_disconnect_task is None
    assert player._client is None


async def test_connection_logs_advertisement_source_and_rssi(player, connector, monkeypatch, caplog):
    caplog.set_level("DEBUG", logger=device.__name__)
    monkeypatch.setattr(device.bluetooth, "async_last_service_info", Mock(return_value=SimpleNamespace(source="proxy-a", rssi=-65)))
    monkeypatch.setattr(device.bluetooth, "async_scanner_by_source", Mock(return_value=SimpleNamespace(name="hallway")))
    await player.async_play_messages(MESSAGES)
    assert "source=proxy-a scanner=hallway RSSI=-65" in caplog.text
    assert "Bluetooth connected" in caplog.text
    assert "BLE MIDI write completed" in caplog.text
