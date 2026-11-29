"""Unit tests for the MIDI string parser."""

from __future__ import annotations

import pytest

from custom_components.murobox_midi.midi_spec import TimedMidiMessage, parse_midi_spec


def test_parse_note_sequence_creates_note_on_and_off_pairs() -> None:
    messages = parse_midi_spec("C4/100@90 E4/150")

    assert messages == [
        TimedMidiMessage(bytes((0x90, 60, 90)), 100),
        TimedMidiMessage(bytes((0x80, 60, 0)), 0),
        TimedMidiMessage(bytes((0x90, 64, 100)), 150),
        TimedMidiMessage(bytes((0x80, 64, 0)), 0),
    ]


@pytest.mark.parametrize("spec, notes", (("C4", (60,)), ("C4 D4 E4", (60, 62, 64))))
def test_bare_notes_are_used_when_hex_is_incomplete(spec: str, notes: tuple[int, ...]) -> None:
    assert parse_midi_spec(spec) == [
        message
        for note in notes
        for message in (
            TimedMidiMessage(bytes((0x90, note, 100)), 250),
            TimedMidiMessage(bytes((0x80, note, 0))),
        )
    ]


def test_mixed_hex_stays_a_raw_program_change() -> None:
    assert parse_midi_spec("C4 40") == [TimedMidiMessage(bytes.fromhex("C4 40"))]


@pytest.mark.parametrize("spec", ("F6", "F8", "FA", "FC", "FE", "FF", "F6 F8"))
def test_valid_raw_system_events_take_precedence_over_notes(spec: str) -> None:
    assert parse_midi_spec(spec) == [
        TimedMidiMessage(bytes.fromhex(token)) for token in spec.split()
    ]


def test_duration_suffix_forces_note_instead_of_clock() -> None:
    assert parse_midi_spec("F8/10") == [
        TimedMidiMessage(bytes((0x90, 113, 100)), 10),
        TimedMidiMessage(bytes((0x80, 113, 0))),
    ]


def test_parse_rest_token_inserts_a_delay() -> None:
    messages = parse_midi_spec("R/75 G4/80")

    assert messages[0] == TimedMidiMessage(b"", 75)
    assert messages[1] == TimedMidiMessage(bytes((0x90, 67, 100)), 80)
    assert messages[2] == TimedMidiMessage(bytes((0x80, 67, 0)), 0)


def test_parse_hex_string_splits_messages() -> None:
    messages = parse_midi_spec("90 3C 64 80 3C 00")

    assert messages == [
        TimedMidiMessage(bytes.fromhex("90 3C 64")),
        TimedMidiMessage(bytes.fromhex("80 3C 00")),
    ]


@pytest.mark.parametrize("status", (0x80, 0x90, 0xA0, 0xB0, 0xC0, 0xD0, 0xE0))
@pytest.mark.parametrize("channel", (0, 15))
def test_raw_channel_message_lengths_and_running_status(status: int, channel: int) -> None:
    first = bytes((status | channel, 0x3C))
    following = bytes((0x3D,))
    if status not in (0xC0, 0xD0):
        first += bytes((0x64,))
        following += bytes((0x65,))

    assert parse_midi_spec((first + following).hex(" ")) == [
        TimedMidiMessage(first),
        TimedMidiMessage(bytes((status | channel,)) + following),
    ]


def test_raw_status_change_replaces_running_status() -> None:
    assert parse_midi_spec("90 3C 64 C1 05 06 D2 07 08") == [
        TimedMidiMessage(bytes.fromhex(message))
        for message in ("90 3C 64", "C1 05", "C1 06", "D2 07", "D2 08")
    ]


@pytest.mark.parametrize("message", ("F1 00", "F2 00 7F", "F3 7F", "F6", "F0 7D 01 F7"))
def test_raw_system_messages(message: str) -> None:
    assert parse_midi_spec(f"{message} 90 3C 64") == [
        TimedMidiMessage(bytes.fromhex(message)),
        TimedMidiMessage(bytes.fromhex("90 3C 64")),
    ]


@pytest.mark.parametrize("message", ("F1 00", "F2 00 7F", "F3 7F", "F6", "F0 7D F7"))
def test_raw_system_messages_clear_running_status(message: str) -> None:
    with pytest.raises(ValueError, match="requires a status"):
        parse_midi_spec(f"90 3C 64 {message} 3D 65")


@pytest.mark.parametrize("realtime", ("F8", "FA", "FB", "FC", "FE", "FF"))
def test_realtime_interrupts_message_without_clearing_running_status(realtime: str) -> None:
    assert parse_midi_spec(f"90 3C {realtime} 64 3D 65") == [
        TimedMidiMessage(bytes.fromhex(realtime)),
        TimedMidiMessage(bytes.fromhex("90 3C 64")),
        TimedMidiMessage(bytes.fromhex("90 3D 65")),
    ]


def test_realtime_between_messages_keeps_order() -> None:
    assert parse_midi_spec("90 3C 64 F8 3D 65 FA") == [
        TimedMidiMessage(bytes.fromhex(message))
        for message in ("90 3C 64", "F8", "90 3D 65", "FA")
    ]


def test_realtime_interrupts_system_common_and_sysex() -> None:
    assert parse_midi_spec("F2 01 F8 02 F0 7D FA 03 F7") == [
        TimedMidiMessage(bytes.fromhex(message))
        for message in ("F8", "F2 01 02", "FA", "F0 7D 03 F7")
    ]


@pytest.mark.parametrize(
    "spec",
    (
        "3C 64", "90", "90 3C", "90 3C 64 3D", "90 3C 80 3C 00",
        "0xF1", "F2 01", "0xF3", "0xF4", "0xF5", "0xF9", "FD", "0xF7", "F6 01",
        "F0 7D", "F0 7D 90 3C 64", "F0 7D F0 F7", "F0 7D F9 F7",
        "90 3C F8", "90 3C 64 F1 01 02", "90 3C GG", "90 3C 100",
    ),
)
def test_malformed_raw_midi_is_rejected(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_midi_spec(spec)


def test_prefixed_hex_and_comma_separators() -> None:
    assert parse_midi_spec("0x90,0x3c,0x64,0x80,0x3c,0x00") == [
        TimedMidiMessage(bytes.fromhex("90 3C 64")),
        TimedMidiMessage(bytes.fromhex("80 3C 00")),
    ]


def test_note_options_and_rests_remain_compatible() -> None:
    assert parse_midi_spec(
        "C4/10@0 R REST/20 D4", channel=15, default_duration_ms=30, default_velocity=40
    ) == [
        TimedMidiMessage(bytes.fromhex("9F 3C 00"), 10),
        TimedMidiMessage(bytes.fromhex("8F 3C 00")),
        TimedMidiMessage(b"", 30),
        TimedMidiMessage(b"", 20),
        TimedMidiMessage(bytes.fromhex("9F 3E 28"), 30),
        TimedMidiMessage(bytes.fromhex("8F 3E 00")),
    ]


def test_parse_flat_note_maps_to_expected_midi_number() -> None:
    messages = parse_midi_spec("Bb3/60")

    assert messages[0] == TimedMidiMessage(bytes((0x90, 58, 100)), 60)


def test_parse_invalid_token_raises() -> None:
    with pytest.raises(ValueError, match="Unsupported MIDI token"):
        parse_midi_spec("not_a_note")
