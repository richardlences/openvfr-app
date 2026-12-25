/**
 * weatherAdvisories — SIGMET / AIRMET polygons (NOAA aviationweather.gov) and
 * live precipitation radar metadata (RainViewer), shared between web, native,
 * and the API proxy.
 *
 * All upstream fetches go through the API server (`/api/weather/advisories`
 * and `/api/weather/radar`) so client IPs are not sent to NOAA or RainViewer
 * and responses are cached once per 5 minutes for all users.
 */
import type { Feature, FeatureCollection, MultiPolygon, Polygon } from 'geojson'

export type AdvisoryType = 'SIGMET' | 'AIRMET'
export type AdvisoryHazard = 'TS' | 'ICE' | 'TURB' | 'MTW' | 'VA' | 'TC' | 'IFR' | 'OTHER'

export interface WeatherAdvisoryProps {
  id: string
  type: AdvisoryType
  hazard: AdvisoryHazard
  hazardLabel: string
  qualifier: string | null
  firId: string | null
  firName: string | null
  validFrom: string | null
  validTo: string | null
  baseFt: number | null
  topFt: number | null
  altitudeText: string
  movement: string | null
  change: string | null
  rawText: string
  label: string
  color: string
  fillColor: string
}

export type WeatherAdvisoryFeature = Feature<Polygon | MultiPolygon, WeatherAdvisoryProps>
export type WeatherAdvisoryCollection = FeatureCollection<Polygon | MultiPolygon, WeatherAdvisoryProps>

export const HAZARD_META: Record<AdvisoryHazard, { label: string; color: string; fill: string }> = {
  TS:    { label: 'Thunderstorms',    color: '#dc2626', fill: 'rgba(220, 38, 38, 0.16)' },
  ICE:   { label: 'Icing',            color: '#2563eb', fill: 'rgba(37, 99, 235, 0.15)' },
  TURB:  { label: 'Turbulence',       color: '#d97706', fill: 'rgba(217, 119, 6, 0.15)' },
  MTW:   { label: 'Mountain wave',    color: '#9333ea', fill: 'rgba(147, 51, 234, 0.14)' },
  VA:    { label: 'Volcanic ash',     color: '#475569', fill: 'rgba(71, 85, 105, 0.18)' },
  TC:    { label: 'Tropical cyclone', color: '#be123c', fill: 'rgba(190, 18, 60, 0.16)' },
  IFR:   { label: 'IFR / Mtn obsc.',  color: '#0d9488', fill: 'rgba(13, 148, 136, 0.14)' },
  OTHER: { label: 'Weather advisory', color: '#ea580c', fill: 'rgba(234, 88, 12, 0.14)' },
}

export function normalizeHazard(raw: unknown): AdvisoryHazard {
  const s = String(raw ?? '').trim().toUpperCase()
  if (/\bTS\b/.test(s) || s === 'CONVECTIVE' || s.includes('TSGR') || s.includes('THUNDER')) return 'TS'
  if (/\bICE\b/.test(s) || s.includes('ICING')) return 'ICE'
  if (s.includes('TURB')) return 'TURB'
  if (/\bMTW\b/.test(s) || s.includes('WAVE')) return 'MTW'
  if (/\bVA\b/.test(s) || s.includes('ASH')) return 'VA'
  if (/\bTC\b/.test(s) || s.includes('CYCLONE')) return 'TC'
  if (/\bIFR\b/.test(s) || s === 'MTN OBSCN' || s.includes('OBSC')) return 'IFR'
  return 'OTHER'
}

function parseIsoOrEpoch(v: unknown): string | null {
  if (typeof v === 'number' && Number.isFinite(v)) {
    const ms = v > 1e12 ? v : v * 1000
    return new Date(ms).toISOString()
  }
  if (typeof v === 'string' && v.trim()) {
    const ms = Date.parse(v.trim())
    if (Number.isFinite(ms)) return new Date(ms).toISOString()
  }
  return null
}

function parseFt(v: unknown): number | null {
  if (typeof v === 'number' && Number.isFinite(v) && v >= 0) return Math.round(v)
  if (typeof v === 'string' && /^\d+$/.test(v.trim())) return Number(v.trim())
  return null
}

