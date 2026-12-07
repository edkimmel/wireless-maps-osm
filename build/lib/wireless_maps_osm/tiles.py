"""Builds base.pmtiles by running the Planetiler profile in tiles/ (Java 25)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .bbox import BBox

JAR_NAME = "wireless-maps-osm-tiles.jar"


def find_jar() -> Path:
    """Locates the tiles jar: $WMO_TILES_JAR, else tiles/target/ in a source checkout."""
    env = os.environ.get("WMO_TILES_JAR")
    candidates = [Path(env)] if env else []
    candidates.append(Path(__file__).resolve().parents[2] / "tiles" / "target" / JAR_NAME)
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(
        f"{JAR_NAME} not found. Build it with `mvn -f tiles/pom.xml package` or set WMO_TILES_JAR."
    )


def find_java() -> str:
    """$WMO_JAVA, else $JAVA_HOME/bin/java, else java on PATH. Planetiler 0.11 needs Java 25+."""
    if os.environ.get("WMO_JAVA"):
        return os.environ["WMO_JAVA"]
    if os.environ.get("JAVA_HOME"):
        return str(Path(os.environ["JAVA_HOME"]) / "bin" / "java")
    java = shutil.which("java")
    if java is None:
        raise FileNotFoundError("java not found. Install Java 25+ or set WMO_JAVA.")
    return java


def build_tiles(
    pbf: Path,
    out: Path,
    bbox: BBox,
    *,
    water_polygons: Path | None = None,
    max_heap: str | None = None,
) -> Path:
    out.unlink(missing_ok=True)
    # Planetiler uses native memory access; these flags silence Java 24+ warnings about it.
    jvm = [find_java(), "--enable-native-access=ALL-UNNAMED", "--sun-misc-unsafe-memory-access=allow"]
    if max_heap:
        jvm.append(f"-Xmx{max_heap}")
    with tempfile.TemporaryDirectory(prefix="wmo-planetiler-") as tmp:
        args = [
            *jvm,
            "-jar", str(find_jar()),
            f"--osm_path={pbf.resolve()}",
            f"--output={out.resolve()}",
            f"--bounds={bbox}",
            f"--tmpdir={tmp}",
            "--force",
        ]
        if water_polygons:
            args.append(f"--water_polygons_path={water_polygons.resolve()}")
        subprocess.run(args, check=True)
    if not out.exists():
        raise RuntimeError(f"Planetiler did not write {out}")
    return out
