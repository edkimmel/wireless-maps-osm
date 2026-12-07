"""Builds routing.tar, a Valhalla tile extract, using the executables bundled with pyvalhalla."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import valhalla


def _run_valhalla(tool: str, *args: str) -> None:
    subprocess.run([sys.executable, "-m", "valhalla", tool, *args], check=True)


def valhalla_config(tile_extract: Path, tile_dir: Path) -> dict:
    # get_config insists that both paths already exist, so give it the tile dir for both
    # and point tile_extract at the real (not yet written) output afterwards.
    config = valhalla.get_config(tile_extract=str(tile_dir), tile_dir=str(tile_dir))
    mjolnir = config["mjolnir"]
    mjolnir["tile_extract"] = str(tile_extract)
    # No admin or timezone databases: they need extra data sources, and a single-city
    # graph doesn't need border crossings or time zone handling.
    mjolnir["admin"] = ""
    mjolnir["timezone"] = ""
    mjolnir["concurrency"] = 0  # 0 = use every core
    return config


def build_routing(pbf: Path, out: Path) -> Path:
    """Builds Valhalla tiles from ``pbf`` and packs them into ``out`` (a .tar)."""
    out.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="wmo-valhalla-") as tmp:
        tile_dir = Path(tmp) / "tiles"
        tile_dir.mkdir()
        config_path = Path(tmp) / "valhalla.json"
        config_path.write_text(json.dumps(valhalla_config(out.resolve(), tile_dir)))
        _run_valhalla("valhalla_build_tiles", "-c", str(config_path), str(pbf.resolve()))
        # valhalla_build_extract is a Python module in pyvalhalla, not a bundled executable.
        subprocess.run(
            [sys.executable, "-m", "valhalla.valhalla_build_extract", "-c", str(config_path), "--overwrite"],
            check=True,
        )
    if not out.exists():
        raise RuntimeError(f"valhalla_build_extract did not write {out}")
    return out
