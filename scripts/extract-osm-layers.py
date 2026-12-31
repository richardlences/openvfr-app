#!/usr/bin/env python3
"""Deterministically normalize osmium-exported OSM GeoJSONSeq into OpenVFR schemas.

Modes:
  landuse   -> GeoJSONSeq with {"kind": farmland|commercial|industrial|wetland}
               for tippecanoe -Z9 -z12 -l landuse
  landmarks -> FeatureCollection with {"kind": church|mast|windmill|water_tower|chimney|lighthouse, ...}
  summits   -> GeoJSONSeq with {"kind": peak|pass, "m", "ft", "tm", "tf", "sort"}
               (filters impossible elevations > 9000 m; pipe into scripts/tier-summits.py)
  aeroways  -> FeatureCollection with {"kind": taxiway|apron|windsock|helipad|model_field, "name"}
  lakes     -> FeatureCollection of Polygon/MultiPolygon waterbodies >= 10 km^2

All outputs sort features stably and serialize JSON with sort_keys=True so identical
OSM extracts always produce byte-identical outputs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any

FT_PER_M = 3.280839895013123
EARTH_RADIUS_M = 6_371_008.8
MIN_LAKE_AREA_KM2 = 10.0
MAX_ELEVATION_M = 9000.0

LANDUSE_MAP = {
    "farmland": "farmland",
    "farm": "farmland",
    "meadow": "farmland",
    "orchard": "farmland",
    "vineyard": "farmland",
    "commercial": "commercial",
    "retail": "commercial",
    "industrial": "industrial",
    "marsh": "wetland",
    "wetland": "wetland",
}

NUM_RE = re.compile(r"-?\d+(?:[.,]\d+)?")


def parse_elev_m(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        v = float(raw)
        return v if math.isfinite(v) else None
    s = str(raw).strip()
    if not s:
        return None
    m = NUM_RE.search(s)
    if not m:
        return None
    v = float(m.group(0).replace(",", "."))
    if "ft" in s.lower() or "'" in s:
        v /= FT_PER_M
    return v if math.isfinite(v) else None


def round_coords(obj: Any, precision: int = 6) -> Any:
    if isinstance(obj, (int, float)) and not isinstance(obj, bool):
        return round(float(obj), precision)
    if isinstance(obj, list):
        return [round_coords(x, precision) for x in obj]
    return obj


def dedupe_ring(ring: list[list[float]]) -> list[list[float]]:
    out: list[list[float]] = []
    for pt in ring:
        if not out or out[-1][0] != pt[0] or out[-1][1] != pt[1]:
            out.append(pt)
    if len(out) >= 3 and out[0] != out[-1]:
        out.append(out[0])
    return out


def simplify_ring(ring: list[list[float]], tol_deg: float) -> list[list[float]]:
    """Deterministic vertex-spacing filter to keep large lake GeoJSON compact."""
    if tol_deg <= 0 or len(ring) <= 6:
        return ring
    kept = [ring[0]]
    tol_sq = tol_deg * tol_deg
    for pt in ring[1:-1]:
        dx = pt[0] - kept[-1][0]
        dy = pt[1] - kept[-1][1]
        if dx * dx + dy * dy >= tol_sq:
            kept.append(pt)
    kept.append(ring[-1])
    return dedupe_ring(kept) if len(kept) >= 4 else ring


def ring_area_m2(ring: list[list[float]]) -> float:
    """Spherical excess approximation of polygon ring area in square metres."""
    if len(ring) < 4:
        return 0.0
    total = 0.0
    for i in range(len(ring) - 1):
        lon1, lat1 = math.radians(ring[i][0]), math.radians(ring[i][1])
        lon2, lat2 = math.radians(ring[i + 1][0]), math.radians(ring[i + 1][1])
        total += (lon2 - lon1) * (2.0 + math.sin(lat1) + math.sin(lat2))
    return abs(total) * (EARTH_RADIUS_M * EARTH_RADIUS_M) * 0.5


def polygon_area_m2(coords: list[Any]) -> float:
    if not coords:
        return 0.0
    area = ring_area_m2(coords[0])
    for hole in coords[1:]:
        area -= ring_area_m2(hole)
    return max(0.0, area)


def geom_area_m2(geom: dict[str, Any]) -> float:
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "Polygon":
        return polygon_area_m2(coords)
    if gtype == "MultiPolygon":
        return sum(polygon_area_m2(poly) for poly in coords)
    return 0.0


def geom_anchor(geom: dict[str, Any]) -> tuple[float, float]:
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if not coords:
        return (0.0, 0.0)
    if gtype == "Point":
        return (float(coords[1]), float(coords[0]))
    if gtype == "LineString" and coords:
        return (float(coords[0][1]), float(coords[0][0]))
    if gtype == "Polygon" and coords and coords[0]:
        return (float(coords[0][0][1]), float(coords[0][0][0]))
    if gtype == "MultiPolygon" and coords and coords[0] and coords[0][0]:
        return (float(coords[0][0][0][1]), float(coords[0][0][0][0]))
    return (0.0, 0.0)


def geom_centroid(geom: dict[str, Any]) -> tuple[float, float] | None:
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Point" and isinstance(coords, list) and len(coords) >= 2:
        return (float(coords[0]), float(coords[1]))
    ring = None
    if gtype == "Polygon" and coords and coords[0]:
        ring = coords[0]
    elif gtype == "MultiPolygon" and coords and coords[0] and coords[0][0]:
        ring = coords[0][0]
    if ring:
        pts = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring
        if pts:
            lon = sum(float(p[0]) for p in pts) / len(pts)
            lat = sum(float(p[1]) for p in pts) / len(pts)
            return (round(lon, 6), round(lat, 6))
    return None


def iter_geojson_features(path: Path):
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip().lstrip("\x1e")
            if not line:
                continue
            obj = json.loads(line)
            if obj.get("type") == "FeatureCollection":
                yield from obj.get("features", [])
            elif obj.get("type") == "Feature":
                yield obj


def classify_landmark(tags: dict[str, Any]) -> tuple[str, str | None] | None:
    man_made = str(tags.get("man_made") or "").lower()
    building = str(tags.get("building") or "").lower()
    amenity = str(tags.get("amenity") or "").lower()
    power = str(tags.get("power") or "").lower()
    tower_type = str(tags.get("tower:type") or "").lower()

    if man_made == "lighthouse":
        return ("lighthouse", None)
    if man_made == "water_tower":
        return ("water_tower", None)
    if man_made == "windmill" or power == "generator" and str(tags.get("generator:source") or "").lower() == "wind":
        return ("windmill", None)
    if man_made == "chimney":
        return ("chimney", None)
    if building in ("church", "cathedral", "chapel", "basilica") or amenity == "place_of_worship" and str(tags.get("religion") or "").lower() == "christian":
        return ("church", None)
    if man_made in ("mast", "tower", "communications_tower"):
        if tower_type == "lighting":
            return ("mast", "lighting")
        return ("mast", None)
    return None


def normalize_landuse(in_path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for feat in iter_geojson_features(in_path):
        geom = feat.get("geometry") or {}
        if geom.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        tags = feat.get("properties") or {}
        raw = str(tags.get("landuse") or tags.get("natural") or "").lower()
        kind = LANDUSE_MAP.get(raw)
        if not kind:
            continue
        out.append({
            "type": "Feature",
            "geometry": {"type": geom["type"], "coordinates": round_coords(geom["coordinates"], 6)},
            "properties": {"kind": kind},
        })
    out.sort(key=lambda f: (f["properties"]["kind"], geom_anchor(f["geometry"]), len(json.dumps(f["geometry"]["coordinates"]))))
    return out


def normalize_landmarks(in_path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int]] = set()
    for feat in iter_geojson_features(in_path):
        geom = feat.get("geometry") or {}
        tags = feat.get("properties") or {}
        cls = classify_landmark(tags)
        if not cls:
            continue
        pt = geom_centroid(geom)
        if not pt:
            continue
        kind, mast_type = cls
        # Deduplicate overlapping node/way representations within ~10 m
        dk = (kind, round(pt[1] * 10000), round(pt[0] * 10000))
        if dk in seen:
            continue
        seen.add(dk)
        props: dict[str, Any] = {"kind": kind}
        name = str(tags.get("name") or "").strip()
        if name:
            props["name"] = name
        if mast_type:
            props["mast_type"] = mast_type
        h = parse_elev_m(tags.get("height"))
        if h is not None and 0 < h < 1000:
            props["height_m"] = round(h, 1)
        out.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [pt[0], pt[1]]},
            "properties": props,
        })
    out.sort(key=lambda f: (f["properties"]["kind"], f["geometry"]["coordinates"][1], f["geometry"]["coordinates"][0], f["properties"].get("name", "")))
    return out


def normalize_summits(in_path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int, str]] = set()
    for feat in iter_geojson_features(in_path):
        geom = feat.get("geometry") or {}
        if geom.get("type") != "Point":
            continue
        tags = feat.get("properties") or {}
        natural = str(tags.get("natural") or "").lower()
        is_pass = str(tags.get("mountain_pass") or "").lower() == "yes" or natural == "saddle"
        if is_pass:
            kind = "pass"
        elif natural == "peak":
            kind = "peak"
        else:
            continue
        elev_m = parse_elev_m(tags.get("ele"))
        if elev_m is None or elev_m <= 0 or elev_m > MAX_ELEVATION_M:
            continue
        lon, lat = round(float(geom["coordinates"][0]), 6), round(float(geom["coordinates"][1]), 6)
        name = str(tags.get("name") or "").strip()
        dk = (kind, round(lat * 10000), round(lon * 10000), name)
        if dk in seen:
            continue
        seen.add(dk)
        m_int = int(round(elev_m))
        ft_int = int(round(elev_m * FT_PER_M))
        m_str = f"{m_int:,} m"
        ft_str = f"{ft_int:,} ft"
        props: dict[str, Any] = {
            "kind": kind,
            "m": m_str,
            "ft": ft_str,
            "tm": f"{name}\n{m_str}" if name else m_str,
            "tf": f"{name}\n{ft_str}" if name else ft_str,
            "sort": -m_int,
        }
        out.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": props,
        })
    out.sort(key=lambda f: (f["properties"]["sort"], f["geometry"]["coordinates"][1], f["geometry"]["coordinates"][0], f["properties"]["tm"]))
    return out


def normalize_aeroways(in_path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for feat in iter_geojson_features(in_path):
        geom = feat.get("geometry") or {}
        tags = feat.get("properties") or {}
        aw = str(tags.get("aeroway") or "").lower()
        name = str(tags.get("ref") or tags.get("name") or "").strip()
        gtype = geom.get("type")
        if aw in ("taxiway", "apron") and gtype in ("LineString", "Polygon"):
            out.append({
                "type": "Feature",
                "geometry": {"type": gtype, "coordinates": round_coords(geom["coordinates"], 6)},
                "properties": {"kind": aw, "name": name},
            })
        elif aw in ("windsock", "helipad"):
            pt = geom_centroid(geom)
            if not pt:
                continue
            out.append({
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [pt[0], pt[1]]},
                "properties": {"kind": aw, "name": name},
            })
        elif str(tags.get("sport") or "").lower() == "model_aerodrome":
            pt = geom_centroid(geom)
            if not pt:
                continue
            out.append({
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [pt[0], pt[1]]},
                "properties": {"kind": "model_field", "name": name},
            })
    out.sort(key=lambda f: (f["properties"]["kind"], f["properties"]["name"], geom_anchor(f["geometry"])))
    return out


def normalize_lakes(in_path: Path, min_area_km2: float, simplify_deg: float) -> list[dict[str, Any]]:
    min_m2 = min_area_km2 * 1_000_000.0
    out: list[dict[str, Any]] = []
    for feat in iter_geojson_features(in_path):
        geom = feat.get("geometry") or {}
        gtype = geom.get("type")
        if gtype not in ("Polygon", "MultiPolygon"):
            continue
        tags = feat.get("properties") or {}
        if str(tags.get("water") or "").lower() == "river" or str(tags.get("waterway") or "").lower() == "riverbank":
            continue
        coords = round_coords(geom["coordinates"], 5)
        area_m2 = geom_area_m2({"type": gtype, "coordinates": coords})
        if area_m2 < min_m2:
            continue
        if gtype == "Polygon":
            simp = [simplify_ring(dedupe_ring(r), simplify_deg) for r in coords]
        else:
            simp = [[simplify_ring(dedupe_ring(r), simplify_deg) for r in poly] for poly in coords]
        props: dict[str, Any] = {"area_km2": round(area_m2 / 1_000_000.0, 2)}
        name = str(tags.get("name") or "").strip()
        if name:
            props["name"] = name
        out.append({
            "type": "Feature",
            "geometry": {"type": gtype, "coordinates": simp},
            "properties": props,
        })
    out.sort(key=lambda f: (-f["properties"]["area_km2"], f["properties"].get("name", ""), geom_anchor(f["geometry"])))
    return out


def write_atomic(path: Path, raw: bytes) -> tuple[int, str]:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)
    return len(raw), hashlib.sha256(raw).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=("landuse", "landmarks", "summits", "aeroways", "lakes"))
    ap.add_argument("input", type=Path, help="Input GeoJSONSeq/GeoJSON from osmium export")
    ap.add_argument("--output", "-o", type=Path, required=True, help="Output path")
    ap.add_argument("--min-lake-km2", type=float, default=MIN_LAKE_AREA_KM2)
    ap.add_argument("--simplify-deg", type=float, default=0.001)
    args = ap.parse_args()

    if args.mode == "landuse":
        feats = normalize_landuse(args.input)
        raw = "".join(json.dumps(f, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n" for f in feats).encode("utf-8")
    elif args.mode == "summits":
        feats = normalize_summits(args.input)
        raw = "".join(json.dumps(f, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n" for f in feats).encode("utf-8")
    elif args.mode == "landmarks":
        feats = normalize_landmarks(args.input)
        raw = json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    elif args.mode == "aeroways":
        feats = normalize_aeroways(args.input)
        raw = json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    else:
        feats = normalize_lakes(args.input, args.min_lake_km2, args.simplify_deg)
        raw = json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")

    size, sha = write_atomic(args.output, raw)
    print(f"[extract-osm-layers] {args.mode}: {len(feats)} features -> {args.output.name} ({size:,} bytes, sha256={sha[:12]})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
