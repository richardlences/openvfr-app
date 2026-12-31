#!/usr/bin/env python3
"""
Build OpenVFR aviation data files for Slovakia (country code: sk, FIR: LZBB).

Sources (all public, no paid credentials required):
  1. OpenFlightMaps (OFM) OFMX + ShapeExtension XML (ODbL):
     https://snapshots.openflightmaps.org/live/{AIRAC}/ofmx/lzbb/latest/ofmx_lz.zip
     -> sk-airspace.geojson, sk-aerodromes.geojson, sk-navaids.geojson,
        sk-waypoints.geojson, sk-runways.geojson, sk-runway-thresholds.geojson
  2. LPS SR eAIP Slovakia (https://aim.lps.sk/web/, © LPS SR, š. p.):
     - ENR 5.4 Area 1 Air Navigation Obstacles (>= 100 m AGL) -> sk-obstacles.geojson
     - AD 2 aerodrome charts (LZIB, LZKZ, LZPP, LZTT, LZZI)  -> sk-charts.public.json,
                                                                 sk-charts.preview.json
  3. LPS SR VFR Manual Slovakia GIS (https://gis.lps.sk/vfrm/, © LPS SR, š. p.):
     - Official aerodrome traffic circuits (23 VFR airfields) -> sk-aerodrome-details.geojson,
       sk-aerodrome-details.preview.geojson, and `circuits` + `provenance` on
       sk-aerodromes.geojson / sk-aerodromes.preview.geojson
     - Official VFR Manual aerodrome chart PDFs               -> merged into sk-charts.*.json
  4. OpenAIP Core API (optional, set OPENAIP_API_KEY, CC BY-NC 4.0):
     https://api.core.openaip.net/api/obstacles?country=SK
     -> merged with LPS SR ENR 5.4 obstacles (deduped within 100 m)

Also updates manifest.json (preserving any other countries' entries) and
search-index.json in the output directory.

Usage:
  python3 scripts/build-slovakia-data.py
  python3 scripts/build-slovakia-data.py --out-dir apps/web/public/tiles
  python3 scripts/build-slovakia-data.py --airac 2613 --ofmx-zip /path/to/ofmx_lz.zip

For optional basemap / landuse / terrain PMTiles covering Slovakia
(bbox 16.8,47.7,22.6,49.6), see docs/self-hosting.md.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import io
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

COUNTRY_CODE = "sk"
FIR_CODE = "lzbb"
OFM_REGION = "lz"
AIRAC_ANCHOR = datetime.date(2003, 1, 23)
USER_AGENT = "open-vfr/1.0 (+https://github.com/OpenVFR/openvfr-app)"
BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
LPS_AIP_INDEX_URL = "https://aim.lps.sk/web/index.php?fn=200&lng=en"
LPS_SOURCE_URL = "https://aim.lps.sk/web/"
LPS_VFRM_URL = "https://gis.lps.sk/vfrm/index.html"
LPS_AUP_RES_URL = (
    "https://gis.lps.sk/server/rest/services/Hosted/Reservation_(Public)2/FeatureServer/0/query"
    "?where=1%3D1&outFields=*&returnGeometry=false&f=json"
)
LPS_AUP_STATUS_URL = (
    "https://gis.lps.sk/server/rest/services/Hosted/Status_(Public)/FeatureServer/0/query"
    "?where=1%3D1&outFields=*&returnGeometry=false&f=json"
)
LPS_VFRM_LINES_URL = (
    "https://gis.lps.sk/server/rest/services/VFRM/VFRM_popup/MapServer/6/query"
    "?where=subtype%3D4&outFields=*&outSR=4326&f=geojson"
)
LPS_VFRM_ADHP_URL = (
    "https://gis.lps.sk/server/rest/services/VFRM/VFRM_popup/MapServer/1/query"
    "?where=1%3D1&outFields=IDENT_TXT,ICAO_TXT,NAME_TXT,PDF_link_EN&returnGeometry=false&f=json"
)
VFRM_NAME_TO_ICAO = {
    "Dobrá Niva": "LZDN",
    "Dobra Niva": "LZDN",
    "Kvetoslavov": "LZKV",
}
FT_PER_M = 3.280839895013123


# ── Helpers ──────────────────────────────────────────────────────────────────


def airac_cycle_for_date(d: datetime.date) -> tuple[str, datetime.date]:
    """Return (YYNN, effective_date) for the AIRAC cycle active on date `d`."""
    days = (d - AIRAC_ANCHOR).days
    n = days // 28
    eff = AIRAC_ANCHOR + datetime.timedelta(days=n * 28)
    y_start = datetime.date(eff.year, 1, 1)
    n0 = ((y_start - AIRAC_ANCHOR).days + 27) // 28
    cycle = f"{eff.year % 100:02d}{n - n0 + 1:02d}"
    return cycle, eff


def http_get(url: str, *, headers: dict[str, str] | None = None, timeout: int = 30) -> bytes:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def write_json_atomic(path: Path, data: Any) -> tuple[int, str]:
    """Write deterministic compact JSON atomically and return (bytes, sha256_hex)."""
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)
    return len(raw), hashlib.sha256(raw).hexdigest()


def parse_ofmx_coord(val: str | None) -> float | None:
    """Parse OFMX coordinate like '48.17000000N' or '017.21277778E' to signed float."""
    if not val:
        return None
    s = val.strip().upper()
    m = re.match(r"^(\d+(?:\.\d+)?)([NSEW])$", s)
    if not m:
        return None
    deg = float(m.group(1))
    hemi = m.group(2)
    return -deg if hemi in ("S", "W") else deg


def parse_dms_coord(token: str) -> float | None:
    """Parse eAIP DMS coordinate like '484334N', '0181643E', or '484334.5N'."""
    s = token.strip().upper()
    m = re.match(r"^(\d{2,3})(\d{2})(\d{2}(?:\.\d+)?)([NSEW])$", s)
    if not m:
        return None
    deg = int(m.group(1))
    mins = int(m.group(2))
    secs = float(m.group(3))
    val = deg + mins / 60.0 + secs / 3600.0
    return -val if m.group(4) in ("S", "W") else val


def parse_float(val: str | None) -> float | None:
    if val is None:
        return None
    s = val.strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def dist_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Fast local planar approximation in metres (accurate at short dedup distances)."""
    kx = math.cos(math.radians((lat1 + lat2) * 0.5)) * 111_320.0
    ky = 110_574.0
    return math.hypot((lon2 - lon1) * kx, (lat2 - lat1) * ky)


