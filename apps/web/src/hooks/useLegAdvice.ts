/**
 * useLegAdvice (web) — the plan screen's per-leg vertical picture: the MSA
 * of every leg (the route table's below-MSA marks) and, from the shared
 * altitude advisor, the suggested level per leg — at or above the MSA, below
 * the controlled floor above it, on a VFR cruising level — for the leg
 * editor's Suggested row and the "Apply suggested levels" action. The same
 * engine feeds the briefing API and the assistant, so the numbers agree
 * everywhere.
 *
 * The route settles first: dragging a point or undo/redo changes it many
 * times a second. The advice stays null while the airspace, obstacle or
 * terrain data is still loading (the row says "loading" instead of judging
 * by half the picture). A terrain failure degrades honestly — the advisor
 * says there is no MSA — but an airspace failure gives no advice at all:
 * a level suggested while ignoring the airspace would be exactly wrong.
 */
import { useEffect, useMemo, useState } from 'react'
import {
  buildVirtualRadarProfile, computeMsaProfile, terrainForMsa, legCorridorMsaFt,
  getMsaLookup, terrainAt, applyTerrainToBands, resolveTerrainGaps, terrainForLimits,
  type VirtualRadarProfile, type MsaPoint, type TerrainPoint,
} from '@open-vfr/shared/virtualRadarCalc'
import { legSpans, legMsaList, type LegSpan } from '@open-vfr/shared/legLevelDrag'
import { routeLegAltitudes, type LegAltitude } from '@open-vfr/shared/legAltitudes'
import { obstacleTipsForMsa, msaTipsFromProfile } from '@open-vfr/shared/obstacleHeights'
import { resolveMsaMargins } from '@open-vfr/shared/msaMargins'
import { fetchTerrainProfileShared } from '@open-vfr/shared/terrainCache'
import { ROUTE_SETTLE_MS } from '@open-vfr/shared/routeSettle'
import { useMsaMargins } from '../db/useSettings'
import { useMefGrids } from './useMefGrids'
import { useSettled } from './useSettled'
import { useSafetyCountryData } from './useSafetyCountryData'
import { useTerrainRetryTick } from './useTerrainRetryTick'
import { getRemoteDem } from '../utils/terrainDem'
import { API_BASE_URL } from '../utils/env'
import type { RouteWaypoint } from '../utils/routeCalc'
import type { LegOverride } from '../db/index'

export type LegAdvice = {
  /** Minimum safe altitude per leg (ft, 0 = unknown), for the table's marks. */
  legMsa: number[]
  spans: LegSpan[]
  totalNm: number
  /** One entry per leg; null while the inputs load or while no advice can be given. */
  advice: LegAltitude[] | null
  /** The airspace file of the route's countries did not load: no advice is given rather than one that ignores airspace. */
  adviceNoAirspace: boolean
}

const NONE: LegAdvice = { legMsa: [], spans: [], totalNm: 0, advice: null, adviceNoAirspace: false }

