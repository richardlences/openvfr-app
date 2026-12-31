"""
Shared OpenFlightMaps (OFMX) parser, manifest/search-index updaters, and
helpers used by national OpenVFR data pipeline scripts.
"""

from __future__ import annotations

import datetime
import hashlib
import html
import io
import json
import math
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

AIRAC_ANCHOR = datetime.date(2003, 1, 23)
USER_AGENT = "open-vfr/1.0 (+https://github.com/OpenVFR/openvfr-app)"
BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
FT_PER_M = 3.280839895013123

MONTH_MAP = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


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


def build_timestamp_iso() -> str:
    """Return UTC ISO-8601 timestamp, honoring SOURCE_DATE_EPOCH for reproducible builds."""
    epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if epoch.isdigit():
        dt = datetime.datetime.fromtimestamp(int(epoch), tz=datetime.timezone.utc)
    else:
        dt = datetime.datetime.now(datetime.timezone.utc)
    return dt.replace(microsecond=0).isoformat()


def parse_ofmx_coord(val: str | None) -> float | None:
    """Parse OFMX coordinate like '50.10083333N' or '014.26000000E' to signed float."""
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
    """Parse DMS coordinate like '484334N', '0181643.5E', or '50°15'16\"N'."""
    s = token.strip().upper()
    m = re.match(r"^(\d{2,3})(\d{2})(\d{2}(?:\.\d+)?)([NSEW])$", s)
    if not m:
        m = re.match(r"^(\d{1,3})\D+(\d{1,2})\D+(\d{1,2}(?:\.\d+)?)\D*([NSEW])$", s)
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
    s = val.strip().replace(",", ".")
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


def fetch_ofmx_zip(fir_code: str, ofm_region: str, airac: str | None, label: str) -> tuple[str, bytes]:
    """Download OFMX zip for a FIR, auto-trying current and nearby AIRAC cycles."""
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
            f"{fir_code}/latest/ofmx_{ofm_region}.zip"
        )
        try:
            print(f"[ofmx] Fetching {url} ...")
            data = http_get(url, timeout=60)
            print(f"[ofmx] Downloaded {label} AIRAC {cyc} ({len(data):,} bytes)")
            return cyc, data
        except urllib.error.HTTPError as exc:
            last_err = exc
            print(f"[ofmx] AIRAC {cyc} unavailable (HTTP {exc.code})")
        except Exception as exc:
            last_err = exc
            print(f"[ofmx] AIRAC {cyc} failed: {exc}")
    raise RuntimeError(f"Could not download {label} OFMX snapshot: {last_err}")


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


def map_airspace_class_type(raw_type: str, raw_class: str, name: str = "") -> tuple[str, str] | None:
    """Map OFMX (codeType, codeClass, name) to OpenVFR (class, type), or None to skip."""
    t = raw_type.strip().upper()
    c = raw_class.strip().upper()
    n = name.strip().upper()

    # Skip FIR/UIR/FIS sectors and unpublished draft polygons
    if t in ("FIR", "UIR", "SECTOR", "PART", "OTA", "DRAFT"):
        return None
    if t == "P":
        return ("R", "P")
    if t == "D":
        return ("D", "D")
    if t == "R":
        return ("R", "R")
    if t in ("TRA", "TSA"):
        return (t, t)
    if t == "ACRO":
        # Aerobatics areas (e.g. Hungary LHSA*): render on TRA activity layer
        return ("TRA", "TRA")
    if t in ("GLDR", "HPGLDR", "W"):
        # Parachute drop zones published under HPGLDR in CZ/HU ("DROPZONE ...", "LHSDZ...")
        if "DROPZONE" in n or "SKYDIVE" in n or re.search(r"\b[A-Z]{2}SDZ", n):
            return ("PARA", "PARA")
        return ("GLDR", "GLDR")
    if t in ("MODEL", "DRONE", "DRA"):
        return ("MODEL", "MODEL" if t == "DRA" else t)
    if t == "PARA":
        return ("PARA", "PARA")
    if t in ("NRA", "PROTECT"):
        return ("NRA", "NRA")
    if t == "LFA":
        return ("LFA", "LFA")
    if t in ("ATZ", "RMZ", "TMZ"):
        return (c or "G", t)
    if t == "TIZ":
        # Traffic Information Zone (Hungary AFIS aerodromes): render on RMZ/ATZ zone layer
        return (c or "G", "RMZ")
    if t == "CLASS":
        # Controlled airspace polygon whose OFMX codeType is generic CLASS (e.g. Hungary SZOLNOK A/B class C)
        return (c or "CTA", "CTA")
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

    ser_info: dict[str, tuple[str, str]] = {}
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
        name = (ase.findtext("txtName") or uid.findtext("codeId") or "").strip()
        mapped = map_airspace_class_type(raw_type, raw_class, name)
        if mapped is None:
            continue
        cls, typ = mapped
        if raw_type.strip().upper() == "TIZ" and "TIZ" not in name.upper():
            name = f"{name} TIZ"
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


