#!/usr/bin/env bash
# Download an OpenStreetMap extract from Geofabrik and verify it. Run from the repo root.
#
#   scripts/osm_download.sh                       # all of the US (~10 GB, slow)
#   scripts/osm_download.sh us/texas us/oklahoma  # chosen states only (recommended to start)
#
# Licence: ODbL 1.0, "© OpenStreetMap contributors". Geofabrik asks for reasonable use:
# download once, reuse the file (it is cached in data/raw/). Not for use with Nominatim.
set -euo pipefail
mkdir -p data/raw
BASE="https://download.geofabrik.de/north-america"
targets=("$@")
[ ${#targets[@]} -eq 0 ] && targets=("us")
for target in "${targets[@]}"; do
  name="${target##*/}"
  file="data/raw/${name}-latest.osm.pbf"
  url="$BASE/${target}-latest.osm.pbf"
  if [ -f "$file" ]; then echo "already have $file (delete it to refresh)"; continue; fi
  echo "Downloading $url"
  curl --fail --location --retry 3 --output "$file.part" "$url"
  curl --fail --silent --location "$url.md5" --output "$file.md5" || true
  if [ -s "$file.md5" ]; then
    expected=$(awk '{print $1}' "$file.md5")
    actual=$(md5sum "$file.part" | awk '{print $1}')
    [ "$expected" = "$actual" ] || { echo "MD5 mismatch for $file"; rm -f "$file.part"; exit 1; }
    echo "MD5 verified"
  else
    echo "warning: no md5 published; verify the file manually"
  fi
  mv "$file.part" "$file"
  sha256sum "$file"
done
echo "Next: python scripts/osm_extract.py data/raw/<file>.osm.pbf --out-dir data"
echo "      (for several state files, merge first: osmium merge a.pbf b.pbf -o data/raw/merged.osm.pbf)"
