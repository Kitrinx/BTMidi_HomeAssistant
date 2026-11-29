"""Keep the HACS copy and release metadata consistent with development."""

import json
from pathlib import Path
import tomllib

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def package_files(directory):
    return {
        path.relative_to(directory): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def test_hacs_package_matches_source():
    assert package_files(ROOT / "custom_components/murobox_midi") == package_files(
        ROOT / "src/custom_components/murobox_midi"
    )


def test_brand_images_have_transparency_and_distinct_dark_variant():
    brand = ROOT / "custom_components/murobox_midi/brand"
    for path in brand.glob("*.png"):
        with Image.open(path) as image:
            assert image.size == (256, 256)
            assert image.mode == "RGBA"
            assert image.getpixel((0, 0))[3] == 0
    assert (brand / "icon.png").read_bytes() != (brand / "dark_icon.png").read_bytes()
    for prefix in ("", "dark_"):
        assert (brand / f"{prefix}icon.png").read_bytes() == (brand / f"{prefix}logo.png").read_bytes()


def test_release_versions_match():
    manifest = json.loads((ROOT / "custom_components/murobox_midi/manifest.json").read_text())
    project = tomllib.loads((ROOT / "build/pyproject.toml").read_text())
    assert manifest["version"] == project["project"]["version"] == "0.1.5"
