"""Builds odbl.sqlite: OSM street addresses and neighborhood polygons.

Every table is prefixed ``odbl_`` because the whole file is ODbL. A consumer copies these
tables into its own database as they are. It must not merge them with other data (see
README, "Using the outputs").
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path

import osmium

from . import ATTRIBUTION, DATA_LICENSE, REPO_URL, __version__
from .bbox import BBox

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE odbl_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE odbl_addresses (
  id          INTEGER PRIMARY KEY,
  osm_type    TEXT NOT NULL,      -- 'n' node, 'w' way, 'r' relation
  osm_id      INTEGER NOT NULL,
  housenumber TEXT NOT NULL,
  street      TEXT NOT NULL,      -- addr:street, or addr:place when there is no street
  postcode    TEXT,
  city        TEXT,
  lng         REAL NOT NULL,
  lat         REAL NOT NULL
);

CREATE VIRTUAL TABLE odbl_addresses_fts USING fts5(
  housenumber, street, postcode, city,
  content='odbl_addresses', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2',
  prefix='1 2 3'
);

CREATE VIRTUAL TABLE odbl_addresses_rtree USING rtree(id, min_lng, max_lng, min_lat, max_lat);

CREATE TABLE odbl_neighborhoods (
  id          INTEGER PRIMARY KEY,
  osm_type    TEXT NOT NULL,
  osm_id      INTEGER NOT NULL,
  name        TEXT NOT NULL,
  name_en     TEXT,
  kind        TEXT NOT NULL,      -- place=* value (neighbourhood, suburb, quarter, borough) or 'admin'
  admin_level INTEGER,
  geometry    TEXT NOT NULL       -- GeoJSON MultiPolygon, [lng, lat]
);

CREATE VIRTUAL TABLE odbl_neighborhoods_rtree USING rtree(id, min_lng, max_lng, min_lat, max_lat);
"""

NEIGHBORHOOD_PLACES = {"neighbourhood", "suburb", "quarter", "borough"}


def _ring_centroid(ring: list[list[float]]) -> tuple[float, float]:
    """Area-weighted centroid of a closed ring, falling back to the vertex mean."""
    area2 = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(ring, ring[1:]):
        cross = x0 * y1 - x1 * y0
        area2 += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(area2) < 1e-18:
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        return sum(xs) / len(xs), sum(ys) / len(ys)
    return cx / (3 * area2), cy / (3 * area2)


def _bounds(multipolygon: list) -> tuple[float, float, float, float]:
    xs = [pt[0] for poly in multipolygon for ring in poly for pt in ring]
    ys = [pt[1] for poly in multipolygon for ring in poly for pt in ring]
    return min(xs), min(ys), max(xs), max(ys)


def _address(tags: osmium.osm.TagList) -> tuple[str, str, str | None, str | None] | None:
    housenumber = tags.get("addr:housenumber")
    street = tags.get("addr:street") or tags.get("addr:place")
    if not housenumber or not street:
        return None
    return housenumber, street, tags.get("addr:postcode"), tags.get("addr:city")


def _neighborhood_kind(tags: osmium.osm.TagList, admin_levels: set[int]) -> tuple[str, int | None] | None:
    if not tags.get("name"):
        return None
    place = tags.get("place")
    if place in NEIGHBORHOOD_PLACES:
        return place, None
    if tags.get("boundary") == "administrative":
        try:
            level = int(tags.get("admin_level", ""))
        except ValueError:
            return None
        if level in admin_levels:
            return "admin", level
    return None


def build_odbl_sqlite(
    pbf: Path,
    out: Path,
    bbox: BBox,
    *,
    admin_levels: Iterable[int] = (9, 10),
    osm_timestamp: str | None = None,
) -> dict[str, int]:
    """Writes ``out`` and returns row counts."""
    out.unlink(missing_ok=True)
    levels = set(admin_levels)
    factory = osmium.geom.GeoJSONFactory()

    db = sqlite3.connect(out)
    db.executescript(SCHEMA)
    addresses: list[tuple] = []
    neighborhoods: list[tuple] = []

    processor = (
        osmium.FileProcessor(str(pbf))
        .with_locations()
        .with_areas()
    )
    for obj in processor:
        if obj.is_node():
            addr = _address(obj.tags)
            if addr is None or not obj.location.valid():
                continue
            lng, lat = obj.location.lon, obj.location.lat
            if bbox.contains(lng, lat):
                addresses.append(("n", obj.id, *addr, lng, lat))
        elif obj.is_area():
            addr = _address(obj.tags)
            hood = _neighborhood_kind(obj.tags, levels)
            if addr is None and hood is None:
                continue
            try:
                geometry = json.loads(factory.create_multipolygon(obj))
            except RuntimeError:
                continue  # broken or incomplete multipolygon
            coords = geometry["coordinates"]
            if not coords:
                continue
            west, south, east, north = _bounds(coords)
            if not bbox.intersects(west, south, east, north):
                continue
            osm_type = "w" if obj.from_way() else "r"
            osm_id = obj.orig_id()
            if addr is not None:
                lng, lat = _ring_centroid(coords[0][0])
                addresses.append((osm_type, osm_id, *addr, lng, lat))
            if hood is not None:
                kind, level = hood
                neighborhoods.append((
                    osm_type, osm_id, obj.tags["name"], obj.tags.get("name:en"), kind, level,
                    json.dumps(geometry, separators=(",", ":")), west, south, east, north,
                ))

    with db:
        db.executemany(
            "INSERT INTO odbl_addresses (osm_type, osm_id, housenumber, street, postcode, city, lng, lat)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            addresses,
        )
        db.execute(
            "INSERT INTO odbl_addresses_rtree SELECT id, lng, lng, lat, lat FROM odbl_addresses"
        )
        db.execute("INSERT INTO odbl_addresses_fts(odbl_addresses_fts) VALUES ('rebuild')")
        for row in neighborhoods:
            cur = db.execute(
                "INSERT INTO odbl_neighborhoods (osm_type, osm_id, name, name_en, kind, admin_level, geometry)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                row[:7],
            )
            west, south, east, north = row[7:]
            db.execute(
                "INSERT INTO odbl_neighborhoods_rtree VALUES (?, ?, ?, ?, ?)",
                (cur.lastrowid, west, east, south, north),
            )
        meta = {
            "schema_version": str(SCHEMA_VERSION),
            "pipeline_repo": REPO_URL,
            "pipeline_version": __version__,
            "license": DATA_LICENSE,
            "attribution": ATTRIBUTION,
            "bbox": str(bbox),
            "osm_replication_timestamp": osm_timestamp or "",
        }
        db.executemany("INSERT INTO odbl_meta VALUES (?, ?)", meta.items())
    db.execute("VACUUM")
    db.close()
    return {"addresses": len(addresses), "neighborhoods": len(neighborhoods)}