def clean_html_text(fragment: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", fragment)
    txt = html.unescape(txt).replace("\xa0", " ")
    return re.sub(r"\s+", " ", txt).strip()


# ── 1. OFMX Slovakia Download & Parser ───────────────────────────────────────


def fetch_ofmx_zip(airac: str | None) -> tuple[str, bytes]:
    """Download Slovakia OFMX zip, auto-trying current and previous AIRAC cycles."""
    candidates: list[str] = []
    if airac:
        candidates.append(airac)
    else:
        today = datetime.date.today()
        for delta_days in (0, -28, 28, -56):
            cyc, _ = airac_cycle_for_date(today + datetime.timedelta(days=delta_days))
            if cyc not in candidates:
                candidates.append(cyc)

    last_err: Exception | None = None
    for cyc in candidates:
        url = (
            f"https://snapshots.openflightmaps.org/live/{cyc}/ofmx/"
            f"{FIR_CODE}/latest/ofmx_{OFM_REGION}.zip"
        )
        try:
            print(f"[ofmx] Fetching {url} ...")
            data = http_get(url, timeout=60)
            print(f"[ofmx] Downloaded AIRAC {cyc} ({len(data):,} bytes)")
            return cyc, data
        except urllib.error.HTTPError as exc:
            last_err = exc
            print(f"[ofmx] AIRAC {cyc} unavailable (HTTP {exc.code})")
        except Exception as exc:
            last_err = exc
            print(f"[ofmx] AIRAC {cyc} failed: {exc}")
    raise RuntimeError(f"Could not download Slovakia OFMX snapshot: {last_err}")


def format_vertical_limit(
    code_ref: str | None, val_str: str | None, uom: str | None, *, is_upper: bool
) -> tuple[str, int]:
    """Convert OFMX vertical limit into OpenVFR (label, feet) pair."""
    ref = (code_ref or "").strip().upper()
    unit = (uom or "").strip().upper()
    val = parse_float(val_str)

    if val is None:
        return ("UNL", 99900) if is_upper else ("GND", 0)

    if unit == "FL" or ref == "STD":
        fl = int(round(val))
        if fl >= 999:
            return "UNL", 99900
        return f"FL{fl:03d}", fl * 100

    ft = int(round(val * FT_PER_M)) if unit == "M" else int(round(val))
    if ref == "HEI":
        if ft <= 0:
            return "GND", 0
        return f"{ft} ft AGL", ft
    if ref == "ALT":
        if ft <= 0 and not is_upper:
            return "SFC", 0
        return f"{ft} ft AMSL", ft
    return (f"{ft} ft", ft) if ft > 0 else ("GND", 0)


def parse_gml_pos_list(text: str) -> list[list[float]]:
    """Parse ShapeExtension <gmlPosList> 'lon,lat,flag ...' into a closed GeoJSON ring."""
    ring: list[list[float]] = []
    for tok in text.strip().split():
        parts = tok.split(",")
        if len(parts) < 2:
            continue
        try:
            lon = round(float(parts[0]), 6)
            lat = round(float(parts[1]), 6)
        except ValueError:
            continue
        if not ring or ring[-1][0] != lon or ring[-1][1] != lat:
            ring.append([lon, lat])
    if len(ring) >= 3 and ring[0] != ring[-1]:
        ring.append(ring[0])
    return ring


def map_airspace_class_type(raw_type: str, raw_class: str) -> tuple[str, str] | None:
    """Map OFMX (codeType, codeClass) to OpenVFR (class, type), or None to skip."""
    t = raw_type.strip().upper()
    c = raw_class.strip().upper()

    # Skip FIR/UIR/FIS sectors — OpenVFR does not draw whole-FIR polygons as airspace
    if t in ("FIR", "UIR", "SECTOR", "PART", "OTA"):
        return None
    if t == "P":
        # OpenVFR draws prohibited areas on the restricted layer with type "P"
        return ("R", "P")
    if t == "D":
        return ("D", "D")
    if t == "R":
        return ("R", "R")
    if t in ("TRA", "TSA"):
        return (t, t)
    if t in ("GLDR", "HPGLDR", "W"):
        return ("GLDR", "GLDR")
    if t in ("MODEL", "DRONE"):
        return ("MODEL", t)
    if t == "PARA":
        return ("PARA", "PARA")
    if t in ("NRA", "PROTECT"):
        return ("NRA", "NRA")
    if t == "LFA":
        return ("LFA", "LFA")
    if t in ("ATZ", "RMZ", "TMZ"):
        return (c or "G", t)
    if t in ("CTR", "TMA", "CTA"):
        return (c or t, t)
    return (c or t, t)


def map_waypoint_type(raw_type: str | None) -> str:
    t = (raw_type or "").strip().upper()
    if "MRP" in t:
        return "MRP"
    if "RP" in t:
        return "RP"
    if "ENR" in t:
        return "ENR"
    return "ICAO"


def parse_ofmx(zip_bytes: bytes) -> dict[str, dict[str, Any]]:
    """Parse OFMX + ShapeExtension zip into OpenVFR GeoJSON FeatureCollections."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        ofmx_candidates = [
            n for n in zf.namelist() if n.endswith(".ofmx") and "isolated" in n
        ] or [n for n in zf.namelist() if n.endswith(".ofmx")]
        shape_candidates = [
            n for n in zf.namelist() if "ShapeExtension.xml" in n and "isolated" in n
        ] or [n for n in zf.namelist() if "ShapeExtension.xml" in n]
        if not ofmx_candidates or not shape_candidates:
            raise RuntimeError(f"Unexpected OFMX archive layout: {zf.namelist()}")
        ofmx_root = ET.fromstring(zf.read(ofmx_candidates[0]))
        shape_root = ET.fromstring(zf.read(shape_candidates[0]))

    # ── ShapeExtension polygons indexed by Ase mid ──────────────────────────
    shapes_by_mid: dict[str, list[list[float]]] = {}
    for ase_shape in shape_root.findall("Ase"):
        mid = ase_shape.attrib.get("mid")
        if not mid:
            uid = ase_shape.find("AseUid")
            mid = uid.attrib.get("mid") if uid is not None else None
        pos_el = ase_shape.find("gmlPosList")
        if mid and pos_el is not None and pos_el.text:
            ring = parse_gml_pos_list(pos_el.text)
            if len(ring) >= 4:
                shapes_by_mid[mid] = ring

    # ── Units, Services, Frequencies, Airspace-Service links ────────────────
    unit_ahp: dict[str, str] = {}
    unit_name: dict[str, str] = {}
    for uni in ofmx_root.findall("Uni"):
        uid = uni.find("UniUid")
        if uid is None:
            continue
        umid = uid.attrib.get("mid", "")
        unit_name[umid] = (uid.findtext("txtName") or "").strip()
        ahp_uid = uni.find("AhpUid")
        if ahp_uid is not None:
            code_id = (ahp_uid.findtext("codeId") or "").strip().upper()
            if code_id:
                unit_ahp[umid] = code_id

    ser_info: dict[str, tuple[str, str]] = {}  # ser_mid -> (uni_mid, service_type)
    for ser in ofmx_root.findall("Ser"):
        suid = ser.find("SerUid")
        if suid is None:
            continue
        smid = suid.attrib.get("mid", "")
        u_el = suid.find("UniUid")
        umid = u_el.attrib.get("mid", "") if u_el is not None else ""
        stype = (suid.findtext("codeType") or "").strip().upper()
        ser_info[smid] = (umid, stype)

    ahp_freqs: dict[str, list[dict[str, Any]]] = {}
    ser_freqs: dict[str, list[dict[str, Any]]] = {}
    for fqy in ofmx_root.findall("Fqy"):
        fuid = fqy.find("FqyUid")
        if fuid is None:
            continue
        suid = fuid.find("SerUid")
        smid = suid.attrib.get("mid", "") if suid is not None else ""
        val = parse_float(fuid.findtext("valFreqTrans"))
        if val is None:
            continue
        uom = (fqy.findtext("uomFreq") or "MHZ").strip().upper()
        freq_mhz = round(val / 1000.0, 4) if uom == "KHZ" else round(val, 4)
        umid, stype = ser_info.get(smid, ("", ""))
        if not stype and suid is not None:
            stype = (suid.findtext("codeType") or "").strip().upper()
        cdl = fqy.find("Cdl")
        callsign = (cdl.findtext("txtCallSign") if cdl is not None else None) or unit_name.get(umid, "")
        callsign = callsign.strip()
        rmk = (fqy.findtext("txtRmk") or "").strip()
        entry: dict[str, Any] = {
            "service": stype or "INFO",
            "freq_mhz": freq_mhz,
            "callsign": callsign,
        }
        if rmk:
            entry["note"] = rmk
        ser_freqs.setdefault(smid, []).append(entry)
        ahp_code = unit_ahp.get(umid)
        if ahp_code:
            ahp_freqs.setdefault(ahp_code, []).append(entry)

    ase_freqs: dict[str, list[dict[str, Any]]] = {}
    for sae in ofmx_root.findall("Sae"):
        sae_uid = sae.find("SaeUid")
        if sae_uid is None:
            continue
        suid = sae_uid.find("SerUid")
        auid = sae_uid.find("AseUid")
        if suid is None or auid is None:
            continue
        smid = suid.attrib.get("mid", "")
        amid = auid.attrib.get("mid", "")
        if amid and smid in ser_freqs:
            ase_freqs.setdefault(amid, []).extend(ser_freqs[smid])

    # ── Airspace ────────────────────────────────────────────────────────────
    airspace_features: list[dict[str, Any]] = []
    for ase in ofmx_root.findall("Ase"):
        uid = ase.find("AseUid")
        if uid is None:
            continue
        mid = uid.attrib.get("mid", "")
        ring = shapes_by_mid.get(mid)
        if not ring:
            continue
        raw_type = uid.findtext("codeType") or ""
        raw_class = ase.findtext("codeClass") or ""
        mapped = map_airspace_class_type(raw_type, raw_class)
        if mapped is None:
            continue
        cls, typ = mapped
        name = (ase.findtext("txtName") or uid.findtext("codeId") or "").strip()
        lower_lbl, lower_ft = format_vertical_limit(
            ase.findtext("codeDistVerLower"),
            ase.findtext("valDistVerLower"),
            ase.findtext("uomDistVerLower"),
            is_upper=False,
        )
        upper_lbl, upper_ft = format_vertical_limit(
            ase.findtext("codeDistVerUpper"),
            ase.findtext("valDistVerUpper"),
            ase.findtext("uomDistVerUpper"),
            is_upper=True,
        )
        props: dict[str, Any] = {
            "class": cls,
            "type": typ,
            "name": name,
            "lower": lower_lbl,
            "upper": upper_lbl,
            "lower_ft": lower_ft,
            "upper_ft": upper_ft,
        }
        rmk = (ase.findtext("txtRmk") or "").strip()
        if rmk:
            props["remarks"] = rmk
        freqs = ase_freqs.get(mid)
        if freqs:
            seen_f: set[tuple[str, float]] = set()
            deduped = []
            for f in freqs:
                k = (f["service"], f["freq_mhz"])
                if k not in seen_f:
                    seen_f.add(k)
                    deduped.append(f)
            props["frequencies"] = deduped
        airspace_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [ring]},
                "properties": props,
            }
        )

    # ── Runways, Thresholds, Declared Distances ─────────────────────────────
    rdd_by_rdn: dict[str, dict[str, int]] = {}
    for rdd in ofmx_root.findall("Rdd"):
        uid = rdd.find("RddUid")
        if uid is None:
            continue
        rdn_uid = uid.find("RdnUid")
        if rdn_uid is None:
            continue
        rdn_mid = rdn_uid.attrib.get("mid", "")
        dtype = (uid.findtext("codeType") or "").strip().lower()
        dist = parse_float(rdd.findtext("valDist"))
        uom = (rdd.findtext("uomDist") or "M").strip().upper()
        if rdn_mid and dtype in ("tora", "toda", "asda", "lda") and dist is not None:
            dist_m_val = int(round(dist / FT_PER_M)) if uom == "FT" else int(round(dist))
            rdd_by_rdn.setdefault(rdn_mid, {})[dtype] = dist_m_val

    rdns_by_rwy: dict[str, list[dict[str, Any]]] = {}
    for rdn in ofmx_root.findall("Rdn"):
        uid = rdn.find("RdnUid")
        if uid is None:
            continue
        rdn_mid = uid.attrib.get("mid", "")
        rwy_uid = uid.find("RwyUid")
        if rwy_uid is None:
            continue
        rwy_mid = rwy_uid.attrib.get("mid", "")
        desig = (uid.findtext("txtDesig") or "").strip()
        lat = parse_ofmx_coord(rdn.findtext("geoLat"))
        lon = parse_ofmx_coord(rdn.findtext("geoLong"))
        true_brg = parse_float(rdn.findtext("valTrueBrg"))
        mag_brg = parse_float(rdn.findtext("valMagBrg"))
        th: dict[str, Any] = {"designator": desig}
        if lat is not None and lon is not None:
            th["lat"] = round(lat, 6)
            th["lon"] = round(lon, 6)
        if true_brg is not None:
            th["true_brg"] = round(true_brg, 1)
        if mag_brg is not None:
            th["mag_brg"] = round(mag_brg, 1)
        dd = rdd_by_rdn.get(rdn_mid)
        if dd:
            th["declared_distances"] = dd
        rdns_by_rwy.setdefault(rwy_mid, []).append(th)

    ahp_runways: dict[str, list[dict[str, Any]]] = {}
    runway_features: list[dict[str, Any]] = []
    threshold_features: list[dict[str, Any]] = []
    for rwy in ofmx_root.findall("Rwy"):
        uid = rwy.find("RwyUid")
        if uid is None:
            continue
        rwy_mid = uid.attrib.get("mid", "")
        ahp_uid = uid.find("AhpUid")
        if ahp_uid is None:
            continue
        icao = (ahp_uid.findtext("codeId") or "").strip().upper()
        desig = (uid.findtext("txtDesig") or "").strip()
        length = parse_float(rwy.findtext("valLen"))
        width = parse_float(rwy.findtext("valWid"))
        uom = (rwy.findtext("uomDimRwy") or "M").strip().upper()
        length_m = int(round((length / FT_PER_M) if uom == "FT" else length)) if length else None
        width_m = int(round((width / FT_PER_M) if uom == "FT" else width)) if width else None
        surface = (rwy.findtext("codeComposition") or "").strip().upper() or "UNKNOWN"

        thresholds = rdns_by_rwy.get(rwy_mid, [])
        strip_dd: dict[str, int] = {}
        for k in ("tora", "toda", "asda", "lda"):
            vals = [t["declared_distances"][k] for t in thresholds if k in t.get("declared_distances", {})]
            if vals:
                strip_dd[k] = min(vals)

        rwy_obj: dict[str, Any] = {
            "designator": desig,
            "length_m": length_m,
            "width_m": width_m,
            "surface": surface,
            "thresholds": thresholds,
        }
        if strip_dd:
            rwy_obj["declared_distances"] = strip_dd
        ahp_runways.setdefault(icao, []).append(rwy_obj)

        pts = [(t["lon"], t["lat"], t) for t in thresholds if "lat" in t and "lon" in t]
        for lon, lat, t in pts:
            threshold_features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                    "properties": {
                        "id": t["designator"],
                        "icao": icao,
                        "mag_brg": t.get("mag_brg"),
                        "true_brg": t.get("true_brg"),
                        "surface": surface,
                    },
                }
            )
        if len(pts) >= 2:
            runway_features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[pts[0][0], pts[0][1]], [pts[1][0], pts[1][1]]],
                    },
                    "properties": {
                        "icao": icao,
                        "designator": desig,
                        "length_m": length_m,
                        "width_m": width_m,
                        "surface": surface,
                        "mag_brg": pts[0][2].get("mag_brg"),
                    },
                }
            )

    # ── Fuel, Contacts, PPR ─────────────────────────────────────────────────
    ahp_fuel: dict[str, list[str]] = {}
    for ful in ofmx_root.findall("Ful"):
        uid = ful.find("FulUid")
        if uid is None:
            continue
        ahp_uid = uid.find("AhpUid")
        icao = (ahp_uid.findtext("codeId") or "").strip().upper() if ahp_uid is not None else ""
        cat = (uid.findtext("codeCat") or "").strip().upper()
        if icao and cat:
            lst = ahp_fuel.setdefault(icao, [])
            if cat not in lst:
                lst.append(cat)

    ahp_contacts: dict[str, list[dict[str, str]]] = {}
    for aha in ofmx_root.findall("Aha"):
        uid = aha.find("AhaUid")
        if uid is None:
            continue
        ahp_uid = uid.find("AhpUid")
        icao = (ahp_uid.findtext("codeId") or "").strip().upper() if ahp_uid is not None else ""
        ctype = (uid.findtext("codeType") or "").strip().upper()
        addr = (aha.findtext("txtAddress") or "").strip()
        if icao and addr:
            ahp_contacts.setdefault(icao, []).append({"type": ctype or "OTHER", "address": addr})

    ahp_ppr: dict[str, bool] = {}
    ahp_ppr_remarks: dict[str, list[str]] = {}
    for ahu in ofmx_root.findall("Ahu"):
        uid = ahu.find("AhuUid")
        if uid is None:
            continue
        ahp_uid = uid.find("AhpUid")
        icao = (ahp_uid.findtext("codeId") or "").strip().upper() if ahp_uid is not None else ""
        if not icao:
            continue
        for ul in ahu.findall("UsageLimitation"):
            lim = (ul.findtext("codeUsageLimitation") or "").strip().upper()
            rmk = (ul.findtext("txtRmk") or "").strip()
            if lim == "RESERV":
                ahp_ppr[icao] = True
            if rmk:
                if "PPR" in rmk.upper():
                    ahp_ppr[icao] = True
                lst = ahp_ppr_remarks.setdefault(icao, [])
                if rmk not in lst:
                    lst.append(rmk)

    # ── Aerodromes ──────────────────────────────────────────────────────────
    aerodrome_features: list[dict[str, Any]] = []
    for ahp in ofmx_root.findall("Ahp"):
        uid = ahp.find("AhpUid")
        if uid is None:
            continue
        icao = (ahp.findtext("codeIcao") or uid.findtext("codeId") or "").strip().upper()
        code_id = (uid.findtext("codeId") or icao).strip().upper()
        lat = parse_ofmx_coord(ahp.findtext("geoLat"))
        lon = parse_ofmx_coord(ahp.findtext("geoLong"))
        if not icao or lat is None or lon is None:
            continue
        name = (ahp.findtext("txtName") or icao).strip()
        ad_type = (ahp.findtext("codeType") or "AD").strip().upper()
        elev = parse_float(ahp.findtext("valElev"))
        elev_uom = (ahp.findtext("uomDistVer") or "FT").strip().upper()
        elev_ft = int(round((elev * FT_PER_M) if elev_uom == "M" else elev)) if elev is not None else None

        freqs = ahp_freqs.get(code_id, []) or ahp_freqs.get(icao, [])
        seen_f = set()
        dedup_freqs = []
        for f in freqs:
            k = (f["service"], f["freq_mhz"])
            if k not in seen_f:
                seen_f.add(k)
                dedup_freqs.append(f)

        ppr_remarks = list(ahp_ppr_remarks.get(code_id, []))
        rmk = (ahp.findtext("txtRmk") or "").strip()
        ppr = ahp_ppr.get(code_id, False)
        if rmk:
            if "PPR" in rmk.upper():
                ppr = True
                if rmk not in ppr_remarks:
                    ppr_remarks.append(rmk)

        aerodrome_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                "properties": {
                    "icao": icao,
                    "name": name,
                    "type": ad_type,
                    "elevation_ft": elev_ft,
                    "frequencies": dedup_freqs,
                    "fuel": ahp_fuel.get(code_id, []),
                    "ppr": ppr,
                    "ppr_remarks": ppr_remarks,
                    "contacts": ahp_contacts.get(code_id, []),
                    "runways": ahp_runways.get(code_id, []),
                },
            }
        )

    # ── Navaids (VOR, NDB, standalone DME) ──────────────────────────────────
    vor_mids_with_dme: set[str] = set()
    standalone_dmes: list[ET.Element] = []
    for dme in ofmx_root.findall("Dme"):
        vuid = dme.find("VorUid")
        if vuid is not None and vuid.attrib.get("mid"):
            vor_mids_with_dme.add(vuid.attrib["mid"])
        else:
            standalone_dmes.append(dme)

    navaid_features: list[dict[str, Any]] = []
    for vor in ofmx_root.findall("Vor"):
        uid = vor.find("VorUid")
        if uid is None:
            continue
        vmid = uid.attrib.get("mid", "")
        nid = (uid.findtext("codeId") or "").strip().upper()
        lat = parse_ofmx_coord(uid.findtext("geoLat"))
        lon = parse_ofmx_coord(uid.findtext("geoLong"))
        if not nid or lat is None or lon is None:
            continue
        vtype = (vor.findtext("codeType") or "VOR").strip().upper()
        has_dme = vmid in vor_mids_with_dme
        navaid_type = f"{vtype}/DME" if has_dme and "DME" not in vtype else vtype
        freq = parse_float(vor.findtext("valFreq"))
        elev = parse_float(vor.findtext("valElev"))
        uom = (vor.findtext("uomDistVer") or "FT").strip().upper()
        elev_ft = int(round((elev * FT_PER_M) if uom == "M" else elev)) if elev is not None else None
        navaid_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                "properties": {
                    "kind": "VOR",
                    "id": nid,
                    "name": (vor.findtext("txtName") or nid).strip(),
                    "navaid_type": navaid_type,
                    "freq": freq,
                    "freq_str": f"{freq:.2f}" if freq is not None else "",
                    "has_dme": has_dme,
                    "elevation_ft": elev_ft,
                },
            }
        )

    for ndb in ofmx_root.findall("Ndb"):
        uid = ndb.find("NdbUid")
        if uid is None:
            continue
        nid = (uid.findtext("codeId") or "").strip().upper()
        lat = parse_ofmx_coord(uid.findtext("geoLat"))
        lon = parse_ofmx_coord(uid.findtext("geoLong"))
        if not nid or lat is None or lon is None:
            continue
        freq = parse_float(ndb.findtext("valFreq"))
        elev = parse_float(ndb.findtext("valElev"))
        uom = (ndb.findtext("uomDistVer") or "FT").strip().upper()
        elev_ft = int(round((elev * FT_PER_M) if uom == "M" else elev)) if elev is not None else None
        navaid_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                "properties": {
                    "kind": "NDB",
                    "id": nid,
                    "name": (ndb.findtext("txtName") or nid).strip(),
                    "navaid_type": "NDB",
                    "freq": freq,
                    "freq_str": f"{freq:.1f}" if freq is not None else "",
                    "has_dme": False,
                    "elevation_ft": elev_ft,
                },
            }
        )

    for dme in standalone_dmes:
        uid = dme.find("DmeUid")
        if uid is None:
            continue
        nid = (uid.findtext("codeId") or "").strip().upper()
        lat = parse_ofmx_coord(uid.findtext("geoLat"))
        lon = parse_ofmx_coord(uid.findtext("geoLong"))
        if not nid or lat is None or lon is None:
            continue
        freq = parse_float(dme.findtext("valGhostFreq"))
        ch = (dme.findtext("codeChannel") or "").strip()
        elev = parse_float(dme.findtext("valElev"))
        uom = (dme.findtext("uomDistVer") or "FT").strip().upper()
        elev_ft = int(round((elev * FT_PER_M) if uom == "M" else elev)) if elev is not None else None
        navaid_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                "properties": {
                    "kind": "DME",
                    "id": nid,
                    "name": (dme.findtext("txtName") or nid).strip(),
                    "navaid_type": "DME",
                    "freq": freq,
                    "freq_str": f"{freq:.2f}" if freq is not None else ch,
                    "has_dme": True,
                    "elevation_ft": elev_ft,
                },
            }
        )

    # ── Waypoints (Designated Points) ───────────────────────────────────────
    waypoint_features: list[dict[str, Any]] = []
    for dpn in ofmx_root.findall("Dpn"):
        uid = dpn.find("DpnUid")
        if uid is None:
            continue
        wid = (uid.findtext("codeId") or "").strip()
        lat = parse_ofmx_coord(uid.findtext("geoLat"))
        lon = parse_ofmx_coord(uid.findtext("geoLong"))
        if not wid or lat is None or lon is None:
            continue
        assoc = dpn.find("AhpUidAssoc")
        ad_code = (assoc.findtext("codeId") or "").strip().upper() if assoc is not None else None
        waypoint_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                "properties": {
                    "id": wid,
                    "name": (dpn.findtext("txtName") or wid).strip(),
                    "wp_type": map_waypoint_type(dpn.findtext("codeType")),
                    "aerodrome": ad_code or None,
                },
            }
        )

    return {
        "airspace": {"type": "FeatureCollection", "features": airspace_features},
        "aerodromes": {"type": "FeatureCollection", "features": aerodrome_features},
        "navaids": {"type": "FeatureCollection", "features": navaid_features},
        "waypoints": {"type": "FeatureCollection", "features": waypoint_features},
        "runways": {"type": "FeatureCollection", "features": runway_features},
        "runway_thresholds": {"type": "FeatureCollection", "features": threshold_features},
    }


# ── 2. LPS SR eAIP Slovakia Discovery, ENR 5.4 Obstacles & AD 2 Charts ───────


MONTH_MAP = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


def discover_active_lps_eaip() -> tuple[str, str]:
    """
    Find the currently effective LPS SR eAIP HTML directory URL and its
    ISO effective date (YYYY-MM-DD) from https://aim.lps.sk/web/index.php?fn=200&lng=en.
    """
    raw = http_get(LPS_AIP_INDEX_URL, headers={"User-Agent": BROWSER_UA}, timeout=20).decode(
        "windows-1250", "ignore"
    )
    links = sorted(
        set(
            re.findall(
                r"https://aim\.lps\.sk/web/eAIP_SR/(AIP_SR_EFF_(\d{2})([A-Z]{3})(\d{4})[^/\"']*)/html/LZ-frameset-en-SK\.html",
                raw,
            )
        )
    )
    if not links:
        raise RuntimeError("Could not locate any eAIP SR link on aim.lps.sk")

    today = datetime.date.today()
    parsed: list[tuple[datetime.date, str]] = []
    for folder, day_s, mon_s, yr_s in links:
        m = MONTH_MAP.get(mon_s.upper())
        if not m:
            continue
        eff = datetime.date(int(yr_s), m, int(day_s))
        parsed.append((eff, f"https://aim.lps.sk/web/eAIP_SR/{folder}/html/"))
    if not parsed:
        raise RuntimeError("Could not parse effective date from eAIP SR links")

    # Prefer the latest edition effective on or before today; otherwise earliest upcoming.
    active = [p for p in parsed if p[0] <= today]
    chosen_date, base_url = max(active, key=lambda x: x[0]) if active else min(parsed, key=lambda x: x[0])
    return base_url, chosen_date.isoformat()


def map_lps_obstacle_kind(raw_type: str) -> str:
    t = raw_type.lower()
    if "wind" in t or "turbine" in t:
        return "wind_turbine"
    if "chimney" in t or "stack" in t:
        return "chimney"
    if "building" in t or "bridge" in t or "cooling" in t or "silo" in t:
        return "building"
    if any(k in t for k in ("tower", "mast", "pole", "antenna", "pylon", "spire", "flare")):
        return "tower"
    return "other"


def fetch_lps_enr54_obstacles(eaip_base: str) -> list[dict[str, Any]]:
    """Fetch and parse official LPS SR eAIP ENR 5.4 Area 1 obstacle table."""
    url = f"{eaip_base}LZ-ENR-5.4-en-SK.html"
    print(f"[eaip] Fetching ENR 5.4 obstacles: {url}")
    page = http_get(url, headers={"User-Agent": BROWSER_UA}, timeout=30).decode("utf-8", "ignore")
    features: list[dict[str, Any]] = []

    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, flags=re.S | re.I):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S | re.I)
        if len(tds) < 4:
            continue
        name = clean_html_text(tds[0])
        otype = clean_html_text(tds[1])
        pos_text = clean_html_text(tds[2])
        elev_text = clean_html_text(tds[3])

        lats = [parse_dms_coord(m) for m in re.findall(r"\b\d{6}(?:\.\d+)?[NS]\b", pos_text)]
        lons = [parse_dms_coord(m) for m in re.findall(r"\b\d{7}(?:\.\d+)?[EW]\b", pos_text)]
        lats_ok = [v for v in lats if v is not None]
        lons_ok = [v for v in lons if v is not None]
        if not lats_ok or not lons_ok:
            continue
        lat = sum(lats_ok) / len(lats_ok)
        lon = sum(lons_ok) / len(lons_ok)

        # Format is typically "353/143" or "308 308 /169" (ELEV/HGT in metres)
        m_eh = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", elev_text)
        if not m_eh:
            continue
        elev_m = float(m_eh.group(1))
        height_m = float(m_eh.group(2))
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                "properties": {
                    "kind": map_lps_obstacle_kind(otype),
                    "name": name or otype.title() or "Obstacle",
                    "elevation_m": round(elev_m, 1),
                    "height_m": round(height_m, 1),
                    "elevation_ft": int(round(elev_m * FT_PER_M)),
                    "source": "lps_sr",
                },
            }
        )
    print(f"[eaip] Parsed {len(features)} official Area 1 obstacles from ENR 5.4")
    return features


def fetch_openaip_obstacles(api_key: str) -> list[dict[str, Any]]:
    """Optionally fetch Slovakia obstacles from OpenAIP Core API."""
    type_map = {1: "chimney", 2: "building", 3: "wind_turbine", 4: "tower"}
    out: list[dict[str, Any]] = []
    page = 1
    while True:
        url = f"https://api.core.openaip.net/api/obstacles?country=SK&page={page}&limit=1000"
        raw = http_get(url, headers={"x-openaip-api-key": api_key}, timeout=30)
        payload = json.loads(raw.decode("utf-8"))
        items = payload.get("items") or []
        for item in items:
            geom = item.get("geometry") or {}
            coords = geom.get("coordinates")
            if geom.get("type") != "Point" or not isinstance(coords, list) or len(coords) < 2:
                continue
            lon, lat = float(coords[0]), float(coords[1])
            elev_m = float((item.get("elevation") or {}).get("value") or 0)
            height_m = float((item.get("heightAgl") or {}).get("value") or 0)
            out.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                    "properties": {
                        "kind": type_map.get(item.get("type"), "other"),
                        "name": (item.get("name") or "Obstacle").strip(),
                        "elevation_m": round(elev_m, 1),
                        "height_m": round(height_m, 1),
                        "elevation_ft": int(round(elev_m * FT_PER_M)),
                        "source": "openaip",
                    },
                }
            )
        total_pages = int(payload.get("totalPages") or 1)
        if page >= total_pages or not items:
            break
        page += 1
    print(f"[openaip] Fetched {len(out)} obstacles for SK")
    return out


def merge_obstacles(
    primary: list[dict[str, Any]], secondary: list[dict[str, Any]], dedup_m: float = 100.0
) -> list[dict[str, Any]]:
    """Keep all primary (LPS SR) obstacles and add non-duplicate secondary ones."""
    merged = list(primary)
    for feat in secondary:
        lon, lat = feat["geometry"]["coordinates"]
        if any(
            dist_m(lat, lon, p["geometry"]["coordinates"][1], p["geometry"]["coordinates"][0])
            <= dedup_m
            for p in primary
        ):
            continue
        merged.append(feat)
    return merged


def classify_chart_kind(title: str) -> str:
    t = title.upper()
    if "VISUAL APPROACH" in t or "VAC" in t:
        return "VAC"
    if "PARKING" in t or "DOCKING" in t or "PDC" in t:
        return "PDC"
    if "GROUND MOVEMENT" in t or "GMC" in t:
        return "GMC"
    if "AERODROME CHART" in t or "HELIPORT CHART" in t:
        return "ADC"
    if "OBSTACLE" in t or "TERRAIN" in t or "AOC" in t or "PATC" in t:
        return "OBST"
    if "AREA CHART" in t or "MINIMUM ALTITUDE" in t or "ATCSMAC" in t or "ATC SURVEILLANCE" in t:
        return "AREA"
    if "STANDARD DEPARTURE" in t or "SID" in t:
        return "SID"
    if "STANDARD ARRIVAL" in t or "STAR" in t:
        return "STAR"
    if "INSTRUMENT APPROACH" in t or "IAC" in t or "ILS" in t or "RNP" in t or "VOR" in t or "NDB" in t:
        return "IAC"
    return "OTHER"


def fetch_lps_charts_index(eaip_base: str, effective_date: str) -> dict[str, Any]:
    """Build an openvfr.charts/1 index from official LPS SR eAIP AD 2 pages."""
    menu_url = f"{eaip_base}LZ-menu-en-SK.html"
    print(f"[eaip] Fetching AD 2 charts index from {menu_url}")
    menu = http_get(menu_url, headers={"User-Agent": BROWSER_UA}, timeout=20).decode("utf-8", "ignore")
    icaos = sorted(set(re.findall(r"LZ-AD-2\.(LZ[A-Z]{2})-en-SK\.html", menu)))
    aerodromes: dict[str, Any] = {}

    for icao in icaos:
        info_url = f"{eaip_base}LZ-AD-2.{icao}-en-SK.html"
        ad_html = http_get(info_url, headers={"User-Agent": BROWSER_UA}, timeout=20).decode(
            "utf-8", "ignore"
        )
        # Extract aerodrome title
        m_title = re.search(r"<title[^>]*>(.*?)</title>", ad_html, flags=re.S | re.I)
        ad_name = clean_html_text(m_title.group(1)) if m_title else icao
        ad_name = re.sub(rf"^eAIP\s+Slovak\s+Republic\s*[-–—]?\s*", "", ad_name, flags=re.I).strip()

        # Locate AD 2.24 section (Charts related to an aerodrome)
        idx = ad_html.find(f"{icao}-AD-2.24")
        section = ad_html[idx:] if idx != -1 else ad_html

        charts: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", section, flags=re.S | re.I):
            hrefs = re.findall(r"href=[\'\"]([^\'\"]+\.pdf)[\'\"]", tr, flags=re.I)
            if not hrefs:
                continue
            pdf_url = urllib.parse.urljoin(info_url, hrefs[0])
            if not pdf_url.startswith("https://") or pdf_url in seen_urls:
                continue
            seen_urls.add(pdf_url)
            tds = [clean_html_text(td) for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S | re.I)]
            title = tds[0] if tds else Path(urllib.parse.urlparse(pdf_url).path).stem
            if not title or title.lower().startswith("printable version"):
                continue
            slug = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(urllib.parse.urlparse(pdf_url).path).stem).strip("_")
            chart_id = f"{slug}_{effective_date.replace('-', '')}"[:64]
            chart_key = f"{icao}-{slug}"[:120]
            charts.append(
                {
                    "id": chart_id,
                    "key": chart_key,
                    "title": title,
                    "kind": classify_chart_kind(title),
                    "url": pdf_url,
                    "effective": effective_date,
                }
            )
        if charts:
            aerodromes[icao] = {
                "name": ad_name or icao,
                "info_url": info_url,
                "charts": charts,
            }
            print(f"[eaip]   {icao}: {len(charts)} charts")

    return {
        "schema": "openvfr.charts/1",
        "country": COUNTRY_CODE,
        "cycle": effective_date,
        "source": {
            "name": "LPS SR · eAIP & VFR Manual Slovakia",
            "url": LPS_SOURCE_URL,
            "attribution": "© LPS SR, š. p.",
        },
        "display": {"document": True, "overlay": False},
        "aerodromes": aerodromes,
    }


# ── 2b. LPS SR VFR Manual Slovakia — Official Aerodrome Traffic Circuits ─────


def _circuit_aircraft_group(desc: str, nazov: str) -> str | None:
    """Map LPS SR Slovak circuit description to OpenVFR aircraft group."""
    text = f"{desc} {nazov}".lower()
    if any(k in text for k in ("bezmotor", "vetron", "vetroň", "glider")):
        return "glider"
    if any(k in text for k in ("motor", "powered")):
        return "powered"
    if any(k in text for k in ("ultralight", "ull")):
        return "ultralight"
    if any(k in text for k in ("heli", "vrtul")):
        return "helicopter"
    return None


def _signed_area_ccw(coords: list[list[float]]) -> float:
    """Shoelace signed area in lon/lat; positive = counter-clockwise (LH)."""
    n = len(coords)
    if n < 3:
        return 0.0
    return (
        sum(
            coords[i][0] * coords[(i + 1) % n][1] - coords[(i + 1) % n][0] * coords[i][1]
            for i in range(n)
        )
        * 0.5
    )


def _select_runways_for_circuit(runways: list[dict[str, Any]], aircraft: str | None) -> list[dict[str, Any]]:
    """Select runways matching the circuit's aircraft category (gliders -> grass, powered -> paved when both exist)."""
    with_thr = [
        rw
        for rw in runways
        if len(rw.get("thresholds") or []) >= 2
        and all("lat" in t and "lon" in t for t in (rw.get("thresholds") or [])[:2])
    ]
    if not with_thr:
        return []
    grass = [rw for rw in with_thr if str(rw.get("surface") or "").upper() in ("GRASS", "TURF", "UNPAVED")]
    paved = [rw for rw in with_thr if str(rw.get("surface") or "").upper() in ("ASPH", "CONC")]
    if aircraft == "glider" and grass:
        return grass
    if aircraft == "powered" and paved:
        return paved
    return with_thr


def _derive_runway_hands(
    coords: list[list[float]], runways: list[dict[str, Any]]
) -> list[tuple[str, str, str, str]]:
    """
    Determine (end0, hand0, end1, hand1) for each runway from the circuit centroid's
    side relative to the runway centerline (cross product of take-off vector and
    midpoint->centroid vector).
    """
    cx = sum(c[0] for c in coords) / len(coords)
    cy = sum(c[1] for c in coords) / len(coords)
    kx = math.cos(math.radians(cy))
    out: list[tuple[str, str, str, str]] = []
    for rw in runways:
        t0, t1 = rw["thresholds"][0], rw["thresholds"][1]
        ux = (t1["lon"] - t0["lon"]) * kx
        uy = t1["lat"] - t0["lat"]
        mx = (t0["lon"] + t1["lon"]) * 0.5
        my = (t0["lat"] + t1["lat"]) * 0.5
        dx = (cx - mx) * kx
        dy = cy - my
        cross = ux * dy - uy * dx
        d0 = str(t0["designator"]).strip().upper()
        d1 = str(t1["designator"]).strip().upper()
        if not d0 or not d1:
            continue
        if cross >= 0:
            out.append((d0, "left", d1, "right"))
        else:
            out.append((d0, "right", d1, "left"))
    return out


def fetch_lps_vfrm_circuits(
    aerodromes_fc: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """
    Fetch official Slovak aerodrome traffic circuits from LPS SR VFR Manual GIS
    (VFRM_popup/MapServer/6, subtype=4), build OpenVFR `sk-aerodrome-details.geojson`
    features, and derive structured `circuits` rows per aerodrome ICAO.
    """
    print(f"[vfrm] Fetching official Slovak traffic circuits: {LPS_VFRM_LINES_URL}")
    raw = http_get(LPS_VFRM_LINES_URL, headers={"User-Agent": BROWSER_UA}, timeout=30)
    gj = json.loads(raw.decode("utf-8"))
    features = gj.get("features") or []

    ad_by_icao: dict[str, dict[str, Any]] = {
        f["properties"]["icao"]: f for f in aerodromes_fc["features"] if f["properties"].get("icao")
    }
    prov = {
        "source_name": "LPS SR · VFR Manual Slovakia",
        "source_url": LPS_VFRM_URL,
        "method": "gis_vfrm",
    }

    detail_features: list[dict[str, Any]] = []
    circuits_by_icao: dict[str, list[dict[str, Any]]] = {}
    seen_geom: set[tuple[str, float, float, int]] = set()

    for feat in features:
        geom = feat.get("geometry") or {}
        if geom.get("type") != "LineString":
            continue
        raw_coords = geom.get("coordinates") or []
        if len(raw_coords) < 2:
            continue
        coords = [[round(float(c[0]), 6), round(float(c[1]), 6)] for c in raw_coords]
        p = feat.get("properties") or {}
        ad_raw = str(p.get("AD") or "").strip()
        desc = str(p.get("description") or "").strip()
        nazov = str(p.get("nazov") or "").strip()
        remark = str(p.get("remark") or "").strip()
        if remark.lower() in ("<null>", "none"):
            remark = ""

        # Resolve aerodrome ICAO (exact match, known Slovak name map, or nearest within 5 km)
        icao = VFRM_NAME_TO_ICAO.get(ad_raw, ad_raw.upper())
        if icao not in ad_by_icao:
            cx = sum(c[0] for c in coords) / len(coords)
            cy = sum(c[1] for c in coords) / len(coords)
            nearest_icao: str | None = None
            nearest_d = 5000.0
            for cand_icao, cand_feat in ad_by_icao.items():
                alon, alat = cand_feat["geometry"]["coordinates"]
                d = dist_m(cy, cx, alat, alon)
                if d < nearest_d:
                    nearest_d = d
                    nearest_icao = cand_icao
            if not nearest_icao:
                continue
            icao = nearest_icao

        # Deduplicate identical geometries published twice in VFRM GIS (e.g. LZNZ, LZKC)
        cx = sum(c[0] for c in coords) / len(coords)
        cy = sum(c[1] for c in coords) / len(coords)
        dedup_key = (icao, round(cx, 4), round(cy, 4), len(coords))
        if dedup_key in seen_geom:
            continue
        seen_geom.add(dedup_key)

        # Holding loop (e.g. LZDV): emit as OpenVFR holding point with orbit direction
        if desc.lower() == "holding":
            direction = "left" if _signed_area_ccw(coords) > 0 else "right"
            detail_features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [round(cx, 6), round(cy, 6)]},
                    "properties": {
                        "icao": icao,
                        "kind": "holding",
                        "name": nazov or "Holding",
                        "direction": direction,
                        "geometry_quality": "exact",
                        "provenance": prov,
                    },
                }
            )
            continue

        aircraft = _circuit_aircraft_group(desc, nazov)
        ad_feat = ad_by_icao[icao]
        matched_rwys = _select_runways_for_circuit(ad_feat["properties"].get("runways") or [], aircraft)
        hands = _derive_runway_hands(coords, matched_rwys)

        # Check whether the LineString is a closed loop (~150 m tolerance, matching OpenVFR's isBothWaysLoop)
        gap = math.hypot(coords[0][0] - coords[-1][0], coords[0][1] - coords[-1][1])
        is_closed = len(coords) >= 4 and gap <= 0.002
        if is_closed and coords[0] != coords[-1]:
            coords.append(coords[0])

        # Build OpenVFR-compatible circuit name ("Traffic circuit ... — RWY 04R RH · RWY 22L LH")
        rwy_ends: list[str] = []
        hand_parts: list[str] = []
        for d0, h0, d1, h1 in hands:
            if d0 not in rwy_ends:
                rwy_ends.append(d0)
            if d1 not in rwy_ends:
                rwy_ends.append(d1)
        if hands:
            d0, h0, d1, h1 = hands[0]
            hand_parts.append(f"RWY {d0} {'LH' if h0 == 'left' else 'RH'}")
            hand_parts.append(f"RWY {d1} {'LH' if h1 == 'left' else 'RH'}")

        label_prefix = ""
        if nazov:
            label_prefix = f"Traffic circuit ({nazov})"
        elif aircraft == "glider":
            label_prefix = "Traffic circuit gliders"
        elif aircraft == "powered":
            label_prefix = "Traffic circuit powered"
        if hand_parts:
            rwy_str = " \u00b7 ".join(hand_parts)
            name = f"{label_prefix} \u2014 {rwy_str}" if label_prefix else rwy_str
        else:
            name = label_prefix or "Traffic circuit"

        props: dict[str, Any] = {
            "icao": icao,
            "kind": "circuit_leg",
            "name": name,
            "oneWay": False,
            "geometry_quality": "exact",
            "provenance": prov,
        }
        if rwy_ends:
            # OpenVFR expects "|04|22|" matching /^\|([0-9]{2}[LRC]?\|)+$/
            valid_ends = [e for e in rwy_ends if re.match(r"^[0-9]{2}[LRC]?$", e)]
            if valid_ends:
                props["rwys"] = "|" + "|".join(valid_ends) + "|"
        if aircraft and aircraft != "powered":
            props["aircraft"] = aircraft
        if remark and remark.lower() != "obojsmerny":
            props["remarks"] = remark

        detail_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": coords},
                "properties": props,
            }
        )

        # Populate aerodrome card `circuits` entries
        ad_circuits = circuits_by_icao.setdefault(icao, [])
        for d0, h0, d1, h1 in hands:
            for rwy_end, direction in ((d0, h0), (d1, h1)):
                entry = {
                    "runway": rwy_end,
                    "direction": direction,
                    "altitude_ft": None,
                    "altitude_ref": None,
                    "aircraft": aircraft if aircraft and aircraft != "powered" else None,
                }
                if entry not in ad_circuits:
                    ad_circuits.append(entry)

    print(
        f"[vfrm] Built {len(detail_features)} circuit/holding features across "
        f"{len(circuits_by_icao)} Slovak aerodromes"
    )
    return {"type": "FeatureCollection", "features": detail_features}, circuits_by_icao


