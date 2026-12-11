#!/usr/bin/env bash
# Fetch an OSM extract for CI, trying mirrors in order.
#
#   scripts/fetch-extract.sh OUT.osm.pbf W,S,E,N URL [URL...]
#
# 1. Each URL in the order given. A download counts only if it is a real PBF (it starts
#    with an OSMHeader blob), not an HTML error page.
# 2. If every URL fails: the Overpass API for the bbox, converted to PBF with osmium-tool.
#    Overpass data has no replication timestamp, so build-info records none.
# 3. If that fails too and OUT already exists (a refresh was forced), keep it with a warning.
#
# An OUT that already exists is used as is (CI restores it from a weekly cache), so every run
# in a week measures the same data: mirrors differ in coverage, so switching between them
# would change tile sizes. Set FETCH_EXTRACT_REFRESH=1 to download anyway. The source URL is
# recorded in OUT.source.
set -uo pipefail

out=$1 bbox=$2
shift 2
tmp="$out.part"
mkdir -p "$(dirname "$out")"

is_pbf() {
  # A PBF starts with a 4-byte header length, then a BlobHeader whose type is "OSMHeader".
  [ -s "$1" ] && head -c 64 "$1" | grep -aq OSMHeader
}

if [ "${FETCH_EXTRACT_REFRESH:-0}" != 1 ] && is_pbf "$out"; then
  echo "fetch-extract: using cached $out ($(stat -c %s "$out") bytes, from $(cat "$out.source" 2>/dev/null || echo 'unknown source'))" >&2
  exit 0
fi

for url in "$@"; do
  echo "fetch-extract: trying $url" >&2
  if curl -fsSL --retry 2 --retry-all-errors --connect-timeout 20 -o "$tmp" "$url" && is_pbf "$tmp"; then
    mv "$tmp" "$out"
    echo "$url" > "$out.source"
    echo "fetch-extract: got $(stat -c %s "$out") bytes from $url" >&2
    exit 0
  fi
  echo "fetch-extract: failed: $url" >&2
done

if command -v osmium >/dev/null; then
  IFS=, read -r w s e n <<<"$bbox"
  query="[out:xml][timeout:900][maxsize:4000000000];(nwr($s,$w,$n,$e););(._;>;);out meta;"
  for api in https://overpass-api.de/api/interpreter https://overpass.private.coffee/api/interpreter; do
    echo "fetch-extract: trying Overpass $api for $bbox" >&2
    if curl -fsS --retry 2 --retry-all-errors --connect-timeout 20 --max-time 1800 \
        --data-urlencode "data=$query" -o "$tmp.osm" "$api" \
        && osmium sort --overwrite -o "$tmp" "$tmp.osm" && is_pbf "$tmp"; then
      rm -f "$tmp.osm"
      mv "$tmp" "$out"
      echo "overpass:$api bbox=$bbox" > "$out.source"
      echo "fetch-extract: got $(stat -c %s "$out") bytes from Overpass" >&2
      exit 0
    fi
    echo "fetch-extract: failed: Overpass $api" >&2
  done
fi
rm -f "$tmp" "$tmp.osm"

if is_pbf "$out"; then
  echo "::warning::fetch-extract: every source failed; using the cached $out ($(stat -c %s "$out") bytes)" >&2
  exit 0
fi
echo "::error::fetch-extract: could not fetch $out from any source" >&2
exit 1
