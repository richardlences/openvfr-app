#!/usr/bin/env python3
"""
Build OpenVFR aviation data files for Austria (country code: at, FIR: LOVV).

Sources (all public, no paid credentials required):
  1. OpenFlightMaps (OFM) OFMX + ShapeExtension XML (ODbL):
     https://snapshots.openflightmaps.org/live/{AIRAC}/ofmx/lovv/latest/ofmx_lo.zip
     -> at-airspace.geojson, at-aerodromes.geojson, at-navaids.geojson,
        at-waypoints.geojson, at-runways.geojson, at-runway-thresholds.geojson
  2. Austro Control ICAO Area 1 Obstacle Data Set (CC BY 4.0):
     https://www.austrocontrol.at/en/pilots/pre-flight_preparation/aim_products/obstacle_data_set_icao
     -> LO_OBS_DS_AREA1_*.zip (Alle - All worksheet, point/grouped/cable-car obstacles)
     -> at-obstacles.geojson
  3. Austro Control eAIP Austria (https://eaip.austrocontrol.at/, © Austro Control GmbH):
     - AD 2 IFR & VFR aerodrome sheets and charts (LOWW, LOWI, LOWS, LOWG, LOWK, LOWL,
       LOAN, LOAV, LOWZ, ...) and AD 3 heliports
       -> at-charts.public.json, at-charts.preview.json
  4. OpenAIP Core API (optional, set OPENAIP_API_KEY, CC BY-NC 4.0):
     https://api.core.openaip.net/api/obstacles?country=AT
     -> merged with Austro Control Area 1 obstacles (deduped within 100 m)

Also updates manifest.json (preserving any other countries' entries) and
search-index.json in the output directory.

Usage:
  python3 scripts/build-austria-data.py
  python3 scripts/build-austria-data.py --out-dir apps/web/public/tiles
  python3 scripts/build-austria-data.py --airac 2613 --ofmx-zip /path/to/ofmx_lo.zip

For optional basemap / landuse / terrain PMTiles covering Austria
(bbox 9.5,46.4,17.2,49.0), see docs/self-hosting.md.
"""

from __future__ import annotations

import argparse
import datetime
import io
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
    MONTH_MAP,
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

COUNTRY_CODE = "at"
FIR_CODE = "lovv"
OFM_REGION = "lo"
ACG_EAIP_INDEX_URL = "https://eaip.austrocontrol.at/"
ACG_OBS_PAGE_URL = "https://www.austrocontrol.at/en/pilots/pre-flight_preparation/aim_products/obstacle_data_set_icao"
ACG_JART_BASE = "https://www.austrocontrol.at/jart/prj3/ac/"


def _safe_urljoin(base: str, rel: str) -> str:
    """Resolve `rel` against `base`, percent-encoding spaces in the path (e.g. 'SECONDARY_ LOAN')."""
    raw = urllib.parse.urljoin(base, rel.strip())
    parsed = urllib.parse.urlsplit(raw)
    encoded_path = urllib.parse.quote(urllib.parse.unquote(parsed.path), safe="/:@!$&'()*+,;=-._~")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, encoded_path, parsed.query, parsed.fragment))


# ── 1. Austro Control ICAO Area 1 Obstacles (CC BY 4.0) ──────────────────────


def _parse_first_metric(cell_line: str) -> tuple[float | None, bool]:
    """Parse '536 / 1760' or '1378 * / 4521 *' -> (metres, is_base_only)."""
    s = cell_line.strip()
    if not s or s == "---":
        return None, False
    is_base = "*" in s
    m = re.search(r"(\d+(?:[.,]\d+)?)", s)
    if not m:
        return None, is_base
    return parse_float(m.group(1)), is_base


def _read_acg_xlsx_sheet2(xlsx_bytes: bytes) -> list[dict[str, str]]:
    """Parse Austro Control Area 1 XLSX sheet 2 ('Alle - All') with pure Python stdlib."""
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        ss_texts: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            ss_texts = [
                "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t"))
                for si in ss_root
            ]
        sheet_path = "xl/worksheets/sheet2.xml" if "xl/worksheets/sheet2.xml" in zf.namelist() else "xl/worksheets/sheet1.xml"
        sheet_xml = ET.fromstring(zf.read(sheet_path))

    rows: list[dict[str, str]] = []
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
        rows.append(cols)
    return rows


