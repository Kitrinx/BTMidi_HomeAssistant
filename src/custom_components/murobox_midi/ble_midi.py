"""Helpers for wrapping raw MIDI messages in BLE MIDI packets."""

from __future__ import annotations

from .midi_spec import split_midi_messages

BLE_MIDI_TIMESTAMP_MASK = 0x1FFF


def encode_ble_midi_packet(message: bytes, timestamp_ms: int) -> bytes:
    """Wrap a MIDI message in the BLE MIDI timestamp envelope."""
    if not message:
        raise ValueError("BLE MIDI packets require at least one MIDI byte")
    if split_midi_messages(message) != [message]:
        raise ValueError("BLE MIDI packets require exactly one complete MIDI message")

    timestamp = timestamp_ms & BLE_MIDI_TIMESTAMP_MASK
    timestamp_high = 0x80 | ((timestamp >> 7) & 0x3F)
    timestamp_low = 0x80 | (timestamp & 0x7F)
    if message[0] == 0xF0:
        # The SysEx terminator needs its own timestamp in BLE MIDI.
        message = message[:-1] + bytes((timestamp_low, 0xF7))
    return bytes((timestamp_high, timestamp_low)) + message
