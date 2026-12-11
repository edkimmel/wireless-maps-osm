"""wmo: build the OSM (ODbL) layers of a city package.

    wmo build --pbf city.osm.pbf --bbox W,S,E,N --out dist/
    wmo stats dist/base.pmtiles [--json report.json] [--budget budget.json] [--compare old.pmtiles]
    wmo fixture test.osm.pbf
    wmo version
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .bbox import BBox


def _build(args: argparse.Namespace) -> int:
    from .buildinfo import osm_replication_timestamp, write_build_info
    from .odbl_sqlite import build_odbl_sqlite

    pbf: Path = args.pbf
    if not pbf.is_file():
        print(f"error: {pbf} not found", file=sys.stderr)
        return 2
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    bbox: BBox = args.bbox
    timestamp = osm_replication_timestamp(pbf)
    if timestamp is None and args.extract_date is None:
        print("error: the extract has no replication timestamp; pass --extract-date YYYY-MM-DD",
              file=sys.stderr)
        return 2

    outputs: list[Path] = []
    print(f"[wmo] odbl.sqlite from {pbf.name}", flush=True)
    counts = build_odbl_sqlite(
        pbf, out / "odbl.sqlite", bbox, admin_levels=args.admin_levels, osm_timestamp=timestamp
    )
    outputs.append(out / "odbl.sqlite")
    print(f"[wmo]   {counts['addresses']} addresses, {counts['neighborhoods']} neighborhoods", flush=True)

    if not args.no_tiles:
        from .tiles import build_tiles

        print("[wmo] base.pmtiles (Planetiler)", flush=True)
        outputs.append(build_tiles(pbf, out / "base.pmtiles", bbox,
                                   water_polygons=args.water_polygons, max_heap=args.max_heap))

    if not args.no_routing:
        from .routing import build_routing

        print("[wmo] routing.tar (Valhalla)", flush=True)
        outputs.append(build_routing(pbf, out / "routing.tar"))

    info = write_build_info(out, pbf, bbox, outputs, osm_timestamp=timestamp,
                            extract_date=args.extract_date, counts=counts)
    print(f"[wmo] wrote {info}", flush=True)
    return 0


def _fixture(args: argparse.Namespace) -> int:
    from .fixture import BBOX, write_fixture

    write_fixture(args.path)
    print(f"wrote {args.path} (bbox {BBOX})")
    return 0


def _stats(args: argparse.Namespace) -> int:
    from .stats import run

    return run(args.pmtiles, json_out=args.json, budget_path=args.budget, compare=args.compare)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wmo", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="build base.pmtiles, odbl.sqlite, routing.tar and build-info.json")
    build.add_argument("--pbf", type=Path, required=True, help="OSM extract (.osm.pbf)")
    build.add_argument("--bbox", type=BBox.parse, required=True, help="west,south,east,north")
    build.add_argument("--out", type=Path, required=True, help="output directory")
    build.add_argument("--water-polygons", type=Path,
                       help="OSM water polygons zip (water-polygons-split-3857.zip) for coastlines")
    build.add_argument("--extract-date", help="YYYY-MM-DD, if the extract has no replication timestamp")
    build.add_argument("--admin-levels", type=lambda s: [int(x) for x in s.split(",")], default=[9, 10],
                       help="admin_level values treated as neighborhoods (default 9,10)")
    build.add_argument("--max-heap", help="JVM max heap for Planetiler, e.g. 4g")
    build.add_argument("--no-tiles", action="store_true", help="skip base.pmtiles")
    build.add_argument("--no-routing", action="store_true", help="skip routing.tar")
    build.set_defaults(func=_build)

    fixture = sub.add_parser("fixture", help="write the synthetic test extract")
    fixture.add_argument("path", type=Path)
    fixture.set_defaults(func=_fixture)

    stats = sub.add_parser("stats", help="per-zoom tile size statistics, with an optional budget check")
    stats.add_argument("pmtiles", type=Path)
    stats.add_argument("--json", type=Path, help="also write the full report as JSON")
    stats.add_argument("--budget", type=Path, help="budget JSON; exit 1 if any limit is exceeded")
    stats.add_argument("--compare", type=Path, help="an earlier build of the same area: print before -> after")
    stats.set_defaults(func=_stats)

    version = sub.add_parser("version", help="print the pipeline version")
    version.set_defaults(func=lambda _: print(__version__) or 0)

    args = parser.parse_args(_join_bbox(sys.argv[1:] if argv is None else argv))
    return args.func(args)


def _join_bbox(argv: list[str]) -> list[str]:
    """Rewrites `--bbox -77.1,38.8,...` as `--bbox=-77.1,38.8,...`.

    argparse reads a value that starts with "-" as an option unless it is a plain number,
    so a western or southern bbox would otherwise fail to parse.
    """
    out: list[str] = []
    it = iter(argv)
    for arg in it:
        if arg == "--bbox":
            value = next(it, None)
            out.append("--bbox" if value is None else f"--bbox={value}")
        else:
            out.append(arg)
    return out


if __name__ == "__main__":
    sys.exit(main())
