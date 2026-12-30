#!/usr/bin/env node
/**
 * Export a coarse country boundary polygon from packages/shared/src/countryShapes.data.ts
 * as a GeoJSON Feature suitable for `pmtiles extract --region=<cc>.geojson`.
 *
 * Note: Natural Earth outlines here are simplified (~3-4 km) and `pmtiles extract --region`
 * still selects whole intersecting tiles rather than clipping polygons inside border tiles.
 * For exact clipping with zero border overlap, clip the OSM PBF with `osmium extract -p`
 * before tiling.
 *
 * Usage:
 *   node scripts/export-country-polygon.mjs sk > sk.geojson
 *   pmtiles extract source.pmtiles sk-basemap.pmtiles --region=sk.geojson --minzoom=7 --maxzoom=12
 */
import { readFileSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const cc = (process.argv[2] ?? '').trim().toLowerCase()
if (!/^[a-z]{2}$/.test(cc)) {
  console.error('Usage: node scripts/export-country-polygon.mjs <cc>')
  process.exit(1)
}

const dataPath = join(dirname(fileURLToPath(import.meta.url)), '../packages/shared/src/countryShapes.data.ts')
const src = readFileSync(dataPath, 'utf8')
const match = src.match(/export const COUNTRY_SHAPES[^=]*=\s*(\{.*\})\s*;?\s*$/s)
if (!match) {
  console.error(`Could not parse COUNTRY_SHAPES from ${dataPath}`)
  process.exit(1)
}

const shapes = JSON.parse(match[1])
const polys = shapes[cc]
if (!polys) {
  console.error(`Unknown country code '${cc}'. Available: ${Object.keys(shapes).sort().join(', ')}`)
  process.exit(1)
}

const geometry = polys.length === 1
  ? { type: 'Polygon', coordinates: polys[0] }
  : { type: 'MultiPolygon', coordinates: polys }

const feature = {
  type: 'Feature',
  properties: { code: cc },
  geometry,
}
process.stdout.write(JSON.stringify(feature) + '\n')
