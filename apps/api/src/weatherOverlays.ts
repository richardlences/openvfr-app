/**
 * weatherOverlays — cached server-side proxies for:
 *  - NOAA aviationweather.gov international SIGMETs & AIRMETs (`GET /api/weather/advisories`)
 *  - RainViewer live precipitation radar frame metadata (`GET /api/weather/radar`)
 *  - LPS SR Slovakia live AUP/UUP airspace activation (`GET /api/activation/sk`)
 *
 * All three keep a short in-memory cache (5–10 min) and deduplicate concurrent
 * misses so upstream hosts see at most one call per refresh window regardless
 * of user count. On transient upstream errors the last good response is served
 * for up to STALE_MAX_MS.
 */
import {
  mergeWeatherAdvisories, parseRainViewerMaps, parseWeatherAdvisories,
  type WeatherAdvisoryCollection, type WeatherRadarFrame,
} from '@open-vfr/shared/weatherAdvisories'
import { ACTIVATION_SCHEMA } from '@open-vfr/shared/dailyUsePlan'

const FRESH_MS = 5 * 60_000
const ACTIVATION_FRESH_MS = 10 * 60_000
const STALE_MAX_MS = 60 * 60_000
const TIMEOUT_MS = 12_000
const UA = 'open-vfr/1.0'
const BROWSER_UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'

const NOAA_ISIGMET_URL = 'https://aviationweather.gov/api/data/isigmet?format=geojson'
const NOAA_AIRSIGMET_URL = 'https://aviationweather.gov/api/data/airsigmet?format=geojson'
const RAINVIEWER_URL = 'https://api.rainviewer.com/public/weather-maps.json'
const LPS_AUP_RES_URL =
  'https://gis.lps.sk/server/rest/services/Hosted/Reservation_(Public)2/FeatureServer/0/query' +
  '?where=1%3D1&outFields=*&returnGeometry=false&f=json'
const LPS_AUP_STATUS_URL =
  'https://gis.lps.sk/server/rest/services/Hosted/Status_(Public)/FeatureServer/0/query' +
  '?where=1%3D1&outFields=*&returnGeometry=false&f=json'

function createSingleFlightCache<T>(
  fetcher: () => Promise<T>,
  freshMs: number,
  now: () => number = Date.now,
): () => Promise<T | null> {
  let cached: { value: T; at: number } | null = null
  let inFlight: Promise<T | null> | null = null
  return () => {
    const t = now()
    if (cached && t - cached.at < freshMs) return Promise.resolve(cached.value)
    if (inFlight) return inFlight
    inFlight = fetcher()
      .then((value) => {
        cached = { value, at: now() }
        return value
      })
      .catch((err) => {
        console.warn('[weather-overlays] upstream fetch failed:', (err as Error)?.message)
        if (cached && now() - cached.at < STALE_MAX_MS) return cached.value
        return null
      })
      .finally(() => { inFlight = null })
    return inFlight
  }
}

export async function fetchNoaaAdvisories(fetchImpl: typeof fetch = fetch): Promise<WeatherAdvisoryCollection> {
  const headers = { 'User-Agent': UA, Accept: 'application/json' }
  const signal = AbortSignal.timeout(TIMEOUT_MS)
  const [iso, air] = await Promise.allSettled([
    fetchImpl(NOAA_ISIGMET_URL, { headers, signal }),
    fetchImpl(NOAA_AIRSIGMET_URL, { headers, signal }),
  ])
  const parts: WeatherAdvisoryCollection[] = []
  let okCount = 0
  for (const [res, defType] of [[iso, 'SIGMET'], [air, 'AIRMET']] as const) {
    if (res.status !== 'fulfilled') continue
    if (res.value.status === 204) { okCount++; continue }
    if (!res.value.ok) continue
    okCount++
    const text = await res.value.text()
    if (!text.trim()) continue
    try {
      parts.push(parseWeatherAdvisories(JSON.parse(text), { defaultType: defType }))
    } catch { /* ignore malformed upstream response */ }
  }
  if (okCount === 0) throw new Error('NOAA advisory endpoints failed')
  return mergeWeatherAdvisories(parts)
}

export async function fetchRainViewerFrame(fetchImpl: typeof fetch = fetch): Promise<WeatherRadarFrame> {
  const res = await fetchImpl(RAINVIEWER_URL, {
    headers: { 'User-Agent': UA, Accept: 'application/json' },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  })
  if (!res.ok) throw new Error(`RainViewer HTTP ${res.status}`)
  const frame = parseRainViewerMaps(await res.json())
  if (!frame) throw new Error('RainViewer returned no valid radar frame')
  return frame
}

// ── LPS SR Slovakia live AUP/UUP -> openvfr.activation/1 ────────────────────

interface LpsReservationAttr {
  airspace?: string | null
  startdate?: number | null
  enddate?: number | null
  base?: string | null
  top_?: string | null
  status?: string | null
  activity_code?: string | null
  label2?: string | null
  airspace_type?: string | null
}