def fetch_acg_area1_obstacles() -> list[dict[str, Any]]:
    """Discover and parse Austro Control's official ICAO Area 1 obstacle dataset."""
    print(f"[obs] Checking {ACG_OBS_PAGE_URL}")
    page = http_get(ACG_OBS_PAGE_URL, headers={"User-Agent": BROWSER_UA}, timeout=25).decode("utf-8", "ignore")
    zips = sorted(set(re.findall(r'href=["\']([^"\']*LO_OBS_DS_AREA1[^"\']+\.zip)["\']', page, flags=re.I)))
    if not zips:
        raise RuntimeError("Could not locate LO_OBS_DS_AREA1_*.zip link on austrocontrol.at")

    # Links include YYYYMMDD in filename; pick the latest effective <= today (or latest available)
    today_ymd = datetime.date.today().strftime("%Y%m%d")
    dated: list[tuple[str, str]] = []
    for z in zips:
        m = re.search(r"AREA1_(\d{8})", z)
        dated.append((m.group(1) if m else "00000000", z))
    active = [x for x in dated if x[0] <= today_ymd]
    chosen_rel = max(active, key=lambda x: x[0])[1] if active else max(dated, key=lambda x: x[0])[1]
    zip_url = urllib.parse.urljoin(ACG_JART_BASE, chosen_rel.lstrip("/"))

    print(f"[obs] Downloading {zip_url} ...")
    zip_bytes = http_get(zip_url, headers={"User-Agent": BROWSER_UA}, timeout=60)
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        xlsx_candidates = [n for n in zf.namelist() if n.lower().endswith(".xlsx")]
        if not xlsx_candidates:
            raise RuntimeError(f"No .xlsx file found inside {zip_url}: {zf.namelist()}")
        xlsx_bytes = zf.read(xlsx_candidates[0])

    raw_rows = _read_acg_xlsx_sheet2(xlsx_bytes)
    features: list[dict[str, Any]] = []

    for row in raw_rows:
        # Data rows have decimal coordinates in col G ('47.87543835 16.47591967')
        coord_cell = row.get("G", "")
        if not coord_cell or "Coordinates" in coord_cell or "Koordinaten" in coord_cell:
            continue

        loc = row.get("C", "").strip()
        # Strip leading "LO_ODS_000001 - " prefix for cleaner map labels
        name = re.sub(r"^LO_ODS_\d+\s*-\s*", "", loc).strip() or loc or "Obstacle"
        raw_type = row.get("D", "").strip()
        geom_kind = row.get("E", "").strip().lower()
        kind = map_obstacle_kind(raw_type)

        coord_lines = [ln.strip() for ln in coord_cell.splitlines()]
        elev_lines = [ln.strip() for ln in row.get("I", "").splitlines()]
        hgt_lines = [ln.strip() for ln in row.get("J", "").splitlines()]

        pts: list[tuple[float, float, int]] = []
        for idx, ln in enumerate(coord_lines):
            m_ll = re.match(r"^(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)$", ln)
            if m_ll:
                pts.append((float(m_ll.group(1)), float(m_ll.group(2)), idx))
        if not pts:
            continue

        if "curve" in geom_kind or "linie" in geom_kind:
            # Cable car / powerline span: emit midpoint with max published elevation & height AGL
            lat = sum(p[0] for p in pts) / len(pts)
            lon = sum(p[1] for p in pts) / len(pts)
            elevs = [_parse_first_metric(ln) for ln in elev_lines]
            hgts = [_parse_first_metric(ln)[0] for ln in hgt_lines]
            valid_hgts = [h for h in hgts if h is not None]
            height_m = max(valid_hgts) if valid_hgts else 0.0
            valid_elevs = [e for e, _ in elevs if e is not None]
            if not valid_elevs:
                continue
            elev_m = max(valid_elevs)
            # If every elevation was marked '*' (base elevation), add max height AGL
            if all(is_base for e, is_base in elevs if e is not None) and height_m > 0:
                elev_m += height_m
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                    "properties": {
                        "kind": kind,
                        "name": name,
                        "elevation_m": round(elev_m, 1),
                        "height_m": round(height_m, 1),
                        "elevation_ft": int(round(elev_m * FT_PER_M)),
                        "source": "austrocontrol",
                    },
                }
            )
            continue

        # Point or grouped point (e.g. wind farm: 1 line per turbine)
        for lat, lon, idx in pts:
            elev_line = elev_lines[idx] if idx < len(elev_lines) else (elev_lines[0] if elev_lines else "")
            hgt_line = hgt_lines[idx] if idx < len(hgt_lines) else (hgt_lines[0] if hgt_lines else "")
            elev_m, is_base = _parse_first_metric(elev_line)
            height_m, _ = _parse_first_metric(hgt_line)
            if elev_m is None:
                continue
            h_val = height_m if height_m is not None else 0.0
            if is_base and h_val > 0:
                elev_m += h_val
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                    "properties": {
                        "kind": kind,
                        "name": name,
                        "elevation_m": round(elev_m, 1),
                        "height_m": round(h_val, 1),
                        "elevation_ft": int(round(elev_m * FT_PER_M)),
                        "source": "austrocontrol",
                    },
                }
            )

    print(f"[obs] Parsed {len(features)} official Area 1 obstacles from Austro Control")
    return features


