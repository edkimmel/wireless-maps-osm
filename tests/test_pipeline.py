"""End-to-end tests on the synthetic fixture (no network, no OSM data).

The tile tests need Java 25+ and the tiles jar (mvn -f tiles/pom.xml package). They are
skipped when either is missing, unless WMO_REQUIRE_TILES=1, which CI sets.
"""

from __future__ import annotations

import gzip
import json
import math
import os
import sqlite3
import struct
import zlib
from pathlib import Path

import pytest
import valhalla

from wireless_maps_osm.buildinfo import sha256
from wireless_maps_osm.cli import main
from wireless_maps_osm.fixture import (
    BBOX, CLUSTER, HORSESHOE, ORIGIN_LAT, ORIGIN_LNG, STEP_LAT, STEP_LNG, write_fixture,
)
from wireless_maps_osm.tiles import find_jar, find_java


def _tiles_available() -> bool:
    try:
        find_jar()
        find_java()
        return True
    except FileNotFoundError:
        return False


TILES = _tiles_available()
REQUIRE_TILES = os.environ.get("WMO_REQUIRE_TILES") == "1"


@pytest.fixture(scope="module")
def dist(tmp_path_factory) -> Path:
    if REQUIRE_TILES and not TILES:
        pytest.fail("WMO_REQUIRE_TILES=1 but the tiles jar or Java was not found")
    root = tmp_path_factory.mktemp("wmo")
    pbf = write_fixture(root / "fixture.osm.pbf")
    out = root / "dist"
    args = ["build", "--pbf", str(pbf), "--bbox", str(BBOX), "--out", str(out)]
    if not TILES:
        args.append("--no-tiles")
    assert main(args) == 0
    return out


# --- odbl.sqlite ------------------------------------------------------------------------

def test_address_prefix_search(dist: Path) -> None:
    db = sqlite3.connect(dist / "odbl.sqlite")
    rows = db.execute(
        "SELECT a.housenumber, a.street FROM odbl_addresses_fts f"
        " JOIN odbl_addresses a ON a.id = f.rowid"
        " WHERE odbl_addresses_fts MATCH ? ORDER BY bm25(odbl_addresses_fts), a.housenumber",
        ('"firs"*',),
    ).fetchall()
    assert sorted(rows) == [("10", "First Street"), ("20", "First Street"),
                            ("30", "First Street"), ("40", "First Street")]


def test_building_address_uses_area_centroid(dist: Path) -> None:
    db = sqlite3.connect(dist / "odbl.sqlite")
    osm_type, lng, lat = db.execute(
        "SELECT osm_type, lng, lat FROM odbl_addresses WHERE street = 'Main Avenue' AND housenumber = '100'"
    ).fetchone()
    assert osm_type == "w"
    # The building sits inside the block north-east of grid point (1, 1).
    assert ORIGIN_LNG + STEP_LNG < lng < ORIGIN_LNG + 2 * STEP_LNG
    assert ORIGIN_LAT + STEP_LAT < lat < ORIGIN_LAT + 2 * STEP_LAT


def test_address_rtree_matches_rows(dist: Path) -> None:
    db = sqlite3.connect(dist / "odbl.sqlite")
    (n,) = db.execute("SELECT count(*) FROM odbl_addresses").fetchone()
    (m,) = db.execute("SELECT count(*) FROM odbl_addresses_rtree").fetchone()
    assert n == m == 5


def _point_in_multipolygon(lng: float, lat: float, multipolygon: list) -> bool:
    def in_ring(ring: list) -> bool:
        inside = False
        for (x0, y0), (x1, y1) in zip(ring, ring[1:]):
            if (y0 > lat) != (y1 > lat) and lng < (x1 - x0) * (lat - y0) / (y1 - y0) + x0:
                inside = not inside
        return inside

    return any(in_ring(poly[0]) and not any(in_ring(h) for h in poly[1:]) for poly in multipolygon)


