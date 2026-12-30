#!/usr/bin/env python3
"""
Build OpenVFR aviation data files for Hungary (country code: hu, FIR: LHCC).

Sources (all public, no paid credentials required):
  1. OpenFlightMaps (OFM) OFMX + ShapeExtension XML (ODbL):
     https://snapshots.openflightmaps.org/live/{AIRAC}/ofmx/lhcc/latest/ofmx_lh.zip
     -> hu-airspace.geojson, hu-aerodromes.geojson, hu-navaids.geojson,
        hu-waypoints.geojson, hu-runways.geojson, hu-runway-thresholds.geojson
  2. HungaroControl eAIP Hungary (https://ais-en.hungarocontrol.hu/aip/, © HungaroControl Zrt.):
     - LHCC FIR Area 1 Electronic Obstacle Dataset (LHCC_Database_*_all_100.xlsx, >= 100 m AGL)
       -> hu-obstacles.geojson
     - AD 2 IFR aerodrome charts (LHBC, LHBP, LHDC, LHNY, LHPP, LHPR, LHSM, LHUD)
       -> hu-charts.public.json, hu-charts.preview.json
  3. HungaroControl VFR Manual Hungary (https://ais-en.hungarocontrol.hu/vfrmanual, © HungaroControl Zrt.):
     - Official VFR aerodrome PDF sheets (70+ airfields on storage.hungarocontrol.hu)
       -> merged into hu-charts.*.json
  4. HungaroControl Airspace Use Plan (https://ais-en.hungarocontrol.hu/airspace-use-plan):
     - Daily AUP/UUP TRA & Danger Area reservations (LHTRA*, LHD*, LHR*)
       -> hu-activation.json (omitted from manifest.json per OpenVFR convention)
  5. OpenAIP Core API (optional, set OPENAIP_API_KEY, CC BY-NC 4.0):
     https://api.core.openaip.net/api/obstacles?country=HU
     -> merged with HungaroControl Area 1 obstacles (deduped within 100 m)

Also updates manifest.json (preserving any other countries' entries) and
search-index.json in the output directory.

Usage:
  python3 scripts/build-hungary-data.py
  python3 scripts/build-hungary-data.py --out-dir apps/web/public/tiles
  python3 scripts/build-hungary-data.py --airac 2613 --ofmx-zip /path/to/ofmx_lh.zip

For optional basemap / landuse / terrain PMTiles covering Hungary
(bbox 16.1,45.7,22.9,48.6), see docs/self-hosting.md.
"""

from __future__ import annotations

import argparse
import datetime
import io
import json
import os
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from ofmx_common import (
    BROWSER_UA,
    FT_PER_M,
    airac_cycle_for_date,
    classify_chart_kind,
    clean_html_text,
    fetch_ofmx_zip,
    fetch_openaip_obstacles,
    http_get,
    map_obstacle_kind,
    merge_obstacles,
    parse_float,
    parse_ofmx,
    update_manifest,
    update_search_index,
    write_json_atomic,
)

COUNTRY_CODE = "hu"
FIR_CODE = "lhcc"
OFM_REGION = "lh"
HC_SOURCE_URL = "https://ais-en.hungarocontrol.hu/"
HC_AIP_INDEX_URL = "https://ais-en.hungarocontrol.hu/aip/"
HC_VFRM_URL = "https://ais-en.hungarocontrol.hu/vfrmanual"
HC_AUP_URL = "https://ais-en.hungarocontrol.hu/airspace-use-plan"


# ── 1. HungaroControl eAIP Discovery & LHCC Area 1 XLSX Obstacles ────────────