# ── 2. Austro Control eAIP Austria Discovery & AD 2 / AD 3 Charts Index ──────


def discover_active_acg_eaip() -> tuple[str, str]:
    """Find the active Austro Control eAIP directory URL and ISO effective date."""
    raw = http_get(ACG_EAIP_INDEX_URL, headers={"User-Agent": BROWSER_UA}, timeout=20).decode("windows-1252", "ignore")

    # Prefer <TR class=current> row
    m_cur = re.search(
        r'<TR[^>]*class=["\']?current["\']?[^>]*>.*?<TD[^>]*>\s*(\d{1,2})\s+([A-Z]{3})\s+(\d{4})\s*</TD>.*?href=["\'](\.?/lo/\d{6}/)index\.htm["\']',
        raw,
        flags=re.S | re.I,
    )
    if m_cur and m_cur.group(2).upper() in MONTH_MAP:
        eff = datetime.date(int(m_cur.group(3)), MONTH_MAP[m_cur.group(2).upper()], int(m_cur.group(1))).isoformat()
        return urllib.parse.urljoin(ACG_EAIP_INDEX_URL, m_cur.group(4)), eff

    # Fallback: first ./lo/YYMMDD/index.htm link
    m_any = re.search(r'href=["\'](\.?/lo/(\d{2})(\d{2})(\d{2})/)index\.htm["\']', raw, flags=re.I)
    if not m_any:
        raise RuntimeError("Could not locate active eAIP link on eaip.austrocontrol.at")
    eff = f"20{m_any.group(2)}-{m_any.group(3)}-{m_any.group(4)}"
    return urllib.parse.urljoin(ACG_EAIP_INDEX_URL, m_any.group(1)), eff


