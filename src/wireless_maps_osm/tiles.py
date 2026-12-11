"""Builds base.pmtiles by running the Planetiler profile in tiles/ (Java 25)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import zipfile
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


def _jvm(max_heap: str | None = None) -> list[str]:
    # Planetiler uses native memory access; these flags silence Java 24+ warnings about it.
    jvm = [find_java(), "--enable-native-access=ALL-UNNAMED", "--sun-misc-unsafe-memory-access=allow"]
    if max_heap:
        jvm.append(f"-Xmx{max_heap}")
    return jvm


def default_layer_config() -> str:
    """The layer config bundled in the tiles jar (config/layers.json when it was built)."""
    jar_path = find_jar()
    with zipfile.ZipFile(jar_path) as jar:
        if "layers.json" not in jar.namelist():
            raise RuntimeError(f"{jar_path} has no bundled layers.json (built before layer configs existed)")
        return jar.read("layers.json").decode("utf-8")


def validate_layer_config(path: Path | None) -> list[str]:
    """Problems the tiles jar finds in a layer config (empty when it is valid)."""
    args = [*_jvm(), "-jar", str(find_jar()), "--validate_only=true"]
    if path is not None:
        args.append(f"--layer_config={Path(path).resolve()}")
    result = subprocess.run(args, capture_output=True, text=True)
    for line in reversed(result.stdout.splitlines()):
        if line.startswith('{"ok":'):
            return json.loads(line)["problems"]
    raise RuntimeError(f"layer config check failed (exit {result.returncode}):\n{result.stdout}{result.stderr}")


def build_tiles(
    pbf: Path,
    out: Path,
    bbox: BBox,
    *,
    water_polygons: Path | None = None,
    max_heap: str | None = None,
    layer_config: Path | None = None,
    minzoom: int | None = None,
    maxzoom: int | None = None,
) -> Path:
    """Runs Planetiler. minzoom/maxzoom override the layer config's range (for quick previews)."""
    out.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="wmo-planetiler-") as tmp:
        args = [
            *_jvm(max_heap),
            "-jar", str(find_jar()),
            f"--osm_path={pbf.resolve()}",
            f"--output={out.resolve()}",
            f"--bounds={bbox}",
            f"--tmpdir={tmp}",
            "--force",
        ]
        if layer_config:
            args.append(f"--layer_config={Path(layer_config).resolve()}")
        if minzoom is not None:
            args.append(f"--minzoom={minzoom}")
        if maxzoom is not None:
            args.append(f"--maxzoom={maxzoom}")
        if water_polygons:
            args.append(f"--water_polygons_path={water_polygons.resolve()}")
        subprocess.run(args, check=True)
    if not out.exists():
        raise RuntimeError(f"Planetiler did not write {out}")
    return out