def discover_hungarocontrol_aip() -> tuple[str, str, str | None]:
    """
    Inspect https://ais-en.hungarocontrol.hu/aip/ and return:
      (active_eaip_dir_url, effective_date_iso, area1_obstacles_xlsx_url_or_None)
    """
    raw = http_get(HC_AIP_INDEX_URL, headers={"User-Agent": BROWSER_UA}, timeout=25).decode("utf-8", "ignore")

    dates = sorted(set(re.findall(r'href=["\']\.?/(\d{4}-\d{2}-\d{2})/?["\']', raw)))
    if not dates:
        raise RuntimeError("Could not locate any eAIP release date on ais-en.hungarocontrol.hu/aip/")

    today = datetime.date.today().isoformat()
    active = [d for d in dates if d <= today]
    eff_date = max(active) if active else min(dates)
    eaip_base = f"https://ais-en.hungarocontrol.hu/aip/{eff_date}/{eff_date}-AIRAC/html/eAIP/"

    xlsx_matches = re.findall(
        r'href=["\'](https://storage\.hungarocontrol\.hu/media/\d+/LHCC_Database[^"\']+\.xlsx)["\']',
        raw,
        flags=re.I,
    )
    area1_xlsx = xlsx_matches[0] if xlsx_matches else None
    return eaip_base, eff_date, area1_xlsx


def _read_xlsx_rows(xlsx_bytes: bytes) -> list[dict[str, str]]:
    """Parse the first worksheet of an .xlsx file using pure stdlib zipfile + XML."""
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        ss_texts: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            ss_texts = [
                "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t"))
                for si in ss_root
            ]
        sheet_xml = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))

    rows: list[dict[str, str]] = []
    headers: dict[str, str] = {}
    for row_el in sheet_xml.iter():
        if not row_el.tag.endswith("}row"):
            continue
        cols: dict[str, str] = {}
        for c in row_el:
            if not c.tag.endswith("}c"):
                continue
            ref = c.attrib.get("r", "")
            col = "".join(ch for ch in ref if ch.isalpha())
            t = c.attrib.get("t", "")
            v = next((ch.text for ch in c if ch.tag.endswith("}v")), None)
            if t == "s" and v is not None:
                val = ss_texts[int(v)]
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter() if x.tag.endswith("}t"))
            else:
                val = v or ""
            cols[col] = val.strip()
        if not headers:
            headers = cols
            continue
        named = {headers[k]: v for k, v in cols.items() if k in headers}
        rows.append(named)
    return rows


def fetch_hc_area1_obstacles(xlsx_url: str) -> list[dict[str, Any]]:
    """Fetch and parse HungaroControl's official LHCC FIR Area 1 obstacle .xlsx dataset."""
    print(f"[eaip] Fetching LHCC Area 1 obstacles XLSX: {xlsx_url}")
    xlsx_bytes = http_get(xlsx_url, headers={"User-Agent": BROWSER_UA}, timeout=45)
    rows = _read_xlsx_rows(xlsx_bytes)

    features: list[dict[str, Any]] = []
    for row in rows:
        lat = parse_float(row.get("Latitude (WGS-84, GML)"))
        lon = parse_float(row.get("Longitude (WGS-84, GML)"))
        if lat is None or lon is None:
            continue
        elev = parse_float(row.get("Elevation (at top)"))
        height = parse_float(row.get("Height"))
        if elev is None or height is None:
            continue
        elev_uom = (row.get("Elevation Uom") or "M").strip().upper()
        hgt_uom = (row.get("Height Uom") or "M").strip().upper()
        elev_m = (elev / FT_PER_M) if elev_uom == "FT" else elev
        height_m = (height / FT_PER_M) if hgt_uom == "FT" else height

        raw_type = (row.get("Type") or "").strip()
        ident = (row.get("Obstacle Identifier") or "").strip()
        name = raw_type.replace("_", " ").title() if raw_type and raw_type.lower() != "other" else (ident or "Obstacle")

        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                "properties": {
                    "kind": map_obstacle_kind(raw_type),
                    "name": name,
                    "elevation_m": round(elev_m, 1),
                    "height_m": round(height_m, 1),
                    "elevation_ft": int(round(elev_m * FT_PER_M)),
                    "source": "hungarocontrol",
                },
            }
        )

    print(f"[eaip] Parsed {len(features)} official Area 1 obstacles from HungaroControl LHCC dataset")
    return features


