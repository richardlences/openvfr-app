/**
 * weatherOverlays — cached server-side proxies for:
 *  - NOAA aviationweather.gov international SIGMETs & AIRMETs (`GET /api/weather/advisories`)
 *  - RainViewer live precipitation radar frame metadata (`GET /api/weather/radar`)
 *  - Live national AUP/UUP airspace activation (`GET /api/activation/:country`):
 *      - Slovakia (`sk`): LPS SR LARA ArcGIS FeatureServer
 *      - Czechia  (`cz`): ANS CR AUP (`aup.ans.cz`)
 *      - Hungary  (`hu`): HungaroControl AUP (`ais-en.hungarocontrol.hu/airspace-use-plan`)
 *
 * All keep a short in-memory cache (5–10 min) and deduplicate concurrent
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
const CZ_AUP_INDEX_URL = 'https://aup.ans.cz/'
const HU_AUP_URL = 'https://ais-en.hungarocontrol.hu/airspace-use-plan'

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

// ── ANS CR Czechia live AUP/UUP -> openvfr.activation/1 ─────────────────────

function stripHtmlText(fragment: string): string {
  return fragment
    .replace(/<[^>]+>/g, ' ')
    .replace(/&nbsp;/gi, ' ')
    .replace(/&amp;/gi, '&')
    .replace(/&lt;/gi, '<')
    .replace(/&gt;/gi, '>')
    .replace(/&quot;/gi, '"')
    .replace(/&#(\d+);/g, (_m, n) => String.fromCharCode(Number(n)))
    .replace(/\s+/g, ' ')
    .trim()
}

function normalizeCzechDesignator(raw: string): string {
  const s = raw.trim().toUpperCase().replace(/[\s-]+/g, '')
  if (/^(?:TRA|TSA|[RDP])\d+[A-Z]?$/.test(s)) return `LK${s}`
  return s
}

function parseDmyDate(d: string, m: string, y: string): string {
  return `${y.padStart(4, '0')}-${m.padStart(2, '0')}-${d.padStart(2, '0')}`
}

function nextUtcDay(ymd: string): string {
  const dt = new Date(`${ymd}T00:00:00Z`)
  dt.setUTCDate(dt.getUTCDate() + 1)
  return dt.toISOString().slice(0, 10)
}

function timeToIso(dayYmd: string, hm: string): string {
  if (hm === '24:00') return `${dayYmd}T23:59:59Z`
  return `${dayYmd}T${hm}:00Z`
}

/**
 * Convert one or more ANS CR `ANG_DDMMYYYY.htm` AUP HTML documents into
 * OpenVFR's `openvfr.activation/1` format. Exported for tests.
 */