export function useLegAdvice(liveWaypoints: RouteWaypoint[], liveOverrides: LegOverride[], defaultAltFt?: number): LegAdvice {
  const waypoints = useSettled(liveWaypoints, ROUTE_SETTLE_MS)
  const legOverrides = useSettled(liveOverrides, ROUTE_SETTLE_MS)

  // The safety set (route + position + home): panning the map does not reload it.
  const airspace = useSafetyCountryData('airspace')
  const obstacles = useSafetyCountryData('obstacles')
  const landmarks = useSafetyCountryData('landmarks')
  const airspaceGeo = airspace.current ? airspace.fc : null
  const obstacleGeo = obstacles.current ? obstacles.fc : null
  const landmarkGeo = landmarks.current ? landmarks.fc : null

  const [terrainPts, setTerrainPts] = useState<TerrainPoint[]>([])
  const [terrainFailed, setTerrainFailed] = useState(false)
  const [terrainDone, setTerrainDone] = useState(false)
  const routeKey = waypoints.map((w) => `${w.lat.toFixed(4)},${w.lng.toFixed(4)}`).join('|')
  const retryTick = useTerrainRetryTick(terrainFailed)
  useEffect(() => {
    setTerrainFailed(false)
    setTerrainDone(false)
    if (waypoints.length < 2) { setTerrainPts([]); return }
    const ctrl = new AbortController()
    fetchTerrainProfileShared(waypoints, API_BASE_URL, ctrl.signal, getRemoteDem())
      .then((pts) => { setTerrainPts(pts); setTerrainDone(true) })
      .catch((err: unknown) => {
        if ((err as { name?: string }).name === 'AbortError') return
        setTerrainPts([])   // not the previous route's ground
        setTerrainFailed(true)
        setTerrainDone(true)
      })
    return () => ctrl.abort()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [routeKey, retryTick])

  const [marginsSetting] = useMsaMargins()
  const margins = resolveMsaMargins(marginsSetting)
  const mefGrids = useMefGrids()

  // The full profile: airspace bands, obstacles and landmarks (the MSA
  // causes), and each leg at the level the pilot planned for it.
  const rawProfile = useMemo<VirtualRadarProfile | null>(() => {
    if (waypoints.length < 2 || !airspaceGeo || !obstacleGeo) return null
    return buildVirtualRadarProfile(
      waypoints, legOverrides, airspaceGeo, obstacleGeo, landmarkGeo ?? undefined,
      Infinity, defaultAltFt, { obstacleNm: margins.abeamNm, landmarkNm: margins.abeamNm },
    )
  }, [waypoints, legOverrides, airspaceGeo, obstacleGeo, landmarkGeo, defaultAltFt, margins.abeamNm])

  // Airspace limits above ground lifted onto the terrain, as the chart and the pre-flight check draw them.
  const resolvedTerrain = useMemo(
    () => resolveTerrainGaps(waypoints, terrainPts, mefGrids),
    [waypoints, terrainPts, mefGrids],
  )
  const profile = useMemo(
    () => rawProfile && { ...rawProfile, airspaceBands: applyTerrainToBands(rawProfile.airspaceBands, terrainForLimits(waypoints, resolvedTerrain, mefGrids)) },
    [rawProfile, waypoints, resolvedTerrain, mefGrids],
  )

  // Fetched terrain, or (once the fetch failed) route samples from the terrain grid.
  const msaTerrain = useMemo(
    () => terrainForMsa(waypoints, terrainPts, mefGrids, marginsSetting, terrainFailed),
    [waypoints, terrainPts, mefGrids, marginsSetting, terrainFailed],
  )

  return useMemo(() => {
    if (!profile) return NONE
    const tips = obstacleTipsForMsa(profile.obstacles, profile.landmarks, (d) => terrainAt(msaTerrain.pts, d))
    const msaPts: MsaPoint[] = msaTerrain.pts.length > 0 ? computeMsaProfile(msaTerrain.pts, margins, tips, msaTerrain.corridorFt) : []
    const spans = legSpans(profile.altitudeProfile)
    const floors = legCorridorMsaFt(waypoints, mefGrids, margins, tips)
    // Without terrain there is no MSA to show either (0 = unknown), like the marks' old hook.
    const legMsa = msaPts.length > 0 ? legMsaList(spans, msaPts, getMsaLookup(msaPts), floors) : spans.map(() => 0)
    // No advice until the ground is final (loaded or failed with no grid to
    // stand in), and none at all without the airspace: engine honesty.
    const groundFinal = terrainDone && (msaTerrain.pts.length > 0 || terrainFailed)
    const advice = groundFinal && !airspace.failed
      ? routeLegAltitudes({
        waypoints, spans, bands: profile.airspaceBands, legMsaFt: legMsa, msaPts,
        totalNm: profile.totalNm,
        terrain: msaTerrain.pts, corridorFt: msaTerrain.corridorFt,
        tips: msaTipsFromProfile(profile.obstacles, profile.landmarks, tips),
        margins,
      })
      : null
    return { legMsa, spans, totalNm: profile.totalNm, advice, adviceNoAirspace: airspace.failed }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profile, msaTerrain, terrainDone, terrainFailed, airspace.failed, waypoints, margins, mefGrids])
}
