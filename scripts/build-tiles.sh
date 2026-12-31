#!/usr/bin/env bash
# Deterministic, resumable OpenVFR tile pipeline for sk, cz, hu, at (and europe-overview.pmtiles).
#
# Requires:
#   - python3, node, curl
#   - pmtiles      (https://github.com/protomaps/go-pmtiles/releases)
#   - osmium       (osmium-tool)
#   - tippecanoe   (https://github.com/felt/tippecanoe)
#   - gdal_contour (only when --with-contours is passed with --dem <path>)
#
# Example (fully pinned / reproducible inputs):
#   SOURCE_DATE_EPOCH=1767139200 \
#   scripts/build-tiles.sh \
#     --country sk \
#     --protomaps-date 20261220 \
#     --pbf /data/osm/slovakia-261220.osm.pbf \
#     --out-dir apps/web/public/tiles \
#     --work-dir .scratch/tile-work
#
# Note on border clipping:
#   Basemap extraction uses scripts/export-country-polygon.mjs (coarse Natural Earth
#   outline) with `pmtiles extract --region=...`. This trims far more overlap than
#   raw `--bbox=...` extracts, though whole intersecting border tiles remain. For
#   exact zero-overlap polygon clipping inside border tiles, pre-clip the source
#   PBF with `osmium extract -p <country>.poly` before tiling.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

COUNTRY="all"
OUT_DIR="$REPO_ROOT/apps/web/public/tiles"
WORK_DIR="$REPO_ROOT/.scratch/tile-work"
PROTOMAPS_DATE=""
PROTOMAPS_PMTILES=""
PBF_OVERRIDE=""
DEM_PATH=""
SKIP_OVERVIEW=0
SKIP_BASEMAP=0
SKIP_OSM=0
SKIP_DISPLAY=0
WITH_CONTOURS=0
TIMESTAMP=""

usage() {
  cat <<'EOF'
Usage: scripts/build-tiles.sh [options]

Options:
  --country <sk|cz|hu|at|all>   Country to build (default: all)
  --out-dir <dir>               Destination tile directory (default: apps/web/public/tiles)
  --work-dir <dir>              Download / intermediate cache directory (default: .scratch/tile-work)
  --protomaps-date <YYYYMMDD>   Pinned Protomaps planet build date (e.g. 20261220)
  --protomaps-file <path>       Use a local Protomaps planet/regional .pmtiles instead of downloading
  --pbf <path>                  Use a local .osm.pbf (only valid with a single --country)
  --dem <path>                  Input DEM GeoTIFF/VRT for contour generation (with --with-contours)
  --with-contours               Generate <cc>-contours.pmtiles from --dem via gdal_contour
  --skip-overview               Skip europe-overview.pmtiles
  --skip-basemap                Skip <cc>-basemap.pmtiles
  --skip-osm                    Skip OSM-derived landuse/landmarks/summits/aeroways/lakes
  --skip-display                Skip <cc>-airspace.pmtiles / <cc>-obstacles.pmtiles from --out-dir GeoJSON
  --timestamp <ISO-8601>        Explicit generated_at timestamp for manifest.json (else SOURCE_DATE_EPOCH)
  -h, --help                    Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --country)         COUNTRY="$2"; shift 2 ;;
    --out-dir)         OUT_DIR="$2"; shift 2 ;;
    --work-dir)        WORK_DIR="$2"; shift 2 ;;
    --protomaps-date)  PROTOMAPS_DATE="$2"; shift 2 ;;
    --protomaps-file)  PROTOMAPS_PMTILES="$2"; shift 2 ;;
    --pbf)             PBF_OVERRIDE="$2"; shift 2 ;;
    --dem)             DEM_PATH="$2"; shift 2 ;;
    --with-contours)   WITH_CONTOURS=1; shift ;;
    --skip-overview)   SKIP_OVERVIEW=1; shift ;;
    --skip-basemap)    SKIP_BASEMAP=1; shift ;;
    --skip-osm)        SKIP_OSM=1; shift ;;
    --skip-display)    SKIP_DISPLAY=1; shift ;;
    --timestamp)       TIMESTAMP="$2"; shift 2 ;;
    -h|--help)         usage; exit 0 ;;
    *) echo "ERROR: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

