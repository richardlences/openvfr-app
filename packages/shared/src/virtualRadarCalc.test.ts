import { describe, it, expect } from 'vitest'

import { plannedAltitudeLine, buildVirtualRadarProfile, DEFAULT_PERF_MODEL, distanceAlongRouteNm, routeLengthNm } from './virtualRadarCalc'
import { pointTableOf } from './pointTable'
describe('plannedAltitudeLine on a short route', () => {
  const prof = [
    { distNm: 0, altFt: 1700 }, { distNm: 2.7, altFt: 1700 },
    { distNm: 2.7, altFt: 2000 }, { distNm: 5.43, altFt: 2000 },
    { distNm: 5.43, altFt: 3500 }, { distNm: 7.96, altFt: 3500 },
  ]
  it('keeps the climbs of earlier legs when the final descent does not fit', () => {
    const line = plannedAltitudeLine(prof, 7.96, DEFAULT_PERF_MODEL, 88, 245)
    // Not a straight line from departure to arrival: the early legs climb.
    expect(line.length).toBeGreaterThan(3)
    expect(Math.max(...line.map((p) => p.altFt))).toBeGreaterThan(1500)
    expect(line[0]).toEqual({ distNm: 0, altFt: 88 })
    expect(line[line.length - 1]).toEqual({ distNm: 7.96, altFt: 245 })
  })
  it('is unchanged when the descent fits', () => {
    const long = [{ distNm: 0, altFt: 3500 }, { distNm: 54, altFt: 3500 }]
    const line = plannedAltitudeLine(long, 54, DEFAULT_PERF_MODEL, 20, 20)
    expect(line.some((p) => p.altFt === 3500 && p.distNm > 10 && p.distNm < 45)).toBe(true)
    expect(line[line.length - 1].altFt).toBe(20)
  })
})

describe('the route profile and gliding sectors', () => {
  const square = (name: string, cls: string, type: string) => ({
    type: 'Feature' as const, geometry: { type: 'Polygon' as const, coordinates: [[[13.4, 55.4], [13.6, 55.4], [13.6, 55.6], [13.4, 55.6], [13.4, 55.4]]] },
    properties: { name, class: cls, type, lower: 'SFC', upper: 'FL060', lower_ft: 0, upper_ft: 6000 },
  })
  const run = (...features: ReturnType<typeof square>[]) => buildVirtualRadarProfile(
    [{ name: 'A', lat: 55.5, lng: 13.3 }, { name: 'B', lat: 55.5, lng: 13.7 }] as never, [],
    { type: 'FeatureCollection', features } as never, { type: 'FeatureCollection', features: [] } as never,
  ).airspaceBands.map(b => b.name)

  it('draws a glider site and a model area, but not a federation\'s gliding sector (a band per sector would swamp the chart)', () => {
    expect(run(square('SITE', 'GLDR', 'GLDR'), square('MODEL', 'MODEL', 'MODEL'), square('SECTOR', 'GLDR', 'GLIDING')).sort()).toEqual(['MODEL', 'SITE'])
    expect(run(square('SECTOR', 'GLDR', 'GLIDING'))).toEqual([])
    expect(run(square('LNG', 'MODEL', 'DRONE'))).toEqual([])   // a rule for drones only
  })
})

describe('distanceAlongRouteNm on a route that runs over its own track', () => {
  const A = { lat: 59.0, lng: 18.0 }, B = { lat: 59.0, lng: 19.0 }
  const outAndBack = [A, B, A]
  const mid = { lat: 59.0, lng: 18.5 }

  it('route length is the whole there-and-back distance', () => {
    const one = routeLengthNm([A, B])
    expect(routeLengthNm(outAndBack)).toBeCloseTo(2 * one, 1)
  })

  it('the end of an out-and-back is at the full length, not 0', () => {
    expect(distanceAlongRouteNm(outAndBack, A)).toBeCloseTo(0, 1)  // the start itself: either end is the same place
    expect(distanceAlongRouteNm(outAndBack, A, routeLengthNm(outAndBack))).toBeCloseTo(routeLengthNm(outAndBack), 1)
  })

  it('on the way back the hint keeps the marker on the return leg', () => {
    const total = routeLengthNm(outAndBack)
    expect(distanceAlongRouteNm(outAndBack, mid, 0.1 * total)).toBeCloseTo(total * 0.25, 0)
    expect(distanceAlongRouteNm(outAndBack, mid, 0.8 * total)).toBeCloseTo(total * 0.75, 0)
  })

  it('a plain route is unchanged', () => {
    const one = routeLengthNm([A, B])
    expect(distanceAlongRouteNm([A, B], mid)).toBeCloseTo(one / 2, 1)
  })
})

