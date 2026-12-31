#!/usr/bin/env python3
"""Prepare a summits GeoJSON or GeoJSONSeq for tippecanoe with elevation-tiered minzoom.

Mirrors packages/shared/src/summitLayers.ts (SUMMIT_ZOOM_FILTER) so dense regional
archives are already thinned at z8-z11 instead of relying on tippecanoe's
--drop-smallest-as-needed (which is a no-op with --no-feature-limit /
--no-tile-size-limit and does not rank Point features meaningfully).

Usage:
  python3 scripts/tier-summits.py summits.clean.geojsonseq > summits.tiered.geojsonseq
  python3 scripts/tier-summits.py summits.clean.geojsonseq | \\
    tippecanoe -o sk-summits.mbtiles --force -q -Z8 -z12 -l summits -r1 \\
      --no-feature-limit --no-tile-size-limit
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter

MAX_ELEVATION_M = 9000.0
MIN_ZOOM = 8
MAX_ZOOM = 12


def summit_minzoom(props: dict) -> int:
    if props.get("kind") == "pass":
        return 11
    sort = props.get("sort")
    if isinstance(sort, (int, float)) and not isinstance(sort, bool) and math.isfinite(sort):
        elev_m = -float(sort)
    else:
        return MIN_ZOOM
    if elev_m >= 1800:
        return 8
    if elev_m >= 1500:
        return 9
    if elev_m >= 1200:
        return 10
    if elev_m >= 850:
        return 11
    return 12


def iter_features(stream):
    first = stream.read(1)
    while first and first.isspace():
        first = stream.read(1)
    if not first:
        return
    rest = stream.read()
    text = first + rest
    if first == "{":
        try:
            obj = json.loads(text)
            if obj.get("type") == "FeatureCollection":
                yield from obj.get("features", [])
                return
            if obj.get("type") == "Feature":
                yield obj
                return
        except json.JSONDecodeError:
            pass
    for line in text.splitlines():
        line = line.strip().lstrip("\x1e")
        if not line:
            continue
        feat = json.loads(line)
        if feat.get("type") == "Feature":
            yield feat


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", nargs="?", help="Input GeoJSON or GeoJSONSeq path (defaults to stdin)")
    ap.add_argument("--output", "-o", help="Output GeoJSONSeq path (defaults to stdout)")
    ap.add_argument("--layer", default="summits", help="Vector tile source-layer name (default: summits)")
    ap.add_argument("--max-elevation-m", type=float, default=MAX_ELEVATION_M, help="Drop features above this elevation (default: 9000)")
    args = ap.parse_args()

    in_f = open(args.input, "r", encoding="utf-8") if args.input else sys.stdin
    out_f = open(args.output, "w", encoding="utf-8") if args.output else sys.stdout
    counts: Counter[int] = Counter()
    dropped = 0
    rows: list[tuple[tuple, dict]] = []
    try:
        for feat in iter_features(in_f):
            props = feat.get("properties") or {}
            sort = props.get("sort")
            sort_num = 0.0
            if isinstance(sort, (int, float)) and not isinstance(sort, bool) and math.isfinite(sort):
                sort_num = float(sort)
                if -sort_num > args.max_elevation_m:
                    dropped += 1
                    continue
            mz = max(MIN_ZOOM, min(MAX_ZOOM, summit_minzoom(props)))
            tc = dict(feat.get("tippecanoe") or {})
            tc["minzoom"] = mz
            tc["layer"] = args.layer
            feat["tippecanoe"] = tc
            counts[mz] += 1
            coords = (feat.get("geometry") or {}).get("coordinates") or [0.0, 0.0]
            key = (
                mz,
                sort_num,
                float(coords[1]) if len(coords) >= 2 else 0.0,
                float(coords[0]) if len(coords) >= 1 else 0.0,
                str(props.get("kind") or ""),
                str(props.get("tm") or props.get("m") or ""),
            )
            rows.append((key, feat))
        rows.sort(key=lambda item: item[0])
        for _, feat in rows:
            out_f.write(json.dumps(feat, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n")
    finally:
        if args.input:
            in_f.close()
        if args.output:
            out_f.close()

    total = sum(counts.values())
    summary = ", ".join(f"z{z}: {counts[z]}" for z in range(MIN_ZOOM, MAX_ZOOM + 1))
    print(f"[tier-summits] wrote {total} features ({summary}); dropped {dropped} above {args.max_elevation_m:.0f} m", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
