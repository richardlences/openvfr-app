import { describe, expect, it } from 'vitest'
import { resolvePlanTap, type PlanTapCandidate } from './planTap'

const raw = { lat: 48.1, lng: 17.1 }
const mk = (kind: string, lat: number, lng: number): PlanTapCandidate => ({ kind, waypoint: { lat, lng } })

const base = {
  tappedPointIndices: [] as (number | undefined)[],
  waypointCount: 3,
  legHitIndex: null as number | null,
  candidates: [] as PlanTapCandidate[],
  raw,
  canStop: true,
  canSelect: true,
  canInsertLeg: true,
  canHint: true,
  canPick: true,
}

describe('resolvePlanTap', () => {
  it('a tap on the route end stops adding points', () => {
    expect(resolvePlanTap({ ...base, tappedPointIndices: [2] })).toEqual({ action: 'stop' })
  })

  it('the end wins over a mid-route point caught in the same box', () => {
    expect(resolvePlanTap({ ...base, tappedPointIndices: [1, 2] })).toEqual({ action: 'stop' })
  })

  it('a tap on one of the route\'s own points selects it, even though the legs meet there', () => {
    expect(resolvePlanTap({ ...base, tappedPointIndices: [1], legHitIndex: 1 })).toEqual({ action: 'select', wpIndex: 1 })
  })

  it('selects the first mid-route point the box caught', () => {
    expect(resolvePlanTap({ ...base, tappedPointIndices: [undefined, 0, 1] })).toEqual({ action: 'select', wpIndex: 0 })
  })

  it('ignores point indices outside the route', () => {
    expect(resolvePlanTap({ ...base, tappedPointIndices: [7, -1] })).toEqual({ action: 'hint' })
  })

  it('without a press callback the old behaviour stands: the leg hit inserts', () => {
    expect(resolvePlanTap({ ...base, tappedPointIndices: [1], legHitIndex: 1, canSelect: false }))
      .toEqual({ action: 'insertLeg', legIndex: 1 })
  })

  it('the end is never selected, so without the end callback the leg hit keeps it', () => {
    expect(resolvePlanTap({ ...base, tappedPointIndices: [2], legHitIndex: 1, canStop: false }))
      .toEqual({ action: 'insertLeg', legIndex: 1 })
  })

  it('a leg tap away from the points inserts into the leg', () => {
    expect(resolvePlanTap({ ...base, legHitIndex: 0 })).toEqual({ action: 'insertLeg', legIndex: 0 })
  })

  it('one nearby feature is appended', () => {
    expect(resolvePlanTap({ ...base, candidates: [mk('AD', 48.2, 17.1)] }))
      .toEqual({ action: 'append', wp: { lat: 48.2, lng: 17.1 } })
  })

  it('nothing nearby shows the hint', () => {
    expect(resolvePlanTap(base)).toEqual({ action: 'hint' })
  })

  it('nothing nearby without the hint callback appends the exact spot, as the web click does', () => {
    expect(resolvePlanTap({ ...base, canHint: false })).toEqual({ action: 'append', wp: raw })
  })

  it('several nearby features open the picker, aerodromes first and the exact spot last', () => {
    const d = resolvePlanTap({ ...base, candidates: [mk('RP', 48.11, 17.1), mk('AD', 48.12, 17.09)] })
    expect(d.action).toBe('picker')
    if (d.action !== 'picker') return
    expect(d.candidates.map(c => c.kind)).toEqual(['AD', 'RP', 'PT'])
  })

  it('several nearby features without a picker callback append the aerodrome', () => {
    expect(resolvePlanTap({ ...base, canPick: false, candidates: [mk('RP', 48.11, 17.1), mk('AD', 48.12, 17.09)] }))
      .toEqual({ action: 'append', wp: { lat: 48.12, lng: 17.09 } })
  })
})
