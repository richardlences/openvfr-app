import { describe, it, expect } from 'vitest'
import { EUROPEAN_REGIONS, isSupportedRegion } from './regions'
import { REGION_ICAO_PREFIXES } from './notamRelevance'
import { countryAt } from './countryShapes'
import { countriesInScope } from './countryScope'
import { notamRegionsFor, regionsForIcaos } from './notamRegionScope'
import { regionFromIcao, routeCountriesAlong } from './preflightPrompts'
import { resolveSelectedCountries } from './countries'
import { regionFromLocale } from './countryList'
import { geoidHeightM } from './geoid'
import { parseChartsIndex } from './chartsIndex'
import { ATTRIBUTION_SOURCES } from './attributionSources'
import {
  circuitEndGroups, directionFeatures, isBothWaysLoop, localInfo, parseAerodromeDetails,
} from './aerodromeDetails'
import { buildDetailsMapData } from './aerodromeDetailsStyle'

describe('Slovakia (sk / LZBB) support', () => {
  it('is registered as a supported European region with LZ ICAO prefix', () => {
    expect(isSupportedRegion('sk')).toBe(true)
    const sk = EUROPEAN_REGIONS.find(r => r.code === 'sk')
    expect(sk).toBeDefined()
    expect(sk!.name).toBe('Slovakia')
    expect(REGION_ICAO_PREFIXES['sk']).toEqual(['LZ'])
    expect(regionFromIcao('LZIB')).toBe('sk')
    expect(regionFromIcao('LZKZ')).toBe('sk')
    expect(regionsForIcaos(['LZIB', 'LZTT', 'LZPP'])).toEqual(['sk'])
  })

  it('resolves major Slovak aerodromes inside Slovakia land outline', () => {
    expect(countryAt(48.1700, 17.2128)).toBe('sk') // LZIB Bratislava
    expect(countryAt(48.6631, 21.2411)).toBe('sk') // LZKZ Kosice
    expect(countryAt(49.0736, 20.2411)).toBe('sk') // LZTT Poprad-Tatry
    expect(countryAt(48.6250, 17.8286)).toBe('sk') // LZPP Piestany
    expect(countryAt(49.2314, 18.6136)).toBe('sk') // LZZI Zilina
  })

  it('scopes country data and regional NOTAMs for Slovak and cross-border routes', () => {
    const bratislavaToKosice = [
      { name: 'LZIB', lat: 48.1700, lng: 17.2128 },
      { name: 'LZTT', lat: 49.0736, lng: 20.2411 },
      { name: 'LZKZ', lat: 48.6631, lng: 21.2411 },
    ]
    expect(countriesInScope({ served: ['se', 'at', 'sk'], route: bratislavaToKosice, home: 'sk' })).toContain('sk')
    expect(notamRegionsFor({ selected: ['sk'], route: bratislavaToKosice })).toEqual(['sk'])
    expect(routeCountriesAlong(bratislavaToKosice)).toEqual(['sk'])

    const viennaToBratislava = [
      { name: 'LOWW', lat: 48.1103, lng: 16.5697 },
      { name: 'LZIB', lat: 48.1700, lng: 17.2128 },
    ]
    expect(routeCountriesAlong(viennaToBratislava)).toEqual(['at', 'sk'])
    expect(notamRegionsFor({ selected: ['sk'], route: viennaToBratislava })).toEqual(['at', 'sk'])
  })

  it('auto-selects Slovakia for sk-SK locale when served', () => {
    expect(regionFromLocale('sk-SK')).toBe('sk')
    const available = [{ code: 'se', name: 'Sweden' }, { code: 'sk', name: 'Slovakia' }]
    expect(resolveSelectedCountries([], available, 'sk')).toEqual(['sk'])
  })

  it('covers Slovakia in the EGM96 geoid grid', () => {
    const u = geoidHeightM(48.17, 17.21) // Bratislava (~43 m)
    expect(u).not.toBeNull()
    expect(u!).toBeGreaterThan(35)
    expect(u!).toBeLessThan(50)
  })

  it('parses an LPS SR Slovakia charts index and credits LPS SR in attribution sources', () => {
    const parsed = parseChartsIndex({
      schema: 'openvfr.charts/1',
      country: 'sk',
      cycle: '2026-12-24',
      source: { name: 'LPS SR · eAIP Slovakia', url: 'https://aim.lps.sk/web/', attribution: '© LPS SR, š. p.' },
      display: { document: true, overlay: false },
      aerodromes: {
        LZIB: {
          name: 'Bratislava/M. R. Štefánik',
          info_url: 'https://aim.lps.sk/web/eAIP_SR/AIP_SR_EFF_24DEC2026_amdt/html/LZ-AD-2.LZIB-en-SK.html',
          charts: [{
            id: 'LZ_AD_2_LZIB_8-1_en_20261224',
            key: 'LZIB-LZ_AD_2_LZIB_8-1_en',
            title: 'Visual Approach Chart - ICAO',
            kind: 'VAC',
            url: 'https://aim.lps.sk/web/eAIP_SR/AIP_SR_EFF_24DEC2026_amdt/pdf/aip/LZ_AD_2_LZIB_8-1_en.pdf',
            effective: '2026-12-24',
          }],
        },
      },
    })
    expect(parsed).not.toBeNull()
    expect(parsed!.country).toBe('sk')
    expect(parsed!.aerodromes['LZIB']?.charts[0]?.kind).toBe('VAC')
    expect(ATTRIBUTION_SOURCES.some(s => s.url === 'https://aim.lps.sk/web/')).toBe(true)
  })

  it('parses Slovak VFR Manual traffic circuits and builds both-ways direction overlays', () => {
    const loop = [[18.58, 48.76], [18.60, 48.77], [18.61, 48.76], [18.59, 48.75], [18.58, 48.76]]
    const details = parseAerodromeDetails({
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          geometry: { type: 'LineString', coordinates: loop },
          properties: {
            icao: 'LZPE',
            kind: 'circuit_leg',
            name: 'Traffic circuit powered \u2014 RWY 04R RH \u00b7 RWY 22L LH',
            rwys: '|04R|22L|',
            oneWay: false,
            geometry_quality: 'exact',
            provenance: { source_name: 'LPS SR \u00b7 VFR Manual Slovakia', source_url: 'https://gis.lps.sk/vfrm/index.html', method: 'gis_vfrm' },
          },
        },
        {
          type: 'Feature',
          geometry: { type: 'LineString', coordinates: loop },
          properties: {
            icao: 'LZPE',
            kind: 'circuit_leg',
            name: 'Traffic circuit (vetronovy okruh) \u2014 RWY 04L LH \u00b7 RWY 22R RH',
            rwys: '|04L|22R|',
            oneWay: false,
            aircraft: 'glider',
            geometry_quality: 'exact',
            provenance: { source_name: 'LPS SR \u00b7 VFR Manual Slovakia', source_url: 'https://gis.lps.sk/vfrm/index.html', method: 'gis_vfrm' },
          },
        },
      ],
    })
    expect(details).not.toBeNull()
    expect(details!.features).toHaveLength(2)
    expect(isBothWaysLoop(details!.features[0]!)).toBe(true)
    expect(isBothWaysLoop(details!.features[1]!)).toBe(true)
    expect(details!.features[1]!.properties.aircraft).toBe('glider')

    // Each both-ways loop generates 2 oriented direction-chevron overlays (one per runway end)
    const dirs = directionFeatures(details!.features)
    expect(dirs.map(d => d.properties.rwys)).toEqual(['|04R|', '|22L|', '|04L|', '|22R|'])

    const info = localInfo({
      circuits: [
        { runway: '04R', direction: 'right', altitude_ft: null, altitude_ref: null, aircraft: null },
        { runway: '22L', direction: 'left', altitude_ft: null, altitude_ref: null, aircraft: null },
        { runway: '04L', direction: 'left', altitude_ft: null, altitude_ref: null, aircraft: 'glider' },
        { runway: '22R', direction: 'right', altitude_ft: null, altitude_ref: null, aircraft: 'glider' },
      ],
      provenance: { circuits: { source_name: 'LPS SR \u00b7 VFR Manual Slovakia', source_url: 'https://gis.lps.sk/vfrm/index.html' } },
    })
    const groups = circuitEndGroups(info.circuits)
    expect(groups.ends.map(e => e.runway)).toEqual(['04L', '04R', '22L', '22R'])
    expect(groups.ends.find(e => e.runway === '04L')!.entries[0]!.who).toBe('glider')

    const mapData = buildDetailsMapData(details!.features, [])
    expect(mapData.features.length).toBeGreaterThanOrEqual(6)
  })
})
