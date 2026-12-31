/**
 * The order in which a planning-mode map tap is resolved (native
 * AviationMap): the route's end first, then one of the route's own points,
 * then a leg, then the snap candidates / the disambiguation picker / the
 * empty-tap hint. Pure so the order is unit-tested; the component owns the
 * map queries (route point circles, the 22 px leg-hit line, snap features)
 * and the callbacks, and only dispatches the decision.
 *
 * The route's-own-point step is what keeps a tap on an existing waypoint
 * from inserting a new one beside it: both legs end at such a point, so the
 * wide leg-hit line always catches these taps too. The pilot aimed at the
 * point, not the leg.
 */
import { sortSnapCandidates } from '@open-vfr/shared/snapChoice'
import type { RouteWaypoint } from './routeCalc'

/** A snap candidate as the map builds them (aerodrome, navaid, reporting point, obstacle…). */
export type PlanTapCandidate = { kind: string; waypoint: RouteWaypoint }

/** What a planning-mode tap means. 'select' opens the point's bubble and ring (draggable on the ground). */
export type PlanTapDecision =
  | { action: 'stop' }
  | { action: 'select'; wpIndex: number }
  | { action: 'insertLeg'; legIndex: number }
  | { action: 'append'; wp: RouteWaypoint }
  | { action: 'picker'; candidates: PlanTapCandidate[] }
  | { action: 'hint' }

export function resolvePlanTap(input: {
  /** wpIndex of every route point circle the tap box caught, in query order. */
  tappedPointIndices: readonly (number | undefined)[]
  waypointCount: number
  /** legIndex of the tapped leg, when the tap box caught one. */
  legHitIndex: number | null
  /** Snap candidates, already deduped by the caller. */
  candidates: readonly PlanTapCandidate[]
  /** The exact tapped position: a lone append, and the picker's last entry. */
  raw: RouteWaypoint
  /** onRouteEndTap / onWaypointPress / onLegTap / onPlanEmptyTap / onPlanCandidates present. */
  canStop: boolean
  canSelect: boolean
  canInsertLeg: boolean
  canHint: boolean
  canPick: boolean
}): PlanTapDecision {
  const last = input.waypointCount - 1
  // The route's end is not a new point: tapping it again stops the mode.
  if (input.canStop && input.tappedPointIndices.includes(last)) return { action: 'stop' }
  const ownPt = input.tappedPointIndices.find(
    (i) => typeof i === 'number' && i !== last && i >= 0 && i < input.waypointCount)
  if (ownPt !== undefined && input.canSelect) return { action: 'select', wpIndex: ownPt }
  if (input.legHitIndex !== null && input.canInsertLeg) return { action: 'insertLeg', legIndex: input.legHitIndex }
  const { candidates, raw } = input
  // Nothing nearby only stays a missed tap when the hint callback exists;
  // without it the exact spot is appended, as the web click does.
  if (candidates.length === 0) return input.canHint ? { action: 'hint' } : { action: 'append', wp: raw }
  if (candidates.length === 1) return { action: 'append', wp: candidates[0]!.waypoint }
  // Several nearby: the picker, aerodromes first and the exact tapped
  // position last; without a picker callback the first of them is appended.
  const sorted = sortSnapCandidates([...candidates, { kind: 'PT', waypoint: raw }], raw)
  if (!input.canPick) return { action: 'append', wp: sorted[0]?.waypoint ?? raw }
  return { action: 'picker', candidates: sorted }
}
