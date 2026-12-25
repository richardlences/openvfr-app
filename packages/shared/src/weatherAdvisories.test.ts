import { describe, it, expect } from 'vitest'
import {
  formatAdvisoryAlt,
  mergeWeatherAdvisories,
  normalizeHazard,
  parseRainViewerMaps,
  parseWeatherAdvisories,
} from './weatherAdvisories'

const POLY = {
  type: 'Polygon' as const,
  coordinates: [[[17.0, 48.0], [18.5, 48.0], [18.5, 49.0], [17.0, 49.0], [17.0, 48.0]]],
}

describe('weatherAdvisories', () => {
  it('normalizes NOAA hazard codes', () => {
    expect(normalizeHazard('TS')).toBe('TS')
    expect(normalizeHazard('CONVECTIVE')).toBe('TS')
    expect(normalizeHazard('SEV ICE')).toBe('ICE')
    expect(normalizeHazard('MOD TURB')).toBe('TURB')
    expect(normalizeHazard('MTW')).toBe('MTW')
    expect(normalizeHazard('VA')).toBe('VA')
    expect(normalizeHazard('MTN OBSCN')).toBe('IFR')
    expect(normalizeHazard('UNKNOWN')).toBe('OTHER')
  })

  it('formats altitude bands with FL at/above 10,000 ft on 500 ft steps', () => {
    expect(formatAdvisoryAlt(0, 12000)).toBe('SFC – FL120')
    expect(formatAdvisoryAlt(4500, 18000)).toBe('4,500 ft – FL180')
    expect(formatAdvisoryAlt(null, 8500)).toBe('SFC – 8,500 ft')
    expect(formatAdvisoryAlt(10000, null)).toBe('ABV FL100')
    expect(formatAdvisoryAlt(null, null)).toBe('')
  })

  it('parses NOAA ISIGMET GeoJSON, drops expired/malformed features, and is idempotent on re-parse', () => {
    const now = Date.parse('2026-12-25T12:00:00Z')
    const raw = {
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          geometry: POLY,
          properties: {
            firId: 'LZBB',
            firName: 'BRATISLAVA FIR',
            seriesId: '3',
            hazard: 'ICE',
            qualifier: 'SEV',
            validTimeFrom: Math.floor(Date.parse('2026-12-25T10:00:00Z') / 1000),
            validTimeTo: Math.floor(Date.parse('2026-12-25T15:00:00Z') / 1000),
            base: 5000,
            top: 14000,
            dir: 'NE',
            spd: '20',
            chng: 'INTSF',
            rawSigmet: 'LZBB SIGMET 3 VALID 251000/251500 LZIB- SEV ICE FCST',
          },
        },
        {
          // Expired: must be dropped
          type: 'Feature',
          geometry: POLY,
          properties: {
            firId: 'LZBB',
            seriesId: '2',
            hazard: 'TS',
            validTimeFrom: Math.floor(Date.parse('2026-12-25T06:00:00Z') / 1000),
            validTimeTo: Math.floor(Date.parse('2026-12-25T11:00:00Z') / 1000),
          },
        },
        {
          // Point geometry: must be ignored
          type: 'Feature',
          geometry: { type: 'Point', coordinates: [17.2, 48.1] },
          properties: { firId: 'LZBB', hazard: 'TS' },
        },
      ],
    }

    const parsed = parseWeatherAdvisories(raw, { nowMs: now, defaultType: 'SIGMET' })
    expect(parsed.features).toHaveLength(1)
    const p = parsed.features[0]!.properties
    expect(p.type).toBe('SIGMET')
    expect(p.hazard).toBe('ICE')
    expect(p.baseFt).toBe(5000)
    expect(p.topFt).toBe(14000)
    expect(p.altitudeText).toBe('5,000 ft – FL140')
    expect(p.movement).toBe('NE 20 kt')
    expect(p.change).toBe('INTSF')
    expect(p.rawText).toContain('SEV ICE FCST')

    // Re-parsing normalized API response preserves every field identically
    const reparsed = parseWeatherAdvisories(parsed, { nowMs: now })
    expect(reparsed).toEqual(parsed)
  })

  it('merges collections and deduplicates by id', () => {
    const now = Date.parse('2026-12-25T12:00:00Z')
    const a = parseWeatherAdvisories({
      type: 'FeatureCollection',
      features: [{
        type: 'Feature',
        geometry: POLY,
        properties: { firId: 'LZBB', seriesId: '1', hazard: 'TURB', validTimeTo: '2026-12-25T16:00:00Z' },
      }],
    }, { nowMs: now })
    const merged = mergeWeatherAdvisories([a, a])
    expect(merged.features).toHaveLength(1)
  })

  it('parses latest valid RainViewer frame and rejects non-RainViewer hosts or unsafe paths', () => {
    const ok = parseRainViewerMaps({
      host: 'https://tilecache.rainviewer.com',
      radar: {
        past: [
          { time: 1700000000, path: '/v2/radar/old_frame' },
          { time: 1700000600, path: '/v2/radar/latest_frame_123' },
        ],
      },
    })
    expect(ok).toEqual({
      time: 1700000600,
      tileUrl: 'https://tilecache.rainviewer.com/v2/radar/latest_frame_123/256/{z}/{x}/{y}/2/1_1.png',
      maxzoom: 7,
    })

    expect(parseRainViewerMaps({
      host: 'https://evil.example.com',
      radar: { past: [{ time: 1700000600, path: '/v2/radar/abc123' }] },
    })).toBeNull()

    expect(parseRainViewerMaps({
      host: 'https://tilecache.rainviewer.com',
      radar: { past: [{ time: 1700000600, path: '/v2/radar/../../etc/passwd' }] },
    })).toBeNull()
  })
})
