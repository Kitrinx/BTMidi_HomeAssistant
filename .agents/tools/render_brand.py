"""Render the shared SVG into Home Assistant's light and dark brand assets.

Run with Python containing resvg-py==0.5.0.
"""

from pathlib import Path

from resvg_py import svg_to_bytes

ROOT = Path(__file__).resolve().parents[2]
svg = (ROOT / "resources/icon.svg").read_text()
variants = {
    "": svg,
    "dark_": svg.replace("#167D91", "#77D2DF").replace(
        'stroke="#263F48"', 'stroke="#D4E5E8"'
    ),
}
for prefix, source in variants.items():
    png = svg_to_bytes(svg_string=source, width=256, height=256, skip_system_fonts=True)
    for package in ("src/custom_components", "custom_components"):
        for kind in ("icon", "logo"):
            (ROOT / package / "murobox_midi/brand" / f"{prefix}{kind}.png").write_bytes(png)