case "$COUNTRY" in
  sk) COUNTRIES=(sk) ;;
  cz) COUNTRIES=(cz) ;;
  hu) COUNTRIES=(hu) ;;
  at) COUNTRIES=(at) ;;
  all) COUNTRIES=(sk cz hu at) ;;
  *) echo "ERROR: unsupported country '$COUNTRY' (expected sk|cz|hu|at|all)" >&2; exit 2 ;;
esac

if [[ -n "$PBF_OVERRIDE" && ${#COUNTRIES[@]} -ne 1 ]]; then
  echo "ERROR: --pbf can only be used with a single --country" >&2
  exit 2
fi

if [[ "$SKIP_BASEMAP" -eq 0 || "$SKIP_OVERVIEW" -eq 0 ]]; then
  if [[ -z "$PROTOMAPS_PMTILES" && -z "$PROTOMAPS_DATE" ]]; then
    echo "ERROR: pass --protomaps-date YYYYMMDD or --protomaps-file <path> (pinned input required for determinism), or pass --skip-basemap --skip-overview" >&2
    exit 2
  fi
fi

if [[ "$WITH_CONTOURS" -eq 1 && ( -z "$DEM_PATH" || ${#COUNTRIES[@]} -ne 1 ) ]]; then
  echo "ERROR: --with-contours requires --dem <path> and a single --country" >&2
  exit 2
fi

require_cmd() {
  local cmd="$1" hint="$2"
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: missing required tool '$cmd' ($hint)" >&2
    exit 1
  fi
}

require_cmd python3 "install Python 3.10+"
require_cmd node "install Node.js 20+"
if [[ "$SKIP_BASEMAP" -eq 0 || "$SKIP_OVERVIEW" -eq 0 ]]; then
  require_cmd pmtiles "https://github.com/protomaps/go-pmtiles/releases"
fi
if [[ "$SKIP_OSM" -eq 0 ]]; then
  require_cmd osmium "install osmium-tool"
  require_cmd tippecanoe "https://github.com/felt/tippecanoe"
  require_cmd pmtiles "https://github.com/protomaps/go-pmtiles/releases"
fi
if [[ "$SKIP_DISPLAY" -eq 0 ]]; then
  require_cmd tippecanoe "https://github.com/felt/tippecanoe"
  require_cmd pmtiles "https://github.com/protomaps/go-pmtiles/releases"
fi
if [[ "$WITH_CONTOURS" -eq 1 ]]; then
  require_cmd gdal_contour "install GDAL"
  require_cmd ogr2ogr "install GDAL"
  require_cmd tippecanoe "https://github.com/felt/tippecanoe"
  require_cmd pmtiles "https://github.com/protomaps/go-pmtiles/releases"
fi

mkdir -p "$OUT_DIR" "$WORK_DIR"

geofabrik_slug() {
  case "$1" in
    sk) echo "slovakia" ;;
    cz) echo "czech-republic" ;;
    hu) echo "hungary" ;;
    at) echo "austria" ;;
  esac
}

mbtiles_to_pmtiles() {
  local mb="$1" dst="$2"
  local tmp="${dst}.tmp"
  rm -f "$tmp"
  pmtiles convert "$mb" "$tmp"
  mv -f "$tmp" "$dst"
}

if [[ -n "$PROTOMAPS_PMTILES" ]]; then
  SRC_PM="$PROTOMAPS_PMTILES"
elif [[ -n "$PROTOMAPS_DATE" ]]; then
  SRC_PM="https://build.protomaps.com/${PROTOMAPS_DATE}.pmtiles"
fi

# 1. Shared Europe overview (z0-z6)
if [[ "$SKIP_OVERVIEW" -eq 0 ]]; then
  echo "[tiles] Building europe-overview.pmtiles from $SRC_PM ..."
  tmp_ov="$OUT_DIR/.europe-overview.pmtiles.tmp"
  rm -f "$tmp_ov"
  pmtiles extract "$SRC_PM" "$tmp_ov" --bbox=-12,34,36,72 --minzoom=0 --maxzoom=6
  mv -f "$tmp_ov" "$OUT_DIR/europe-overview.pmtiles"
fi

for cc in "${COUNTRIES[@]}"; do
  echo "[tiles] === Country: $cc ==="
  cwork="$WORK_DIR/$cc"
  mkdir -p "$cwork"

  # 2. Basemap (z7-z12), region-extracted using repo Natural Earth outline
  if [[ "$SKIP_BASEMAP" -eq 0 ]]; then
    poly="$cwork/${cc}.geojson"
    node "$SCRIPT_DIR/export-country-polygon.mjs" "$cc" > "$poly"
    echo "[tiles] Extracting ${cc}-basemap.pmtiles (z7-z12, --region=${poly}) ..."
    tmp_bm="$OUT_DIR/.${cc}-basemap.pmtiles.tmp"
    rm -f "$tmp_bm"
    pmtiles extract "$SRC_PM" "$tmp_bm" --region="$poly" --minzoom=7 --maxzoom=12
    mv -f "$tmp_bm" "$OUT_DIR/${cc}-basemap.pmtiles"
  fi

  # 3. OSM-derived layers (landuse, landmarks, summits, aeroways, lakes)
  if [[ "$SKIP_OSM" -eq 0 ]]; then
    if [[ -n "$PBF_OVERRIDE" ]]; then
      pbf="$PBF_OVERRIDE"
    else
      slug="$(geofabrik_slug "$cc")"
      pbf="$cwork/${slug}-latest.osm.pbf"
      if [[ ! -f "$pbf" ]]; then
        echo "[tiles] Downloading Geofabrik ${slug}-latest.osm.pbf (tip: pass a dated --pbf for strict reproducibility) ..."
        curl -fL --retry 3 -o "${pbf}.tmp" "https://download.geofabrik.de/europe/${slug}-latest.osm.pbf"
        mv -f "${pbf}.tmp" "$pbf"
      fi
    fi

    # 3a. Landuse (z9-z12 only — avoids z7-z8 100k+ vertex bloat on mobile GPUs)
    echo "[tiles] Building ${cc}-landuse.pmtiles (z9-z12) ..."
    osmium tags-filter "$pbf" --overwrite -o "$cwork/landuse.osm.pbf" \
      a/landuse=farmland,farm,meadow,orchard,vineyard,commercial,retail,industrial \
      a/natural=wetland
    osmium export "$cwork/landuse.osm.pbf" --overwrite -f geojsonseq -o "$cwork/landuse.raw.geojsonseq"
    python3 "$SCRIPT_DIR/extract-osm-layers.py" landuse "$cwork/landuse.raw.geojsonseq" -o "$cwork/landuse.clean.geojsonseq"
    tippecanoe -o "$cwork/landuse.mbtiles" --force -q -Z9 -z12 -l landuse \
      --coalesce-densest-as-needed --extend-zooms-if-still-dropping \
      "$cwork/landuse.clean.geojsonseq"
    mbtiles_to_pmtiles "$cwork/landuse.mbtiles" "$OUT_DIR/${cc}-landuse.pmtiles"

    # 3b. Landmarks (grouped GeoJSON + z8-z14 display tiles)
    echo "[tiles] Building ${cc}-landmarks.geojson & ${cc}-landmarks.pmtiles (z8-z14, grouped) ..."
    osmium tags-filter "$pbf" --overwrite -o "$cwork/landmarks.osm.pbf" \
      nwr/man_made=lighthouse,water_tower,windmill,chimney,mast,tower,communications_tower \
      nwr/building=church,cathedral,chapel,basilica \
      nwr/amenity=place_of_worship \
      nwr/power=generator
    osmium export "$cwork/landmarks.osm.pbf" --overwrite -f geojsonseq -o "$cwork/landmarks.raw.geojsonseq"
    python3 "$SCRIPT_DIR/extract-osm-layers.py" landmarks "$cwork/landmarks.raw.geojsonseq" -o "$cwork/landmarks.ungrouped.geojson"
    python3 "$SCRIPT_DIR/group-points.py" landmarks "$cwork/landmarks.ungrouped.geojson" -o "$OUT_DIR/${cc}-landmarks.geojson"
    tippecanoe -o "$cwork/landmarks.mbtiles" --force -q -Z8 -z14 -l landmarks -r1 \
      --no-feature-limit --no-tile-size-limit \
      "$OUT_DIR/${cc}-landmarks.geojson"
    mbtiles_to_pmtiles "$cwork/landmarks.mbtiles" "$OUT_DIR/${cc}-landmarks.pmtiles"

    # 3c. Summits & passes (tiered per packages/shared/src/summitLayers.ts)
    echo "[tiles] Building ${cc}-summits.pmtiles (z8-z12, elevation-tiered) ..."
    osmium tags-filter "$pbf" --overwrite -o "$cwork/summits.osm.pbf" \
      n/natural=peak,saddle n/mountain_pass=yes
    osmium export "$cwork/summits.osm.pbf" --overwrite -f geojsonseq -o "$cwork/summits.raw.geojsonseq"
    python3 "$SCRIPT_DIR/extract-osm-layers.py" summits "$cwork/summits.raw.geojsonseq" -o "$cwork/summits.clean.geojsonseq"
    python3 "$SCRIPT_DIR/tier-summits.py" "$cwork/summits.clean.geojsonseq" -o "$cwork/summits.tiered.geojsonseq"
    tippecanoe -o "$cwork/summits.mbtiles" --force -q -Z8 -z12 -l summits -r1 \
      --no-feature-limit --no-tile-size-limit \
      "$cwork/summits.tiered.geojsonseq"
    mbtiles_to_pmtiles "$cwork/summits.mbtiles" "$OUT_DIR/${cc}-summits.pmtiles"

    # 3d. Aeroways (taxiways, aprons, windsocks, helipads, model fields)
    echo "[tiles] Building ${cc}-aeroways.geojson & ${cc}-aeroways.pmtiles (z11-z14) ..."
    osmium tags-filter "$pbf" --overwrite -o "$cwork/aeroways.osm.pbf" \
      w/aeroway=taxiway,apron nwr/aeroway=windsock,helipad nwr/sport=model_aerodrome
    osmium export "$cwork/aeroways.osm.pbf" --overwrite -f geojsonseq -o "$cwork/aeroways.raw.geojsonseq"
    python3 "$SCRIPT_DIR/extract-osm-layers.py" aeroways "$cwork/aeroways.raw.geojsonseq" -o "$OUT_DIR/${cc}-aeroways.geojson"
    tippecanoe -o "$cwork/aeroways.mbtiles" --force -q -Z11 -z14 -l aeroways -r1 \
      --no-feature-limit --no-tile-size-limit \
      "$OUT_DIR/${cc}-aeroways.geojson"
    mbtiles_to_pmtiles "$cwork/aeroways.mbtiles" "$OUT_DIR/${cc}-aeroways.pmtiles"

    # 3e. Simplified large lakes (>= 10 km^2)
    echo "[tiles] Building ${cc}-lakes.geojson (>= 10 km^2) ..."
    osmium tags-filter "$pbf" --overwrite -o "$cwork/water.osm.pbf" \
      a/natural=water
    osmium export "$cwork/water.osm.pbf" --overwrite -f geojsonseq -o "$cwork/water.raw.geojsonseq"
    python3 "$SCRIPT_DIR/extract-osm-layers.py" lakes "$cwork/water.raw.geojsonseq" -o "$OUT_DIR/${cc}-lakes.geojson"
  fi

  # 4. Aviation display tiles from GeoJSON already generated by scripts/build-<country>-data.py
  if [[ "$SKIP_DISPLAY" -eq 0 ]]; then
    if [[ -f "$OUT_DIR/${cc}-airspace.geojson" ]]; then
      echo "[tiles] Building ${cc}-airspace.pmtiles (z4-z10) ..."
      tippecanoe -o "$cwork/airspace.mbtiles" --force -q -Z4 -z10 -l airspace -r1 \
        --no-feature-limit --no-tile-size-limit \
        "$OUT_DIR/${cc}-airspace.geojson"
      mbtiles_to_pmtiles "$cwork/airspace.mbtiles" "$OUT_DIR/${cc}-airspace.pmtiles"
    else
      echo "[tiles] Skipping ${cc}-airspace.pmtiles (${OUT_DIR}/${cc}-airspace.geojson not found)"
    fi
    if [[ -f "$OUT_DIR/${cc}-obstacles.geojson" ]]; then
      echo "[tiles] Building ${cc}-obstacles.pmtiles (z8-z12, grouped) ..."
      python3 "$SCRIPT_DIR/group-points.py" obstacles "$OUT_DIR/${cc}-obstacles.geojson" -o "$cwork/obstacles.grouped.geojson"
      tippecanoe -o "$cwork/obstacles.mbtiles" --force -q -Z8 -z12 -l obstacles -r1 \
        --no-feature-limit --no-tile-size-limit \
        "$cwork/obstacles.grouped.geojson"
      mbtiles_to_pmtiles "$cwork/obstacles.mbtiles" "$OUT_DIR/${cc}-obstacles.pmtiles"
    else
      echo "[tiles] Skipping ${cc}-obstacles.pmtiles (${OUT_DIR}/${cc}-obstacles.geojson not found)"
    fi
  fi

  # 5. Optional vector contours from a prepared Copernicus DEM mosaic
  if [[ "$WITH_CONTOURS" -eq 1 ]]; then
    echo "[tiles] Building ${cc}-contours.pmtiles (z6-z12, 100 ft intervals) ..."
    rm -f "$cwork/contours.gpkg" "$cwork/contours.geojsonseq"
    # 30.48 m = 100 ft interval; convert elev_m -> integer elev_ft
    gdal_contour -a elev_m -i 30.48 "$DEM_PATH" "$cwork/contours.gpkg"
    python3 - "$cwork/contours.gpkg" "$cwork/contours.geojsonseq" <<'PYEOF'
import json, subprocess, sys
src, dst = sys.argv[1], sys.argv[2]
raw = subprocess.check_output(["ogr2ogr", "-f", "GeoJSONSeq", "/vsistdout/", src], text=True)
with open(dst, "w", encoding="utf-8") as out:
    for line in raw.splitlines():
        line = line.strip().lstrip("\x1e")
        if not line:
            continue
        f = json.loads(line)
        em = float((f.get("properties") or {}).get("elev_m") or 0.0)
        f["properties"] = {"elev_ft": int(round(em * 3.280839895013123 / 100.0) * 100)}
        out.write(json.dumps(f, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n")
PYEOF
    tippecanoe -o "$cwork/contours.mbtiles" --force -q -Z6 -z12 -l contours \
      --coalesce-densest-as-needed --extend-zooms-if-still-dropping \
      "$cwork/contours.geojsonseq"
    mbtiles_to_pmtiles "$cwork/contours.mbtiles" "$OUT_DIR/${cc}-contours.pmtiles"
  fi
done

# 6. Deterministically rebuild manifest.json (hashes, sizes, PMTiles maxzoom, airspace_classes)
manifest_args=(--dir "$OUT_DIR")
if [[ -n "$TIMESTAMP" ]]; then
  manifest_args+=(--timestamp "$TIMESTAMP")
fi
python3 "$SCRIPT_DIR/write-manifest.py" "${manifest_args[@]}"
echo "[tiles] Done."