def _neighborhood_at(db: sqlite3.Connection, lng: float, lat: float) -> str | None:
    """Reference reverse geocode: R-Tree prefilter, then point-in-polygon."""
    rows = db.execute(
        "SELECT n.name, n.geometry FROM odbl_neighborhoods_rtree r"
        " JOIN odbl_neighborhoods n ON n.id = r.id"
        " WHERE r.min_lng <= ? AND r.max_lng >= ? AND r.min_lat <= ? AND r.max_lat >= ?",
        (lng, lng, lat, lat),
    ).fetchall()
    for name, geometry in rows:
        if _point_in_multipolygon(lng, lat, json.loads(geometry)["coordinates"]):
            return name
    return None


def test_reverse_geocode_neighborhoods(dist: Path) -> None:
    db = sqlite3.connect(dist / "odbl.sqlite")
    north = (ORIGIN_LNG + 1.5 * STEP_LNG, ORIGIN_LAT + 2.5 * STEP_LAT)
    south = (ORIGIN_LNG + 1.5 * STEP_LNG, ORIGIN_LAT + 0.5 * STEP_LAT)
    outside = (ORIGIN_LNG - 0.001, ORIGIN_LAT - 0.001)
    assert _neighborhood_at(db, *north) == "Northside"
    assert _neighborhood_at(db, *south) == "Southside"
    assert _neighborhood_at(db, *outside) is None
    kinds = dict(db.execute("SELECT name, kind FROM odbl_neighborhoods").fetchall())
    assert kinds == {"Northside": "neighbourhood", "Southside": "admin", "Horseshoe": "neighbourhood"}


def test_meta_records_license_and_source(dist: Path) -> None:
    db = sqlite3.connect(dist / "odbl.sqlite")
    meta = dict(db.execute("SELECT key, value FROM odbl_meta").fetchall())
    assert meta["license"] == "ODbL-1.0"
    assert meta["attribution"] == "© OpenStreetMap contributors"
    assert meta["pipeline_repo"] == "https://github.com/edkimmel/wireless-maps-osm"
    assert meta["osm_replication_timestamp"] == "2026-01-01T00:00:00Z"


# --- routing.tar ------------------------------------------------------------------------

@pytest.mark.parametrize("costing", ["pedestrian", "bicycle", "auto"])
def test_route_across_grid(dist: Path, tmp_path: Path, costing: str) -> None:
    config = valhalla.get_config(tile_extract=str(dist / "routing.tar"), tile_dir=str(tmp_path))
    actor = valhalla.Actor(config)
    result = actor.route({
        "locations": [
            {"lon": ORIGIN_LNG, "lat": ORIGIN_LAT},
            {"lon": ORIGIN_LNG + 3 * STEP_LNG, "lat": ORIGIN_LAT + 3 * STEP_LAT},
        ],
        "costing": costing,
        "units": "kilometers",
    })
    if isinstance(result, str):
        result = json.loads(result)
    summary = result["trip"]["summary"]
    # Corner to corner on the grid is at least the straight-line distance (~0.38 km).
    assert 0.35 < summary["length"] < 1.5
    assert result["trip"]["legs"][0]["maneuvers"]


# --- base.pmtiles -----------------------------------------------------------------------

def _pmtiles_metadata(path: Path) -> tuple[dict, dict]:
    data = path.read_bytes()
    assert data[:7] == b"PMTiles" and data[7] == 3
    meta_offset, meta_length = struct.unpack_from("<QQ", data, 24)
    compression = data[97]
    raw = data[meta_offset:meta_offset + meta_length]
    if compression == 2:
        raw = gzip.decompress(raw)
    elif compression not in (0, 1):
        raw = zlib.decompress(raw)
    header = {"min_zoom": data[100], "max_zoom": data[101],
              "tile_type": data[99], "addressed_tiles": struct.unpack_from("<Q", data, 72)[0]}
    return header, json.loads(raw)


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_tiles_schema_has_no_poi_layer(dist: Path) -> None:
    header, metadata = _pmtiles_metadata(dist / "base.pmtiles")
    assert header["tile_type"] == 1  # MVT
    assert header["addressed_tiles"] > 0
    layers = {layer["id"] for layer in metadata["vector_layers"]}
    assert {"transportation", "building", "landcover", "water", "place"} <= layers
    assert layers <= {"water", "waterway", "landcover", "landuse", "building", "transportation", "place"}
    assert "poi" not in layers
    assert "OpenStreetMap contributors" in metadata["attribution"]


