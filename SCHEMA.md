# Output schema

Schema version 1. Coordinates are WGS84 `[lng, lat]`.

## base.pmtiles

PMTiles v3, Mapbox Vector Tiles, zoom 0–14. Built by the Planetiler profile in
[`tiles/`](tiles/src/main/java/io/github/edkimmel/wmo/BaseMapProfile.java). The classes,
zooms, attribute gates and simplification below are the defaults in
[`config/layers.json`](config/layers.json); a build with another layer config can differ
(its `layers.json` ships alongside the tiles).

**There is deliberately no POI layer.** Shops, restaurants and other points of interest are
left out so an app can draw its own POIs from its own data, without duplicates and without
mixing them with OSM data.

Every attribute is on an allowlist. Most are emitted only from the zoom where a style
would use them (the "from zN" notes): dropping attributes at lower zooms keeps those tiles
small and lets neighbouring features merge. Missing values are omitted, never empty.

| Layer | Geometry | Attributes | Min zoom |
| --- | --- | --- | --- |
| `water` | polygon | `class` (`ocean`, `lake`, `river`, `reservoir`, `basin`, `pond`); `name` from z12 | 6 (ocean from 0) |
| `waterway` | line | `class` (`river`, `canal`, `stream`, `drain`, `ditch`); `name` from z13 | 8 (rivers, canals), 13 |
| `landcover` | polygon | `class` (`park`, `pitch`, `grass`, `wood`, `cemetery`, `sand`, `wetland`) | 10 |
| `landuse` | polygon | `class` (`residential`, `commercial`, `retail`, `industrial`, `railway`, `construction`, `education`) | 11 |
| `building` | polygon | z14 only: `height`, `min_height`, `levels` (numbers, when tagged) | 13 |
| `transportation` | line | see below | 5 (motorway, trunk) to 14 (paths) |
| `place` | point | `class` (`city`, `town`, `village`, `hamlet`, `suburb`, `quarter`, `neighbourhood`, `island`), `name`, `name_en`, `population` | 4 (city) to 13 (neighbourhood) |

### transportation

| Attribute | Values | From zoom |
| --- | --- | --- |
| `class` | `motorway`, `trunk`, `primary`, `secondary`, `tertiary`, `minor`, `service`, `path`, `rail`, `subway`, `light_rail`, `tram`, `monorail`, `ferry` | always |
| `name`, `name_en` | street or line name | 10 (motorway, trunk, primary), 12 (secondary, tertiary, rail, transit, ferry), 13 (minor), 14 (service, path) |
| `subclass` | raw `highway` or `railway` value | 13 |
| `brunnel` | `bridge`, `tunnel` | 12 |
| `layer` | integer | 12 |
| `oneway` | `1` | 14 |
| `route_1_network` … `route_3_network`, `route_1_ref` … `route_3_ref` | road shields, see below | always |
| `transit_refs`, `transit_colours` | rail and transit lines, see below | 12 |

**Road shields.** A road's shields come from the `type=route` + `route=road` relations it
belongs to, ranked Interstate (`US:I`), then US routes (`US:US`), then state routes
(`US:XX`), then other networks, then by route number. The top three become
`route_N_network` (the relation's `network`, e.g. `US:I`) and `route_N_ref` (its `ref`,
e.g. `95`), so a style can pick a shield image from the network and draw the ref on it. A
road in no route relation falls back to its own `ref` tag, split on `;`, with no network.
Bus routes are ignored.

**Transit lines.** Rail and transit ways list the `subway`, `light_rail`, `tram`, `train`
and `monorail` route relations they carry: `transit_refs` is the sorted, `;`-separated
refs (numbers first, e.g. `2;10;A;C`, at most 8), and `transit_colours` the distinct
relation `colour` values as `#RRGGBB`, in the same order (named colours are dropped).

**Draw order.** Features carry a sort key: within `transportation`, by `layer`, then by
road importance (paths first, motorways last), so a style that draws in feature order gets
bridges and big roads on top.

### place labels

Area places (e.g. a neighbourhood mapped as a polygon) are labelled at the polygon's
*innermost point* (pole of inaccessibility), which always lies inside it, rather than at
its centroid, which can fall outside a concave shape. Below z14 the labels are thinned with
a grid: in each 128 px cell, only the 3 most important labels are kept, ranked by class
(city > town > suburb > village, quarter > island, neighbourhood > hamlet) and then
population. At z14 every place is kept and the client's collision detection decides.

### Simplification

Below z14, polygons are simplified at 0.5 px and lines at 0.25 px (z14 keeps full detail,
because the client overzooms it). Buildings smaller than 4 px are dropped below z14
(1 px at z14), other polygons smaller than 2 px at every zoom. Below z14, lines with
identical attributes are merged and overlapping polygons of the same class are unioned.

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