function fmtUtcHm(ms: number): string {
  const d = new Date(ms)
  return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`
}

/**
 * Convert LPS SR ArcGIS Reservation_(Public)2 + Status_(Public) JSON payloads
 * into OpenVFR's `openvfr.activation/1` format (read directly by dailyUsePlan.ts).
 * Exported for tests.
 */
export function buildSlovakiaActivationFile(
  reservationsRaw: unknown,
  statusRaw: unknown,
  nowMs: number = Date.now(),
): Record<string, unknown> {
  const resFeats = Array.isArray((reservationsRaw as { features?: unknown })?.features)
    ? ((reservationsRaw as { features: { attributes?: LpsReservationAttr }[] }).features)
    : []
  const stFeats = Array.isArray((statusRaw as { features?: unknown })?.features)
    ? ((statusRaw as { features: { attributes?: { latestupdate?: number | null } }[] }).features)
    : []

  let latestMs = 0
  for (const s of stFeats) {
    const u = s?.attributes?.latestupdate
    if (typeof u === 'number' && Number.isFinite(u) && u > latestMs) latestMs = u
  }
  const created = latestMs > 0 ? new Date(latestMs).toISOString().replace(/\.\d{3}Z$/, 'Z') : new Date(nowMs).toISOString().replace(/\.\d{3}Z$/, 'Z')

  const byDate = new Map<string, Record<string, unknown[]>>()
  const todayUtc = new Date(nowMs).toISOString().slice(0, 10)
  byDate.set(todayUtc, {})

  for (const f of resFeats) {
    const a = f?.attributes
    if (!a || typeof a.airspace !== 'string' || !a.airspace.trim()) continue
    const status = String(a.status ?? '').trim().toUpperCase()
    if (status === 'CANCELLED') continue
    const desig = a.airspace.trim().toUpperCase().replace(/\s+/g, '')
    const startMs = typeof a.startdate === 'number' && Number.isFinite(a.startdate) ? a.startdate : null
    const endMs = typeof a.enddate === 'number' && Number.isFinite(a.enddate) ? a.enddate : null
    if (startMs == null || endMs == null || endMs <= startMs) continue

    const startIso = new Date(startMs).toISOString().replace(/\.\d{3}Z$/, 'Z')
    const endIso = new Date(endMs).toISOString().replace(/\.\d{3}Z$/, 'Z')
    const startDay = startIso.slice(0, 10)
    const endDay = endIso.slice(0, 10)

    const row = {
      desig,
      name: String(a.label2 ?? desig).trim(),
      upper: String(a.top_ ?? '').trim(),
      start: startIso,
      end: endIso,
      start_raw: startDay === endDay ? fmtUtcHm(startMs) : startDay,
      end_raw: startDay === endDay ? fmtUtcHm(endMs) : endDay,
      activity: String(a.activity_code ?? '').trim(),
      info: [a.base, a.top_].filter(Boolean).join(' – '),
      section: String(a.airspace_type ?? 'AUP').trim(),
    }

    // Attach to every UTC day touched by [startDay, endDay] (capped at 7 days for safety)
    const cur = new Date(`${startDay}T00:00:00Z`)
    const last = new Date(`${endDay}T00:00:00Z`)
    for (let k = 0; k < 7 && cur <= last; k++) {
      const day = cur.toISOString().slice(0, 10)
      let areas = byDate.get(day)
      if (!areas) { areas = {}; byDate.set(day, areas) }
      const list = (areas[desig] ??= [])
      list.push(row)
      cur.setUTCDate(cur.getUTCDate() + 1)
    }
  }

  const plans = [...byDate.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, areas]) => ({
      date,
      version: 1,
      created,
      areas,
    }))

  return {
    schema: ACTIVATION_SCHEMA,
    country: 'sk',
    source: {
      name: 'LPS SR AUP/UUP (LARA)',
      url: 'https://gis.lps.sk/vfrm/index.html',
      attribution: 'LPS SR AUP/UUP',
    },
    plans,
  }
}

export async function fetchSlovakiaActivation(fetchImpl: typeof fetch = fetch): Promise<Record<string, unknown>> {
  const headers = { 'User-Agent': BROWSER_UA, Accept: 'application/json' }
  const signal = AbortSignal.timeout(TIMEOUT_MS)
  const [resResp, stResp] = await Promise.all([
    fetchImpl(LPS_AUP_RES_URL, { headers, signal }),
    fetchImpl(LPS_AUP_STATUS_URL, { headers, signal }),
  ])
  if (!resResp.ok) throw new Error(`LPS SR AUP HTTP ${resResp.status}`)
  const resJson = await resResp.json()
  const stJson = stResp.ok ? await stResp.json().catch(() => null) : null
  return buildSlovakiaActivationFile(resJson, stJson)
}

export const getWeatherAdvisories = createSingleFlightCache(() => fetchNoaaAdvisories(), FRESH_MS)
export const getWeatherRadar = createSingleFlightCache(() => fetchRainViewerFrame(), FRESH_MS)
export const getSlovakiaActivation = createSingleFlightCache(() => fetchSlovakiaActivation(), ACTIVATION_FRESH_MS)
