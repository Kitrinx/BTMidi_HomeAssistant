"""Parsing helpers for converting automation-friendly strings into MIDI data."""

from __future__ import annotations

from dataclasses import dataclass
import re

TOKEN_SPLIT_RE = re.compile(r"[\s,]+")
HEX_TOKEN_RE = re.compile(r"^(?:0x)?[0-9a-fA-F]{2}$")
NOTE_TOKEN_RE = re.compile(
    r"^(?:(?P<rest>R|REST)(?:/(?P<rest_duration>\d+))?|"
    r"(?P<note>[A-Ga-g])(?P<accidental>[#b]?)(?P<octave>-?\d+)"
    r"(?:/(?P<duration>\d+))?(?:@(?P<velocity>\d{1,3}))?)$"
)

NOTE_OFFSETS = {
    "C": 0,
    "D": 2,
    "E": 4,
    "F": 5,
    "G": 7,
    "A": 9,
    "B": 11,
}


@dataclass(frozen=True, slots=True)
class TimedMidiMessage:
    """A MIDI message plus the delay to wait after transmitting it."""

    data: bytes
    delay_after_ms: int = 0


def parse_midi_spec(
    spec: str,
    *,
    channel: int = 0,
    default_duration_ms: int = 250,
    default_velocity: int = 100,
) -> list[TimedMidiMessage]:
    """Parse either raw hex bytes or a note sequence into MIDI messages.

    Supported note syntax:
    - `C4`
    - `C4/180`
    - `C4/180@96`
    - `R/120` or `REST/120` for a silent delay

    Tokens can be separated by spaces or commas. Valid raw MIDI takes precedence
    over notes (F8 is clock); invalid raw falls back to notes (C4 is a note).
    Use 0x prefixes to force hex or a duration suffix to force notes.
    """
    tokens = [token for token in TOKEN_SPLIT_RE.split(spec.strip()) if token]
    if not tokens:
        raise ValueError("The MIDI string is empty")

    if not 0 <= channel <= 15:
        raise ValueError("MIDI channel must be between 0 and 15")
    if default_duration_ms < 0:
        raise ValueError("Default duration must be zero or greater")
    if not 0 <= default_velocity <= 127:
        raise ValueError("Default velocity must be between 0 and 127")

    if all(HEX_TOKEN_RE.fullmatch(token) for token in tokens):
        raw = bytes(_parse_hex_token(token) for token in tokens)
        try:
            return [TimedMidiMessage(message) for message in split_midi_messages(raw)]
        except ValueError:
            if not all(NOTE_TOKEN_RE.fullmatch(token) for token in tokens):
                raise

    messages: list[TimedMidiMessage] = []
    status_note_on = 0x90 | channel
    status_note_off = 0x80 | channel

    for token in tokens:
        match = NOTE_TOKEN_RE.fullmatch(token)
        if match is None:
            raise ValueError(f"Unsupported MIDI token: {token}")

        if match.group("rest"):
            rest_duration = int(match.group("rest_duration") or default_duration_ms)
            if rest_duration < 0:
                raise ValueError("Rest durations must be zero or greater")
            messages.append(TimedMidiMessage(b"", rest_duration))
            continue

        note_number = _note_to_midi(
            match.group("note"),
            match.group("accidental"),
            int(match.group("octave")),
        )
        velocity = int(match.group("velocity") or default_velocity)
        duration_ms = int(match.group("duration") or default_duration_ms)

        if not 0 <= velocity <= 127:
            raise ValueError("Note velocity must be between 0 and 127")
        if duration_ms < 0:
            raise ValueError("Note duration must be zero or greater")

        messages.append(
            TimedMidiMessage(bytes((status_note_on, note_number, velocity)), duration_ms)
        )
        messages.append(TimedMidiMessage(bytes((status_note_off, note_number, 0))))

    return messages


def split_midi_messages(data: bytes) -> list[bytes]:
    """Validate a MIDI stream and expand running status into complete messages."""
    messages: list[bytes] = []
    pending = bytearray()
    running_status: int | None = None
    remaining = 0
    in_sysex = False

    for value in data:
        if value in (0xF4, 0xF5, 0xF9, 0xFD):
            raise ValueError(f"Undefined MIDI status: {value:02X}")
        if value >= 0xF8:
            # Realtime events interrupt messages without changing their parser state.
            messages.append(bytes((value,)))
            continue

        if in_sysex:
            if value == 0xF7:
                pending.append(value)
                messages.append(bytes(pending))
                pending.clear()
                in_sysex = False
            elif value & 0x80:
                raise ValueError("SysEx must end with F7 before another MIDI status")
            else:
                pending.append(value)
            continue

        if value & 0x80:
            if remaining:
                raise ValueError("Incomplete MIDI message before another status")
            if value < 0xF0:
                running_status = value
                remaining = 1 if value & 0xF0 in (0xC0, 0xD0) else 2
            else:
                running_status = None
                if value == 0xF0:
                    pending.append(value)
                    in_sysex = True
                    continue
                if value == 0xF6:
                    messages.append(bytes((value,)))
                    continue
                if value == 0xF7:
                    raise ValueError("Unexpected SysEx end F7")
                remaining = 2 if value == 0xF2 else 1
            pending.append(value)
            continue

        if not remaining:
            if running_status is None:
                raise ValueError("MIDI data byte requires a status")
            pending.append(running_status)
            remaining = 1 if running_status & 0xF0 in (0xC0, 0xD0) else 2
        pending.append(value)
        remaining -= 1
        if not remaining:
            messages.append(bytes(pending))
            pending.clear()

    if in_sysex:
        raise ValueError("Unterminated SysEx message; expected F7")
    if remaining:
        raise ValueError("Incomplete MIDI message at end of input")
    return messages


def _parse_hex_token(token: str) -> int:
    """Convert a hex token into a byte value."""
    if token.lower().startswith("0x"):
        token = token[2:]
    return int(token, 16)


def _note_to_midi(note: str, accidental: str, octave: int) -> int:
    """Translate a note name into a MIDI note number."""
    offset = NOTE_OFFSETS[note.upper()]
    if accidental == "#":
        offset += 1
    elif accidental == "b":
        offset -= 1

    midi_note = ((octave + 1) * 12) + offset
    if not 0 <= midi_note <= 127:
        raise ValueError(f"Note {note}{accidental}{octave} is outside the MIDI range")
    return midi_note
