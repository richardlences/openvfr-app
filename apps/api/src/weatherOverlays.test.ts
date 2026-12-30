import { test } from 'node:test'
import assert from 'node:assert/strict'
import { parseDailyUsePlans, dailyUsePlanLines, plannedActiveDesignators } from '@open-vfr/shared/dailyUsePlan'
import {
  buildSlovakiaActivationFile, buildCzechiaActivationFile, buildHungaryActivationFile,
  fetchNoaaAdvisories, fetchRainViewerFrame,
} from './weatherOverlays.js'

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

test('buildCzechiaActivationFile parses ANS CR ANG HTML into openvfr.activation/1', () => {
  const now = Date.parse('2026-12-30T10:30:00Z')
  const sampleHtml = `
    <TR><TD class="title1">AIRSPACE USE PLAN of the Czech Republic </TD></TR>
    <TR><TD class="title1">from 30. 12. 2026 06:00 until 31. 12. 2026 06:00 </TD></TR>
    <TR><TD class="title2">Date and Time of Transmission: 29. 12. 2026 11:32:12</TD></TR>
    <TR><TH class="titlex">C/ AMC Manageable Areas (AMA):</TH></TR>
    <TR><TD><TABLE>
      <TR><TD>1.</TD><TD>TRA36</TD><TD>F125</TD><TD>F155</TD><TD>09:45</TD><TD>11:45</TD><TD>LKPD</TD><TD>OAT</TD></TR>
      <TR><TD>2.</TD><TD>TSA42</TD><TD>F095</TD><TD>F225</TD><TD>08:00</TD><TD>14:55</TD><TD>LKMI</TD><TD>OAT</TD></TR>
      <TR><TD>3.</TD><TD>TRA71</TD><TD>GND</TD><TD>1000FT/AGL</TD><TD>01:00</TD><TD>03:00</TD><TD>LKPD</TD><TD>OAT</TD></TR>
    </TABLE></TD></TR>
    <TR><TD>D/ NONAMC Manageable areas (NAM) : N I L</TD></TR>
  `
  const doc = buildCzechiaActivationFile([sampleHtml], now)
  const plans = parseDailyUsePlans(doc)
  assert.ok(plans.length >= 2)
  const day1 = plans.find((p) => p.date === '2026-12-30')!
  const day2 = plans.find((p) => p.date === '2026-12-31')!
  assert.equal(day1.country, 'cz')
  assert.equal(day1.created, '2026-12-29T11:32:12Z')
  // TRA36 & TSA42 normalized with LK prefix and active at 10:30Z on 2026-12-30
  assert.deepEqual([...plannedActiveDesignators(plans, now)].sort(), ['LKTRA36', 'LKTSA42'])
  // Early-morning 01:00-03:00 window falls on the endDate (2026-12-31)
  assert.ok(day2.areas['LKTRA71']?.length === 1)
  assert.equal(day2.areas['LKTRA71']![0]!.start, '2026-12-31T01:00:00Z')
  const lines = dailyUsePlanLines('LKTRA36', plans, now)
  assert.ok(lines && lines.includes('09:45Z–11:45Z'))
  assert.ok(lines.includes('Source: ANS CR AUP/UUP.'))
})

test('buildHungaryActivationFile parses HungaroControl AUP HTML and deduplicates responsive tables', () => {
  const now = Date.parse('2026-12-30T10:30:00Z')
  const dayBlock = `
    <iframe src="/map?date=2026-12-30"></iframe>
    <table>
      <tr><th>Airspace designator</th><th>Airspace name</th><th>Lower limit</th><th>Upper limit</th><th>Start</th><th>End</th></tr>
      <tr><th>LHTRA11A</th><td>PAPA ALPHA</td><td>3500 feet</td><td>FL 125</td><td>08:00</td><td>14:00</td></tr>
      <tr><th>LHKE MCTR</th><td></td><td>GND</td><td>4000 feet</td><td>00:00</td><td>23:59</td></tr>
    </table>
    <table>
      <tr><th>Airspace designator</th><th>Limit</th><th>Start</th><th>End</th></tr>
      <tr><th>LH-D52 KŐSZEG</th><td>2300 feet</td><td>08:00</td><td>16:00</td></tr>
    </table>
  `
  // Simulate desktop + mobile duplicate blocks on the same page
  const doc = buildHungaryActivationFile(dayBlock + dayBlock, now)
  const plans = parseDailyUsePlans(doc)
  assert.equal(plans.length, 1)
  assert.equal(plans[0]!.country, 'hu')
  assert.deepEqual([...plannedActiveDesignators(plans, now)].sort(), ['LHD52', 'LHTRA11A'])
  assert.equal(plans[0]!.areas['LHD52']!.length, 1)
  const lines = dailyUsePlanLines('LHD52 / KŐSZEG', plans, now)
  assert.ok(lines && lines.includes('08:00Z–16:00Z'))
  assert.ok(lines.includes('Source: HungaroControl AUP/UUP.'))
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