def _tile_features(path: Path, zoom: int, layer: str) -> list[dict]:
    """Every feature of one layer at one zoom, with geometry converted to lng/lat."""
    import mapbox_vector_tile
    from pmtiles.reader import MmapSource, Reader, all_tiles

    features = []
    with path.open("rb") as f:
        reader = Reader(MmapSource(f))
        for (z, x, y), data in all_tiles(reader.get_bytes):
            if z != zoom:
                continue
            raw = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
            decoded = mapbox_vector_tile.decode(raw, default_options={"y_coord_down": True})
            if layer not in decoded:
                continue
            extent = decoded[layer]["extent"]
            n = 2 ** z

            def to_lnglat(pt, x=x, y=y, extent=extent, n=n):
                lng = (x + pt[0] / extent) / n * 360 - 180
                merc = math.pi * (1 - 2 * (y + pt[1] / extent) / n)
                return lng, math.degrees(math.atan(math.sinh(merc)))

            for feature in decoded[layer]["features"]:
                geometry = feature["geometry"]
                if geometry["type"] == "Point":
                    feature = {**feature, "lnglat": to_lnglat(geometry["coordinates"])}
                features.append(feature)
    return features


def _props(features: list[dict], **match) -> list[dict]:
    return [f["properties"] for f in features
            if all(f["properties"].get(k) == v for k, v in match.items())]


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_area_label_uses_innermost_point(dist: Path) -> None:
    labels = [f for f in _tile_features(dist / "base.pmtiles", 14, "place")
              if f["properties"].get("name") == "Horseshoe"]
    assert labels, "no Horseshoe label at z14"
    ring = [list(p) for p in HORSESHOE + [HORSESHOE[0]]]
    for label in labels:
        assert _point_in_multipolygon(*label["lnglat"], [[ring]])


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_place_label_grid_keeps_most_important(dist: Path) -> None:
    cluster = {name for name, _ in CLUSTER}
    by_population = [name for name, _ in sorted(CLUSTER, key=lambda c: -c[1])]
    for zoom in (12, 13):
        names = {p["name"] for p in _props(_tile_features(dist / "base.pmtiles", zoom, "place"))}
        # The cluster fills one grid cell; only the three most populous suburbs survive.
        assert names & cluster == set(by_population[:3]), zoom
    names = {p["name"] for p in _props(_tile_features(dist / "base.pmtiles", 14, "place"))}
    assert cluster <= names


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_transportation_attributes_are_zoom_gated(dist: Path) -> None:
    pm = dist / "base.pmtiles"
    z12 = _tile_features(pm, 12, "transportation")
    z13 = _tile_features(pm, 13, "transportation")
    z14 = _tile_features(pm, 14, "transportation")
    # Primary roads are named from z10, minor roads from z13.
    assert _props(z12, name="Main Avenue")
    assert _props(z12, **{"class": "minor"}) and not any("name" in p for p in _props(z12, **{"class": "minor"}))
    assert _props(z13, name="First Street")
    # subclass from z13, brunnel and layer from z12.
    assert not any("subclass" in p for p in _props(z12))
    assert all("subclass" in p for p in _props(z13))
    subway12 = _props(z12, **{"class": "subway"})
    assert subway12 and all(p.get("brunnel") == "tunnel" and p.get("layer") == -1 for p in subway12)
    # The footway (path) appears only at z14.
    assert not _props(z13, **{"class": "path"}) and _props(z14, **{"class": "path"})


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_road_shields_from_route_relations(dist: Path) -> None:
    main = _props(_tile_features(dist / "base.pmtiles", 14, "transportation"), name="Main Avenue")
    assert main
    for p in main:
        shields = [(p.get(f"route_{i}_network"), p.get(f"route_{i}_ref")) for i in (1, 2, 3, 4)]
        assert shields == [("US:I", "95"), ("US:US", "1"), ("US:MD", "355"), (None, None)]
    fourth = _props(_tile_features(dist / "base.pmtiles", 14, "transportation"), name="Fourth Street")
    assert fourth
    for p in fourth:
        assert [(p.get(f"route_{i}_network"), p.get(f"route_{i}_ref")) for i in (1, 2, 3)] == \
            [(None, "A1"), (None, "B2"), (None, None)]


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_transit_lines_from_route_relations(dist: Path) -> None:
    subway = _props(_tile_features(dist / "base.pmtiles", 14, "transportation"), **{"class": "subway"})
    assert subway
    for p in subway:
        assert p["transit_refs"] == "2;10;A;C"
        assert p["transit_colours"] == "#FF0000;#0039A6"


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_building_heights_only_at_max_zoom(dist: Path) -> None:
    pm = dist / "base.pmtiles"
    assert _props(_tile_features(pm, 14, "building"), levels=4)
    z13 = _props(_tile_features(pm, 13, "building"))
    assert not any("levels" in p for p in z13)


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_profile_logs_no_errors(tmp_path: Path, capfd) -> None:
    from wireless_maps_osm.tiles import build_tiles

    build_tiles(write_fixture(tmp_path / "fixture.osm.pbf"), tmp_path / "base.pmtiles", BBOX)
    out, err = capfd.readouterr()
    log = out + err
    assert "Finished in" in log
    # Planetiler logs profile exceptions as "ERR [stage] ..." and carries on, so check the log.
    assert "ERR [" not in log, log[log.index("ERR ["):][:2000]


