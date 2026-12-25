import { test } from 'node:test'
import assert from 'node:assert/strict'
import { parseDailyUsePlans, dailyUsePlanLines, plannedActiveDesignators } from '@open-vfr/shared/dailyUsePlan'
import { buildSlovakiaActivationFile, fetchNoaaAdvisories, fetchRainViewerFrame } from './weatherOverlays.js'

test('buildSlovakiaActivationFile converts LPS SR LARA reservations into openvfr.activation/1', () => {
  const now = Date.parse('2026-12-25T10:00:00Z')
  const reservations = {
    features: [
      {
        attributes: {
          airspace: 'LZTRA 3',
          startdate: Date.parse('2026-12-25T08:00:00Z'),
          enddate: Date.parse('2026-12-25T12:00:00Z'),
          base: '1000FT AGL',
          top_: 'FL125',
          status: 'ACTIVE',
          activity_code: 'MIL',
          label2: 'LZTRA3 SLIAC',
          airspace_type: 'TRA',
        },
      },
      {
        attributes: {
          airspace: 'LZR24',
          startdate: Date.parse('2026-12-25T07:00:00Z'),
          enddate: Date.parse('2026-12-25T14:00:00Z'),
          base: 'GND',
          top_: '5000FT AMSL',
          status: 'CANCELLED',
          activity_code: 'MIL',
          label2: 'LZR24 MALACKY',
          airspace_type: 'R',
        },
      },
    ],
  }
  const status = {
    features: [{ attributes: { latestupdate: Date.parse('2026-12-25T06:30:00Z') } }],
  }

  const doc = buildSlovakiaActivationFile(reservations, status, now)
  const plans = parseDailyUsePlans(doc)
  assert.equal(plans.length, 1)
  assert.equal(plans[0]!.country, 'sk')
  assert.equal(plans[0]!.created, '2026-12-25T06:30:00Z')

  // Active LZTRA3 is listed and marked active; CANCELLED LZR24 is excluded
  const active = plannedActiveDesignators(plans, now)
  assert.deepEqual([...active], ['LZTRA3'])

  const lines = dailyUsePlanLines('LZTRA3 SLIAC', plans, now)
  assert.ok(lines && lines.includes('08:00Z–12:00Z'))
  assert.ok(lines.includes('Source: LPS SR AUP/UUP.'))

  const cancelledLines = dailyUsePlanLines('LZR24 MALACKY', plans, now)
  assert.ok(cancelledLines && cancelledLines.includes('not listed'))
})

test('fetchNoaaAdvisories merges ISIGMET and AIRMET responses and tolerates 204', async () => {
  const poly = {
    type: 'Polygon',
    coordinates: [[[17, 48], [18, 48], [18, 49], [17, 49], [17, 48]]],
  }
  const futureIso = new Date(Date.now() + 3600_000).toISOString()
  const mockFetch = (async (url: string | URL) => {
    const u = String(url)
    if (u.includes('isigmet')) {
      return new Response(JSON.stringify({
        type: 'FeatureCollection',
        features: [{
          type: 'Feature',
          geometry: poly,
          properties: { firId: 'LZBB', seriesId: '1', hazard: 'TS', validTimeTo: futureIso, base: 0, top: 30000 },
        }],
      }), { status: 200 })
    }
    return new Response(null, { status: 204 })
  }) as unknown as typeof fetch

  const fc = await fetchNoaaAdvisories(mockFetch)
  assert.equal(fc.features.length, 1)
  assert.equal(fc.features[0]!.properties.hazard, 'TS')
})

test('fetchRainViewerFrame validates upstream host and returns tileUrl', async () => {
  const mockFetch = (async () => new Response(JSON.stringify({
    host: 'https://tilecache.rainviewer.com',
    radar: { past: [{ time: 1700001200, path: '/v2/radar/abc12345' }] },
  }), { status: 200 })) as unknown as typeof fetch

  const frame = await fetchRainViewerFrame(mockFetch)
  assert.equal(frame.time, 1700001200)
  assert.match(frame.tileUrl, /^https:\/\/tilecache\.rainviewer\.com\/v2\/radar\/abc12345\//)
})
