# Output schema

Schema version 1. Coordinates are WGS84 `[lng, lat]`.

## base.pmtiles

PMTiles v3, Mapbox Vector Tiles, zoom 0–14. Built by the Planetiler profile in
[`tiles/`](tiles/src/main/java/io/github/edkimmel/wmo/BaseMapProfile.java).

**There is deliberately no POI layer.** Shops, restaurants and other points of interest are
left out so an app can draw its own POIs from its own data, without duplicates and without
mixing them with OSM data.

| Layer | Geometry | Attributes | Min zoom |
| --- | --- | --- | --- |
| `water` | polygon | `class` (`ocean`, `lake`, `river`, `reservoir`, `basin`, `pond`), `name` | 6 (ocean from 0) |
| `waterway` | line | `class` (`river`, `canal`, `stream`, `drain`, `ditch`), `name` | 8 (rivers, canals), 13 |
| `landcover` | polygon | `class` (`park`, `pitch`, `grass`, `wood`, `cemetery`, `sand`, `wetland`) | 10 |
| `landuse` | polygon | `class` (`residential`, `commercial`, `retail`, `industrial`, `railway`, `construction`, `education`) | 11 |
| `building` | polygon | `height`, `min_height`, `levels` (numbers, when tagged) | 13 |
| `transportation` | line | `class` (`motorway`, `trunk`, `primary`, `secondary`, `tertiary`, `minor`, `service`, `path`, `rail`, `subway`, `light_rail`, `tram`, `monorail`, `ferry`), `subclass` (raw `highway`/`railway` value), `name`, `name_en`, `ref`, `oneway` (1), `brunnel` (`bridge`, `tunnel`), `layer` | 5 (motorway, trunk) to 14 (paths) |
| `place` | point | `class` (`city`, `town`, `village`, `hamlet`, `suburb`, `quarter`, `neighbourhood`, `island`), `name`, `name_en`, `population` | 4 (city) to 13 (neighbourhood) |

Ocean polygons come only from the optional `--water-polygons` input
(`water-polygons-split-3857.zip` from osmdata.openstreetmap.de, which is itself derived
from OSM). Without it, coastal cities have no sea.

## odbl.sqlite

SQLite with FTS5 and R-Tree. Every table is prefixed `odbl_`.

| Table | Purpose |
| --- | --- |
| `odbl_meta` | `schema_version`, `pipeline_repo`, `pipeline_version`, `license`, `attribution`, `bbox`, `osm_replication_timestamp` |
| `odbl_addresses` | `id`, `osm_type` (`n`/`w`/`r`), `osm_id`, `housenumber`, `street` (`addr:street`, or `addr:place` when there is no street), `postcode`, `city`, `lng`, `lat`. Buildings and other areas use their outer ring's centroid. |
| `odbl_addresses_fts` | FTS5 index (external content) over `housenumber`, `street`, `postcode`, `city`. Tokenizer `unicode61 remove_diacritics 2`, prefix indexes 1–3. |
| `odbl_addresses_rtree` | R-Tree on address points |
| `odbl_neighborhoods` | `id`, `osm_type`, `osm_id`, `name`, `name_en`, `kind` (`neighbourhood`, `suburb`, `quarter`, `borough` or `admin`), `admin_level`, `geometry` (GeoJSON MultiPolygon) |
| `odbl_neighborhoods_rtree` | R-Tree on neighborhood bounding boxes |

Neighborhoods are areas tagged `place=neighbourhood|suburb|quarter|borough`, or
`boundary=administrative` with an `admin_level` in `--admin-levels` (default `9,10`). Place
*nodes* aren't included, because a point can't be used for reverse geocoding.

Example queries:

```sql
-- Address search, prefix match
SELECT a.* FROM odbl_addresses_fts f JOIN odbl_addresses a ON a.id = f.rowid
WHERE odbl_addresses_fts MATCH '"main"* "12"*' ORDER BY bm25(odbl_addresses_fts) LIMIT 20;

-- Reverse geocode: R-Tree candidates, then point-in-polygon on `geometry` in your code
SELECT n.name, n.geometry FROM odbl_neighborhoods_rtree r JOIN odbl_neighborhoods n ON n.id = r.id
WHERE r.min_lng <= :lng AND r.max_lng >= :lng AND r.min_lat <= :lat AND r.max_lat >= :lat;
```

## routing.tar

A Valhalla tile extract, built with the Valhalla version pinned by `pyvalhalla`. It supports
the `pedestrian`, `bicycle` and `auto` costings. It has no admin or time zone data and no
transit. Load it by setting `mjolnir.tile_extract` to the file.

## build-info.json

```json
{
  "pipeline": { "repo": "...", "version": "0.1.0", "tag": "v0.1.0", "commit": "..." },
  "osm": { "source_file": "...", "replication_timestamp": "...", "extract_date": "YYYY-MM-DD" },
  "bbox": [west, south, east, north],
  "license": "ODbL-1.0",
  "attribution": "© OpenStreetMap contributors",
  "built_at": "...",
  "outputs": { "base.pmtiles": { "sha256": "...", "bytes": 0 } },
  "counts": { "addresses": 0, "neighborhoods": 0 }
}
```