def merge_lps_vfrm_charts(charts_index: dict[str, Any], effective_date: str) -> int:
    """Merge official LPS SR VFR Manual aerodrome PDF sheets (gis.lps.sk) into charts_index."""
    print(f"[vfrm] Fetching VFR Manual aerodrome PDF links: {LPS_VFRM_ADHP_URL}")
    raw = http_get(LPS_VFRM_ADHP_URL, headers={"User-Agent": BROWSER_UA}, timeout=20)
    data = json.loads(raw.decode("utf-8"))
    added = 0
    for feat in data.get("features") or []:
        a = feat.get("attributes") or {}
        icao = str(a.get("ICAO_TXT") or a.get("IDENT_TXT") or "").strip().upper()
        name = str(a.get("NAME_TXT") or icao).strip()
        pdf_en = str(a.get("PDF_link_EN") or "").strip()
        if not re.match(r"^[A-Z]{4}$", icao) or not pdf_en.startswith("https://") or not pdf_en.lower().endswith(".pdf"):
            continue
        ad_entry = charts_index["aerodromes"].setdefault(
            icao, {"name": name, "info_url": LPS_VFRM_URL, "charts": []}
        )
        if any(c.get("url") == pdf_en for c in ad_entry["charts"]):
            continue
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(urllib.parse.urlparse(pdf_en).path).stem).strip("_")
        ad_entry["charts"].append(
            {
                "id": f"{slug}_{effective_date.replace('-', '')}"[:64],
                "key": f"{icao}-{slug}"[:120],
                "title": "VFR Manual Aerodrome Sheet (EN)",
                "kind": "VAC",
                "url": pdf_en,
                "effective": effective_date,
            }
        )
        added += 1
    print(f"[vfrm] Merged {added} VFR Manual aerodrome PDF sheets into charts index")
    return added


