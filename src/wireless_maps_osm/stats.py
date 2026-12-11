"""Tile size statistics for a .pmtiles file, per zoom level and per layer.

Used to set and check size budgets:

    wmo stats dist/base.pmtiles
    wmo stats dist/base.pmtiles --json report.json --budget budget.json

A budget file maps zoom levels to limits on the *compressed* (gzip) tile size in bytes:

    {"default": {"max": 500000, "p95": 150000},
     "14":      {"max": 500000, "p95": 200000},
     "total_bytes": 150000000}

Any limit can be omitted. Zoom keys are strings because they come from JSON.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from pmtiles.reader import MmapSource, Reader, all_tiles


# --- Minimal MVT reader: layer names, feature counts and byte sizes, no geometry ---------

def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def _fields(buf: bytes):
    """Yields (field_number, wire_type, value) for a protobuf message.

    For length-delimited fields the value is the bytes; for others it is the raw int.
    """
    pos, end = 0, len(buf)
    while pos < end:
        key, pos = _varint(buf, pos)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = _varint(buf, pos)
        elif wire == 1:
            value, pos = int.from_bytes(buf[pos:pos + 8], "little"), pos + 8
        elif wire == 2:
            length, pos = _varint(buf, pos)
            value, pos = buf[pos:pos + length], pos + length
        elif wire == 5:
            value, pos = int.from_bytes(buf[pos:pos + 4], "little"), pos + 4
        else:
            raise ValueError(f"unsupported protobuf wire type {wire}")
        yield number, wire, value


def mvt_layers(raw: bytes) -> dict[str, tuple[int, int]]:
    """{layer name: (uncompressed bytes, feature count)} for an uncompressed MVT tile."""
    layers: dict[str, tuple[int, int]] = {}
    for number, wire, value in _fields(raw):
        if number != 3 or wire != 2:
            continue
        name, features = "", 0
        for n, w, v in _fields(value):
            if n == 1 and w == 2:
                name = v.decode("utf-8")
            elif n == 2 and w == 2:
                features += 1
        size, count = layers.get(name, (0, 0))
        layers[name] = (size + len(value), count + features)
    return layers


# --- Statistics ---------------------------------------------------------------------------

def _percentile(sorted_values: list[int], q: float) -> int:
    if not sorted_values:
        return 0
    index = min(len(sorted_values) - 1, max(0, math.ceil(q * len(sorted_values)) - 1))
    return sorted_values[index]


@dataclass
class ZoomStats:
    zoom: int
    sizes: list[int] = field(default_factory=list)          # compressed size of every addressed tile
    raw_sizes: list[int] = field(default_factory=list)      # uncompressed size of every addressed tile
    unique: set[bytes] = field(default_factory=set)         # content hashes stored at this zoom
    stored_bytes: int = 0                                   # compressed bytes of unique contents
    layer_bytes: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    layer_features: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    largest: tuple[int, tuple[int, int, int]] = (0, (0, 0, 0))

    def summary(self) -> dict:
        s = sorted(self.sizes)
        raw_total = sum(self.layer_bytes.values()) or 1
        return {
            "zoom": self.zoom,
            "tiles": len(s),
            "unique_tiles": len(self.unique),
            "stored_bytes": self.stored_bytes,
            "mean": round(sum(s) / len(s)) if s else 0,
            "p50": _percentile(s, 0.50),
            "p90": _percentile(s, 0.90),
            "p95": _percentile(s, 0.95),
            "p99": _percentile(s, 0.99),
            "max": s[-1] if s else 0,
            "max_raw": max(self.raw_sizes, default=0),
            "largest_tile": "{}/{}/{}".format(*self.largest[1]),
            "layers": {
                name: {
                    "share": round(self.layer_bytes[name] / raw_total, 3),
                    "raw_bytes": self.layer_bytes[name],
                    "features": self.layer_features[name],
                }
                for name in sorted(self.layer_bytes, key=lambda n: -self.layer_bytes[n])
            },
        }


def tile_stats(path: Path) -> dict:
    zooms: dict[int, ZoomStats] = {}
    seen_global: set[bytes] = set()
    with path.open("rb") as f:
        reader = Reader(MmapSource(f))
        header = reader.header()
        gzipped = header["tile_compression"].name == "GZIP"
        for (z, x, y), data in all_tiles(reader.get_bytes):
            zs = zooms.setdefault(z, ZoomStats(z))
            digest = hashlib.blake2b(data, digest_size=16).digest()
            raw = gzip.decompress(data) if gzipped else data
            zs.sizes.append(len(data))
            zs.raw_sizes.append(len(raw))
            if len(data) > zs.largest[0]:
                zs.largest = (len(data), (z, x, y))
            # Layer shares are counted per addressed tile, so they reflect what a client downloads
            # and parses, not what is stored after deduplication.
            for name, (size, count) in mvt_layers(raw).items():
                zs.layer_bytes[name] += size
                zs.layer_features[name] += count
            if digest not in zs.unique:
                zs.unique.add(digest)
                zs.stored_bytes += len(data)
            seen_global.add(digest)
    return {
        "file": path.name,
        "file_bytes": path.stat().st_size,
        "tile_compression": header["tile_compression"].name,
        "addressed_tiles": header["addressed_tiles_count"],
        "unique_contents": len(seen_global),
        "zooms": [zooms[z].summary() for z in sorted(zooms)],
    }


def check_budget(report: dict, budget: dict) -> list[str]:
    """Returns a list of human-readable violations (empty when within budget)."""
    problems = []
    if "total_bytes" in budget and report["file_bytes"] > budget["total_bytes"]:
        problems.append(f"file is {report['file_bytes']:,} B, budget {budget['total_bytes']:,} B")
    default = budget.get("default", {})
    for z in report["zooms"]:
        limits = {**default, **budget.get(str(z["zoom"]), {})}
        for key in ("max", "p99", "p95", "p90", "p50", "mean"):
            if key in limits and z[key] > limits[key]:
                problems.append(
                    f"z{z['zoom']} {key} is {z[key]:,} B, budget {limits[key]:,} B"
                    + (f" (largest tile {z['largest_tile']})" if key == "max" else "")
                )
    return problems


def _kb(n: int) -> str:
    return f"{n / 1000:.1f}"


def format_table(report: dict) -> str:
    lines = [
        f"{report['file']}: {report['file_bytes']:,} B, {report['addressed_tiles']:,} tiles, "
        f"{report['unique_contents']:,} unique ({report['tile_compression']})",
        "",
        "Sizes are compressed kB per tile. 'stored' counts each unique tile once.",
        f"{'z':>2} {'tiles':>7} {'stored MB':>9} {'mean':>7} {'p50':>7} {'p90':>7} {'p95':>7} "
        f"{'p99':>7} {'max':>7}  largest       top layers (share of uncompressed bytes)",
    ]
    for z in report["zooms"]:
        top = ", ".join(f"{name} {v['share']:.0%}" for name, v in list(z["layers"].items())[:3])
        lines.append(
            f"{z['zoom']:>2} {z['tiles']:>7,} {z['stored_bytes'] / 1e6:>9.2f} {_kb(z['mean']):>7} "
            f"{_kb(z['p50']):>7} {_kb(z['p90']):>7} {_kb(z['p95']):>7} {_kb(z['p99']):>7} "
            f"{_kb(z['max']):>7}  {z['largest_tile']:<13} {top}"
        )
    return "\n".join(lines)


def tile_digests(path: Path) -> dict[tuple[int, int, int], bytes]:
    """Content hash of every addressed tile, keyed by (z, x, y)."""
    with path.open("rb") as f:
        reader = Reader(MmapSource(f))
        return {zxy: hashlib.blake2b(data, digest_size=16).digest() for zxy, data in all_tiles(reader.get_bytes)}


def changed_tiles(before: Path, after: Path) -> dict[int, dict[str, int]]:
    """Per zoom: tiles added, removed and changed (different bytes) between two builds."""
    a, b = tile_digests(before), tile_digests(after)
    result: dict[int, dict[str, int]] = {}
    for zxy in a.keys() | b.keys():
        kind = "added" if zxy not in a else "removed" if zxy not in b else "changed" if a[zxy] != b[zxy] else None
        z = result.setdefault(zxy[0], {"added": 0, "removed": 0, "changed": 0, "same": 0})
        z[kind or "same"] += 1
    return dict(sorted(result.items()))


def format_changes(changes: dict[int, dict[str, int]]) -> str:
    total = {k: sum(z[k] for z in changes.values()) for k in ("added", "removed", "changed", "same")}
    if not (total["added"] or total["removed"] or total["changed"]):
        return f"Tiles: all {total['same']:,} identical."
    parts = [f"z{zoom}: {c['changed']} changed" + (f", {c['added']} added" if c["added"] else "")
             + (f", {c['removed']} removed" if c["removed"] else "")
             for zoom, c in changes.items() if c["added"] or c["removed"] or c["changed"]]
    return (f"Tiles: {total['changed']:,} changed, {total['added']:,} added, {total['removed']:,} removed, "
            f"{total['same']:,} identical. " + "; ".join(parts))


def _pct(old: int, new: int) -> str:
    if old == 0:
        return "   new" if new else "     -"
    return f"{(new - old) / old:+6.0%}"


def format_comparison(before: dict, after: dict) -> str:
    """Per-zoom before -> after for p50, p95, max and stored bytes, plus layer shifts at the top zoom."""
    old = {z["zoom"]: z for z in before["zooms"]}
    new = {z["zoom"]: z for z in after["zooms"]}
    lines = [
        f"{before['file']} ({before['file_bytes']:,} B) -> {after['file']} ({after['file_bytes']:,} B): "
        f"{_pct(before['file_bytes'], after['file_bytes']).strip()}",
        "",
        "Compressed kB per tile, before -> after (change).",
        f"{'z':>2} {'p50':>22} {'p95':>22} {'max':>22} {'stored MB':>22}",
    ]
    empty = {"p50": 0, "p95": 0, "max": 0, "stored_bytes": 0}
    for zoom in sorted(old.keys() | new.keys()):
        a, b = old.get(zoom, empty), new.get(zoom, empty)
        cells = [f"{_kb(a[k]):>6} -> {_kb(b[k]):>6} {_pct(a[k], b[k])}" for k in ("p50", "p95", "max")]
        cells.append(f"{a['stored_bytes'] / 1e6:>6.2f} -> {b['stored_bytes'] / 1e6:>6.2f} "
                     f"{_pct(a['stored_bytes'], b['stored_bytes'])}")
        lines.append(f"{zoom:>2} " + " ".join(f"{c:>22}" for c in cells))
    for zoom in sorted(old.keys() & new.keys())[-1:]:
        la, lb = old[zoom]["layers"], new[zoom]["layers"]
        lines += ["", f"z{zoom} uncompressed bytes per layer, summed over tiles:"]
        for name in sorted(la.keys() | lb.keys(), key=lambda n: -lb.get(n, la.get(n, {})).get("raw_bytes", 0)):
            ra, rb = la.get(name, {}).get("raw_bytes", 0), lb.get(name, {}).get("raw_bytes", 0)
            lines.append(f"  {name:<15} {ra / 1e3:>10,.1f} kB -> {rb / 1e3:>10,.1f} kB {_pct(ra, rb)}")
    return "\n".join(lines)


def run(path: Path, json_out: Path | None = None, budget_path: Path | None = None,
        compare: Path | None = None) -> int:
    report = tile_stats(path)
    print(format_table(report))
    if compare:
        before = tile_stats(compare)
        changes = changed_tiles(compare, path)
        print()
        print(format_comparison(before, report))
        print()
        print(format_changes(changes))
        # In the JSON, "compare" holds the baseline's report and the per-zoom tile changes.
        report = {**report, "compare": {"report": before,
                                        "changed_tiles": {str(z): c for z, c in changes.items()}}}
    if json_out:
        json_out.write_text(json.dumps(report, indent=2) + "\n")
    if budget_path:
        problems = check_budget(report, json.loads(budget_path.read_text()))
        if problems:
            print("\nOver budget:")
            for p in problems:
                print(f"  - {p}")
            return 1
        print("\nWithin budget.")
    return 0
