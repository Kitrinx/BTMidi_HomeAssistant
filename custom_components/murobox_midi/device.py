"""BLE client wrapper for sending MIDI messages to a Muro Box device."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import time

from bleak import BleakClient
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .ble_midi import encode_ble_midi_packet
from .const import (
    BLE_MIDI_CHARACTERISTIC_UUID,
    DEFAULT_DISCONNECT_MODE,
    DEFAULT_IDLE_DISCONNECT_SECONDS,
    DISCONNECT_MODE_DELAYED,
    DISCONNECT_MODE_IMMEDIATE,
    DOMAIN,
    VALID_DISCONNECT_MODES,
)
from .midi_spec import TimedMidiMessage, parse_midi_spec

_LOGGER = logging.getLogger(__name__)


class MuroBoxClient:
    """Thin async BLE MIDI client for one Muro Box device."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        name: str,
        disconnect_mode: str = DEFAULT_DISCONNECT_MODE,
        idle_disconnect_seconds: int = DEFAULT_IDLE_DISCONNECT_SECONDS,
    ) -> None:
        self.hass = hass
        self.address = address
        self.name = name
        self.disconnect_mode = (
            disconnect_mode
            if disconnect_mode in VALID_DISCONNECT_MODES
            else DEFAULT_DISCONNECT_MODE
        )
        self.idle_disconnect_seconds = max(1, int(idle_disconnect_seconds))
        self._client: BleakClient | None = None
        self._idle_disconnect_task: asyncio.Task[None] | None = None
        self._connect_lock = asyncio.Lock()
        self._play_lock = asyncio.Lock()

    async def async_play_spec(self, spec: str) -> None:
        """Parse and send an automation-friendly MIDI string."""
        await self.async_play_messages(parse_midi_spec(spec))

    async def async_play_messages(self, messages: list[TimedMidiMessage]) -> None:
        """Send timed messages, reconnecting once if the first write fails."""
        async with self._play_lock:
            self._cancel_idle_disconnect_timer()
            for attempt in range(2):
                client = None
                completed = False
                sent_message = False
                try:
                    client = await self._async_ensure_connected()
                    for timed_message in messages:
                        if timed_message.data:
                            try:
                                await self._async_write_message(client, timed_message.data)
                            except Exception as err:
                                # Replaying after a successful write could duplicate notes.
                                if not sent_message and attempt == 0:
                                    _LOGGER.debug(
                                        "%s (%s): first write failed; reconnecting once: %s",
                                        self.name, self.address, err, exc_info=True,
                                    )
                                    break
                                _LOGGER.warning(
                                    "%s (%s): MIDI write failed (replay=%s): %s",
                                    self.name, self.address, bool(attempt), err,
                                )
                                raise HomeAssistantError(
                                    f"Unable to send BLE MIDI data to {self.name}"
                                ) from err
                            sent_message = True

                        if timed_message.delay_after_ms:
                            await asyncio.sleep(timed_message.delay_after_ms / 1000)
                    else:
                        completed = True
                finally:
                    cleanup_ok = False
                    try:
                        if client is not None:
                            await self._async_send_cleanup(client)
                        cleanup_ok = True
                    except Exception:
                        _LOGGER.warning(
                            "%s (%s): note cleanup failed; disconnecting to stop playback",
                            self.name, self.address, exc_info=True,
                        )
                    finally:
                        if completed and cleanup_ok:
                            await self._async_apply_disconnect_policy()
                        else:
                            await self.async_disconnect(reason="playback interrupted or cleanup failed")
                if completed:
                    return

    async def async_disconnect(self, *, reason: str = "requested") -> None:
        """Tear down the BLE connection if one is open."""
        self._cancel_idle_disconnect_timer()
        async with self._connect_lock:
            if self._client is None:
                return

            client, self._client = self._client, None
            _LOGGER.debug(
                "%s (%s): integration disconnect requested: %s",
                self.name, self.address, reason,
            )
            try:
                await client.disconnect()
            except Exception:
                _LOGGER.warning(
                    "%s (%s): disconnect failed (%s)",
                    self.name, self.address, reason, exc_info=True,
                )
            else:
                _LOGGER.debug("%s (%s): disconnect completed", self.name, self.address)

    def _disconnected(self, client: BleakClient) -> None:
        """Discard a dropped connection without clearing a newer one."""
        if self._client is client:
            self._client = None
            self._cancel_idle_disconnect_timer()
            _LOGGER.debug(
                "%s (%s): unexpected BLE disconnect; backend supplied no reason",
                self.name, self.address,
            )
        else:
            _LOGGER.debug(
                "%s (%s): disconnect callback for an inactive connection",
                self.name, self.address,
            )

    async def _async_ensure_connected(self) -> BleakClient:
        """Connect to the Muro Box when required."""
        async with self._connect_lock:
            if self._client is not None and self._client.is_connected:
                return self._client

            self._client = None
            ble_device = bluetooth.async_ble_device_from_address(
                self.hass,
                self.address,
                True,
            )
            if ble_device is None:
                _LOGGER.warning(
                    "%s (%s): device is not available from Home Assistant Bluetooth",
                    self.name, self.address,
                )
                raise HomeAssistantError(
                    f"{self.name} is not available from Home Assistant Bluetooth right now"
                )

            info = bluetooth.async_last_service_info(self.hass, self.address, True)
            source = info.source if info else None
            scanner = bluetooth.async_scanner_by_source(self.hass, source) if source else None
            _LOGGER.debug(
                "%s (%s): connecting with retry connector (max_attempts=3); "
                "last advertisement source=%s scanner=%s RSSI=%s",
                self.name, self.address, source,
                getattr(scanner, "name", None), info.rssi if info else None,
            )
            try:
                client = await establish_connection(
                    BleakClientWithServiceCache,
                    ble_device,
                    self.name,
                    disconnected_callback=self._disconnected,
                    max_attempts=3,
                )
                if not client.is_connected:
                    raise HomeAssistantError("Device disconnected while establishing connection")
            except Exception as err:
                _LOGGER.warning(
                    "%s (%s): Bluetooth connection failed after retry connector attempts: %s",
                    self.name, self.address, err, exc_info=True,
                )
                raise HomeAssistantError(
                    f"Unable to connect to {self.name} over Bluetooth"
                ) from err

            self._client = client
            _LOGGER.debug("%s (%s): Bluetooth connected", self.name, self.address)
            return client

    async def _async_write_message(self, client: BleakClient, message: bytes) -> None:
        """Encode and send a single raw MIDI message."""
        packet = encode_ble_midi_packet(
            message,
            int(time.monotonic() * 1000),
        )
        _LOGGER.debug(
            "%s (%s): writing BLE MIDI packet %s", self.name, self.address, packet.hex(" "),
        )
        await client.write_gatt_char(
            BLE_MIDI_CHARACTERISTIC_UUID,
            packet,
            response=False,
        )
        _LOGGER.debug("%s (%s): BLE MIDI write completed", self.name, self.address)

    async def _async_send_cleanup(self, client: BleakClient) -> None:
        """Send a best-effort stop sequence after playback."""
        for cleanup_message in _cleanup_messages():
            await self._async_write_message(client, cleanup_message)

    async def _async_apply_disconnect_policy(self) -> None:
        """Apply the configured post-playback disconnect behavior."""
        if self.disconnect_mode == DISCONNECT_MODE_IMMEDIATE:
            await self.async_disconnect(reason="immediate disconnect policy")
            return

        if self.disconnect_mode == DISCONNECT_MODE_DELAYED:
            self._schedule_idle_disconnect()

    def _schedule_idle_disconnect(self) -> None:
        """Start or reset the delayed idle-disconnect timer."""
        self._cancel_idle_disconnect_timer()
        if self._client is None or not self._client.is_connected:
            return
        _LOGGER.debug(
            "%s (%s): starting idle disconnect timer (%ss)",
            self.name, self.address, self.idle_disconnect_seconds,
        )
        self._idle_disconnect_task = self.hass.async_create_background_task(
            self._async_delayed_disconnect(), f"{DOMAIN} idle disconnect",
        )

    async def _async_delayed_disconnect(self) -> None:
        """Disconnect after the configured idle timeout."""
        try:
            await asyncio.sleep(self.idle_disconnect_seconds)
            async with self._play_lock:
                await self.async_disconnect(reason="idle timeout expired")
        except asyncio.CancelledError:
            return
        finally:
            if self._idle_disconnect_task is asyncio.current_task():
                self._idle_disconnect_task = None

    def _cancel_idle_disconnect_timer(self) -> None:
        """Cancel any pending delayed disconnect timer."""
        task = self._idle_disconnect_task
        self._idle_disconnect_task = None
        if task is None or task.done():
            return
        if task is not asyncio.current_task():
            _LOGGER.debug("%s (%s): cancelling idle disconnect timer", self.name, self.address)
            task.cancel()


@dataclass(slots=True)
class MuroBoxRuntime:
    """Runtime objects stored per config entry."""

    entry_id: str
    address: str
    name: str
    client: MuroBoxClient

    @property
    def device_identifiers(self) -> set[tuple[str, str]]:
        """Return the Home Assistant device identifiers for this runtime."""
        return {(DOMAIN, self.entry_id)}


def _cleanup_messages() -> tuple[bytes, ...]:
    """Broadcast All Sound Off on every MIDI channel."""
    return tuple(
        bytes((0xB0 | channel, 0x78, 0x00))
        for channel in range(16)
    )
