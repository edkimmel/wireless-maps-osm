# wireless-maps-osm

Builds the OpenStreetMap layers of an offline city map package from one OSM extract:

| Output | What it is | Built with |
| --- | --- | --- |
| `base.pmtiles` | Vector tiles for the base map (zoom 0–14) with **no POI layer** | [Planetiler](https://github.com/onthegomap/planetiler) (Java 25) |
| `odbl.sqlite` | Street addresses (FTS5 + R-Tree) and neighborhood polygons (R-Tree) | [pyosmium](https://osmcode.org/pyosmium/) + SQLite |
| `routing.tar` | Walking, cycling and driving graph | [Valhalla](https://github.com/valhalla/valhalla) via `pyvalhalla` |
| `layers.json` | The layer config the tiles were built with | [`config/layers.json`](config/layers.json) or `--layer-config` |
| `build-info.json` | Pipeline version, OSM extract date, bounding box, checksums | `wmo` |

The repo's only input is OSM data, and every tool it uses is open source. The schema is
described in [SCHEMA.md](SCHEMA.md).

The outputs are ODbL-licensed and must be credited "© OpenStreetMap contributors". See
[Using the outputs](#using-the-outputs) and [DATA_LICENSE.md](DATA_LICENSE.md).

## Quick start (container)

```sh
mkdir -p work && cd work
curl -LO https://download.geofabrik.de/europe/monaco-latest.osm.pbf
docker run --rm -v "$PWD:/data" ghcr.io/edkimmel/wireless-maps-osm:latest \
  build --pbf monaco-latest.osm.pbf --bbox 7.40,43.71,7.44,43.76 --out dist
```

Images are published for each `v*` tag. Pin a tag (for example `:v0.1.0`) in anything that
ships.

## Quick start (local)

Requires Java 25+, Maven, and Python 3.11+.

```sh
mvn -B -f tiles/pom.xml package          # → tiles/target/wireless-maps-osm-tiles.jar
python -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'
wmo build --pbf city.osm.pbf --bbox W,S,E,N --out dist
```

`wmo build` options:

| Option | Meaning |
| --- | --- |
| `--pbf` | OSM extract, e.g. from [Geofabrik](https://download.geofabrik.de/) or a city clip made with `osmium extract` |
| `--bbox` | `west,south,east,north`. Tiles are clipped to it; addresses and neighborhoods are filtered to it. |
| `--water-polygons` | [`water-polygons-split-3857.zip`](https://osmdata.openstreetmap.de/data/water-polygons.html), needed for sea in coastal cities |
| `--extract-date` | `YYYY-MM-DD`, required only when the extract has no replication timestamp |
| `--admin-levels` | `admin_level` values treated as neighborhoods (default `9,10`) |
| `--max-heap` | JVM heap for Planetiler, e.g. `4g` |
| `--layer-config` | A layer config to use instead of the bundled [`config/layers.json`](config/layers.json) (see [Layer config](#layer-config)) |
| `--no-tiles`, `--no-routing` | Skip a stage |

Environment: `WMO_TILES_JAR` (jar path), `WMO_JAVA` or `JAVA_HOME` (Java 25+).

## Layer config

[`config/layers.json`](config/layers.json) holds the tile settings: which OSM tags make
each layer's classes, each class's zooms, which attributes are emitted from which zoom,
simplification, and the place label grid. It is validated by
[`config/layers.schema.json`](config/layers.schema.json) (JSON Schema, for editors) and,
more strictly, by the tiles jar, which also catches zooms above `maxzoom` and a tag listed in
two classes. The jar bundles the file as its default. Logic that isn't a setting, such as
how water classes are derived, shield ranking, and innermost-point labels, stays in
[`BaseMapProfile.java`](tiles/src/main/java/io/github/edkimmel/wmo/BaseMapProfile.java).

```sh
wmo check-config my-layers.json                               # ok, or a list of problems (exit 2)
wmo tiles --pbf city.osm.pbf --bbox W,S,E,N --out preview.pmtiles \
  --layer-config my-layers.json [--minzoom 12 --maxzoom 14]   # tiles only, for quick previews
wmo stats preview.pmtiles --compare dist/base.pmtiles         # what the change did
```

For interactive tools that build many small areas, such as a map editor, the jar also runs
as a warm worker. Start it once and send one JSON request per line on stdin. `args` are the
jar's own command-line arguments without the leading `--`. Each request gets one reply line on
stdout, prefixed with `@@wmo-worker `, among Planetiler's log lines:

```sh
java -jar tiles/target/wireless-maps-osm-tiles.jar --worker=true
# <- @@wmo-worker {"ready":true}
# -> {"id":"b1","args":{"osm_path":"/abs/block.osm.pbf","output":"/abs/block.pmtiles","bounds":"W,S,E,N","layer_config":"/abs/layers.json","tmpdir":"/abs/tmp","force":"true"}}
# <- @@wmo-worker {"id":"b1","ok":true,"ms":340}
```

A failed request gets `"ok":false` with an `error` (and `problems` for an invalid layer
config) and the worker carries on. A request with `"validate_only":"true"` only checks its
`layer_config` and replies `"ok":true` with the `problems` found (an empty list when valid). After a fatal JVM error the worker reports it and exits
with status 3. On a small area a warm build takes about a third of the time of a fresh
`java -jar` run, and the output is byte-identical.

`wmo build` always writes the config it used to `dist/layers.json` and sets
`build-info.json`'s `layer_config` to `default` or `custom`. That file is part of the
method that makes the tiles: ship a custom one with your share-alike offer, or upstream it.

## Tile size report

```sh
wmo stats dist/base.pmtiles                         # per-zoom table: mean, p50/p90/p95/p99, max, top layers
wmo stats dist/base.pmtiles --json report.json      # full report, including per-layer bytes and feature counts
wmo stats dist/base.pmtiles --budget budget.json    # exit 1 if any limit is exceeded
wmo stats dist/base.pmtiles --compare old.pmtiles   # before -> after per zoom and layer, and which tiles changed
```

Sizes are compressed (gzip) bytes per tile, the amount a client reads from disk. Layer
shares are based on uncompressed bytes, the amount a client parses. The budget file format
is described in [`stats.py`](src/wireless_maps_osm/stats.py). CI publishes a report for
Washington, DC on every push (`size-report` job summary and artifact).

## Using the outputs

1. **Attribution.** Show "© OpenStreetMap contributors" wherever the data appears, such as
   on the map's attribution control. The tile metadata includes it.
2. **Share-alike offer.** Ship `pipeline.repo`, `pipeline.tag` and `osm.extract_date` from
   `build-info.json` with your product (for example on a "Data sources" screen) and keep
   that tag public. That tells anyone how to rebuild the same ODbL data. If
   `layer_config` is `custom`, also make that `layers.json` available (or commit it to
   this repo), since the tag alone no longer reproduces the tiles.
3. **Keep your data separate.** Copy the `odbl_*` tables as they are. Don't merge your own
   POIs or other data into them, and don't use them to edit your data. Combine the two only
   at query or render time. See [DATA_LICENSE.md](DATA_LICENSE.md).

## Development

```sh
mvn -B -f tiles/pom.xml package
WMO_REQUIRE_TILES=1 pytest
```

Tests run the whole pipeline on a **synthetic** extract (`wmo fixture`). It is generated
data, not OSM data, so it needs no network access and no ODbL notice. The tests check:

- address prefix search
- neighborhood reverse geocoding
- walking, cycling and driving routes through Valhalla
- the tile layer list, including that there is no POI layer
- `build-info.json` checksums

CI runs the same tests, then builds the container image and smoke-tests it.

## Releasing

1. Bump the version in `pyproject.toml` **and** `tiles/pom.xml`. A test fails if they differ.
2. Tag `vX.Y.Z` and push the tag. CI checks that the tag matches the version, then publishes
   `ghcr.io/edkimmel/wireless-maps-osm:vX.Y.Z` and `:latest`.

## Licence

- Code: [MIT](LICENSE).
- Data produced from OpenStreetMap: [ODbL 1.0](DATA_LICENSE.md).
