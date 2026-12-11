"""Writes a small synthetic .osm.pbf for tests and CI.

The data is invented, not taken from OpenStreetMap, so it carries no ODbL obligations and
can be generated anywhere without network access. It contains:

* a street grid with names, a footway, and a subway line under the grid;
* road route relations on Main Avenue (shields) and transit route relations on the subway;
* address nodes and a building with an address;
* a park and a lake;
* neighborhoods: a closed way, a boundary relation, and a U-shaped closed way whose
  centroid falls outside it (label placement must use the innermost point instead);
* a cluster of suburb nodes for the place label grid.
"""

from __future__ import annotations

from pathlib import Path

import osmium
from osmium.osm.mutable import Node, Relation, Way

from .bbox import BBox

# A 4 x 4 street grid, roughly 1 km across. The location is arbitrary.
ORIGIN_LNG, ORIGIN_LAT = 10.0, 50.0
STEP_LNG, STEP_LAT = 0.003, 0.002
BBOX = BBox(ORIGIN_LNG - 0.002, ORIGIN_LAT - 0.002, ORIGIN_LNG + 0.011, ORIGIN_LAT + 0.008)
TIMESTAMP = "2026-01-01T00:00:00Z"

STREETS = ["First Street", "Second Street", "Third Street", "Fourth Street"]  # west-east
AVENUES = ["Alder Avenue", "Main Avenue", "Cedar Avenue", "Dogwood Avenue"]  # south-north

# Road routes on Main Avenue, deliberately out of order; the profile ranks them by network
# and keeps three. The bus route must be ignored.
MAIN_AVENUE_ROUTES = [
    {"type": "route", "route": "road", "network": "US:MD:Montgomery", "ref": "CR 5"},
    {"type": "route", "route": "road", "network": "US:MD", "ref": "355"},
    {"type": "route", "route": "road", "network": "US:US", "ref": "1"},
    {"type": "route", "route": "road", "network": "US:I", "ref": "95"},
    {"type": "route", "route": "bus", "network": "Testville Transit", "ref": "B7"},
    {"type": "route", "name": "Route relation with no route tag"},  # real data has these
]
# Way-level ref with no route relations: shields fall back to the split ref.
FOURTH_STREET_REF = "A1;B2"
# Subway lines through one tunnel way; A and C share a colour written two ways.
SUBWAY_ROUTES = [
    {"type": "route", "route": "subway", "ref": "C", "colour": "#0039a6", "name": "C Line"},
    {"type": "route", "route": "subway", "ref": "10", "colour": "#F00", "name": "10 Line"},
    {"type": "route", "route": "subway", "ref": "A", "colour": "#0039A6", "name": "A Line"},
    {"type": "route", "route": "subway", "ref": "2", "name": "2 Line"},
]

# U-shaped neighbourhood east of the grid, opening north: thin arms, so its centroid lies
# in the gap between them, outside the polygon.
HORSESHOE = [
    (10.0092, 50.0005), (10.0108, 50.0005), (10.0108, 50.0055), (10.0104, 50.0055),
    (10.0104, 50.0009), (10.0096, 50.0009), (10.0096, 50.0055), (10.0092, 50.0055),
]

# Five suburbs close together (one label grid cell at z12-13), with rising population.
CLUSTER = [(f"Cluster {n}", 1000 * n) for n in range(1, 6)]
CLUSTER_ORIGIN = (10.0040, 50.0050)


def _grid(i: int, j: int) -> tuple[float, float]:
    return ORIGIN_LNG + i * STEP_LNG, ORIGIN_LAT + j * STEP_LAT