# ── 2. HungaroControl eAIP AD 2 & VFR Manual Charts Index ────────────────────


def fetch_hc_charts_index(eaip_base: str, effective_date: str) -> dict[str, Any]:
    """Build an openvfr.charts/1 index from official HungaroControl eAIP AD 2 pages."""
    menu_url = f"{eaip_base}LH-menu-en-HU.html"
    print(f"[eaip] Fetching AD 2 charts index from {menu_url}")
    menu = http_get(menu_url, headers={"User-Agent": BROWSER_UA}, timeout=25).decode("utf-8", "ignore")
    icaos = sorted(set(re.findall(r"LH-AD-2\.(LH[A-Z]{2})-en-HU\.html", menu)))
    aerodromes: dict[str, Any] = {}

    for icao in icaos:
        info_url = f"{eaip_base}LH-AD-2.{icao}-en-HU.html"
        ad_html = http_get(info_url, headers={"User-Agent": BROWSER_UA}, timeout=25).decode("utf-8", "ignore")

        m_title = re.search(r"<h3[^>]*class=[\"']Title[\"'][^>]*>(.*?)</h3>", ad_html, flags=re.S | re.I)
        ad_name = clean_html_text(m_title.group(1)) if m_title else icao
        ad_name = re.sub(rf"^{icao}\s*[-–—]?\s*", "", ad_name, flags=re.I).strip() or icao

        idx = ad_html.find("AD-2.24")
        section = ad_html[idx:] if idx != -1 else ad_html

        charts: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", section, flags=re.S | re.I):
            hrefs = re.findall(r'href=["\']([^"\']+\.pdf)["\']', tr, flags=re.I)
            if not hrefs:
                continue
            pdf_url = urllib.parse.urljoin(info_url, hrefs[0])
            if not pdf_url.startswith("https://") or pdf_url in seen_urls:
                continue
            seen_urls.add(pdf_url)
            tds = [clean_html_text(td) for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S | re.I)]
            title = next((t for t in tds if t and not t.lower().startswith("ad 2")), "") or Path(
                urllib.parse.urlparse(pdf_url).path
            ).stem
            slug = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(urllib.parse.urlparse(pdf_url).path).stem).strip("_")
            charts.append(
                {
                    "id": f"{slug}_{effective_date.replace('-', '')}"[:64],
                    "key": f"{icao}-{slug}"[:120],
                    "title": title,
                    "kind": classify_chart_kind(title),
                    "url": pdf_url,
                    "effective": effective_date,
                }
            )
        if charts:
            aerodromes[icao] = {
                "name": ad_name,
                "info_url": info_url,
                "charts": charts,
            }
            print(f"[eaip]   {icao}: {len(charts)} AD 2 charts")

    return {
        "schema": "openvfr.charts/1",
        "country": COUNTRY_CODE,
        "cycle": effective_date,
        "source": {
            "name": "HungaroControl · eAIP & VFR Manual Hungary",
            "url": HC_SOURCE_URL,
            "attribution": "© HungaroControl Zrt.",
        },
        "display": {"document": True, "overlay": False},
        "aerodromes": aerodromes,
    }