export function buildCzechiaActivationFile(
  aupHtmlDocs: readonly string[],
  nowMs: number = Date.now(),
): Record<string, unknown> {
  const todayUtc = new Date(nowMs).toISOString().slice(0, 10)
  const byDate = new Map<string, { created: string; areas: Record<string, unknown[]> }>()
  const defaultCreated = new Date(nowMs).toISOString().replace(/\.\d{3}Z$/, 'Z')
  byDate.set(todayUtc, { created: defaultCreated, areas: {} })

  for (const html of aupHtmlDocs) {
    const validMatch = /from\s+(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})\s+(\d{2}:\d{2})\s+until\s+(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})\s+(\d{2}:\d{2})/i.exec(html)
    if (!validMatch) continue
    const startDate = parseDmyDate(validMatch[1]!, validMatch[2]!, validMatch[3]!)
    const endDate = parseDmyDate(validMatch[5]!, validMatch[6]!, validMatch[7]!)

    const txMatch = /Date\s+and\s+Time\s+of\s+Transmission:\s*(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})\s+(\d{2}:\d{2}:\d{2})/i.exec(html)
    const created = txMatch
      ? `${parseDmyDate(txMatch[1]!, txMatch[2]!, txMatch[3]!)}T${txMatch[4]!}Z`
      : defaultCreated

    if (!byDate.has(startDate)) byDate.set(startDate, { created, areas: {} })
    else byDate.get(startDate)!.created = created

    // Extract Section C (AMC Manageable Areas) up to Section D
    const cStart = html.search(/C\/\s*AMC\s+Manageable\s+Areas/i)
    if (cStart === -1) continue
    const dStart = html.indexOf('D/', cStart + 5)
    const secC = dStart === -1 ? html.slice(cStart) : html.slice(cStart, dStart)

    const trRe = /<tr[^>]*>([\s\S]*?)<\/tr>/gi
    let trMatch: RegExpExecArray | null
    while ((trMatch = trRe.exec(secC)) !== null) {
      const cells: string[] = []
      const tdRe = /<td[^>]*>([\s\S]*?)<\/td>/gi
      let tdMatch: RegExpExecArray | null
      while ((tdMatch = tdRe.exec(trMatch[1]!)) !== null) {
        cells.push(stripHtmlText(tdMatch[1]!))
      }
      if (cells.length < 6) continue
      // Row format: Nr. | Area | Lower limit | Upper limit | From | Until | Resp.unit | Add.info
      if (!/^\d+\.?$/.test(cells[0]!)) continue
      const areaRaw = cells[1]!
      const lower = cells[2]!
      const upper = cells[3]!
      const fromHm = cells[4]!
      const untilHm = cells[5]!
      const respUnit = cells[6] ?? ''
      const addInfo = cells[7] ?? ''
      if (!areaRaw || !/^\d{2}:\d{2}$/.test(fromHm) || !/^\d{2}:\d{2}$/.test(untilHm)) continue

      const desig = normalizeCzechDesignator(areaRaw)
      // AUP validity runs 06:00Z on startDate through 06:00Z on endDate: times < 06:00 belong to endDate
      const sDay = fromHm < '06:00' ? endDate : startDate
      const eDay = untilHm < '06:00' || (untilHm < fromHm && untilHm !== '00:00') ? endDate : sDay
      const startIso = timeToIso(sDay, fromHm)
      const endIso = timeToIso(eDay, untilHm)
      const info = [lower, upper].filter(Boolean).join(' – ')
      const activity = [addInfo, respUnit].filter(Boolean).join(' ')

      const row = {
        desig,
        name: desig,
        upper,
        start: startIso,
        end: endIso,
        start_raw: sDay === eDay ? fromHm : sDay,
        end_raw: sDay === eDay ? untilHm : eDay,
        activity,
        info,
        section: 'AMC',
      }

      for (const day of new Set([sDay, eDay])) {
        let bucket = byDate.get(day)
        if (!bucket) { bucket = { created, areas: {} }; byDate.set(day, bucket) }
        const list = (bucket.areas[desig] ??= [])
        if (!list.some((x) => (x as { start?: string; end?: string; upper?: string }).start === startIso && (x as { end?: string }).end === endIso && (x as { upper?: string }).upper === upper)) {
          list.push(row)
        }
      }
    }
  }

  const plans = [...byDate.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, { created, areas }]) => ({ date, version: 1, created, areas }))

  return {
    schema: ACTIVATION_SCHEMA,
    country: 'cz',
    source: {
      name: 'ANS CR AUP/UUP',
      url: CZ_AUP_INDEX_URL,
      attribution: 'ANS CR AUP/UUP',
    },
    plans,
  }
}

