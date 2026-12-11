"""Download GeoNames US data and reduce it to data/us_places.csv.

Run once by a developer; the application never downloads anything.
GeoNames data is licensed CC BY 4.0 (https://www.geonames.org).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import tempfile
import urllib.request
import zipfile
from collections.abc import Iterable, Iterator
from datetime import date
from pathlib import Path

SOURCE_URL = "https://download.geonames.org/export/dump/US.zip"
DATA = Path(__file__).resolve().parent.parent / "data"
COLUMNS = ("geonameid", "name", "ascii_name", "state", "latitude", "longitude", "population")
# Populated places that no longer exist: historical, abandoned, destroyed.
DEFUNCT = {"PPLH", "PPLQ", "PPLW"}


def reduce_dump(lines: Iterable[str]) -> Iterator[tuple[str, ...]]:
    """Keep current US populated places from the tab-separated GeoNames dump."""
    for line in lines:
        f = line.rstrip("\n").split("\t")
        if len(f) < 19 or f[6] != "P" or f[7] in DEFUNCT or f[8] != "US" or not f[10]:
            continue
        yield (f[0], f[1], f[2], f[10], f[4], f[5], f[14])


def main() -> None:
    """Download, reduce, and record where the result came from."""
    DATA.mkdir(exist_ok=True)
    with tempfile.TemporaryFile() as download:
        request = urllib.request.Request(SOURCE_URL, headers={"User-Agent": "fuel-route-api"})
        with urllib.request.urlopen(request, timeout=120) as response:
            while chunk := response.read(1 << 20):
                download.write(chunk)
        download.seek(0)
        source_hash = hashlib.sha256(download.read()).hexdigest()
        target = DATA / "us_places.csv"
        count = 0
        with zipfile.ZipFile(download) as archive, archive.open("US.txt") as raw:
            with target.open("w", encoding="utf-8", newline="") as out:
                writer = csv.writer(out)
                writer.writerow(COLUMNS)
                for row in reduce_dump(io.TextIOWrapper(raw, encoding="utf-8")):
                    writer.writerow(row)
                    count += 1
    metadata = {
        "source": SOURCE_URL,
        "licence": "CC BY 4.0",
        "downloaded": date.today().isoformat(),
        "source_sha256": source_hash,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "places": count,
    }
    (DATA / "us_places.meta.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    main()