def merge_hc_vfrm_charts(charts_index: dict[str, Any], effective_date: str) -> int:
    """Merge official HungaroControl VFR Manual PDF sheets into charts_index."""
    print(f"[vfrm] Fetching VFR Manual Hungary index: {HC_VFRM_URL}")
    raw = http_get(HC_VFRM_URL, headers={"User-Agent": BROWSER_UA}, timeout=25).decode("utf-8", "ignore")

    # Extract English/Hungarian aerodrome names from embedded page JSON
    names: dict[str, str] = {}
    for m in re.finditer(r'"icao":"(LH[A-Z]{2})","name":\{"hu":"([^"]*)","en":"([^"]*)"\}', raw):
        icao = m.group(1)
        try:
            en_name = json.loads(f'"{m.group(3)}"')
            hu_name = json.loads(f'"{m.group(2)}"')
        except Exception:
            en_name, hu_name = m.group(3), m.group(2)
        names[icao] = (en_name or hu_name or icao).strip()

    pdfs = sorted(set(re.findall(r"https://storage\.hungarocontrol\.hu/media/\d+/VFR_[^\"'/]+\.pdf", raw)))
    added = 0
    for pdf_url in pdfs:
        stem = Path(urllib.parse.urlparse(pdf_url).path).stem
        m_icao = re.match(r"^VFR_(LH[A-Z]{2})(?:[_.\s-]|$)", stem, flags=re.I)
        if not m_icao:
            continue
        icao = m_icao.group(1).upper()
        ad_entry = charts_index["aerodromes"].setdefault(
            icao,
            {
                "name": names.get(icao, icao),
                "info_url": f"{HC_VFRM_URL}/{icao}",
                "charts": [],
            },
        )
        if any(c.get("url") == pdf_url for c in ad_entry["charts"]):
            continue
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_")
        ad_entry["charts"].append(
            {
                "id": f"{slug}_{effective_date.replace('-', '')}"[:64],
                "key": f"{icao}-{slug}"[:120],
                "title": "VFR Manual Aerodrome Sheet (ADC/VAC)",
                "kind": "VAC",
                "url": pdf_url,
                "effective": effective_date,
            }
        )
        added += 1

    print(f"[vfrm] Merged {added} Hungarian VFR Manual PDF sheets across {len(charts_index['aerodromes'])} aerodromes")
    return added


# ── 3. HungaroControl Live AUP/UUP Activation -> hu-activation.json ──────────


def _normalize_hu_designator(raw: str) -> str | None:
    m = re.match(r"^(LH-?(?:[RDP]|T[RS]A)\s?\d{1,4}[A-Z]?)\b", raw.strip().upper())
    if not m:
        return None
    return re.sub(r"[\s-]+", "", m.group(1))


def _time_iso(day_ymd: str, hm: str) -> str:
    if hm == "24:00":
        return f"{day_ymd}T23:59:59Z"
    return f"{day_ymd}T{hm}:00Z"


