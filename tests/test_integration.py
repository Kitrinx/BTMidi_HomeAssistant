"""Integration lifecycle checks against the installed Home Assistant APIs."""

from importlib import import_module
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_asyncio
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID, CONF_NAME, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from custom_components import murobox_midi as integration
from custom_components.murobox_midi.config_flow import (
    MuroBoxMidiConfigFlow,
    MuroBoxMidiOptionsFlow,
)
from custom_components.murobox_midi.const import (
    CONF_ADDRESS,
    CONF_DISCONNECT_MODE,
    CONF_ENTRY_ID,
    CONF_IDLE_DISCONNECT_SECONDS,
    CONF_MIDI,
    DEFAULT_TEST_CHIME,
    DISCONNECT_MODE_DELAYED,
    DOMAIN,
    SERVICE_PLAY_CHIME,
)
from custom_components.murobox_midi.device import MuroBoxRuntime


@pytest_asyncio.fixture
async def hass(tmp_path):
    instance = HomeAssistant(str(tmp_path))
    instance.config_entries = Mock()
    instance.config_entries.async_entries.return_value = []
    instance.config_entries.async_forward_entry_setups = AsyncMock()
    instance.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    instance.config_entries.async_reload = AsyncMock()
    yield instance
    await instance.async_stop()


def make_entry(entry_id="one", *, state=ConfigEntryState.LOADED):
    entry = ConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        data={CONF_ADDRESS: "AA:BB:CC:DD:EE:FF", CONF_NAME: "Music box"},
        options={
            CONF_DISCONNECT_MODE: DISCONNECT_MODE_DELAYED,
            CONF_IDLE_DISCONNECT_SECONDS: 45,
        },
        discovery_keys=MappingProxyType({}),
        minor_version=1,
        source="user",
        state=state,
        subentries_data=None,
        title="Music box",
        unique_id=entry_id,
        version=1,
    )
    entry.runtime_data = MuroBoxRuntime(
        entry_id=entry_id,
        address=entry.data[CONF_ADDRESS],
        name=entry.title,
        client=SimpleNamespace(
            async_play_spec=AsyncMock(), async_disconnect=AsyncMock()
        ),
    )
    return entry


def play_call(hass, **targets):
    return ServiceCall(hass, DOMAIN, SERVICE_PLAY_CHIME, {CONF_MIDI: "C5", **targets})


@pytest.mark.asyncio
@pytest.mark.parametrize("advertised", [True, False])
async def test_setup_uses_runtime_data_and_registers_even_without_advertising(
    hass, caplog, advertised
):
    from homeassistant.components import bluetooth

    entry = make_entry(state=ConfigEntryState.SETUP_IN_PROGRESS)
    old_runtime = entry.runtime_data
    registry = Mock()
    client = Mock()
    with (
        patch.object(dr, "async_get", return_value=registry),
        patch.object(
            bluetooth,
            "async_ble_device_from_address",
            return_value=Mock() if advertised else None,
        ) as lookup,
        patch(
            "custom_components.murobox_midi.device.MuroBoxClient", return_value=client
        ) as factory,
    ):
        assert await integration.async_setup(hass, {})
        assert await integration.async_setup_entry(hass, entry)

    assert entry.runtime_data is not old_runtime
    assert entry.runtime_data.client is client
    assert DOMAIN not in hass.data
    factory.assert_called_once_with(
        hass,
        entry.data[CONF_ADDRESS],
        "Music box",
        disconnect_mode=DISCONNECT_MODE_DELAYED,
        idle_disconnect_seconds=45,
    )
    lookup.assert_called_once_with(hass, entry.data[CONF_ADDRESS], connectable=True)
    registry.async_get_or_create.assert_called_once()
    assert registry.async_get_or_create.call_args.kwargs["config_entry_id"] == "one"
    hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(
        entry, [Platform.BUTTON]
    )
    assert any(record.levelname == "WARNING" for record in caplog.records) is not advertised
    assert len(entry.update_listeners) == 1
    await entry.update_listeners[0](hass, entry)
    hass.config_entries.async_reload.assert_awaited_once_with("one")


@pytest.mark.asyncio
@pytest.mark.parametrize("unload_ok", [True, False])
async def test_unload_disconnects_only_after_platforms_unload(hass, unload_ok):
    entry = make_entry()
    hass.config_entries.async_unload_platforms.return_value = unload_ok
    assert await integration.async_unload_entry(hass, entry) is unload_ok
    if unload_ok:
        entry.runtime_data.client.async_disconnect.assert_awaited_once_with(
            reason="entry unload"
        )
    else:
        entry.runtime_data.client.async_disconnect.assert_not_awaited()