def fetch_acg_charts_index(eaip_base: str, effective_date: str) -> dict[str, Any]:
    """Build an openvfr.charts/1 index from Austro Control eAIP AD 2 (and AD 3) pages."""
    ad2_url = urllib.parse.urljoin(eaip_base, "ad_2.htm")
    print(f"[eaip] Fetching AD 2 aerodrome index: {ad2_url}")
    ad2_html = http_get(ad2_url, headers={"User-Agent": BROWSER_UA}, timeout=25).decode("windows-1252", "ignore")

    aerodromes: dict[str, Any] = {}
    chart_pages: list[tuple[str, str, str]] = []

    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", ad2_html, flags=re.S | re.I):
        hrefs = re.findall(r'href=["\']([^"\']+)["\']', tr, flags=re.I)
        pdf_rel = next((h for h in hrefs if re.search(r"LO_AD_2_(LO[A-Z]{2})_en\.pdf$", h, flags=re.I)), None)
        if not pdf_rel:
            continue
        m_icao = re.search(r"(LO[A-Z]{2})", pdf_rel, flags=re.I)
        if not m_icao:
            continue
        icao = m_icao.group(1).upper()

        tds = [clean_html_text(td) for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S | re.I)]
        ad_name = next((t for t in reversed(tds) if t and t.upper() != icao and "KARTEN" not in t.upper()), icao)
        chart_rel = next((h for h in hrefs if re.search(r"ad_2_lo[a-z]{2}\.htm$", h, flags=re.I)), None)
        info_url = _safe_urljoin(eaip_base, chart_rel or pdf_rel)

        ad_pdf_url = _safe_urljoin(eaip_base, pdf_rel)
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(urllib.parse.urlparse(ad_pdf_url).path).stem).strip("_")
        charts: list[dict[str, Any]] = [
            {
                "id": f"{slug}_{effective_date.replace('-', '')}"[:64],
                "key": f"{icao}-{slug}"[:120],
                "title": f"AIP AD 2 {icao} Aerodrome Information (EN)",
                "kind": "OTHER",
                "url": ad_pdf_url,
                "effective": effective_date,
            }
        ]
        aerodromes[icao] = {"name": ad_name, "info_url": info_url, "charts": charts}
        if chart_rel:
            chart_pages.append((icao, ad_name, urllib.parse.urljoin(eaip_base, chart_rel)))

    # Fetch individual AD 2 chart pages (24 airfields)
    total_charts = 0
    for icao, _ad_name, page_url in chart_pages:
        try:
            page_html = http_get(page_url, headers={"User-Agent": BROWSER_UA}, timeout=20).decode("windows-1252", "ignore")
        except Exception as exc:
            print(f"[eaip]   Warning: failed to fetch {page_url}: {exc}", file=sys.stderr)
            continue
        ad_entry = aerodromes[icao]
        seen_urls = {c["url"] for c in ad_entry["charts"]}
        added_here = 0
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page_html, flags=re.S | re.I):
            hrefs = re.findall(r'href=["\']([^"\']+\.pdf)["\']', tr, flags=re.I)
            if not hrefs:
                continue
            pdf_url = _safe_urljoin(page_url, hrefs[0])
            if not pdf_url.startswith("https://") or pdf_url in seen_urls:
                continue
            seen_urls.add(pdf_url)
            tds = [clean_html_text(td) for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S | re.I)]
            title = tds[1] if len(tds) >= 2 and tds[1] else (tds[0] if tds else Path(urllib.parse.urlparse(pdf_url).path).stem)
            slug = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(urllib.parse.urlparse(pdf_url).path).stem).strip("_")
            ad_entry["charts"].append(
                {
                    "id": f"{slug}_{effective_date.replace('-', '')}"[:64],
                    "key": f"{icao}-{slug}"[:120],
                    "title": title,
                    "kind": classify_chart_kind(title),
                    "url": pdf_url,
                    "effective": effective_date,
                }
            )
            added_here += 1
        total_charts += added_here
        print(f"[eaip]   {icao}: {added_here} AD 2 charts")

    # Also include AD 3 heliports
    try:
        ad3_url = urllib.parse.urljoin(eaip_base, "ad_3.htm")
        ad3_html = http_get(ad3_url, headers={"User-Agent": BROWSER_UA}, timeout=20).decode("windows-1252", "ignore")
        heli_added = 0
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", ad3_html, flags=re.S | re.I):
            hrefs = re.findall(r'href=["\']([^"\']*LO_AD_3_(LO[A-Z]{2})_en\.pdf)["\']', tr, flags=re.I)
            if not hrefs:
                continue
            pdf_rel, icao_raw = hrefs[0]
            icao = icao_raw.upper()
            if icao in aerodromes:
                continue
            tds = [clean_html_text(td) for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S | re.I)]
            ad_name = next((t for t in reversed(tds) if t and t.upper() != icao), icao)
            pdf_url = _safe_urljoin(eaip_base, pdf_rel)
            slug = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(urllib.parse.urlparse(pdf_url).path).stem).strip("_")
            aerodromes[icao] = {
                "name": ad_name,
                "info_url": pdf_url,
                "charts": [
                    {
                        "id": f"{slug}_{effective_date.replace('-', '')}"[:64],
                        "key": f"{icao}-{slug}"[:120],
                        "title": f"AIP AD 3 {icao} Heliport Information (EN)",
                        "kind": "ADC",
                        "url": pdf_url,
                        "effective": effective_date,
                    }
                ],
            }
            heli_added += 1
        print(f"[eaip] Added {heli_added} AD 3 heliports ({total_charts} AD 2 charts across {len(aerodromes)} total locations)")
    except Exception as exc:
        print(f"[eaip] Warning: AD 3 heliport fetch failed ({exc})", file=sys.stderr)

    return {
        "schema": "openvfr.charts/1",
        "country": COUNTRY_CODE,
        "cycle": effective_date,
        "source": {
            "name": "Austro Control · eAIP Austria",
            "url": ACG_EAIP_INDEX_URL,
            "attribution": "© Austro Control GmbH",
        },
        "display": {"document": True, "overlay": False},
        "aerodromes": aerodromes,
    }