def fetch_lps_aup_activation() -> dict[str, Any]:
    """
    Fetch live Slovak AUP/UUP airspace reservations from LPS SR's public LARA
    ArcGIS FeatureServer and convert to OpenVFR's `openvfr.activation/1` schema
    for `sk-activation.json` (deliberately omitted from manifest.json).
    """
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/json"}
    res_data = json.loads(http_get(LPS_AUP_RES_URL, headers=headers, timeout=20).decode("utf-8"))
    try:
        st_data = json.loads(http_get(LPS_AUP_STATUS_URL, headers=headers, timeout=15).decode("utf-8"))
    except Exception:
        st_data = {}

    latest_ms = 0
    for f in st_data.get("features") or []:
        u = (f.get("attributes") or {}).get("latestupdate")
        if isinstance(u, (int, float)) and u > latest_ms:
            latest_ms = int(u)
    now_dt = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    created_dt = (
        datetime.datetime.fromtimestamp(latest_ms / 1000.0, tz=datetime.timezone.utc).replace(microsecond=0)
        if latest_ms > 0
        else now_dt
    )
    created_iso = created_dt.isoformat().replace("+00:00", "Z")

    by_date: dict[str, dict[str, list[dict[str, Any]]]] = {now_dt.date().isoformat(): {}}
    row_count = 0
    for feat in res_data.get("features") or []:
        a = feat.get("attributes") or {}
        airspace = str(a.get("airspace") or "").strip()
        if not airspace:
            continue
        if str(a.get("status") or "").strip().upper() == "CANCELLED":
            continue
        desig = re.sub(r"\s+", "", airspace.upper())
        start_ms = a.get("startdate")
        end_ms = a.get("enddate")
        if not isinstance(start_ms, (int, float)) or not isinstance(end_ms, (int, float)) or end_ms <= start_ms:
            continue

        start_dt = datetime.datetime.fromtimestamp(start_ms / 1000.0, tz=datetime.timezone.utc).replace(microsecond=0)
        end_dt = datetime.datetime.fromtimestamp(end_ms / 1000.0, tz=datetime.timezone.utc).replace(microsecond=0)
        start_iso = start_dt.isoformat().replace("+00:00", "Z")
        end_iso = end_dt.isoformat().replace("+00:00", "Z")
        start_day = start_dt.date()
        end_day = end_dt.date()

        base = str(a.get("base") or "").strip()
        top = str(a.get("top_") or "").strip()
        info = " – ".join(x for x in (base, top) if x)
        row = {
            "desig": desig,
            "name": str(a.get("label2") or desig).strip(),
            "upper": top,
            "start": start_iso,
            "end": end_iso,
            "start_raw": start_dt.strftime("%H:%M") if start_day == end_day else start_day.isoformat(),
            "end_raw": end_dt.strftime("%H:%M") if start_day == end_day else end_day.isoformat(),
            "activity": str(a.get("activity_code") or "").strip(),
            "info": info,
            "section": str(a.get("airspace_type") or "AUP").strip(),
        }

        cur = start_day
        for _ in range(7):
            if cur > end_day:
                break
            by_date.setdefault(cur.isoformat(), {}).setdefault(desig, []).append(row)
            cur += datetime.timedelta(days=1)
        row_count += 1

    plans = [
        {"date": d, "version": 1, "created": created_iso, "areas": areas}
        for d, areas in sorted(by_date.items())
    ]
    print(f"[aup] Fetched {row_count} active LPS SR AUP/UUP reservations across {len(plans)} day(s)")
    return {
        "schema": "openvfr.activation/1",
        "country": COUNTRY_CODE,
        "source": {
            "name": "LPS SR AUP/UUP (LARA)",
            "url": LPS_VFRM_URL,
            "attribution": "LPS SR AUP/UUP",
        },
        "plans": plans,
    }


