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
})