# --- build-info.json --------------------------------------------------------------------

def test_build_info_checksums_and_offer(dist: Path) -> None:
    info = json.loads((dist / "build-info.json").read_text())
    assert info["pipeline"]["repo"] == "https://github.com/edkimmel/wireless-maps-osm"
    assert info["pipeline"]["tag"] == f"v{info['pipeline']['version']}"
    assert info["osm"]["extract_date"] == "2026-01-01"
    assert info["license"] == "ODbL-1.0"
    assert info["layer_config"] == ("default" if TILES else None)
    expected = {"odbl.sqlite", "routing.tar"} | ({"base.pmtiles", "layers.json"} if TILES else set())
    assert set(info["outputs"]) == expected
    for name, entry in info["outputs"].items():
        assert entry["sha256"] == sha256(dist / name)
        assert entry["bytes"] == (dist / name).stat().st_size


def test_cli_accepts_negative_bbox(tmp_path: Path) -> None:
    # Western-hemisphere bboxes start with "-", which argparse would read as an option.
    pbf = write_fixture(tmp_path / "fixture.osm.pbf")
    out = tmp_path / "dist"
    assert main(["build", "--pbf", str(pbf), "--bbox", "-77.12,38.79,-76.91,39.00", "--out", str(out),
                 "--no-tiles", "--no-routing"]) == 0
    assert json.loads((out / "build-info.json").read_text())["bbox"] == [-77.12, 38.79, -76.91, 39.0]


def test_python_and_java_versions_match() -> None:
    import re
    import tomllib

    root = Path(__file__).resolve().parents[1]
    py_version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    pom = (root / "tiles" / "pom.xml").read_text()
    java_version = re.search(r"<artifactId>wireless-maps-osm-tiles</artifactId>\s*<version>([^<]+)</version>", pom)
    assert java_version and java_version.group(1) == py_version



# --- layer config ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config" / "layers.json"