export function formatAdvisoryAlt(baseFt: number | null, topFt: number | null): string {
  const fmt = (ft: number): string => {
    if (ft <= 0) return 'SFC'
    if (ft >= 10000 && ft % 500 === 0) return `FL${String(Math.round(ft / 100)).padStart(3, '0')}`
    return `${ft.toLocaleString('en-US')} ft`
  }
  if (baseFt == null && topFt == null) return ''
  if (baseFt != null && topFt != null) return `${fmt(baseFt)} – ${fmt(topFt)}`
  if (topFt != null) return `SFC – ${fmt(topFt)}`
  return `ABV ${fmt(baseFt!)}`
}

function isAreaGeometry(g: unknown): g is Polygon | MultiPolygon {
  if (!g || typeof g !== 'object') return false
  const t = (g as { type?: unknown }).type
  const c = (g as { coordinates?: unknown }).coordinates
  return (t === 'Polygon' || t === 'MultiPolygon') && Array.isArray(c) && c.length > 0
}

/**
 * Parse a NOAA aviationweather.gov ISIGMET or AIRSIGMET GeoJSON payload into
 * normalized WeatherAdvisoryFeature objects, dropping expired or malformed rows.
 */
export function parseWeatherAdvisories(
  raw: unknown,
  opts: { nowMs?: number; defaultType?: AdvisoryType } = {},
): WeatherAdvisoryCollection {
  const nowMs = opts.nowMs ?? Date.now()
  const defaultType = opts.defaultType ?? 'SIGMET'
  if (!raw || typeof raw !== 'object') return { type: 'FeatureCollection', features: [] }
  const feats = (raw as { features?: unknown }).features
  if (!Array.isArray(feats)) return { type: 'FeatureCollection', features: [] }

  const out: WeatherAdvisoryFeature[] = []
  const seen = new Set<string>()

  for (const f of feats) {
    if (!f || typeof f !== 'object') continue
    const geom = (f as { geometry?: unknown }).geometry
    if (!isAreaGeometry(geom)) continue
    const p = ((f as { properties?: unknown }).properties ?? {}) as Record<string, unknown>

    const validFrom = parseIsoOrEpoch(p['validTimeFrom'] ?? p['validFrom'])
    const validTo = parseIsoOrEpoch(p['validTimeTo'] ?? p['validTo'])
    if (validTo && Date.parse(validTo) < nowMs) continue

    const rawText = String(p['rawSigmet'] ?? p['rawAirSigmet'] ?? p['rawText'] ?? '').trim()
    const typeStr = String(p['airSigmetType'] ?? p['type'] ?? '').toUpperCase()
    const type: AdvisoryType = typeStr.includes('AIRMET') ? 'AIRMET' : typeStr.includes('SIGMET') ? 'SIGMET' : defaultType
    const hazard = normalizeHazard(p['hazard'])
    const meta = HAZARD_META[hazard]
    const qualifier = typeof p['qualifier'] === 'string' && p['qualifier'].trim() ? p['qualifier'].trim() : null
    const firId = typeof p['firId'] === 'string' && p['firId'].trim() ? p['firId'].trim() : null
    const firName = typeof p['firName'] === 'string' && p['firName'].trim() ? p['firName'].trim() : null
    const seriesId = String(p['seriesId'] ?? '').trim()
    const existingId = typeof p['id'] === 'string' && /^(?:SIGMET|AIRMET):/.test(p['id']) ? p['id'] : null
    const id = existingId ?? `${type}:${firId ?? p['icaoId'] ?? ''}:${seriesId || String(p['id'] ?? '').trim() || hazard}:${validFrom ?? ''}`
    if (seen.has(id)) continue
    seen.add(id)

    const baseFt = parseFt(p['baseFt'] ?? p['base'] ?? p['altitudeLow1'] ?? p['altitudeLow2'])
    const topFt = parseFt(p['topFt'] ?? p['top'] ?? p['altitudeHi1'] ?? p['altitudeHi2'])
    const altitudeText = formatAdvisoryAlt(baseFt, topFt)
    const dir = typeof p['dir'] === 'string' && p['dir'].trim() ? p['dir'].trim()
      : (typeof p['movementDir'] === 'number' ? `${p['movementDir']}°` : null)
    const spd = p['spd'] != null && String(p['spd']).trim() ? `${String(p['spd']).trim()} kt`
      : (typeof p['movementSpd'] === 'number' ? `${p['movementSpd']} kt` : null)
    const movement = typeof p['movement'] === 'string' && p['movement'].trim()
      ? p['movement'].trim()
      : (dir && spd ? `${dir} ${spd}` : (dir ?? spd))
    const changeRaw = p['change'] ?? p['chng']
    const change = typeof changeRaw === 'string' && changeRaw.trim() ? changeRaw.trim() : null

    const shortHead = `${type} ${hazard}`
    const label = altitudeText ? `${shortHead}\n${altitudeText}` : shortHead

    out.push({
      type: 'Feature',
      geometry: geom,
      properties: {
        id, type, hazard,
        hazardLabel: meta.label,
        qualifier, firId, firName,
        validFrom, validTo,
        baseFt, topFt, altitudeText,
        movement, change, rawText,
        label,
        color: meta.color,
        fillColor: meta.fill,
      },
    })
  }
  return { type: 'FeatureCollection', features: out }
}

