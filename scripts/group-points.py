#!/usr/bin/env python3
"""Deterministically pre-group obstacles or landmarks across zoom levels 8..15.

Matches the exact contract in packages/shared/src/pointSymbolStyle.ts:
  - n<z> (z = 8..15): feature is drawn at zoom z and represents this many
    features of the same kind (itself included). Missing means another nearby
    representative stands for it (or it does not appear yet at z). Every
    feature receives `n15` so clients detect a grouped archive.
  - t<z> (obstacles only): highest top AMSL (ft) among the group's members, set
    when another member reaches strictly higher than the representative.
  - e<z> (obstacles only): 1 when that highest top rests on an estimated height.

Groups strictly within the same `kind` (and landmarks with `mast_type == "lighting"`
form their own sub-kind). Obstacles use a 2 NM (3,704 m) max grouping radius and
rank by highest effective top AMSL so the tallest hazard always represents the
group. Landmarks rank known >= 60 m first, then named ones.

All outputs are stably sorted and serialized with sort_keys=True so identical
inputs always produce byte-identical GeoJSON.

Usage:
  python3 scripts/group-points.py obstacles at-obstacles.geojson -o at-obstacles.grouped.geojson
  python3 scripts/group-points.py landmarks sk-landmarks.geojson -o sk-landmarks.geojson
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

FT_PER_M = 3.28084
MAX_OBS_RADIUS_M = 3704.0  # 2 NM (matches pointSymbolStyle.ts)
MAX_LMK_RADIUS_M = 5000.0
FIRST_ZOOM = 8
LAST_ZOOM = 15

# Mirror of packages/shared/src/obstacleHeights.ts ESTIMATED_HEIGHT_M
ESTIMATED_HEIGHT_M: dict[str, float] = {
    "wind_turbine": 200.0,
    "tower": 91.0,
    "mast": 91.0,
    "chimney": 55.0,
    "building": 40.0,
    "water_tower": 30.0,
    "church": 25.0,
    "windmill": 20.0,
    "lighthouse": 25.0,
}
DEFAULT_ESTIMATED_HEIGHT_M = 60.0

EARTH_M_PER_DEG_LAT = 110_574.0
EARTH_M_PER_DEG_LON_EQ = 111_320.0
MERCATOR_M_PER_PX_Z0 = 156_543.03392


def _as_float(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
        return float(val)
    if isinstance(val, str):
        try:
            v = float(val.strip())
            return v if math.isfinite(v) else None
        except ValueError:
            return None
    return None


def effective_height_m(props: dict[str, Any]) -> tuple[float, bool]:
    known = _as_float(props.get("height_m"))
    if known is not None and known > 0:
        return (known, False)
    data_est = _as_float(props.get("height_est_m"))
    if data_est is not None and data_est > 0:
        return (data_est, True)
    kind = str(props.get("kind") or "")
    return (ESTIMATED_HEIGHT_M.get(kind, DEFAULT_ESTIMATED_HEIGHT_M), True)


def effective_top_ft(props: dict[str, Any]) -> tuple[float, bool]:
    h_m, est = effective_height_m(props)
    ground_ft = _as_float(props.get("elevation_ft")) or 0.0
    if ground_ft < 0:
        ground_ft = 0.0
    return (ground_ft + h_m * FT_PER_M, est)


def dist_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    kx = math.cos(math.radians((lat1 + lat2) * 0.5)) * EARTH_M_PER_DEG_LON_EQ
    return math.hypot((lon2 - lon1) * kx, (lat2 - lat1) * EARTH_M_PER_DEG_LAT)


def group_key(mode: str, props: dict[str, Any]) -> str:
    kind = str(props.get("kind") or "other")
    if mode == "landmarks" and kind == "mast" and str(props.get("mast_type") or "") == "lighting":
        return "mast:lighting"
    return kind


def eligible_as_rep(mode: str, props: dict[str, Any], z: int) -> bool:
    known_h = _as_float(props.get("height_m")) or 0.0
    if mode == "obstacles":
        if z == 8 and 0 < known_h < 90.0:
            return False
        if z == 9 and 0 < known_h < 60.0:
            return False
        return True
    # landmarks (matches pointSymbolStyle.ts)
    if z >= 12:
        return True
    kind = str(props.get("kind") or "")
    if kind in ("lighthouse", "water_tower") or known_h >= 60.0:
        return True
    if z >= 11 and kind == "chimney":
        return True
    if z >= 10 and not (kind == "mast" and str(props.get("mast_type") or "") == "lighting"):
        return True
    return False


def radius_m_at_zoom(mode: str, z: int, mean_lat: float) -> float:
    cos_lat = max(0.1, math.cos(math.radians(mean_lat)))
    px_per_symbol = 28.0 if mode == "obstacles" else 30.0
    cap_m = MAX_OBS_RADIUS_M if mode == "obstacles" else MAX_LMK_RADIUS_M
    return min(cap_m, (px_per_symbol * MERCATOR_M_PER_PX_Z0 * cos_lat) / (2 ** z))


def group_kind_at_zoom(
    mode: str,
    indices: list[int],
    coords: list[tuple[float, float]],
    props_list: list[dict[str, Any]],
    tops: list[tuple[float, bool]],
    z: int,
    full_zoom: int,
) -> None:
    n_key = f"n{z}"
    t_key = f"t{z}"
    e_key = f"e{z}"
    if z >= full_zoom:
        for i in indices:
            props_list[i][n_key] = 1
        return

    mean_lat = sum(coords[i][1] for i in indices) / len(indices)
    r_m = radius_m_at_zoom(mode, z, mean_lat)
    cell_lat = r_m / EARTH_M_PER_DEG_LAT
    cell_lon = r_m / max(1.0, math.cos(math.radians(mean_lat)) * EARTH_M_PER_DEG_LON_EQ)

    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    reps: list[int] = []
    rep_count: dict[int, int] = {}
    rep_max_top: dict[int, tuple[float, bool]] = {}

    def find_rep(i: int) -> int | None:
        lon, lat = coords[i]
        cx = int(math.floor(lon / cell_lon))
        cy = int(math.floor(lat / cell_lat))
        best_r: int | None = None
        best_d = r_m
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for r in grid.get((cy + dy, cx + dx), ()):
                    rlon, rlat = coords[r]
                    d = dist_m(lat, lon, rlat, rlon)
                    if d <= best_d:
                        best_d = d
                        best_r = r
        return best_r

    def add_rep(i: int) -> None:
        lon, lat = coords[i]
        cx = int(math.floor(lon / cell_lon))
        cy = int(math.floor(lat / cell_lat))
        grid[(cy, cx)].append(i)
        reps.append(i)
        rep_count[i] = 1
        rep_max_top[i] = tops[i]

    # Pass 1: priority-ordered eligible representatives claim nearby points.
    deferred: list[int] = []
    for i in indices:
        if not eligible_as_rep(mode, props_list[i], z):
            deferred.append(i)
            continue
        r = find_rep(i)
        if r is None:
            add_rep(i)
        else:
            rep_count[r] += 1
            if mode == "obstacles" and tops[i][0] > rep_max_top[r][0]:
                rep_max_top[r] = tops[i]

    # Pass 2: low/ineligible points still contribute to the count & top of a nearby rep.
    for i in deferred:
        r = find_rep(i)
        if r is not None:
            rep_count[r] += 1
            if mode == "obstacles" and tops[i][0] > rep_max_top[r][0]:
                rep_max_top[r] = tops[i]

    for r in reps:
        props_list[r][n_key] = rep_count[r]
        if mode == "obstacles":
            max_ft, max_est = rep_max_top[r]
            own_ft = tops[r][0]
            if max_ft > own_ft + 0.5:
                props_list[r][t_key] = int(round(max_ft))
                if max_est:
                    props_list[r][e_key] = 1


def group_features(mode: str, features: list[dict[str, Any]]) -> list[dict[str, Any]]:
    point_feats: list[dict[str, Any]] = []
    other_feats: list[dict[str, Any]] = []
    for f in features:
        geom = f.get("geometry") or {}
        if geom.get("type") == "Point" and isinstance(geom.get("coordinates"), list) and len(geom["coordinates"]) >= 2:
            # Strip any previous grouping tags so repeated runs are idempotent.
            props = {
                k: v for k, v in (f.get("properties") or {}).items()
                if not (len(k) in (2, 3) and k[0] in ("n", "t", "e") and k[1:].isdigit() and FIRST_ZOOM <= int(k[1:]) <= LAST_ZOOM)
            }
            point_feats.append({"type": "Feature", "geometry": geom, "properties": props})
        else:
            other_feats.append(f)

    coords = [(float(f["geometry"]["coordinates"][0]), float(f["geometry"]["coordinates"][1])) for f in point_feats]
    props_list = [f["properties"] for f in point_feats]
    tops = [effective_top_ft(p) for p in props_list]

    by_kind: dict[str, list[int]] = defaultdict(list)
    for i, p in enumerate(props_list):
        by_kind[group_key(mode, p)].append(i)

    full_zoom = 12 if mode == "obstacles" else 14
    for gk in sorted(by_kind):
        idxs = by_kind[gk]
        if mode == "obstacles":
            idxs.sort(key=lambda i: (
                -tops[i][0],
                -effective_height_m(props_list[i])[0],
                coords[i][1],
                coords[i][0],
                str(props_list[i].get("name") or ""),
            ))
        else:
            idxs.sort(key=lambda i: (
                0 if (_as_float(props_list[i].get("height_m")) or 0.0) >= 60.0 else 1,
                -(_as_float(props_list[i].get("height_m")) or 0.0),
                0 if str(props_list[i].get("name") or "").strip() else 1,
                coords[i][1],
                coords[i][0],
                str(props_list[i].get("name") or ""),
            ))
        for z in range(FIRST_ZOOM, LAST_ZOOM + 1):
            group_kind_at_zoom(mode, idxs, coords, props_list, tops, z, full_zoom)

    # Sort output stably by (kind, lat, lon, name)
    point_feats.sort(key=lambda f: (
        str(f["properties"].get("kind") or ""),
        float(f["geometry"]["coordinates"][1]),
        float(f["geometry"]["coordinates"][0]),
        str(f["properties"].get("name") or ""),
    ))
    return point_feats + other_feats


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=("obstacles", "landmarks"))
    ap.add_argument("input", type=Path, help="Input GeoJSON FeatureCollection path")
    ap.add_argument("--output", "-o", type=Path, required=True, help="Output GeoJSON FeatureCollection path")
    args = ap.parse_args()

    doc = json.loads(args.input.read_text(encoding="utf-8"))
    feats = doc.get("features") if isinstance(doc, dict) else []
    grouped = group_features(args.mode, feats or [])
    out_doc = {"type": "FeatureCollection", "features": grouped}
    raw = json.dumps(out_doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    tmp = args.output.with_name(f".{args.output.name}.tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, args.output)

    z8_drawn = sum(1 for f in grouped if (f.get("properties") or {}).get("n8", 0) > 0)
    z10_drawn = sum(1 for f in grouped if (f.get("properties") or {}).get("n10", 0) > 0)
    sha = hashlib.sha256(raw).hexdigest()[:12]
    print(
        f"[group-points] {args.mode}: {len(grouped)} total -> z8={z8_drawn} drawn, z10={z10_drawn} drawn "
        f"({len(raw):,} bytes, sha256={sha})",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