def test_default_layer_config_matches_schema() -> None:
    import jsonschema

    schema = json.loads((ROOT / "config" / "layers.schema.json").read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate(json.loads(DEFAULT_CONFIG.read_text()), schema)
    broken = json.loads(DEFAULT_CONFIG.read_text())
    broken["layers"]["building"]["attributes"]["colour"] = 14
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(broken, schema)


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_jar_bundles_default_config() -> None:
    from wireless_maps_osm.tiles import default_layer_config, validate_layer_config

    assert default_layer_config() == DEFAULT_CONFIG.read_text()
    assert validate_layer_config(None) == []
    assert validate_layer_config(DEFAULT_CONFIG) == []


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_invalid_layer_config_is_reported(tmp_path: Path) -> None:
    from wireless_maps_osm.tiles import validate_layer_config

    path = tmp_path / "layers.json"
    config = json.loads(DEFAULT_CONFIG.read_text())
    config["layers"]["water"]["minzoom"] = 20
    config["layers"]["transportation"]["classes"]["minor"]["match"].append("highway=primary")
    config["layers"]["place"]["attributes"]["wikidata"] = 10
    path.write_text(json.dumps(config))
    problems = validate_layer_config(path)
    assert any(p.startswith("/layers/water/minzoom must be 0-14") for p in problems), problems
    assert any('"highway=primary" is already in class primary' in p for p in problems), problems
    assert any('unknown attribute "wikidata"' in p for p in problems), problems

    config = json.loads(DEFAULT_CONFIG.read_text())
    config["layers"]["building"]["colour"] = "red"
    path.write_text(json.dumps(config))
    (problem,) = validate_layer_config(path)
    assert 'unknown key "colour" at /layers/building' in problem
    assert main(["check-config", str(path)]) == 2
    assert main(["check-config", str(DEFAULT_CONFIG)]) == 0


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_custom_layer_config_changes_tiles(dist: Path, tmp_path: Path) -> None:
    config = json.loads(DEFAULT_CONFIG.read_text())
    config["layers"]["building"]["attributes"]["levels"] = None
    config["layers"]["transportation"]["classes"]["minor"]["minzoom"] = 14
    config["layers"]["place"]["label_grid"]["limit"] = 1
    path = tmp_path / "layers.json"
    path.write_text(json.dumps(config))
    pbf = write_fixture(tmp_path / "fixture.osm.pbf")
    out = tmp_path / "custom.pmtiles"
    assert main(["tiles", "--pbf", str(pbf), "--bbox", str(BBOX), "--out", str(out),
                 "--layer-config", str(path)]) == 0

    assert _props(_tile_features(out, 14, "building")) and not _props(_tile_features(out, 14, "building"), levels=4)
    assert not _props(_tile_features(out, 13, "transportation"), **{"class": "minor"})
    assert _props(_tile_features(out, 14, "transportation"), **{"class": "minor"})
    cluster = {name for name, _ in CLUSTER}
    names = {p["name"] for p in _props(_tile_features(out, 13, "place"))}
    assert names & cluster == {"Cluster 5"}

    # The default build is unaffected, and --compare sees exactly which zooms changed.
    from wireless_maps_osm.stats import changed_tiles

    changes = changed_tiles(dist / "base.pmtiles", out)
    assert changes[13]["changed"] > 0 and changes[14]["changed"] > 0
    # Suburbs (and so the label grid) start at z11; nothing below that changes.
    assert changes[11]["changed"] > 0
    assert all(c["changed"] == 0 for z, c in changes.items() if z < 11)


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_preview_zoom_range(tmp_path: Path) -> None:
    pbf = write_fixture(tmp_path / "fixture.osm.pbf")
    out = tmp_path / "preview.pmtiles"
    assert main(["tiles", "--pbf", str(pbf), "--bbox", str(BBOX), "--out", str(out),
                 "--minzoom", "12", "--maxzoom", "13"]) == 0
    header, _ = _pmtiles_metadata(out)
    assert (header["min_zoom"], header["max_zoom"]) == (12, 13)


@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_worker_builds_many_in_one_jvm(dist: Path, tmp_path: Path) -> None:
    import subprocess

    from wireless_maps_osm.tiles import _jvm

    pbf = write_fixture(tmp_path / "fixture.osm.pbf")
    bad = tmp_path / "bad.json"
    config = json.loads(DEFAULT_CONFIG.read_text())
    config["layers"]["water"]["minzoom"] = 20
    bad.write_text(json.dumps(config))
    proc = subprocess.Popen([*_jvm(), "-jar", str(find_jar()), "--worker=true"], text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def reply() -> dict:
        for line in proc.stdout:
            if line.startswith("@@wmo-worker "):
                return json.loads(line[len("@@wmo-worker "):])
        raise AssertionError("worker exited")

    def request(id: str, **args: str) -> dict:
        proc.stdin.write(json.dumps({"id": id, "args": {"bounds": str(BBOX), "force": "true",
                                                          "tmpdir": str(tmp_path / id), **args}}) + "\n")
        proc.stdin.flush()
        return reply()

    try:
        assert reply() == {"ready": True}
        first = request("a", osm_path=str(pbf), output=str(tmp_path / "a.pmtiles"))
        assert first["ok"] and first["id"] == "a", first
        invalid = request("b", osm_path=str(pbf), output=str(tmp_path / "b.pmtiles"), layer_config=str(bad))
        assert not invalid["ok"] and any("/layers/water/minzoom" in p for p in invalid["problems"]), invalid
        checked = request("v", validate_only="true", layer_config=str(bad))
        assert checked["ok"] and any("/layers/water/minzoom" in p for p in checked["problems"]), checked
        assert request("w", validate_only="true", layer_config=str(DEFAULT_CONFIG))["problems"] == []
        missing = request("c", output=str(tmp_path / "c.pmtiles"))
        assert not missing["ok"] and "osm_path" in missing["error"], missing
        # A failed request doesn't stop the worker, and its builds match the command line's.
        again = request("d", osm_path=str(pbf), output=str(tmp_path / "d.pmtiles"))
        assert again["ok"], again
        assert (tmp_path / "d.pmtiles").read_bytes() == (dist / "base.pmtiles").read_bytes()
    finally:
        proc.stdin.close()
        assert proc.wait(timeout=60) == 0


# --- wmo stats ----------------------------------------------------------------------------

@pytest.mark.skipif(not TILES and not REQUIRE_TILES, reason="tiles jar or Java 25 not available")
def test_stats_report_and_budget(dist: Path, tmp_path: Path) -> None:
    from wireless_maps_osm.stats import check_budget, tile_stats

    report = tile_stats(dist / "base.pmtiles")
    assert sum(z["tiles"] for z in report["zooms"]) == report["addressed_tiles"]
    assert [z["zoom"] for z in report["zooms"]] == sorted(z["zoom"] for z in report["zooms"])
    z14 = report["zooms"][-1]
    assert z14["zoom"] == 14
    assert z14["p50"] <= z14["p95"] <= z14["max"] and z14["max_raw"] >= z14["max"]
    assert {"transportation", "building"} <= set(z14["layers"])
    assert abs(sum(v["share"] for v in z14["layers"].values()) - 1) < 0.01
    assert check_budget(report, {"default": {"max": 10_000_000}}) == []
    assert check_budget(report, {"14": {"max": 1}}) and check_budget(report, {"total_bytes": 1})

    budget = tmp_path / "budget.json"
    budget.write_text('{"default": {"max": 1}}')
    assert main(["stats", str(dist / "base.pmtiles"), "--budget", str(budget)]) == 1
    budget.write_text('{"default": {"max": 10000000}}')
    assert main(["stats", str(dist / "base.pmtiles"), "--json", str(tmp_path / "r.json"),
                 "--budget", str(budget)]) == 0
    assert json.loads((tmp_path / "r.json").read_text())["addressed_tiles"] == report["addressed_tiles"]

    from wireless_maps_osm.stats import format_comparison
    same = format_comparison(report, report)
    assert "+0%" in same and "z14 uncompressed bytes per layer" in same
    from wireless_maps_osm.stats import changed_tiles, format_changes
    assert format_changes(changed_tiles(dist / "base.pmtiles", dist / "base.pmtiles")).startswith("Tiles: all ")
    assert main(["stats", str(dist / "base.pmtiles"), "--compare", str(dist / "base.pmtiles"),
                 "--json", str(tmp_path / "c.json")]) == 0
    compared = json.loads((tmp_path / "c.json").read_text())
    assert compared["compare"]["report"]["file_bytes"] == compared["file_bytes"]
    assert compared["compare"]["changed_tiles"]["14"]["changed"] == 0
