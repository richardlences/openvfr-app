/**
 * weatherCrossSection — GRAMET-style vertical weather cross-section along a
 * route, built from Open-Meteo standard pressure-level temperature & cloud
 * cover plus the freezing level height.
 *
 * Uses at most 9 Open-Meteo variables per request (4 standard pressure levels:
 * 925 / 850 / 700 / 600 hPa x temperature + cloud_cover + freezing_level_height),
 * staying inside Open-Meteo's single-call billing threshold (<= 10 variables).
 *
 * Output per route column:
 *  - `freezingLevelFt`: 0 °C isotherm altitude (ft AMSL)
 *  - `clouds`: vertical cloud layers with cover % (40–100%), temperature (°C),
 *    and icing risk ('none' | 'light' | 'moderate') when visible moisture sits
 *    in the supercooled icing band (-20 °C .. 0 °C).
 */
import { openMeteoJson, snapCoord, currentExpiresAt } from './openMeteo'
import { coordinateAlongRouteNm, regularIntervalDistances } from './virtualRadarCalc'

export type IcingRisk = 'none' | 'light' | 'moderate'

export interface CloudLayerBand {
  /** Pressure level (hPa) this band represents. */
  hPa: number
  /** Band bottom and top (ft AMSL) for vertical profile shading. */
  lowerFt: number
  upperFt: number
  /** Model cloud cover at this pressure level (0–100%). */
  coverPct: number
  /** Model temperature at this pressure level (°C), null when absent. */
  tempC: number | null
  /** Heuristic icing risk: supercooled cloud moisture between -20 °C and 0 °C. */
  icing: IcingRisk
}

export interface WeatherCrossSectionColumn {
  distNm: number
  freezingLevelFt: number | null
  clouds: CloudLayerBand[]
}

/** Standard Open-Meteo pressure levels with nominal ISA altitude bands (ft AMSL). */
export const WX_PROFILE_LEVELS: readonly { hPa: number; altFt: number; lowerFt: number; upperFt: number }[] = [
  { hPa: 925, altFt: 2500,  lowerFt: 1400,  upperFt: 3650 },
  { hPa: 850, altFt: 4800,  lowerFt: 3650,  upperFt: 7350 },
  { hPa: 700, altFt: 9900,  lowerFt: 7350,  upperFt: 11850 },
  { hPa: 600, altFt: 13800, lowerFt: 11850, upperFt: 16000 },
]

const FT_PER_M = 3.280839895013123
const MIN_CLOUD_COVER_PCT = 35
const COLUMN_INTERVAL_NM = 20
const MAX_COLUMNS = 8
const MAX_BATCH = 25

/** Classify structural icing risk from cloud cover (%) and temperature (°C). */
export function classifyIcingRisk(coverPct: number, tempC: number | null): IcingRisk {
  if (tempC == null || coverPct < 55) return 'none'
  if (tempC > 0 || tempC < -20) return 'none'
  if (tempC <= -2 && tempC >= -12 && coverPct >= 75) return 'moderate'
  return 'light'
}

/**
 * Derive one column's freezing level and cloud/icing bands from an Open-Meteo
 * `current` (or single-hour) record. Exported for unit tests.
 */
export function parseCrossSectionSample(
  cur: Record<string, number | null | undefined> | null | undefined,
  distNm = 0,
): WeatherCrossSectionColumn {
  if (!cur) return { distNm, freezingLevelFt: null, clouds: [] }

  const temps: { altFt: number; tempC: number }[] = []
  const clouds: CloudLayerBand[] = []

  for (const lv of WX_PROFILE_LEVELS) {
    const t = cur[`temperature_${lv.hPa}hPa`]
    const c = cur[`cloud_cover_${lv.hPa}hPa`]
    const tempC = typeof t === 'number' && Number.isFinite(t) ? t : null
    if (tempC != null) temps.push({ altFt: lv.altFt, tempC })
    if (typeof c === 'number' && Number.isFinite(c) && c >= MIN_CLOUD_COVER_PCT) {
      const coverPct = Math.min(100, Math.max(0, Math.round(c)))
      clouds.push({
        hPa: lv.hPa,
        lowerFt: lv.lowerFt,
        upperFt: lv.upperFt,
        coverPct,
        tempC: tempC != null ? Math.round(tempC * 10) / 10 : null,
        icing: classifyIcingRisk(coverPct, tempC),
      })
    }
  }

  let freezingLevelFt: number | null = null
  const fzlM = cur['freezing_level_height']
  if (typeof fzlM === 'number' && Number.isFinite(fzlM) && fzlM >= 0) {
    freezingLevelFt = Math.round(fzlM * FT_PER_M)
  } else if (temps.length >= 2) {
    // Fallback: linearly interpolate 0 °C crossing between adjacent pressure levels
    for (let i = 0; i < temps.length - 1; i++) {
      const a = temps[i]!, b = temps[i + 1]!
      if ((a.tempC >= 0 && b.tempC <= 0) || (a.tempC <= 0 && b.tempC >= 0)) {
        const dt = b.tempC - a.tempC
        const frac = dt === 0 ? 0 : (0 - a.tempC) / dt
        freezingLevelFt = Math.round(a.altFt + frac * (b.altFt - a.altFt))
        break
      }
    }
    if (freezingLevelFt == null && temps[0]!.tempC <= 0) freezingLevelFt = 0
  }

  return { distNm, freezingLevelFt, clouds }
}

