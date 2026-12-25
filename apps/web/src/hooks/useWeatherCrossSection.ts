/**
 * useWeatherCrossSection — GRAMET-style clouds, freezing level (0 °C), and
 * icing risk along the planned route for VirtualRadar (Open-Meteo pressure
 * levels; see @open-vfr/shared/weatherCrossSection).
 */
import { useEffect, useState } from 'react'
import type { RouteWaypoint } from '../utils/routeCalc'
import { API_BASE_URL } from '../utils/env'
import {
  fetchWeatherCrossSectionAlongRoute,
  type WeatherCrossSectionColumn,
} from '@open-vfr/shared/weatherCrossSection'

const DEBOUNCE_MS = 400

export function useWeatherCrossSection(
  waypoints: RouteWaypoint[],
  totalNm: number,
  enabled: boolean,
): WeatherCrossSectionColumn[] {
  const [columns, setColumns] = useState<WeatherCrossSectionColumn[]>([])
  const routeKey = waypoints.map((w) => `${w.lat.toFixed(3)},${w.lng.toFixed(3)}`).join('|')

  useEffect(() => {
    if (!enabled || waypoints.length < 2 || totalNm <= 0) {
      setColumns([])
      return
    }
    const ac = new AbortController()
    const timer = setTimeout(() => {
      fetchWeatherCrossSectionAlongRoute(waypoints, totalNm, API_BASE_URL, ac.signal)
        .then((cols) => { if (!ac.signal.aborted) setColumns(cols) })
        .catch(() => { /* aborted or offline */ })
    }, DEBOUNCE_MS)
    return () => { clearTimeout(timer); ac.abort() }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [routeKey, totalNm, enabled])

  return columns
}