/** Merge several normalized advisory collections, deduped by id. */
export function mergeWeatherAdvisories(collections: readonly WeatherAdvisoryCollection[]): WeatherAdvisoryCollection {
  const seen = new Set<string>()
  const features: WeatherAdvisoryFeature[] = []
  for (const fc of collections) {
    for (const f of fc.features) {
      if (seen.has(f.properties.id)) continue
      seen.add(f.properties.id)
      features.push(f)
    }
  }
  return { type: 'FeatureCollection', features }
}

// ── RainViewer precipitation radar ──────────────────────────────────────────

export interface WeatherRadarFrame {
  /** Frame timestamp (UTC Unix seconds). */
  time: number
  /** MapLibre XYZ raster tile URL template (`.../256/{z}/{x}/{y}/2/1_1.png`). */
  tileUrl: string
  /** Recommended max native tile zoom for RainViewer (overzoomed smoothly above). */
  maxzoom: number
}

const ALLOWED_RADAR_HOST = /^https:\/\/[a-z0-9-]+\.rainviewer\.com$/i
const SAFE_RADAR_PATH = /^\/v2\/radar\/[A-Za-z0-9_-]{4,80}$/

/** Parse RainViewer's `/public/weather-maps.json` into the latest verified precipitation radar frame. */
export function parseRainViewerMaps(raw: unknown): WeatherRadarFrame | null {
  if (!raw || typeof raw !== 'object') return null
  const o = raw as { host?: unknown; radar?: { past?: unknown } }
  const host = typeof o.host === 'string' ? o.host.replace(/\/+$/, '') : ''
  if (!ALLOWED_RADAR_HOST.test(host)) return null
  const past = Array.isArray(o.radar?.past) ? o.radar.past : []
  for (let i = past.length - 1; i >= 0; i--) {
    const item = past[i] as { time?: unknown; path?: unknown } | null
    if (!item || typeof item.time !== 'number' || typeof item.path !== 'string') continue
    if (!SAFE_RADAR_PATH.test(item.path)) continue
    return {
      time: Math.floor(item.time),
      // Color scheme 2 (Universal Blue / Aviation precipitation), smooth=1, snow=1
      tileUrl: `${host}${item.path}/256/{z}/{x}/{y}/2/1_1.png`,
      maxzoom: 7,
    }
  }
  return null
}

/** Fetch active SIGMET/AIRMET GeoJSON from the API server. */
export async function fetchWeatherAdvisories(baseUrl = '', signal?: AbortSignal): Promise<WeatherAdvisoryCollection> {
  const res = await fetch(`${baseUrl}/api/weather/advisories`, { credentials: 'include', signal })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return parseWeatherAdvisories(await res.json())
}

const SAFE_RADAR_TILE_URL = /^https:\/\/[a-z0-9-]+\.rainviewer\.com\/v2\/radar\/[A-Za-z0-9_-]{4,80}\/256\/\{z\}\/\{x\}\/\{y\}\/\d+\/[01]_[01]\.png$/i

/** Fetch the latest RainViewer radar frame metadata from the API server. */
export async function fetchWeatherRadar(baseUrl = '', signal?: AbortSignal): Promise<WeatherRadarFrame | null> {
  const res = await fetch(`${baseUrl}/api/weather/radar`, { credentials: 'include', signal })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const json = (await res.json()) as { time?: unknown; tileUrl?: unknown; maxzoom?: unknown } | null
  if (!json || typeof json.time !== 'number' || typeof json.tileUrl !== 'string') return null
  if (!SAFE_RADAR_TILE_URL.test(json.tileUrl)) return null
  return {
    time: json.time,
    tileUrl: json.tileUrl,
    maxzoom: typeof json.maxzoom === 'number' ? json.maxzoom : 7,
  }
}