# ── 3. Manifest & Search Index Updates ───────────────────────────────────────


def update_search_index(
    out_dir: Path,
    aerodromes: dict[str, Any],
    navaids: dict[str, Any],
    waypoints: dict[str, Any],
) -> tuple[int, str]:
    """Merge Slovakia items into search-index.json (preserving other countries)."""
    path = out_dir / "search-index.json"
    existing_items: list[Any] = []
    existing_countries: set[str] = set()
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if old.get("v") == 1 and isinstance(old.get("items"), list):
                existing_items = [it for it in old["items"] if len(it) >= 5 and it[4] != COUNTRY_CODE]
                existing_countries = {str(c) for c in old.get("countries", [])}
        except Exception:
            pass

    sk_items: list[list[Any]] = []
    for f in aerodromes["features"]:
        lon, lat = f["geometry"]["coordinates"]
        p = f["properties"]
        sk_items.append(["AD", p["icao"], p["name"], p["icao"], COUNTRY_CODE, lon, lat])
    for f in navaids["features"]:
        lon, lat = f["geometry"]["coordinates"]
        p = f["properties"]
        kind = "VOR" if p.get("kind") == "VOR" else "NDB"
        sk_items.append([kind, p["id"], p["name"], p.get("freq_str") or "", COUNTRY_CODE, lon, lat])
    for f in waypoints["features"]:
        lon, lat = f["geometry"]["coordinates"]
        p = f["properties"]
        kind = "MRP" if p.get("wp_type") == "MRP" else "RP"
        sk_items.append(
            [kind, p["id"], p["name"], p.get("aerodrome") or p.get("wp_type") or "", COUNTRY_CODE, lon, lat]
        )

    existing_countries.add(COUNTRY_CODE)
    merged_items = sorted(
        existing_items + sk_items,
        key=lambda it: (str(it[4]), str(it[0]), str(it[1]), str(it[2]), float(it[5]), float(it[6])),
    )
    doc = {
        "v": 1,
        "countries": sorted(existing_countries),
        "items": merged_items,
    }
    return write_json_atomic(path, doc)