describe('obstacle/landmark corridor markers (corridor candidates + plain-math projection)', () => {
  // East-west route at lat 55.5, ~0.4° lng ≈ 13.7 NM per leg segment at this latitude.
  const route = [
    { name: 'A', lat: 55.5, lng: 13.3 },
    { name: 'B', lat: 55.5, lng: 13.7 },
    { name: 'C', lat: 55.9, lng: 13.7 },
  ] as never
  const pt = (lng: number, lat: number, properties: Record<string, unknown>) => ({
    type: 'Feature' as const, geometry: { type: 'Point' as const, coordinates: [lng, lat] }, properties,
  })
  const obstacles = { type: 'FeatureCollection', features: [
    pt(13.5, 55.5, { kind: 'mast', name: 'ONLEG1', elevation_ft: 1000, height_m: 100 }),          // on leg 1, halfway
    pt(13.7, 55.7, { kind: 'mast', name: 'ONLEG2', elevation_ft: 1000, height_m: 100 }),          // on leg 2, halfway
    pt(13.5, 55.62, { kind: 'mast', name: 'NEAR1', elevation_ft: 1000, height_m: 100 }),          // ~7 NM north of leg 1: outside a 5 NM corridor at default widths, inside at 10
    pt(20.0, 58.0, { kind: 'mast', name: 'FARAWAY', elevation_ft: 1000, height_m: 100 }),         // elsewhere in the dataset
  ] } as never
  const landmarks = { type: 'FeatureCollection', features: [
    pt(13.45, 55.51, { kind: 'peak', name: 'LMK1', height_m: 50 }),
  ] } as never
  const empty = { type: 'FeatureCollection', features: [] } as never

  it('finds markers on each leg of a bent route and projects their along-route distance', () => {
    const prof = buildVirtualRadarProfile(route, [], empty, obstacles, landmarks, Infinity, 3500, { obstacleNm: 5, landmarkNm: 5 })
    expect(prof.obstacles.map(o => o.name).sort()).toEqual(['ONLEG1', 'ONLEG2'])
    const leg1Nm = routeLengthNm([{ lat: 55.5, lng: 13.3 }, { lat: 55.5, lng: 13.7 }])
    const leg2Nm = routeLengthNm([{ lat: 55.5, lng: 13.7 }, { lat: 55.9, lng: 13.7 }])
    const on1 = prof.obstacles.find(o => o.name === 'ONLEG1')!
    const on2 = prof.obstacles.find(o => o.name === 'ONLEG2')!
    expect(on1.distNm).toBeCloseTo(leg1Nm / 2, 0)
    expect(on1.lateralNm).toBeCloseTo(0, 0)
    expect(on2.distNm).toBeCloseTo(leg1Nm + leg2Nm / 2, 0)
    expect(prof.landmarks.map(l => l.name)).toEqual(['LMK1'])
  })

  it('widens with the corridor width and stays correct on a second call with the same dataset object', () => {
    const wide = buildVirtualRadarProfile(route, [], empty, obstacles, undefined, Infinity, 3500, { obstacleNm: 10 })
    expect(wide.obstacles.map(o => o.name)).toContain('NEAR1')
    const narrowAgain = buildVirtualRadarProfile(route, [], empty, obstacles, undefined, Infinity, 3500, { obstacleNm: 5 })
    expect(narrowAgain.obstacles.map(o => o.name)).not.toContain('NEAR1')
  })

  it('gives the same markers from point tables (native) as from the collections (web)', () => {
    const fromTables = buildVirtualRadarProfile(route, [], empty, pointTableOf(obstacles as never), pointTableOf(landmarks as never), Infinity, 3500, { obstacleNm: 5, landmarkNm: 5 })
    const fromCollections = buildVirtualRadarProfile(route, [], empty, obstacles, landmarks, Infinity, 3500, { obstacleNm: 5, landmarkNm: 5 })
    expect(fromTables.obstacles).toEqual(fromCollections.obstacles)
    expect(fromTables.landmarks).toEqual(fromCollections.landmarks)
  })
})

describe('terrainProfileFromLookup on a partly covered route (offline, a country without terrain)', () => {
  it('marks the uncovered samples noData and terrainGapNm adds up their distance', async () => {
    const { terrainProfileFromLookup, terrainGapNm } = await import('./virtualRadarCalc')
    const samples = [0, 1, 2, 3, 4].map(d => ({ distNm: d, lat: 55, lng: 13 + d }))
    // covered up to lng 14, nothing past it
    const pts = await terrainProfileFromLookup(samples, { elevationFt: async (_lat, lng) => (lng <= 14 ? 300 : null) })
    expect(pts.map(p => p.elevFt)).toEqual([300, 300, 300, 300, 300])
    expect(pts.map(p => !!p.noData)).toEqual([false, false, true, true, true])
    expect(terrainGapNm(pts)).toBeCloseTo(2.5)
    expect(terrainGapNm(pts.slice(0, 2))).toBe(0)
  })
})