def map_obstacle_kind(raw_type: str) -> str:
    t = raw_type.lower()
    if any(k in t for k in ("wind", "turbine", "větr", "vetr", "szél", "szel")):
        return "wind_turbine"
    if any(k in t for k in ("chimney", "stack", "komín", "komin", "kémény", "kemeny", "schornstein", "kamin")):
        return "chimney"
    if any(
        k in t
        for k in (
            "building", "bridge", "cooling", "silo", "budov", "most", "chlad",
            "épület", "híd", "gebäude", "gebaude", "brücke", "brucke", "kühlturm", "kuhlturm", "kraftwerk",
        )
    ):
        return "building"
    if any(
        k in t
        for k in (
            "tower", "mast", "pole", "antenna", "pylon", "spire", "flare", "navaid",
            "stožár", "stozar", "věž", "vez", "vysílač", "vysilac", "torony", "árboc",
            "turm", "antenne", "sendemast", "seilbahn", "cable", "freileitung",
        )
    ):
        return "tower"
    return "other"


def fetch_openaip_obstacles(country_iso_upper: str, api_key: str) -> list[dict[str, Any]]:
    """Optionally fetch obstacles for a country from OpenAIP Core API."""
    type_map = {1: "chimney", 2: "building", 3: "wind_turbine", 4: "tower"}
    out: list[dict[str, Any]] = []
    page = 1
    while True:
        url = f"https://api.core.openaip.net/api/obstacles?country={country_iso_upper}&page={page}&limit=1000"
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
    print(f"[openaip] Fetched {len(out)} obstacles for {country_iso_upper}")
    return out


def merge_obstacles(
    primary: list[dict[str, Any]], secondary: list[dict[str, Any]], dedup_m: float = 100.0
) -> list[dict[str, Any]]:
    """Keep all primary obstacles and add non-duplicate secondary ones."""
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
    if (
        "VISUAL APPROACH" in t or "VFR ARRIVAL" in t or "VFR DEPARTURE" in t
        or "CHART FOR VFR" in t or "SICHTFLUGKARTE" in t or "VFRC" in t or "VAC" in t
    ):
        return "VAC"
    if "PARKING" in t or "DOCKING" in t or "PDC" in t:
        return "PDC"
    if "GROUND MOVEMENT" in t or "TAXI" in t or "GMC" in t or "TRCA" in t:
        return "GMC"
    if "AERODROME CHART" in t or "HELIPORT CHART" in t or "FLUGPLATZKARTE" in t or "ADC" in t:
        return "ADC"
    if "OBSTACLE" in t or "TERRAIN" in t or "AOC" in t or "PATC" in t:
        return "OBST"
    if "AREA CHART" in t or "MINIMUM ALTITUDE" in t or "ATCSMA" in t or "ATC SURVEILLANCE" in t:
        return "AREA"
    if "STANDARD DEPARTURE" in t or "OMNIDIRECTIONAL DEPARTURE" in t or "SID" in t:
        return "SID"
    if "STANDARD ARRIVAL" in t or "STAR" in t:
        return "STAR"
    if "INSTRUMENT APPROACH" in t or "IAC" in t or "ILS" in t or "RNP" in t or "VOR" in t or "NDB" in t:
        return "IAC"
    return "OTHER"


def update_search_index(
    out_dir: Path,
    country_code: str,
    aerodromes: dict[str, Any],
    navaids: dict[str, Any],
    waypoints: dict[str, Any],
) -> tuple[int, str]:
    """Merge a country's items into search-index.json (preserving other countries)."""
    path = out_dir / "search-index.json"
    existing_items: list[Any] = []
    existing_countries: set[str] = set()
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if old.get("v") == 1 and isinstance(old.get("items"), list):
                existing_items = [it for it in old["items"] if len(it) >= 5 and it[4] != country_code]
                existing_countries = {str(c) for c in old.get("countries", [])}
        except Exception:
            pass

    items: list[list[Any]] = []
    for f in aerodromes["features"]:
        lon, lat = f["geometry"]["coordinates"]
        p = f["properties"]
        items.append(["AD", p["icao"], p["name"], p["icao"], country_code, lon, lat])
    for f in navaids["features"]:
        lon, lat = f["geometry"]["coordinates"]
        p = f["properties"]
        kind = "VOR" if p.get("kind") == "VOR" else "NDB"
        items.append([kind, p["id"], p["name"], p.get("freq_str") or "", country_code, lon, lat])
    for f in waypoints["features"]:
        lon, lat = f["geometry"]["coordinates"]
        p = f["properties"]
        kind = "MRP" if p.get("wp_type") == "MRP" else "RP"
        items.append(
            [kind, p["id"], p["name"], p.get("aerodrome") or p.get("wp_type") or "", country_code, lon, lat]
        )

    existing_countries.add(country_code)
    merged_items = sorted(
        existing_items + items,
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
    country_code: str,
    airac: str,
    file_meta: dict[str, tuple[int, str]],
    dataset_counts: dict[str, int],
    airspace_classes: list[str],
) -> None:
    """Merge a country's files, dataset metadata, and airspace_classes into manifest.json."""
    path = out_dir / "manifest.json"
    now_iso = build_timestamp_iso()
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

    cc_datasets = manifest["countries"].setdefault(country_code, {})
    for ds_id, count in sorted(dataset_counts.items()):
        entry = {"loaded_at": now_iso, "row_count": count}
        if ds_id in ("airspace", "aerodromes", "navaids", "waypoints", "runways", "runway_thresholds"):
            entry["airac_cycle"] = airac
        cc_datasets[ds_id] = entry

    manifest["airspace_classes"][country_code] = sorted(set(airspace_classes))
    write_json_atomic(path, manifest)
