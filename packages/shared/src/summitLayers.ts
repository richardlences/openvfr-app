/**
 * Summits and mountain passes with their height on the 2D map, web and native: the layers over one country's
 * `<cc>-summits.pmtiles` (source layer `summits`). The archive decides what shows from which zoom (a summit only while no
 * higher one is close by) and holds the finished texts; "~" marks a height read from the elevation model, which reads sharp
 * summits low.
 */
import { SUMMIT_COLORS } from './featureColors'
import type { Units } from './units'

export const SUMMITS_SOURCE_LAYER = 'summits'
/** Base ids; a country's layers are `<id>@<cc>`. */
export const SUMMIT_LAYER_IDS = ['summits-dot', 'passes-mark', 'summits-label'] as const

export interface MapLayer { id: string; type: string; minzoom: number; filter?: unknown[]; layout: Record<string, unknown>; paint: Record<string, unknown> }

/** Name and height; below zoom 10 the height alone. Metres with the metric units, as for obstacles. */
export function summitText(units: Pick<Units, 'distance'>): unknown[] {
  const [height, full] = units.distance === 'km' ? ['m', 'tm'] : ['ft', 'tf']
  return ['step', ['zoom'], ['get', height], 10, ['get', full]]
}

/**
 * Keep only higher peaks when zoomed out (sort = -elevation_m). Some regional archives pack 1,000+ peaks into a single
 * z8 tile; shaping and collision-checking all of them dropped Android map rendering from 93 FPS to 3.7 FPS.
 * Also drops impossible elevations above 9,000 m (e.g. OSM decimal-point typos like 9,118 m / 29,915 ft).
 * Missing `sort` stays visible so untagged features aren't lost.
 */
const SUMMIT_SORT = ['to-number', ['get', 'sort'], 0]
export const SUMMIT_ZOOM_FILTER: unknown[] = [
  'all',
  ['any', ['!', ['has', 'sort']], ['>=', SUMMIT_SORT, -9000]],
  [
    'any',
    ['!', ['has', 'sort']],
    ['>=', ['zoom'], 12],
    ['all', ['>=', ['zoom'], 11], ['<=', SUMMIT_SORT, -850]],
    ['all', ['>=', ['zoom'], 10], ['<=', SUMMIT_SORT, -1200]],
    ['all', ['>=', ['zoom'], 9], ['<=', SUMMIT_SORT, -1500]],
    ['<=', SUMMIT_SORT, -1800],
  ],
]

export function summitLayers(units: Pick<Units, 'distance'>, visible: boolean): MapLayer[] {
  const visibility = visible ? 'visible' : 'none'
  const font = ['Noto Sans Regular']
  return [
    {
      id: SUMMIT_LAYER_IDS[0], type: 'circle', minzoom: 8, filter: ['all', ['==', ['get', 'kind'], 'peak'], SUMMIT_ZOOM_FILTER],
      layout: { visibility },
      paint: {
        'circle-radius': ['interpolate', ['linear'], ['zoom'], 8, 1.8, 12, 3],
        'circle-color': SUMMIT_COLORS.mark, 'circle-stroke-color': SUMMIT_COLORS.halo, 'circle-stroke-width': 1,
      },
    },
    {
      // the chart sign of a pass
      id: SUMMIT_LAYER_IDS[1], type: 'symbol', minzoom: 11, filter: ['==', ['get', 'kind'], 'pass'],
      layout: { visibility, 'text-field': ')(', 'text-font': font, 'text-size': 13, 'text-allow-overlap': false, 'text-ignore-placement': false },
      paint: { 'text-color': SUMMIT_COLORS.mark, 'text-halo-color': SUMMIT_COLORS.halo, 'text-halo-width': 1.4 },
    },
    {
      id: SUMMIT_LAYER_IDS[2], type: 'symbol', minzoom: 8, filter: SUMMIT_ZOOM_FILTER,
      layout: {
        visibility, 'text-field': summitText(units), 'text-font': font, 'text-size': ['interpolate', ['linear'], ['zoom'], 8, 9.5, 12, 11.5],
        // Single anchor + wider padding: 4x less collision placement work on dense unthinned mountain tiles.
        'text-anchor': 'top', 'text-offset': [0, 0.35], 'text-justify': 'center', 'text-max-width': 9, 'text-padding': 6,
        'symbol-sort-key': ['get', 'sort'],
      },
      paint: { 'text-color': SUMMIT_COLORS.text, 'text-halo-color': SUMMIT_COLORS.halo, 'text-halo-width': 1.4 },
    },
  ]
}
