"""Unit tests for BLE MIDI packet encoding."""

from __future__ import annotations

import pytest

from custom_components.murobox_midi.ble_midi import encode_ble_midi_packet
from custom_components.murobox_midi.midi_spec import parse_midi_spec


def test_raw_hex_messages_get_separate_timestamp_envelopes() -> None:
    packets = [
        encode_ble_midi_packet(message.data, 0x123)
        for message in parse_midi_spec("90 3C 64 80 3C 00")
    ]

    assert packets == [bytes.fromhex("82 A3 90 3C 64"), bytes.fromhex("82 A3 80 3C 00")]


def test_encode_ble_midi_packet_adds_timestamp_prefix() -> None:
    packet = encode_ble_midi_packet(b"\x90\x3C\x64", 0x123)

    assert packet[:2] == bytes((0x82, 0xA3))
    assert packet[2:] == b"\x90\x3C\x64"


def test_encode_ble_midi_packet_wraps_timestamp_to_13_bits() -> None:
    wrapped = encode_ble_midi_packet(b"\x80\x3C\x00", 0x2001)
    base = encode_ble_midi_packet(b"\x80\x3C\x00", 0x0001)

    assert wrapped[:2] == base[:2]


@pytest.mark.parametrize("timestamp", (0, 0x7F, 0x80, 0x1FFF, 0x2001))
def test_sysex_terminator_gets_timestamp(timestamp: int) -> None:
    high = 0x80 | ((timestamp >> 7) & 0x3F)
    low = 0x80 | (timestamp & 0x7F)

    assert encode_ble_midi_packet(bytes.fromhex("F0 7D 01 F7"), timestamp) == bytes(
        (high, low, 0xF0, 0x7D, 0x01, low, 0xF7)
    )


@pytest.mark.parametrize("message", ("C0 01", "D0 02", "F1 03", "F2 01 02", "F3 04", "F6", "F8"))
def test_short_messages_get_one_timestamp(message: str) -> None:
    raw = bytes.fromhex(message)
    assert encode_ble_midi_packet(raw, 0) == bytes.fromhex("80 80") + raw


def test_running_status_messages_get_independent_packets() -> None:
    assert [
        encode_ble_midi_packet(message.data, 0)
        for message in parse_midi_spec("90 3C 64 3D 65")
    ] == [bytes.fromhex("80 80 90 3C 64"), bytes.fromhex("80 80 90 3D 65")]


@pytest.mark.parametrize(
    "message",
    ("90 3C 64 80 3C 00", "90 3C 64 3D 65", "90 3C F8 64", "F0 7D F8 F7", "F8 FA"),
)
def test_encoder_rejects_multiple_messages(message: str) -> None:
    with pytest.raises(ValueError, match="exactly one complete MIDI message"):
        encode_ble_midi_packet(bytes.fromhex(message), 0)


@pytest.mark.parametrize("message", ("3C 64", "90 3C", "F0 7D", "F7", "F4", "F9"))
def test_encoder_rejects_malformed_messages(message: str) -> None:
    with pytest.raises(ValueError):
        encode_ble_midi_packet(bytes.fromhex(message), 0)


def test_encode_ble_midi_packet_rejects_empty_messages() -> None:
    with pytest.raises(ValueError, match="at least one MIDI byte"):
        encode_ble_midi_packet(b"", 0)