def write_fixture(path: Path) -> Path:
    path.unlink(missing_ok=True)
    nodes: list[Node] = []
    ways: list[Way] = []
    relations: list[Relation] = []
    next_node = iter(range(1, 10_000))
    next_way = iter(range(1, 1_000))

    def node(lng: float, lat: float, tags: dict | None = None) -> int:
        nid = next(next_node)
        nodes.append(Node(id=nid, version=1, timestamp=TIMESTAMP, location=(lng, lat), tags=tags or {}))
        return nid

    def way(refs: list[int], tags: dict) -> int:
        wid = next(next_way)
        ways.append(Way(id=wid, version=1, timestamp=TIMESTAMP, nodes=refs, tags=tags))
        return wid

    def ring(points: list[tuple[float, float]]) -> list[int]:
        ids = [node(lng, lat) for lng, lat in points]
        return ids + [ids[0]]

    grid = {(i, j): node(*_grid(i, j)) for i in range(4) for j in range(4)}

    for j, name in enumerate(STREETS):
        way([grid[(i, j)] for i in range(4)], {"highway": "residential", "name": name})
    for i, name in enumerate(AVENUES):
        highway = "primary" if name == "Main Avenue" else "residential"
        way([grid[(i, j)] for j in range(4)], {"highway": highway, "name": name})
    way([grid[(0, 0)], grid[(1, 1)], grid[(2, 2)]], {"highway": "footway"})
    main_avenue = 4 + AVENUES.index("Main Avenue") + 1  # ways 1-4 are streets, 5-8 avenues
    fourth_street = STREETS.index("Fourth Street") + 1
    for w in ways:
        if w.id == fourth_street:
            w.tags = {**w.tags, "ref": FOURTH_STREET_REF}
    assert next(w for w in ways if w.id == main_avenue).tags["name"] == "Main Avenue"

    # A subway in a tunnel along the middle of the grid's second row of blocks.
    subway = way([node(*_grid(0, 1.5)), node(*_grid(3, 1.5))],
                 {"railway": "subway", "tunnel": "yes", "layer": "-1"})

    next_relation = iter(range(100, 1_000))
    for tags in MAIN_AVENUE_ROUTES:
        relations.append(Relation(id=next(next_relation), version=1, timestamp=TIMESTAMP,
                                  members=[("w", main_avenue, "")], tags=tags))
    for tags in SUBWAY_ROUTES:
        relations.append(Relation(id=next(next_relation), version=1, timestamp=TIMESTAMP,
                                  members=[("w", subway, "")], tags=tags))

    # Address nodes along First Street (j = 0), offset slightly north of the street.
    for n, i in enumerate((0.25, 0.75, 1.25, 1.75), start=1):
        lng, lat = _grid(0, 0)
        node(lng + i * STEP_LNG, lat + 0.0002, {
            "addr:housenumber": str(10 * n), "addr:street": "First Street",
            "addr:postcode": "10001", "addr:city": "Testville",
        })

    # A building with an address, inside the block between Main and Cedar avenues.
    lng, lat = _grid(1, 1)
    way(ring([(lng + 0.0005, lat + 0.0005), (lng + 0.0015, lat + 0.0005),
              (lng + 0.0015, lat + 0.0012), (lng + 0.0005, lat + 0.0012)]),
        {"building": "yes", "building:levels": "4",
         "addr:housenumber": "100", "addr:street": "Main Avenue", "addr:city": "Testville"})

    # A park and a lake.
    lng, lat = _grid(2, 2)
    way(ring([(lng + 0.0003, lat + 0.0003), (lng + 0.0027, lat + 0.0003),
              (lng + 0.0027, lat + 0.0017), (lng + 0.0003, lat + 0.0017)]),
        {"leisure": "park", "name": "Grid Park"})
    way(ring([(lng + 0.0010, lat + 0.0007), (lng + 0.0020, lat + 0.0007),
              (lng + 0.0015, lat + 0.0013)]),
        {"natural": "water", "name": "Grid Pond"})

    # Northside: the north half of the grid, as a closed way tagged place=neighbourhood.
    (w0, s0), (e0, n0) = _grid(0, 2), _grid(3, 3)
    way(ring([(w0, s0), (e0, s0), (e0, n0), (w0, n0)]),
        {"place": "neighbourhood", "name": "Northside", "name:en": "Northside"})

    # Southside: the south half, as an admin_level=10 boundary relation with one outer way.
    (w1, s1), (e1, n1) = _grid(0, 0), _grid(3, 2)
    outer = way(ring([(w1, s1), (e1, s1), (e1, n1), (w1, n1)]), {})
    relations.append(Relation(
        id=1, version=1, timestamp=TIMESTAMP,
        members=[("w", outer, "outer")],
        tags={"type": "boundary", "boundary": "administrative", "admin_level": "10", "name": "Southside"},
    ))

    node(*_grid(1, 2), {"place": "suburb", "name": "Testville Center"})

    way(ring(HORSESHOE), {"place": "neighbourhood", "name": "Horseshoe"})

    lng, lat = CLUSTER_ORIGIN
    for n, (name, population) in enumerate(CLUSTER):
        node(lng + 0.0001 * n, lat + 0.00005 * n,
             {"place": "suburb", "name": name, "population": str(population)})

    header = osmium.io.Header()
    header.set("generator", "wireless-maps-osm fixture")
    header.set("osmosis_replication_timestamp", TIMESTAMP)
    header.add_box(osmium.osm.Box(osmium.osm.Location(BBOX.west, BBOX.south),
                                  osmium.osm.Location(BBOX.east, BBOX.north)))
    with osmium.SimpleWriter(str(path), header=header) as writer:
        for n in nodes:
            writer.add_node(n)
        for w in ways:
            writer.add_way(w)
        for r in sorted(relations, key=lambda r: r.id):
            writer.add_relation(r)
    return path