export async function fetchCzechiaActivation(fetchImpl: typeof fetch = fetch): Promise<Record<string, unknown>> {
  const headers = { 'User-Agent': BROWSER_UA, Accept: 'text/html,*/*' }
  const signal = AbortSignal.timeout(TIMEOUT_MS)
  const idxRes = await fetchImpl(CZ_AUP_INDEX_URL, { headers, signal })
  if (!idxRes.ok) throw new Error(`ANS CR AUP index HTTP ${idxRes.status}`)
  const idxHtml = await idxRes.text()
  const relLinks = [...new Set([...idxHtml.matchAll(/href=["'](data\/ANG_\d{8}\.htm)["']/gi)].map((m) => m[1]!))].slice(0, 2)
  if (relLinks.length === 0) throw new Error('ANS CR AUP index contained no ANG_*.htm links')

  const docs = await Promise.all(
    relLinks.map(async (rel) => {
      const r = await fetchImpl(new URL(rel, CZ_AUP_INDEX_URL).toString(), { headers, signal: AbortSignal.timeout(TIMEOUT_MS) })
      if (!r.ok) return ''
      return r.text()
    }),
  )
  const validDocs = docs.filter(Boolean)
  if (validDocs.length === 0) throw new Error('ANS CR AUP detail fetch failed')
  return buildCzechiaActivationFile(validDocs)
}

// ── HungaroControl Hungary live AUP/UUP -> openvfr.activation/1 ─────────────

function normalizeHungaryDesignator(raw: string): string | null {
  const clean = raw.trim().toUpperCase()
  const m = /^(LH-?(?:[RDP]|T[RS]A)\s?\d{1,4}[A-Z]?)\b/.exec(clean)
  if (m) return m[1]!.replace(/[\s-]+/g, '')
  return null
}

/**
 * Convert the HungaroControl `/airspace-use-plan` HTML page (which embeds all
 * currently published UTC days as tab panels) into OpenVFR's
 * `openvfr.activation/1` format. Exported for tests.
 */
export function buildHungaryActivationFile(
  pageHtml: string,
  nowMs: number = Date.now(),
): Record<string, unknown> {
  const created = new Date(nowMs).toISOString().replace(/\.\d{3}Z$/, 'Z')
  const todayUtc = new Date(nowMs).toISOString().slice(0, 10)
  const byDate = new Map<string, Record<string, unknown[]>>()
  byDate.set(todayUtc, {})

  // Each published day panel has an iframe `/map?date=YYYY-MM-DD` immediately followed by its tables.
  // The page renders desktop + mobile markup for the same date, so we only parse the first occurrence per date.
  const markers = [...pageHtml.matchAll(/\/map\?date=(\d{4}-\d{2}-\d{2})/g)]
  const seenDates = new Set<string>()

  for (let i = 0; i < markers.length; i++) {
    const day = markers[i]![1]!
    if (seenDates.has(day)) continue
    seenDates.add(day)
    const startIdx = markers[i]!.index ?? 0
    const endIdx = i + 1 < markers.length ? (markers[i + 1]!.index ?? pageHtml.length) : pageHtml.length
    const chunk = pageHtml.slice(startIdx, endIdx)

    let areas = byDate.get(day)
    if (!areas) { areas = {}; byDate.set(day, areas) }

    const trRe = /<tr[^>]*>([\s\S]*?)<\/tr>/gi
    let trMatch: RegExpExecArray | null
    while ((trMatch = trRe.exec(chunk)) !== null) {
      const cells: string[] = []
      const cellRe = /<t[hd][^>]*>([\s\S]*?)<\/t[hd]>/gi
      let cellMatch: RegExpExecArray | null
      while ((cellMatch = cellRe.exec(trMatch[1]!)) !== null) {
        cells.push(stripHtmlText(cellMatch[1]!))
      }
      if (cells.length !== 4 && cells.length !== 6) continue

      let rawDesig = ''
      let name = ''
      let lower = ''
      let upper = ''
      let fromHm = ''
      let untilHm = ''
      let section = 'AUP'

      if (cells.length === 6) {
        // TRA table: Designator | Name | Lower | Upper | Start | End
        ;[rawDesig, name, lower, upper, fromHm, untilHm] = cells as [string, string, string, string, string, string]
        section = 'TRA'
      } else {
        // DA table: Designator + Name | Limit | Start | End
        ;[rawDesig, upper, fromHm, untilHm] = cells as [string, string, string, string]
        name = rawDesig
        section = 'DA'
      }

      if (!/^\d{2}:\d{2}$/.test(fromHm) || !/^\d{2}:\d{2}$/.test(untilHm)) continue
      const desig = normalizeHungaryDesignator(rawDesig)
      if (!desig) continue

      const startIso = timeToIso(day, fromHm)
      const endDay = untilHm < fromHm && untilHm !== '00:00' ? nextUtcDay(day) : day
      const endIso = timeToIso(endDay, untilHm)
      const info = [lower, upper].filter(Boolean).join(' – ')

      const row = {
        desig,
        name: name || desig,
        upper,
        start: startIso,
        end: endIso,
        start_raw: fromHm,
        end_raw: untilHm,
        activity: '',
        info,
        section,
      }

      const list = (areas[desig] ??= [])
      if (!list.some((x) => (x as { start?: string; end?: string; upper?: string }).start === startIso && (x as { end?: string }).end === endIso && (x as { upper?: string }).upper === upper)) {
        list.push(row)
      }
    }
  }

  const plans = [...byDate.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, areas]) => ({ date, version: 1, created, areas }))

  return {
    schema: ACTIVATION_SCHEMA,
    country: 'hu',
    source: {
      name: 'HungaroControl AUP/UUP',
      url: HU_AUP_URL,
      attribution: 'HungaroControl AUP/UUP',
    },
    plans,
  }
}

export async function fetchHungaryActivation(fetchImpl: typeof fetch = fetch): Promise<Record<string, unknown>> {
  const headers = { 'User-Agent': BROWSER_UA, Accept: 'text/html,*/*' }
  const res = await fetchImpl(HU_AUP_URL, { headers, signal: AbortSignal.timeout(TIMEOUT_MS) })
  if (!res.ok) throw new Error(`HungaroControl AUP HTTP ${res.status}`)
  return buildHungaryActivationFile(await res.text())
}

export const getWeatherAdvisories = createSingleFlightCache(() => fetchNoaaAdvisories(), FRESH_MS)
export const getWeatherRadar = createSingleFlightCache(() => fetchRainViewerFrame(), FRESH_MS)
export const getSlovakiaActivation = createSingleFlightCache(() => fetchSlovakiaActivation(), ACTIVATION_FRESH_MS)
export const getCzechiaActivation = createSingleFlightCache(() => fetchCzechiaActivation(), ACTIVATION_FRESH_MS)
export const getHungaryActivation = createSingleFlightCache(() => fetchHungaryActivation(), ACTIVATION_FRESH_MS)
