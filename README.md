# Muro Box BLE MIDI for Home Assistant

Custom Home Assistant integration for sending Bluetooth Low Energy MIDI chimes
to a Muro Box N-20 music box.

This repository is structured for two use cases:

- `src/` contains the development source; `tests/` contains the tests.
- `custom_components/murobox_midi/` contains the HACS-ready distribution copy.

## Features

- Config flow with manual Bluetooth address entry and Bluetooth discovery.
- `murobox_midi.play_chime` service for automations.
- Configurable disconnect behavior per device:
  - immediately after each chime
  - after a configurable idle timeout
  - never (keep connected)
- Note-string input such as `C5/120 E5/120 G5/240`.
- Raw MIDI hex input such as `90 48 64 80 48 00`.
- Diagnostic button entity to trigger a built-in test chime.

## Install with HACS

1. In Home Assistant, open HACS.
2. Add this repository as a custom repository.
3. Set the repository type to `Integration`.
4. Install `Muro Box BLE MIDI`.
5. Restart Home Assistant.
6. Add the integration from `Settings -> Devices & Services`.

## Usage

Example automation action:

```yaml
- action: murobox_midi.play_chime
  target:
    device_id: 0123456789abcdef0123456789abcdef
  data:
    midi: "C5/120 E5/120 G5/240"
```

Supported MIDI formats:

- Note tokens: `C5/120 E5/120 G5/240`
- Raw MIDI hex: `90 48 64 80 48 00`

Notes use `NOTE/DURATION_MS@VELOCITY`:

- `C5`
- `C5/120`
- `C5/120@96`
- `R/100` for a rest

Preset Home Assistant scripts for six longer notification chimes are included in
[resources/](resources/) as `murobox_chime1_script.yaml` through
`murobox_chime6_script.yaml`.
Copy those entries into your Home Assistant `scripts.yaml`, then call
`script.murobox_chime1` through `script.murobox_chime6` from automations.

## Troubleshooting Bluetooth

Enable debug logging from the integration's menu in **Settings → Devices & Services**,
or add these logger settings to `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.murobox_midi: debug
    bleak_retry_connector: debug
    bleak: debug
```

Logs include connection results, the last connectable advertisement's scanner/source
and RSSI when available, MIDI writes, disconnect requests/reasons, and idle timer
start/cancel events. The advertisement source is a diagnostic hint, not proof of
which adapter ultimately handled a connection. The retry connector logs its individual
connection attempts. Unexpected disconnect callbacks have no backend reason code.

Missing Bluetooth devices and exhausted connection retries produce warnings even
without debug logging. Playback errors propagate to the calling automation. Setup
still registers an absent device, so a later chime can retry discovery without reloading.
If the device stops advertising, software retries cannot make it reappear; check its
power/firmware and the Bluetooth adapter or proxy. These logs help distinguish that
case from a failed connection or write.

A failed first write triggers one reconnect and sequence retry. Later write failures
are not replayed, to avoid repeating a partly played chime. Cleanup is attempted on
success, failure, and cancellation; failures force a best-effort disconnect. Successful
playback keeps the selected immediate, delayed, or never-disconnect behavior. For
delayed mode, each chime restarts the configured idle timeout (including 30 seconds).
A lost Bluetooth link can prevent cleanup from reaching the box; physical silence
cannot be guaranteed by software alone.

Raw hex is split into complete MIDI messages, each with its own BLE timestamp.
Running status is expanded. Incomplete messages are rejected. Valid hex wins ambiguous
inputs such as `F8` (MIDI clock); use `F8/250` for the note or `0xF8` to force hex.
SysEx must fit one BLE write; long SysEx transfer is not supported.

## Integration Icon

The Home Assistant integration icon/logo assets are bundled directly in:

- `src/custom_components/murobox_midi/brand/`

and distributed for HACS from:

- `custom_components/murobox_midi/brand/`

The editable source is [resources/icon.svg](resources/icon.svg). Render the light and
dark 256×256 PNGs into both packages with:

```sh
.agents/venv/bin/python -m pip install resvg-py==0.5.0
.agents/venv/bin/python .agents/tools/render_brand.py
```

The original illustration follows the [N20 Standard's physical design](https://murobox.com/en/product/muro-box-20-note/):
maple case, curved clear cover, brass mechanism, and silver nameplate. The dark variant
brightens the glass edges so the transparent cover remains visible on dark backgrounds.

## Development

The full suite uses Home Assistant 2026.11.3 and requires Python 3.14+.
On Linux or macOS:

```sh
python3.14 -m venv .agents/venv
.agents/venv/bin/python -m pip install -r build/requirements-dev.txt
.agents/venv/bin/python -m pytest -c build/pytest.ini
```

Bluetooth clients and HA boundaries are mocked; tests do not contact hardware.
The suite also checks that the development and HACS packages are identical.

The existing PowerShell helpers install dependencies into `libraries/test_support`:

```powershell
.\build\bootstrap_tests.ps1
```

Run the tests:

```powershell
.\build\run_tests.ps1
```

If you change files under `src/custom_components/murobox_midi`, sync the HACS
copy before publishing:

```powershell
.\build\sync_hacs_package.ps1
```

## License

MIT. See [LICENSE](LICENSE).
