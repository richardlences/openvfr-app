#!/usr/bin/env python3
"""
Build OpenVFR aviation data files for Czechia (country code: cz, FIR: LKAA).

Sources (all public, no paid credentials required):
  1. OpenFlightMaps (OFM) OFMX + ShapeExtension XML (ODbL):
     https://snapshots.openflightmaps.org/live/{AIRAC}/ofmx/lkaa/latest/ofmx_lk.zip
     -> cz-airspace.geojson, cz-aerodromes.geojson, cz-navaids.geojson,
        cz-waypoints.geojson, cz-runways.geojson, cz-runway-thresholds.geojson
  2. ANS CR / ŘLP ČR eAIP Czech Republic (https://aim.rlp.cz/, © ŘLP ČR, s. p.):
     - ENR 5.4 Area 1 Air Navigation Obstacles (>= 100 m AGL, e5-4.pdf via pdftotext)
       -> cz-obstacles.geojson
     - AD 2 IFR aerodrome charts (LKPR, LKTB, LKMT, LKKV, LKPD, ...)
       -> cz-charts.public.json, cz-charts.preview.json
  3. ANS CR VFR Manual Czech Republic (https://aim.rlp.cz/vfrmanual/, © ŘLP ČR, s. p.):
     - Official VFR aerodrome map & text PDF sheets (160+ airfields)
       -> merged into cz-charts.*.json
  4. ANS CR Airspace Use Plan (https://aup.ans.cz/, © ŘLP ČR, s. p.):
     - Daily AUP/UUP AMC Manageable Areas (LKTRA*, LKTSA*, LKR*, LKD*)
       -> cz-activation.json (omitted from manifest.json per OpenVFR convention)
  5. OpenAIP Core API (optional, set OPENAIP_API_KEY, CC BY-NC 4.0):
     https://api.core.openaip.net/api/obstacles?country=CZ
     -> merged with ANS CR ENR 5.4 obstacles (deduped within 100 m)

Also updates manifest.json (preserving any other countries' entries) and
search-index.json in the output directory.

Usage:
  python3 scripts/build-czechia-data.py
  python3 scripts/build-czechia-data.py --out-dir apps/web/public/tiles
  python3 scripts/build-czechia-data.py --airac 2613 --ofmx-zip /path/to/ofmx_lk.zip

For optional basemap / landuse / terrain PMTiles covering Czechia
(bbox 12.1,48.5,18.9,51.1), see docs/self-hosting.md.
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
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
    parse_dms_coord,
    parse_ofmx,
    update_manifest,
    update_search_index,
    write_json_atomic,
)

COUNTRY_CODE = "cz"
FIR_CODE = "lkaa"
OFM_REGION = "lk"
ANS_SOURCE_URL = "https://aim.rlp.cz/"
ANS_AIP_MENU_URL = "https://aim.rlp.cz/ais_data/aip/control/aip_obsah_en.htm"
ANS_ENR54_PDF_URL = "https://aim.rlp.cz/ais_data/aip/data/valid/e5-4.pdf"
ANS_VFRM_INDEX_URL = "https://aim.rlp.cz/vfrmanual/index_en.html"
ANS_VFRM_AD1_URL = "https://aim.rlp.cz/vfrmanual/actual/ad_1_en.html"
ANS_VFRM_ACTUAL_BASE = "https://aim.rlp.cz/vfrmanual/actual/"
ANS_AUP_INDEX_URL = "https://aup.ans.cz/"


# ── 1. ANS CR eAIP ENR 5.4 Obstacles (PDF via pdftotext -layout) ─────────────


COORD_PAIR_RE = re.compile(
    r"(\d{2}°\d{2}'\d{2}(?:\.\d+)?\"[NS])\s+(\d{2,3}°\d{2}'\d{2}(?:\.\d+)?\"[EW])"
)
ELEV_HGT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)")


def fetch_ans_enr54_obstacles() -> list[dict[str, Any]]:
    """Download and parse official ANS CR eAIP ENR 5.4 Area 1 obstacle PDF."""
    if not shutil.which("pdftotext"):
        print("[eaip] Warning: 'pdftotext' not installed; skipping Czech ENR 5.4 PDF parsing", file=sys.stderr)
        return []

    print(f"[eaip] Fetching ENR 5.4 obstacles PDF: {ANS_ENR54_PDF_URL}")
    pdf_bytes = http_get(ANS_ENR54_PDF_URL, headers={"User-Agent": BROWSER_UA}, timeout=45)
    with tempfile.NamedTemporaryFile(suffix=".pdf") as tmp:
        tmp.write(pdf_bytes)
        tmp.flush()
        proc = subprocess.run(
            ["pdftotext", "-layout", tmp.name, "-"],
            capture_output=True,
            text=True,
            check=True,
        )
    lines = proc.stdout.splitlines()

    features: list[dict[str, Any]] = []
    for i, line in enumerate(lines):
        m_coord = COORD_PAIR_RE.search(line)
        if not m_coord:
            continue
        lat = parse_dms_coord(m_coord.group(1))
        lon = parse_dms_coord(m_coord.group(2))
        if lat is None or lon is None:
            continue

        after_coord = line[m_coord.end():]
        m_eh = ELEV_HGT_RE.search(after_coord)
        if not m_eh:
            continue
        elev_m = float(m_eh.group(1))
        height_m = float(m_eh.group(2))

        # Left of coordinates: optional row ID + designation name
        left = line[:m_coord.start()].strip()
        m_id = re.match(r"^[0-9]+[a-z]?\s+(.*)$", left)
        name = (m_id.group(1) if m_id else left).strip()
        name = re.sub(r"\s{2,}.*$", "", name).strip()

        # Obstacle type is printed on the line directly above (Czech) and below (English)
        prev_type = lines[i - 1].strip() if i > 0 else ""
        next_type = lines[i + 1].strip() if i + 1 < len(lines) else ""
        # Strip trailing YES/NO/ANO/NE lighting flags from type lines
        type_clean = re.sub(r"\s+(?:ANO|NE|YES|NO)\s*$", "", f"{prev_type} {next_type}", flags=re.I)
        kind = map_obstacle_kind(type_clean)

        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                "properties": {
                    "kind": kind,
                    "name": name or "Obstacle",
                    "elevation_m": round(elev_m, 1),
                    "height_m": round(height_m, 1),
                    "elevation_ft": int(round(elev_m * FT_PER_M)),
                    "source": "ans_cr",
                },
            }
        )

    print(f"[eaip] Parsed {len(features)} official Area 1 obstacles from Czech ENR 5.4")
    return features


# ── 2. ANS CR eAIP AD 2 & VFR Manual Charts Index ────────────────────────────


def discover_vfrm_effective_date() -> str:
    """Read the current Czech VFR Manual effective date from index_en.html."""
    try:
        raw = http_get(ANS_VFRM_INDEX_URL, headers={"User-Agent": BROWSER_UA}, timeout=20).decode("utf-8", "ignore")
        m = re.search(r"\b(\d{1,2})\s+([A-Z]{3})\s+(\d{4})\b", raw)
        if m and m.group(2).upper() in MONTH_MAP:
            return datetime.date(int(m.group(3)), MONTH_MAP[m.group(2).upper()], int(m.group(1))).isoformat()
    except Exception:
        pass
    return datetime.date.today().isoformat()


def fetch_ans_charts_index(effective_date: str) -> dict[str, Any]:
    """Build an openvfr.charts/1 index from official ANS CR eAIP AD 2 menu."""
    print(f"[eaip] Fetching AD 2 charts index from {ANS_AIP_MENU_URL}")
    menu = http_get(ANS_AIP_MENU_URL, headers={"User-Agent": BROWSER_UA}, timeout=25).decode("utf-8", "ignore")

    idx = menu.find('id="a2"')
    ad2_html = menu[idx:] if idx != -1 else menu

    # Split by aerodrome headers: <span>LKXX</span><span class="aip_nazev">NAME</span>
    ad_blocks = list(
        re.finditer(
            r'<span>(LK[A-Z]{2})</span><span\s+class="aip_nazev">([^<]+)</span>',
            ad2_html,
            flags=re.I,
        )
    )
    aerodromes: dict[str, Any] = {}
    for pos, m in enumerate(ad_blocks):
        icao = m.group(1).strip().upper()
        ad_name = clean_html_text(m.group(2))
        block_start = m.end()
        block_end = ad_blocks[pos + 1].start() if pos + 1 < len(ad_blocks) else len(ad2_html)
        block = ad2_html[block_start:block_end]

        charts: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for link in re.finditer(
            r'<a\s+href="([^"]+\.pdf)"[^>]*>(.*?)</a>\s*</span>\s*(?:<span[^>]*class="aip_nazev"[^>]*>(.*?)</span>)?',
            block,
            flags=re.S | re.I,
        ):
            pdf_url = urllib.parse.urljoin(ANS_AIP_MENU_URL, link.group(1).strip())
            if not pdf_url.startswith("https://") or pdf_url in seen_urls:
                continue
            seen_urls.add(pdf_url)
            short_lbl = clean_html_text(link.group(2))
            long_lbl = clean_html_text(link.group(3) or "")
            if short_lbl.upper() == "TEXT":
                continue
            title = long_lbl or short_lbl or Path(urllib.parse.urlparse(pdf_url).path).stem
            if short_lbl and long_lbl and short_lbl.upper() not in long_lbl.upper():
                title = f"{short_lbl} — {long_lbl}"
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
                "name": ad_name or icao,
                "info_url": "https://aim.rlp.cz/ais_data/www_main_control/frm_en_aip.htm",
                "charts": charts,
            }
            print(f"[eaip]   {icao}: {len(charts)} AD 2 charts")

    return {
        "schema": "openvfr.charts/1",
        "country": COUNTRY_CODE,
        "cycle": effective_date,
        "source": {
            "name": "ANS CR · eAIP & VFR Manual Czech Republic",
            "url": ANS_SOURCE_URL,
            "attribution": "© ŘLP ČR, s. p.",
        },
        "display": {"document": True, "overlay": False},
        "aerodromes": aerodromes,
    }


def merge_ans_vfrm_charts(charts_index: dict[str, Any], effective_date: str) -> int:
    """Merge official ANS CR VFR Manual aerodrome map & text PDF sheets into charts_index."""
    print(f"[vfrm] Fetching VFR Manual aerodrome list: {ANS_VFRM_AD1_URL}")
    ad1 = http_get(ANS_VFRM_AD1_URL, headers={"User-Agent": BROWSER_UA}, timeout=25).decode("utf-8", "ignore")
    entries = re.findall(
        r'<li><a\s+href="(lk[a-z0-9]+_text_en\.html)">([A-Z0-9]+)\s*<span>([^<]+)</span></a></li>',
        ad1,
        flags=re.I,
    )
    added = 0
    for page_rel, code_raw, name_raw in entries:
        icao = code_raw.strip().upper()
        if not re.match(r"^LK[A-Z]{2}$", icao):
            continue
        ad_name = clean_html_text(name_raw) or icao
        info_url = urllib.parse.urljoin(ANS_VFRM_ACTUAL_BASE, page_rel)
        ad_entry = charts_index["aerodromes"].setdefault(
            icao, {"name": ad_name, "info_url": info_url, "charts": []}
        )

        lc = icao.lower()
        for suffix, title, kind in (
            (f"pdf/ad-{lc}_map_en.pdf", "VFR Manual Aerodrome Chart (VAC/VOC)", "VAC"),
            (f"pdf/ad-{lc}_text_en.pdf", "VFR Manual Aerodrome Information (EN)", "OTHER"),
        ):
            pdf_url = urllib.parse.urljoin(ANS_VFRM_ACTUAL_BASE, suffix)
            if any(c.get("url") == pdf_url for c in ad_entry["charts"]):
                continue
            slug = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(suffix).stem).strip("_")
            ad_entry["charts"].append(
                {
                    "id": f"{slug}_{effective_date.replace('-', '')}"[:64],
                    "key": f"{icao}-{slug}"[:120],
                    "title": title,
                    "kind": kind,
                    "url": pdf_url,
                    "effective": effective_date,
                }
            )
            added += 1

    print(f"[vfrm] Merged {added} Czech VFR Manual PDF charts across {len(charts_index['aerodromes'])} aerodromes")
    return added


# ── 3. ANS CR Live AUP/UUP Activation -> cz-activation.json ──────────────────


def _normalize_cz_designator(raw: str) -> str:
    s = re.sub(r"[\s-]+", "", raw.strip().upper())
    if re.match(r"^(?:TRA|TSA|[RDP])\d+[A-Z]?$", s):
        return f"LK{s}"
    return s


def _time_iso(day_ymd: str, hm: str) -> str:
    if hm == "24:00":
        return f"{day_ymd}T23:59:59Z"
    return f"{day_ymd}T{hm}:00Z"


def fetch_ans_aup_activation() -> dict[str, Any]:
    """Fetch live Czech AUP/UUP from aup.ans.cz and convert to openvfr.activation/1."""
    headers = {"User-Agent": BROWSER_UA, "Accept": "text/html,*/*"}
    idx_html = http_get(ANS_AUP_INDEX_URL, headers=headers, timeout=20).decode("utf-8", "ignore")
    rel_links = sorted(set(re.findall(r'href=["\'](data/ANG_\d{8}\.htm)["\']', idx_html, flags=re.I)))[:2]
    if not rel_links:
        raise RuntimeError("aup.ans.cz returned no data/ANG_*.htm links")

    now_dt = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    default_created = now_dt.isoformat().replace("+00:00", "Z")
    by_date: dict[str, dict[str, Any]] = {now_dt.date().isoformat(): {"created": default_created, "areas": {}}}
    row_count = 0

    for rel in rel_links:
        doc_url = urllib.parse.urljoin(ANS_AUP_INDEX_URL, rel)
        page = http_get(doc_url, headers=headers, timeout=20).decode("windows-1250", "ignore")
        m_val = re.search(
            r"from\s+(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})\s+(\d{2}:\d{2})\s+until\s+(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})\s+(\d{2}:\d{2})",
            page,
            flags=re.I,
        )
        if not m_val:
            continue
        start_date = datetime.date(int(m_val.group(3)), int(m_val.group(2)), int(m_val.group(1))).isoformat()
        end_date = datetime.date(int(m_val.group(7)), int(m_val.group(6)), int(m_val.group(5))).isoformat()

        m_tx = re.search(
            r"Date\s+and\s+Time\s+of\s+Transmission:\s*(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})\s+(\d{2}:\d{2}:\d{2})",
            page,
            flags=re.I,
        )
        created = (
            f"{datetime.date(int(m_tx.group(3)), int(m_tx.group(2)), int(m_tx.group(1))).isoformat()}T{m_tx.group(4)}Z"
            if m_tx
            else default_created
        )
        by_date.setdefault(start_date, {"created": created, "areas": {}})["created"] = created

        m_c = re.search(r"C/\s*AMC\s+Manageable\s+Areas", page, flags=re.I)
        if not m_c:
            continue
        d_idx = page.find("D/", m_c.end())
        sec_c = page[m_c.start():d_idx] if d_idx != -1 else page[m_c.start():]

        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", sec_c, flags=re.S | re.I):
            cells = [clean_html_text(td) for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S | re.I)]
            if len(cells) < 6 or not re.match(r"^\d+\.?$", cells[0]):
                continue
            area_raw, lower, upper, from_hm, until_hm = cells[1], cells[2], cells[3], cells[4], cells[5]
            resp_unit = cells[6] if len(cells) > 6 else ""
            add_info = cells[7] if len(cells) > 7 else ""
            if not area_raw or not re.match(r"^\d{2}:\d{2}$", from_hm) or not re.match(r"^\d{2}:\d{2}$", until_hm):
                continue

            desig = _normalize_cz_designator(area_raw)
            s_day = end_date if from_hm < "06:00" else start_date
            e_day = end_date if (until_hm < "06:00" or (until_hm < from_hm and until_hm != "00:00")) else s_day
            start_iso = _time_iso(s_day, from_hm)
            end_iso = _time_iso(e_day, until_hm)
            row = {
                "desig": desig,
                "name": desig,
                "upper": upper,
                "start": start_iso,
                "end": end_iso,
                "start_raw": from_hm if s_day == e_day else s_day,
                "end_raw": until_hm if s_day == e_day else e_day,
                "activity": " ".join(x for x in (add_info, resp_unit) if x),
                "info": " – ".join(x for x in (lower, upper) if x),
                "section": "AMC",
            }
            for day in {s_day, e_day}:
                bucket = by_date.setdefault(day, {"created": created, "areas": {}})
                lst = bucket["areas"].setdefault(desig, [])
                if not any(x["start"] == start_iso and x["end"] == end_iso and x["upper"] == upper for x in lst):
                    lst.append(row)
            row_count += 1

    plans = [
        {"date": d, "version": 1, "created": info["created"], "areas": info["areas"]}
        for d, info in sorted(by_date.items())
    ]
    print(f"[aup] Fetched {row_count} active ANS CR AUP/UUP reservations across {len(plans)} day(s)")
    return {
        "schema": "openvfr.activation/1",
        "country": COUNTRY_CODE,
        "source": {
            "name": "ANS CR AUP/UUP",
            "url": ANS_AUP_INDEX_URL,
            "attribution": "ANS CR AUP/UUP",
        },
        "plans": plans,
    }


# ── Main ─────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build OpenVFR aviation data files for Czechia (cz / LKAA).")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("apps/web/public/tiles"),
        help="Destination directory for cz-*.geojson, charts, search-index.json and manifest.json",
    )
    parser.add_argument("--airac", help="Explicit 4-digit AIRAC cycle (e.g. 2613); auto-detected by default")
    parser.add_argument("--ofmx-zip", type=Path, help="Use a local ofmx_lk.zip instead of downloading from OFM")
    parser.add_argument("--skip-eaip", action="store_true", help="Skip fetching ANS CR eAIP obstacles and AD 2 charts")
    parser.add_argument("--skip-vfrm", action="store_true", help="Skip fetching ANS CR VFR Manual PDF sheets")
    parser.add_argument("--skip-aup", action="store_true", help="Skip fetching live ANS CR AUP/UUP into cz-activation.json")
    parser.add_argument(
        "--openaip-key",
        default=os.environ.get("OPENAIP_API_KEY", ""),
        help="Optional OpenAIP API key to merge additional CZ obstacles",
    )
    args = parser.parse_args(argv)

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. OFMX aviation datasets
    if args.ofmx_zip:
        airac = args.airac or airac_cycle_for_date(datetime.date.today())[0]
        zip_bytes = args.ofmx_zip.read_bytes()
    else:
        airac, zip_bytes = fetch_ofmx_zip(FIR_CODE, OFM_REGION, args.airac, "Czechia")

    datasets = parse_ofmx(zip_bytes)

    # 2. Obstacles & official AD 2 / VFR Manual charts from ANS CR
    ans_obstacles: list[dict[str, Any]] = []
    charts_index: dict[str, Any] | None = None
    eff_date = discover_vfrm_effective_date()
    if not args.skip_eaip:
        try:
            ans_obstacles = fetch_ans_enr54_obstacles()
        except Exception as exc:
            print(f"[eaip] Warning: ANS CR ENR 5.4 obstacle fetch failed ({exc})", file=sys.stderr)
        try:
            charts_index = fetch_ans_charts_index(eff_date)
        except Exception as exc:
            print(f"[eaip] Warning: ANS CR AD 2 charts fetch failed ({exc})", file=sys.stderr)

    if not args.skip_vfrm:
        try:
            if charts_index is None:
                charts_index = {
                    "schema": "openvfr.charts/1",
                    "country": COUNTRY_CODE,
                    "cycle": eff_date,
                    "source": {
                        "name": "ANS CR · VFR Manual Czech Republic",
                        "url": ANS_VFRM_INDEX_URL,
                        "attribution": "© ŘLP ČR, s. p.",
                    },
                    "display": {"document": True, "overlay": False},
                    "aerodromes": {},
                }
            merge_ans_vfrm_charts(charts_index, eff_date)
        except Exception as exc:
            print(f"[vfrm] Warning: ANS CR VFR Manual fetch failed ({exc})", file=sys.stderr)

    openaip_obstacles: list[dict[str, Any]] = []
    if args.openaip_key:
        try:
            openaip_obstacles = fetch_openaip_obstacles("CZ", args.openaip_key)
        except Exception as exc:
            print(f"[openaip] Warning: OpenAIP obstacle fetch failed ({exc})", file=sys.stderr)

    obstacles_fc = {
        "type": "FeatureCollection",
        "features": merge_obstacles(ans_obstacles, openaip_obstacles),
    }

    # 3. Write all Czechia files atomically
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
            activation_doc = fetch_ans_aup_activation()
            act_name = f"{COUNTRY_CODE}-activation.json"
            act_size, _ = write_json_atomic(out_dir / act_name, activation_doc)
            print(f"[write] {act_name}: {len(activation_doc['plans'])} plan day(s) ({act_size:,} bytes)")
        except Exception as exc:
            print(f"[aup] Warning: ANS CR AUP/UUP fetch failed ({exc}); skipping cz-activation.json", file=sys.stderr)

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
        "\nNext (optional basemap/landuse/terrain PMTiles for Czechia bbox 12.1,48.5,18.9,51.1):\n"
        "  Clip along the border rather than shipping raw overlapping --bbox extracts:\n"
        "    pmtiles extract https://build.protomaps.com/<YYYYMMDD>.pmtiles "
        f"{out_dir}/cz-basemap.pmtiles --bbox=12.1,48.5,18.9,51.1 --minzoom=7 --maxzoom=12\n"
        "  (Raw --bbox extracts overlap neighbor tiles 2-4x and keep heavy z7-z8 landuse polygons;\n"
        "   simplify/drop z7-z8 landuse, start cz-landuse.pmtiles at minzoom=9, thin summits by zoom,\n"
        "   and filter OSM elevation typos > 9000 m.)\n"
        "  Geofabrik OSM extract: https://download.geofabrik.de/europe/czech-republic-latest.osm.pbf\n"
        "  See docs/self-hosting.md for landuse, hillshade/terrain, contours and MEF grids."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
