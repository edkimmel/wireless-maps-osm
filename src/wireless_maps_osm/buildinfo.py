"""build-info.json: what a set of outputs was built from, which serves as the ODbL offer.

A consumer copies ``pipeline.repo``, ``pipeline.version`` and ``osm.extract_date`` into its
own manifest and credits, so anyone can rebuild the same outputs from the same tag and extract.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import osmium

from . import ATTRIBUTION, DATA_LICENSE, REPO_URL, __version__
from .bbox import BBox


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def osm_replication_timestamp(pbf: Path) -> str | None:
    header = osmium.io.Reader(str(pbf), osmium.osm.osm_entity_bits.NOTHING).header()
    return header.get("osmosis_replication_timestamp") or None


def _git_commit() -> str | None:
    if os.environ.get("WMO_GIT_COMMIT"):
        return os.environ["WMO_GIT_COMMIT"]
    try:
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        )
        return result.stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def write_build_info(
    out_dir: Path,
    pbf: Path,
    bbox: BBox,
    outputs: list[Path],
    *,
    osm_timestamp: str | None,
    extract_date: str | None,
    counts: dict[str, int] | None = None,
    layer_config: str | None = None,
) -> Path:
    if extract_date is None and osm_timestamp:
        extract_date = osm_timestamp[:10]
    info = {
        "pipeline": {
            "repo": REPO_URL,
            "version": __version__,
            "tag": f"v{__version__}",
            "commit": _git_commit(),
        },
        "osm": {
            "source_file": pbf.name,
            "replication_timestamp": osm_timestamp,
            "extract_date": extract_date,
        },
        "bbox": bbox.as_list(),
        # "default" (config/layers.json at pipeline.tag) or "custom"; either way the exact
        # config is shipped as layers.json, listed in outputs.
        "layer_config": layer_config,
        "license": DATA_LICENSE,
        "attribution": ATTRIBUTION,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "outputs": {
            p.name: {"sha256": sha256(p), "bytes": p.stat().st_size} for p in outputs
        },
        "counts": counts or {},
    }
    path = out_dir / "build-info.json"
    path.write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n")
    return path