def fetch_hc_aup_activation() -> dict[str, Any]:
    """Fetch live Hungarian AUP/UUP from ais-en.hungarocontrol.hu and convert to openvfr.activation/1."""
    page = http_get(HC_AUP_URL, headers={"User-Agent": BROWSER_UA, "Accept": "text/html,*/*"}, timeout=25).decode(
        "utf-8", "ignore"
    )
    now_dt = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    created_iso = now_dt.isoformat().replace("+00:00", "Z")
    by_date: dict[str, dict[str, list[dict[str, Any]]]] = {now_dt.date().isoformat(): {}}

    markers = list(re.finditer(r"/map\?date=(\d{4}-\d{2}-\d{2})", page))
    seen_dates: set[str] = set()
    row_count = 0

    for i, m in enumerate(markers):
        day = m.group(1)
        if day in seen_dates:
            continue
        seen_dates.add(day)
        chunk_end = markers[i + 1].start() if i + 1 < len(markers) else len(page)
        chunk = page[m.start():chunk_end]
        areas = by_date.setdefault(day, {})

        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", chunk, flags=re.S | re.I):
            cells = [clean_html_text(cell) for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, flags=re.S | re.I)]
            if len(cells) == 6:
                raw_desig, name, lower, upper, from_hm, until_hm = cells
                section = "TRA"
            elif len(cells) == 4:
                raw_desig, upper, from_hm, until_hm = cells
                name, lower, section = raw_desig, "", "DA"
            else:
                continue

            if not re.match(r"^\d{2}:\d{2}$", from_hm) or not re.match(r"^\d{2}:\d{2}$", until_hm):
                continue
            desig = _normalize_hu_designator(raw_desig)
            if not desig:
                continue

            end_day = day
            if until_hm < from_hm and until_hm != "00:00":
                end_day = (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()
            start_iso = _time_iso(day, from_hm)
            end_iso = _time_iso(end_day, until_hm)
            row = {
                "desig": desig,
                "name": name or desig,
                "upper": upper,
                "start": start_iso,
                "end": end_iso,
                "start_raw": from_hm,
                "end_raw": until_hm,
                "activity": "",
                "info": " – ".join(x for x in (lower, upper) if x),
                "section": section,
            }
            lst = areas.setdefault(desig, [])
            if not any(x["start"] == start_iso and x["end"] == end_iso and x["upper"] == upper for x in lst):
                lst.append(row)
                row_count += 1

    plans = [
        {"date": d, "version": 1, "created": created_iso, "areas": areas}
        for d, areas in sorted(by_date.items())
    ]
    print(f"[aup] Fetched {row_count} active HungaroControl AUP/UUP reservations across {len(plans)} day(s)")
    return {
        "schema": "openvfr.activation/1",
        "country": COUNTRY_CODE,
        "source": {
            "name": "HungaroControl AUP/UUP",
            "url": HC_AUP_URL,
            "attribution": "HungaroControl AUP/UUP",
        },
        "plans": plans,
    }


# ── Main ─────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build OpenVFR aviation data files for Hungary (hu / LHCC).")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("apps/web/public/tiles"),
        help="Destination directory for hu-*.geojson, charts, search-index.json and manifest.json",
    )
    parser.add_argument("--airac", help="Explicit 4-digit AIRAC cycle (e.g. 2613); auto-detected by default")
    parser.add_argument("--ofmx-zip", type=Path, help="Use a local ofmx_lh.zip instead of downloading from OFM")
    parser.add_argument("--skip-eaip", action="store_true", help="Skip fetching HungaroControl Area 1 obstacles and AD 2 charts")
    parser.add_argument("--skip-vfrm", action="store_true", help="Skip fetching HungaroControl VFR Manual PDF sheets")
    parser.add_argument("--skip-aup", action="store_true", help="Skip fetching live HungaroControl AUP/UUP into hu-activation.json")
    parser.add_argument(
        "--openaip-key",
        default=os.environ.get("OPENAIP_API_KEY", ""),
        help="Optional OpenAIP API key to merge additional HU obstacles",
    )
    args = parser.parse_args(argv)

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. OFMX aviation datasets
    if args.ofmx_zip:
        airac = args.airac or airac_cycle_for_date(datetime.date.today())[0]
        zip_bytes = args.ofmx_zip.read_bytes()
    else:
        airac, zip_bytes = fetch_ofmx_zip(FIR_CODE, OFM_REGION, args.airac, "Hungary")

    datasets = parse_ofmx(zip_bytes)

    # 2. Obstacles & official AD 2 / VFR Manual charts from HungaroControl
    hc_obstacles: list[dict[str, Any]] = []
    charts_index: dict[str, Any] | None = None
    eff_date = datetime.date.today().isoformat()
    if not args.skip_eaip:
        try:
            eaip_base, eff_date, area1_xlsx = discover_hungarocontrol_aip()
            print(f"[eaip] Active eAIP Hungary effective {eff_date}: {eaip_base}")
            if area1_xlsx:
                hc_obstacles = fetch_hc_area1_obstacles(area1_xlsx)
            else:
                print("[eaip] Warning: LHCC Area 1 obstacle XLSX link not found on /aip/", file=sys.stderr)
            charts_index = fetch_hc_charts_index(eaip_base, eff_date)
        except Exception as exc:
            print(f"[eaip] Warning: HungaroControl eAIP fetch failed ({exc}); continuing with OFMX data", file=sys.stderr)

    if not args.skip_vfrm:
        try:
            if charts_index is None:
                charts_index = {
                    "schema": "openvfr.charts/1",
                    "country": COUNTRY_CODE,
                    "cycle": eff_date,
                    "source": {
                        "name": "HungaroControl · VFR Manual Hungary",
                        "url": HC_VFRM_URL,
                        "attribution": "© HungaroControl Zrt.",
                    },
                    "display": {"document": True, "overlay": False},
                    "aerodromes": {},
                }
            merge_hc_vfrm_charts(charts_index, eff_date)
        except Exception as exc:
            print(f"[vfrm] Warning: HungaroControl VFR Manual fetch failed ({exc})", file=sys.stderr)

    openaip_obstacles: list[dict[str, Any]] = []
    if args.openaip_key:
        try:
            openaip_obstacles = fetch_openaip_obstacles("HU", args.openaip_key)
        except Exception as exc:
            print(f"[openaip] Warning: OpenAIP obstacle fetch failed ({exc})", file=sys.stderr)

    obstacles_fc = {
        "type": "FeatureCollection",
        "features": merge_obstacles(hc_obstacles, openaip_obstacles),
    }

    # 3. Write all Hungary files atomically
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

    ad_prev = f"{COUNTRY_CODE}-aerodromes.preview.geojson"
    size, sha = write_json_atomic(out_dir / ad_prev, datasets["aerodromes"])
    file_meta[ad_prev] = (size, sha)

    if charts_index is not None:
        for suffix in ("charts.public.json", "charts.preview.json"):
            fname = f"{COUNTRY_CODE}-{suffix}"
            size, sha = write_json_atomic(out_dir / fname, charts_index)
            file_meta[fname] = (size, sha)
            print(f"[write] {fname}: {len(charts_index['aerodromes'])} aerodromes ({size:,} bytes)")

    if not args.skip_aup:
        try:
            activation_doc = fetch_hc_aup_activation()
            act_name = f"{COUNTRY_CODE}-activation.json"
            act_size, _ = write_json_atomic(out_dir / act_name, activation_doc)
            print(f"[write] {act_name}: {len(activation_doc['plans'])} plan day(s) ({act_size:,} bytes)")
        except Exception as exc:
            print(f"[aup] Warning: HungaroControl AUP/UUP fetch failed ({exc}); skipping hu-activation.json", file=sys.stderr)

    si_size, si_sha = update_search_index(
        out_dir, COUNTRY_CODE, datasets["aerodromes"], datasets["navaids"], datasets["waypoints"]
    )
    file_meta["search-index.json"] = (si_size, si_sha)

    airspace_classes = [
        str(f["properties"].get("class", ""))
        for f in datasets["airspace"]["features"]
        if f["properties"].get("class")
    ]
    update_manifest(out_dir, COUNTRY_CODE, airac, file_meta, dataset_counts, airspace_classes)
    print(f"[write] manifest.json updated for country '{COUNTRY_CODE}' (AIRAC {airac})")
    print(
        "\nNext (optional basemap/landuse/terrain PMTiles for Hungary bbox 16.1,45.7,22.9,48.6):\n"
        "  Clip along the border rather than shipping raw overlapping --bbox extracts:\n"
        "    pmtiles extract https://build.protomaps.com/<YYYYMMDD>.pmtiles "
        f"{out_dir}/hu-basemap.pmtiles --bbox=16.1,45.7,22.9,48.6 --minzoom=7 --maxzoom=12\n"
        "  (Raw --bbox extracts overlap neighbor tiles 2-4x and keep heavy z7-z8 landuse polygons;\n"
        "   simplify/drop z7-z8 landuse, start hu-landuse.pmtiles at minzoom=9, thin summits by zoom,\n"
        "   and filter OSM elevation typos > 9000 m.)\n"
        "  Geofabrik OSM extract: https://download.geofabrik.de/europe/hungary-latest.osm.pbf\n"
        "  See docs/self-hosting.md for landuse, hillshade/terrain, contours and MEF grids."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
