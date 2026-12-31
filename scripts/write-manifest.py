#!/usr/bin/env python3
"""Deterministically build or refresh manifest.json for an OpenVFR tile directory.

Features:
- Computes exact sha256 and byte size for every served GeoJSON/JSON/PMTiles/MEF file.
- Reads PMTiles v3 headers directly (byte 101 = maxZoom) — no external `pmtiles` binary required.
- Preserves existing `countries` dataset metadata and per-file `levels` entries.
- Rebuilds `airspace_classes[cc]` from `<cc>-airspace.geojson` when present.
- Sorts all JSON keys and honors `--timestamp` / `SOURCE_DATE_EPOCH` for byte-identical manifests.

Usage:
  python3 scripts/write-manifest.py --dir apps/web/public/tiles
  SOURCE_DATE_EPOCH=1767139200 python3 scripts/write-manifest.py --dir /path/to/tiles
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

SKIP_NAMES = {"manifest.json"}
INCLUDE_SUFFIXES = (".geojson", ".json", ".pmtiles", ".mef")
AIRSPACE_RE = re.compile(r"^([a-z]{2})-airspace\.geojson$")
CHUNK_SIZE = 1024 * 1024


def sha256_and_size(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        while True:
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def read_pmtiles_maxzoom(path: Path) -> int | None:
    """Read maxZoom (offset 101) from a PMTiles v3 header."""
    with path.open("rb") as f:
        hdr = f.read(127)
    if len(hdr) < 102 or hdr[:7] != b"PMTiles" or hdr[7] != 3:
        return None
    return int(hdr[101])


def is_served_file(path: Path) -> bool:
    name = path.name
    if not path.is_file() or name.startswith(".") or name in SKIP_NAMES:
        return False
    if name.endswith("-activation.json"):
        # Daily AUP/UUP files change intraday and are deliberately omitted from manifest.json.
        return False
    return name.endswith(INCLUDE_SUFFIXES)


def resolve_timestamp(explicit: str | None) -> str:
    if explicit:
        return explicit
    epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if epoch.isdigit():
        dt = datetime.datetime.fromtimestamp(int(epoch), tz=datetime.timezone.utc)
    else:
        dt = datetime.datetime.now(datetime.timezone.utc)
    return dt.replace(microsecond=0).isoformat()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=Path, required=True, help="Tile output directory containing served files")
    ap.add_argument("--timestamp", help="Explicit UTC ISO-8601 generated_at timestamp (overrides SOURCE_DATE_EPOCH)")
    args = ap.parse_args()

    tile_dir = args.dir
    if not tile_dir.is_dir():
        print(f"ERROR: directory not found: {tile_dir}", file=sys.stderr)
        return 1

    manifest_path = tile_dir / "manifest.json"
    old: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                old = loaded
        except Exception as exc:
            print(f"WARN: ignoring unreadable existing manifest.json: {exc}", file=sys.stderr)

    old_files = old.get("files") if isinstance(old.get("files"), dict) else {}
    countries = old.get("countries") if isinstance(old.get("countries"), dict) else {}
    airspace_classes: dict[str, list[str]] = {}
    if isinstance(old.get("airspace_classes"), dict):
        for cc, cls_list in old["airspace_classes"].items():
            if isinstance(cls_list, list):
                airspace_classes[cc] = sorted({str(c) for c in cls_list})

    files_out: dict[str, dict[str, Any]] = {}
    for path in sorted((p for p in tile_dir.iterdir() if is_served_file(p)), key=lambda p: p.name):
        sha, size = sha256_and_size(path)
        entry: dict[str, Any] = {"bytes": size, "sha256": sha}
        prev = old_files.get(path.name)
        if path.name.endswith(".pmtiles"):
            mz = read_pmtiles_maxzoom(path)
            if mz is not None:
                entry["maxzoom"] = mz
            elif isinstance(prev, dict) and isinstance(prev.get("maxzoom"), int):
                entry["maxzoom"] = prev["maxzoom"]
        if isinstance(prev, dict) and isinstance(prev.get("levels"), dict):
            entry["levels"] = prev["levels"]
        files_out[path.name] = entry

        m = AIRSPACE_RE.match(path.name)
        if m:
            cc = m.group(1)
            try:
                fc = json.loads(path.read_text(encoding="utf-8"))
                classes = sorted({
                    str((f.get("properties") or {}).get("class") or "").strip().upper()
                    for f in (fc.get("features") or [])
                    if (f.get("properties") or {}).get("class")
                })
                airspace_classes[cc] = classes
            except Exception as exc:
                print(f"WARN: could not read airspace classes from {path.name}: {exc}", file=sys.stderr)

    doc: dict[str, Any] = {
        "airspace_classes": dict(sorted(airspace_classes.items())),
        "countries": dict(sorted(countries.items())),
        "files": dict(sorted(files_out.items())),
        "generated_at": resolve_timestamp(args.timestamp),
    }
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    tmp = manifest_path.with_name(f".{manifest_path.name}.tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, manifest_path)
    print(f"[write-manifest] {len(files_out)} files -> {manifest_path} ({len(raw):,} bytes)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