@pytest.mark.asyncio
async def test_service_explicit_entry_takes_precedence_and_implicit_single(hass):
    entry = make_entry()
    hass.config_entries.async_entries.return_value = [entry]
    assert integration._resolve_target_clients(hass, play_call(hass)) == [
        entry.runtime_data.client
    ]
    assert integration._resolve_target_clients(
        hass, play_call(hass, entry_id="one", device_id="unrelated")
    ) == [entry.runtime_data.client]


@pytest.mark.asyncio
@pytest.mark.parametrize("device_ids", ["device-one", ["device-one", "device-one"]])
async def test_service_device_string_and_list_deduplicate(hass, device_ids):
    entry = make_entry()
    hass.config_entries.async_entries.return_value = [entry]
    registry = Mock()
    registry.async_get.return_value = SimpleNamespace(config_entries={"one", "foreign"})
    with patch.object(dr, "async_get", return_value=registry):
        assert integration._resolve_target_clients(
            hass, play_call(hass, **{ATTR_DEVICE_ID: device_ids})
        ) == [entry.runtime_data.client]


@pytest.mark.asyncio
async def test_service_multiple_device_targets(hass):
    entries = [make_entry("one"), make_entry("two")]
    hass.config_entries.async_entries.return_value = entries
    registry = Mock()
    registry.async_get.side_effect = lambda device_id: SimpleNamespace(
        config_entries={device_id}
    )
    with patch.object(dr, "async_get", return_value=registry):
        clients = integration._resolve_target_clients(
            hass, play_call(hass, device_id=["one", "two"])
        )
    assert clients == [entry.runtime_data.client for entry in entries]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entry_ids", "targets", "message"),
    [
        ([], {}, "No Muro Box"),
        (["one"], {CONF_ENTRY_ID: "missing"}, "Unknown config entry"),
        (["one", "two"], {}, "Specify entry_id"),
        (["one"], {ATTR_DEVICE_ID: "missing"}, "not managed"),
    ],
)
async def test_service_target_errors(hass, entry_ids, targets, message):
    hass.config_entries.async_entries.return_value = [make_entry(i) for i in entry_ids]
    registry = Mock()
    registry.async_get.return_value = None
    with patch.object(dr, "async_get", return_value=registry):
        with pytest.raises(HomeAssistantError, match=message):
            integration._resolve_target_clients(hass, play_call(hass, **targets))


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [s for s in ConfigEntryState if s != ConfigEntryState.LOADED])
async def test_service_ignores_entries_that_are_not_loaded(hass, state):
    loaded = make_entry("loaded")
    unavailable = make_entry("unavailable", state=state)
    hass.config_entries.async_entries.return_value = [loaded, unavailable]
    assert integration._resolve_target_clients(hass, play_call(hass)) == [
        loaded.runtime_data.client
    ]
    with pytest.raises(HomeAssistantError, match="Unknown config entry"):
        integration._resolve_target_clients(hass, play_call(hass, entry_id="unavailable"))


@pytest.mark.asyncio
async def test_registered_service_plays_and_setup_is_idempotent(hass):
    entry = make_entry()
    hass.config_entries.async_entries.return_value = [entry]
    assert await integration.async_setup(hass, {})
    handler = hass.services.async_services()[DOMAIN][SERVICE_PLAY_CHIME]
    assert await integration.async_setup(hass, {})
    assert hass.services.async_services()[DOMAIN][SERVICE_PLAY_CHIME] is handler
    await hass.services.async_call(
        DOMAIN, SERVICE_PLAY_CHIME, {CONF_MIDI: "C5", CONF_ENTRY_ID: "one"}, blocking=True
    )
    entry.runtime_data.client.async_play_spec.assert_awaited_once_with("C5")


@pytest.mark.asyncio
async def test_options_flow_uses_framework_config_entry(hass):
    entry = make_entry()
    hass.config_entries.async_get_known_entry.return_value = entry
    flow = MuroBoxMidiOptionsFlow()
    flow.hass = hass
    flow.handler = entry.entry_id
    form = await flow.async_step_init()
    assert form["data_schema"]({}) == dict(entry.options)
    options = {CONF_DISCONNECT_MODE: DISCONNECT_MODE_DELAYED, CONF_IDLE_DISCONNECT_SECONDS: 90}
    assert (await flow.async_step_init(options))["data"] == options
    assert isinstance(MuroBoxMidiConfigFlow.async_get_options_flow(entry), MuroBoxMidiOptionsFlow)


@pytest.mark.asyncio
async def test_button_import_runtime_and_press(hass):
    button = import_module("custom_components.murobox_midi.button")
    entry = make_entry()
    add_entities = Mock()
    await button.async_setup_entry(hass, entry, add_entities)
    entity = add_entities.call_args.args[0][0]
    assert entity.unique_id == "one_test_chime"
    assert entity.device_info["identifiers"] == entry.runtime_data.device_identifiers
    assert entity.device_info["name"] == "Music box"
    await entity.async_press()
    entry.runtime_data.client.async_play_spec.assert_awaited_once_with(DEFAULT_TEST_CHIME)
