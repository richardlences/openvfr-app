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

describe('Hungary (hu / LHCC) support', () => {
  it('is registered as a supported European region with LH ICAO prefix', () => {
    expect(isSupportedRegion('hu')).toBe(true)
    const hu = EUROPEAN_REGIONS.find(r => r.code === 'hu')
    expect(hu).toBeDefined()
    expect(hu!.name).toBe('Hungary')
    expect(REGION_ICAO_PREFIXES['hu']).toEqual(['LH'])
    expect(regionFromIcao('LHBP')).toBe('hu')
    expect(regionFromIcao('LHDC')).toBe('hu')
    expect(regionsForIcaos(['LHBP', 'LHDC', 'LHSM', 'LHPR'])).toEqual(['hu'])
  })

  it('resolves major Hungarian aerodromes inside Hungary land outline', () => {
    expect(countryAt(47.4369, 19.2556)).toBe('hu') // LHBP Budapest Liszt Ferenc
    expect(countryAt(47.4889, 21.6153)).toBe('hu') // LHDC Debrecen
    expect(countryAt(46.6864, 17.1592)).toBe('hu') // LHSM Heviz-Balaton
    expect(countryAt(45.9908, 18.2411)).toBe('hu') // LHPP Pecs-Pogany
    expect(countryAt(47.6272, 17.8083)).toBe('hu') // LHPR Gyor-Per
  })

  it('scopes country data and regional NOTAMs for Hungarian and cross-border routes', () => {
    const budapestToDebrecen = [
      { name: 'LHBP', lat: 47.4369, lng: 19.2556 },
      { name: 'LHDC', lat: 47.4889, lng: 21.6153 },
    ]
    expect(countriesInScope({ served: ['se', 'sk', 'hu'], route: budapestToDebrecen, home: 'hu' })).toContain('hu')
    expect(notamRegionsFor({ selected: ['hu'], route: budapestToDebrecen })).toEqual(['hu'])
    expect(routeCountriesAlong(budapestToDebrecen)).toEqual(['hu'])

    const bratislavaToBudapest = [
      { name: 'LZIB', lat: 48.1700, lng: 17.2128 },
      { name: 'LHPR', lat: 47.6272, lng: 17.8083 },
      { name: 'LHBP', lat: 47.4369, lng: 19.2556 },
    ]
    expect(routeCountriesAlong(bratislavaToBudapest)).toEqual(['sk', 'hu'])
    expect(notamRegionsFor({ selected: ['hu'], route: bratislavaToBudapest })).toEqual(['hu', 'sk'])
  })

  it('auto-selects Hungary for hu-HU locale when served', () => {
    expect(regionFromLocale('hu-HU')).toBe('hu')
    const available = [{ code: 'se', name: 'Sweden' }, { code: 'hu', name: 'Hungary' }]
    expect(resolveSelectedCountries([], available, 'hu')).toEqual(['hu'])
  })

  it('covers Hungary in the EGM96 geoid grid', () => {
    const u = geoidHeightM(47.44, 19.26) // Budapest (~41 m)
    expect(u).not.toBeNull()
    expect(u!).toBeGreaterThan(35)
    expect(u!).toBeLessThan(50)
  })

  it('parses a HungaroControl Hungary charts index and credits HungaroControl in attribution sources', () => {
    const parsed = parseChartsIndex({
      schema: 'openvfr.charts/1',
      country: 'hu',
      cycle: '2026-11-26',
      source: { name: 'HungaroControl · eAIP & VFR Manual Hungary', url: 'https://ais-en.hungarocontrol.hu/', attribution: '© HungaroControl Zrt.' },
      display: { document: true, overlay: false },
      aerodromes: {
        LHBP: {
          name: 'BUDAPEST/Liszt Ferenc International',
          info_url: 'https://ais-en.hungarocontrol.hu/aip/2026-11-26/2026-11-26-AIRAC/html/eAIP/LH-AD-2.LHBP-en-HU.html',
          charts: [{
            id: 'LH_AD_2_LHBP_ADC_en_20261126',
            key: 'LHBP-LH_AD_2_LHBP_ADC_en',
            title: 'Aerodrome Chart - ICAO',
            kind: 'ADC',
            url: 'https://ais-en.hungarocontrol.hu/aip/2026-11-26/2026-11-26-AIRAC/graphics/eAIP/LH_AD_2_LHBP_ADC_en.pdf',
            effective: '2026-11-26',
          }],
        },
        LHBD: {
          name: 'Börgönd Airport',
          info_url: 'https://ais-en.hungarocontrol.hu/vfrmanual/LHBD',
          charts: [{
            id: 'VFR_LHBD_print_v8n_20261126',
            key: 'LHBD-VFR_LHBD_print_v8n',
            title: 'VFR Manual Aerodrome Sheet (ADC/VAC)',
            kind: 'VAC',
            url: 'https://storage.hungarocontrol.hu/media/896/VFR_LHBD_print_v8n.pdf',
            effective: '2026-11-26',
          }],
        },
      },
    })
    expect(parsed).not.toBeNull()
    expect(parsed!.country).toBe('hu')
    expect(parsed!.aerodromes['LHBP']?.charts[0]?.kind).toBe('ADC')
    expect(parsed!.aerodromes['LHBD']?.charts[0]?.kind).toBe('VAC')
    expect(ATTRIBUTION_SOURCES.some(s => s.url === 'https://ais-en.hungarocontrol.hu/')).toBe(true)
  })
})