def update_manifest(
    out_dir: Path,
    airac: str,
    file_meta: dict[str, tuple[int, str]],
    dataset_counts: dict[str, int],
    airspace_classes: list[str],
) -> None:
    """Merge Slovakia files, dataset metadata, and airspace_classes into manifest.json."""
    path = out_dir / "manifest.json"
    epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    now_dt = (
        datetime.datetime.fromtimestamp(int(epoch), tz=datetime.timezone.utc)
        if epoch.isdigit()
        else datetime.datetime.now(datetime.timezone.utc)
    )
    now_iso = now_dt.replace(microsecond=0).isoformat()
    manifest: dict[str, Any] = {"generated_at": now_iso, "countries": {}, "files": {}, "airspace_classes": {}}
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(old, dict):
                manifest.update(old)
        except Exception:
            pass

    manifest["generated_at"] = now_iso
    manifest.setdefault("files", {})
    manifest.setdefault("countries", {})
    manifest.setdefault("airspace_classes", {})

    for fname, (size, sha) in sorted(file_meta.items()):
        entry: dict[str, Any] = {"sha256": sha, "bytes": size}
        prev = manifest["files"].get(fname)
        if isinstance(prev, dict):
            for extra in ("maxzoom", "levels"):
                if extra in prev:
                    entry[extra] = prev[extra]
        manifest["files"][fname] = entry

    sk_datasets = manifest["countries"].setdefault(COUNTRY_CODE, {})
    for ds_id, count in sorted(dataset_counts.items()):
        entry = {"loaded_at": now_iso, "row_count": count}
        if ds_id in ("airspace", "aerodromes", "navaids", "waypoints", "runways", "runway_thresholds"):
            entry["airac_cycle"] = airac
        sk_datasets[ds_id] = entry

    manifest["airspace_classes"][COUNTRY_CODE] = sorted(set(airspace_classes))
    write_json_atomic(path, manifest)