# ── Main ─────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build OpenVFR aviation data files for Austria (at / LOVV).")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("apps/web/public/tiles"),
        help="Destination directory for at-*.geojson, charts, search-index.json and manifest.json",
    )
    parser.add_argument("--airac", help="Explicit 4-digit AIRAC cycle (e.g. 2613); auto-detected by default")
    parser.add_argument("--ofmx-zip", type=Path, help="Use a local ofmx_lo.zip instead of downloading from OFM")
    parser.add_argument("--skip-obs", action="store_true", help="Skip fetching Austro Control Area 1 obstacle dataset")
    parser.add_argument("--skip-eaip", action="store_true", help="Skip fetching Austro Control eAIP AD 2 / AD 3 charts")
    parser.add_argument(
        "--openaip-key",
        default=os.environ.get("OPENAIP_API_KEY", ""),
        help="Optional OpenAIP API key to merge additional AT obstacles",
    )
    args = parser.parse_args(argv)

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. OFMX aviation datasets
    if args.ofmx_zip:
        airac = args.airac or airac_cycle_for_date(datetime.date.today())[0]
        zip_bytes = args.ofmx_zip.read_bytes()
    else:
        airac, zip_bytes = fetch_ofmx_zip(FIR_CODE, OFM_REGION, args.airac, "Austria")

    datasets = parse_ofmx(zip_bytes)

    # 2. Official Area 1 obstacles from Austro Control (+ optional OpenAIP)
    acg_obstacles: list[dict[str, Any]] = []
    if not args.skip_obs:
        try:
            acg_obstacles = fetch_acg_area1_obstacles()
        except Exception as exc:
            print(f"[obs] Warning: Austro Control Area 1 obstacle fetch failed ({exc})", file=sys.stderr)

    openaip_obstacles: list[dict[str, Any]] = []
    if args.openaip_key:
        try:
            openaip_obstacles = fetch_openaip_obstacles("AT", args.openaip_key)
        except Exception as exc:
            print(f"[openaip] Warning: OpenAIP obstacle fetch failed ({exc})", file=sys.stderr)

    obstacles_fc = {
        "type": "FeatureCollection",
        "features": merge_obstacles(acg_obstacles, openaip_obstacles),
    }

    # 3. Official eAIP AD 2 & AD 3 charts from Austro Control
    charts_index: dict[str, Any] | None = None
    if not args.skip_eaip:
        try:
            eaip_base, eff_date = discover_active_acg_eaip()
            print(f"[eaip] Active eAIP Austria effective {eff_date}: {eaip_base}")
            charts_index = fetch_acg_charts_index(eaip_base, eff_date)
        except Exception as exc:
            print(f"[eaip] Warning: Austro Control eAIP charts fetch failed ({exc})", file=sys.stderr)

    # 4. Write all Austria files atomically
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
        "\nNext (optional basemap/landuse/terrain PMTiles for Austria bbox 9.5,46.4,17.2,49.0):\n"
        "  Clip along the border rather than shipping raw overlapping --bbox extracts:\n"
        "    pmtiles extract https://build.protomaps.com/<YYYYMMDD>.pmtiles "
        f"{out_dir}/at-basemap.pmtiles --bbox=9.5,46.4,17.2,49.0 --minzoom=7 --maxzoom=12\n"
        "  (Raw --bbox extracts overlap neighbor tiles 2-4x and keep heavy z7-z8 landuse polygons;\n"
        "   simplify/drop z7-z8 landuse, start at-landuse.pmtiles at minzoom=9, thin summits by zoom,\n"
        "   and filter OSM elevation typos > 9000 m.)\n"
        "  Geofabrik OSM extract: https://download.geofabrik.de/europe/austria-latest.osm.pbf\n"
        "  See docs/self-hosting.md for landuse, hillshade/terrain, contours and MEF grids."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
