/**
 * useWeatherOverlays — live precipitation radar (RainViewer) and SIGMET/AIRMET
 * advisories (NOAA aviationweather.gov) for the web map.
 *
 * Both layers are off by default (LAYER_GROUPS 'radar' and 'advisories') so
 * they make zero network calls until enabled. While enabled they refresh every
 * 5 minutes (matching the API server's cache TTL).
 */
import { useEffect, useState } from 'react'
import type * as maplibregl from 'maplibre-gl'
import {
  fetchWeatherAdvisories, fetchWeatherRadar,
  type WeatherAdvisoryCollection, type WeatherRadarFrame,
} from '@open-vfr/shared/weatherAdvisories'
import { API_BASE_URL } from '../utils/env'

const REFRESH_MS = 5 * 60_000
const EMPTY_FC: WeatherAdvisoryCollection = { type: 'FeatureCollection', features: [] }
const RADAR_SOURCE_ID = 'weather-radar'
const RADAR_LAYER_ID = 'weather-radar-raster'

/** Polls active international SIGMET & AIRMET polygons while `enabled`. */
export function useWeatherAdvisories(enabled: boolean): WeatherAdvisoryCollection {
  const [fc, setFc] = useState<WeatherAdvisoryCollection>(EMPTY_FC)

  useEffect(() => {
    if (!enabled) { setFc(EMPTY_FC); return }
    let active = true
    let ac = new AbortController()
    const load = () => {
      ac.abort()
      ac = new AbortController()
      fetchWeatherAdvisories(API_BASE_URL, ac.signal)
        .then((data) => { if (active) setFc(data) })
        .catch(() => { /* keep last good advisories */ })
    }
    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => { active = false; clearInterval(timer); ac.abort() }
  }, [enabled])

  return fc
}

/**
 * Dynamically mounts/updates the RainViewer precipitation radar raster layer
 * below the airspace layers while `enabled`, and removes it when disabled.
 * Returns the active radar frame metadata (timestamp) for status display.
 */
export function useWeatherRadar(
  map: maplibregl.Map | null,
  enabled: boolean,
): WeatherRadarFrame | null {
  const [frame, setFrame] = useState<WeatherRadarFrame | null>(null)

  useEffect(() => {
    if (!enabled) { setFrame(null); return }
    let active = true
    let ac = new AbortController()
    const load = () => {
      ac.abort()
      ac = new AbortController()
      fetchWeatherRadar(API_BASE_URL, ac.signal)
        .then((f) => { if (active) setFrame(f) })
        .catch(() => { /* keep previous frame */ })
    }
    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => { active = false; clearInterval(timer); ac.abort() }
  }, [enabled])

  useEffect(() => {
    if (!map) return
    const remove = () => {
      if (map.getLayer(RADAR_LAYER_ID)) map.removeLayer(RADAR_LAYER_ID)
      if (map.getSource(RADAR_SOURCE_ID)) map.removeSource(RADAR_SOURCE_ID)
    }
    if (!enabled || !frame) {
      remove()
      return
    }
    remove()
    map.addSource(RADAR_SOURCE_ID, {
      type: 'raster',
      tiles: [frame.tileUrl],
      tileSize: 256,
      maxzoom: frame.maxzoom,
      attribution: '<a href="https://www.rainviewer.com/">RainViewer</a>',
    })
    // Insert right below airspace fills so precipitation never obscures airspace borders or airfields
    const beforeId = ['airspace-fill-g', 'airspace-fill-restricted', 'ofm-runways'].find((id) => map.getLayer(id))
    map.addLayer(
      {
        id: RADAR_LAYER_ID,
        type: 'raster',
        source: RADAR_SOURCE_ID,
        paint: {
          'raster-opacity': 0.55,
          'raster-fade-duration': 0,
        },
      },
      beforeId,
    )
    return () => {
      try { remove() } catch { /* map already destroyed */ }
    }
  }, [map, enabled, frame])

  return frame
}