# ── Main ─────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build OpenVFR aviation data files for Slovakia (sk / LZBB).")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("apps/web/public/tiles"),
        help="Destination directory for sk-*.geojson, charts, search-index.json and manifest.json",
    )
    parser.add_argument("--airac", help="Explicit 4-digit AIRAC cycle (e.g. 2613); auto-detected by default")
    parser.add_argument("--ofmx-zip", type=Path, help="Use a local ofmx_lz.zip instead of downloading from OFM")
    parser.add_argument("--skip-eaip", action="store_true", help="Skip fetching LPS SR eAIP obstacles and charts")
    parser.add_argument(
        "--skip-vfrm",
        action="store_true",
        help="Skip fetching LPS SR VFR Manual traffic circuits and VFR aerodrome PDF sheets",
    )
    parser.add_argument(
        "--skip-aup",
        action="store_true",
        help="Skip fetching live LPS SR AUP/UUP airspace activation into sk-activation.json",
    )
    parser.add_argument(
        "--openaip-key",
        default=os.environ.get("OPENAIP_API_KEY", ""),
        help="Optional OpenAIP API key to merge additional SK obstacles",
    )
    args = parser.parse_args(argv)

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. OFMX aviation datasets
    if args.ofmx_zip:
        airac = args.airac or airac_cycle_for_date(datetime.date.today())[0]
        zip_bytes = args.ofmx_zip.read_bytes()
    else:
        airac, zip_bytes = fetch_ofmx_zip(args.airac)

    datasets = parse_ofmx(zip_bytes)

    # 2. Obstacles & official charts from LPS SR eAIP (+ optional OpenAIP)
    lps_obstacles: list[dict[str, Any]] = []
    charts_index: dict[str, Any] | None = None
    eff_date = datetime.date.today().isoformat()
    if not args.skip_eaip:
        try:
            eaip_base, eff_date = discover_active_lps_eaip()
            print(f"[eaip] Active eAIP SR effective {eff_date}: {eaip_base}")
            lps_obstacles = fetch_lps_enr54_obstacles(eaip_base)
            charts_index = fetch_lps_charts_index(eaip_base, eff_date)
        except Exception as exc:
            print(f"[eaip] Warning: LPS SR eAIP fetch failed ({exc}); continuing with OFMX data", file=sys.stderr)

    # 2b. Official aerodrome traffic circuits & VFR sheets from LPS SR VFR Manual GIS
    aerodrome_details_fc: dict[str, Any] | None = None
    if not args.skip_vfrm:
        try:
            aerodrome_details_fc, circuits_by_icao = fetch_lps_vfrm_circuits(datasets["aerodromes"])
            vfrm_prov = {
                "source_name": "LPS SR · VFR Manual Slovakia",
                "source_url": LPS_VFRM_URL,
                "method": "gis_vfrm",
            }
            for ad_feat in datasets["aerodromes"]["features"]:
                icao = ad_feat["properties"].get("icao")
                if icao and icao in circuits_by_icao:
                    ad_feat["properties"]["circuits"] = circuits_by_icao[icao]
                    ad_feat["properties"].setdefault("provenance", {})["circuits"] = vfrm_prov
            if charts_index is None:
                charts_index = {
                    "schema": "openvfr.charts/1",
                    "country": COUNTRY_CODE,
                    "cycle": eff_date,
                    "source": {
                        "name": "LPS SR · VFR Manual Slovakia",
                        "url": LPS_VFRM_URL,
                        "attribution": "© LPS SR, š. p.",
                    },
                    "display": {"document": True, "overlay": False},
                    "aerodromes": {},
                }
            merge_lps_vfrm_charts(charts_index, eff_date)
        except Exception as exc:
            print(f"[vfrm] Warning: LPS SR VFR Manual fetch failed ({exc}); continuing without circuits", file=sys.stderr)

    openaip_obstacles: list[dict[str, Any]] = []
    if args.openaip_key:
        try:
            openaip_obstacles = fetch_openaip_obstacles(args.openaip_key)
        except Exception as exc:
            print(f"[openaip] Warning: OpenAIP obstacle fetch failed ({exc})", file=sys.stderr)

    obstacles_fc = {
        "type": "FeatureCollection",
        "features": merge_obstacles(lps_obstacles, openaip_obstacles),
    }

    # 3. Write all Slovakia files atomically
    outputs: list[tuple[str, str, Any]] = [
        ("airspace", f"{COUNTRY_CODE}-airspace.geojson", datasets["airspace"]),
        ("aerodromes", f"{COUNTRY_CODE}-aerodromes.geojson", datasets["aerodromes"]),
        ("navaids", f"{COUNTRY_CODE}-navaids.geojson", datasets["navaids"]),
        ("waypoints", f"{COUNTRY_CODE}-waypoints.geojson", datasets["waypoints"]),
        ("runways", f"{COUNTRY_CODE}-runways.geojson", datasets["runways"]),
        ("runway_thresholds", f"{COUNTRY_CODE}-runway-thresholds.geojson", datasets["runway_thresholds"]),
        ("obstacles", f"{COUNTRY_CODE}-obstacles.geojson", obstacles_fc),
    ]

    file_meta: dict[str, tuple[int, str]] = {}
    dataset_counts: dict[str, int] = {}
    for ds_id, fname, payload in outputs:
        size, sha = write_json_atomic(out_dir / fname, payload)
        file_meta[fname] = (size, sha)
        dataset_counts[ds_id] = len(payload["features"])
        print(f"[write] {fname}: {len(payload['features'])} features ({size:,} bytes)")

    # Write curated preview copy of aerodromes and aerodrome traffic-circuit details
    ad_prev = f"{COUNTRY_CODE}-aerodromes.preview.geojson"
    size, sha = write_json_atomic(out_dir / ad_prev, datasets["aerodromes"])
    file_meta[ad_prev] = (size, sha)

    if aerodrome_details_fc is not None:
        for suffix in ("aerodrome-details.geojson", "aerodrome-details.preview.geojson"):
            fname = f"{COUNTRY_CODE}-{suffix}"
            size, sha = write_json_atomic(out_dir / fname, aerodrome_details_fc)
            file_meta[fname] = (size, sha)
            print(f"[write] {fname}: {len(aerodrome_details_fc['features'])} features ({size:,} bytes)")

    if charts_index is not None:
        for suffix in ("charts.public.json", "charts.preview.json"):
            fname = f"{COUNTRY_CODE}-{suffix}"
            size, sha = write_json_atomic(out_dir / fname, charts_index)
            file_meta[fname] = (size, sha)
            print(f"[write] {fname}: {len(charts_index['aerodromes'])} aerodromes ({size:,} bytes)")

    # 2c. Live AUP/UUP airspace activation (deliberately omitted from manifest.json per OpenVFR convention)
    if not args.skip_aup:
        try:
            activation_doc = fetch_lps_aup_activation()
            act_name = f"{COUNTRY_CODE}-activation.json"
            act_size, _ = write_json_atomic(out_dir / act_name, activation_doc)
            print(f"[write] {act_name}: {len(activation_doc['plans'])} plan day(s) ({act_size:,} bytes)")
        except Exception as exc:
            print(f"[aup] Warning: LPS SR AUP/UUP fetch failed ({exc}); skipping sk-activation.json", file=sys.stderr)

    si_size, si_sha = update_search_index(
        out_dir, datasets["aerodromes"], datasets["navaids"], datasets["waypoints"]
    )
    file_meta["search-index.json"] = (si_size, si_sha)

    airspace_classes = [
        str(f["properties"].get("class", ""))
        for f in datasets["airspace"]["features"]
        if f["properties"].get("class")
    ]
    update_manifest(out_dir, airac, file_meta, dataset_counts, airspace_classes)
    print(f"[write] manifest.json updated for country '{COUNTRY_CODE}' (AIRAC {airac})")
    print(
        "\nNext (optional basemap/landuse/terrain PMTiles for Slovakia bbox 16.8,47.7,22.6,49.6):\n"
        "  Clip along the border rather than shipping raw overlapping --bbox extracts:\n"
        "    pmtiles extract https://build.protomaps.com/<YYYYMMDD>.pmtiles "
        f"{out_dir}/sk-basemap.pmtiles --bbox=16.8,47.7,22.6,49.6 --minzoom=7 --maxzoom=12\n"
        "  (Raw --bbox extracts overlap neighbor tiles 2-4x and keep heavy z7-z8 landuse polygons;\n"
        "   simplify/drop z7-z8 landuse, start sk-landuse.pmtiles at minzoom=9, thin summits by zoom,\n"
        "   and filter OSM elevation typos > 9000 m.)\n"
        "  Geofabrik OSM extract: https://download.geofabrik.de/europe/slovakia-latest.osm.pbf\n"
        "  See docs/self-hosting.md for landuse, hillshade/terrain, contours and MEF grids."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