// ── In-memory cache (snapped 0.05 deg cells, 15-min freshness) ──────────────

interface CacheEntry { sample: Omit<WeatherCrossSectionColumn, 'distNm'>; expiresAt: number }
const cache = new Map<string, CacheEntry>()
const CACHE_MAX = 400

function cellKey(lat: number, lng: number): string {
  return `${snapCoord(lat).toFixed(2)}_${snapCoord(lng).toFixed(2)}`
}

type CurrentJson = { current?: Record<string, number> } | { current?: Record<string, number> }[]

/**
 * Fetch GRAMET-style weather cross-section columns at regular intervals along a route.
 * Never throws on upstream failure (returns whatever columns are cached or empty).
 */
export async function fetchWeatherCrossSectionAlongRoute(
  waypoints: { lat: number; lng: number }[],
  totalNm: number,
  baseUrl = '',
  signal?: AbortSignal,
): Promise<WeatherCrossSectionColumn[]> {
  if (waypoints.length < 2 || totalNm <= 0) return []
  const distances = regularIntervalDistances(totalNm, COLUMN_INTERVAL_NM, MAX_COLUMNS)
  if (distances.length === 0) return []
  const pts = distances.map((d) => coordinateAlongRouteNm(waypoints, d))
  const now = Date.now()

  const missingMap = new Map<string, { lat: number; lng: number }>()
  for (const p of pts) {
    const k = cellKey(p.lat, p.lng)
    const hit = cache.get(k)
    if (!hit || hit.expiresAt <= now) {
      missingMap.set(k, { lat: snapCoord(p.lat), lng: snapCoord(p.lng) })
    }
  }
  const missing = [...missingMap.values()]
  const vars = [
    'freezing_level_height',
    ...WX_PROFILE_LEVELS.flatMap((l) => [`temperature_${l.hPa}hPa`, `cloud_cover_${l.hPa}hPa`]),
  ].join(',')

  for (let start = 0; start < missing.length; start += MAX_BATCH) {
    const cells = missing.slice(start, start + MAX_BATCH)
    const params = new URLSearchParams()
    params.set('latitude', cells.map((c) => c.lat.toFixed(2)).join(','))
    params.set('longitude', cells.map((c) => c.lng.toFixed(2)).join(','))
    params.set('current', vars)
    params.set('forecast_days', '1')
    params.set('timeformat', 'unixtime')
    try {
      const json = await openMeteoJson<CurrentJson>(`${baseUrl}/api/open-meteo/forecast?${params.toString()}`, signal)
      const list = Array.isArray(json) ? json : [json]
      cells.forEach((cell, i) => {
        const cur = list[i]?.current
        if (!cur) return
        const parsed = parseCrossSectionSample(cur, 0)
        if (cache.size >= CACHE_MAX) cache.clear()
        cache.set(cellKey(cell.lat, cell.lng), {
          sample: { freezingLevelFt: parsed.freezingLevelFt, clouds: parsed.clouds },
          expiresAt: currentExpiresAt(cur, Date.now()),
        })
      })
    } catch (err) {
      if ((err as { name?: string }).name === 'AbortError') throw err
    }
  }

  return distances.flatMap((distNm, i) => {
    const hit = cache.get(cellKey(pts[i]!.lat, pts[i]!.lng))
    return hit ? [{ distNm, ...hit.sample }] : []
  })
}
