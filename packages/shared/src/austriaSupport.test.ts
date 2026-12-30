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

describe('Austria (at / LOVV) support', () => {
  it('is registered as a supported European region with LO ICAO prefix', () => {
    expect(isSupportedRegion('at')).toBe(true)
    const at = EUROPEAN_REGIONS.find(r => r.code === 'at')
    expect(at).toBeDefined()
    expect(at!.name).toBe('Austria')
    expect(REGION_ICAO_PREFIXES['at']).toEqual(['LO'])
    expect(regionFromIcao('LOWW')).toBe('at')
    expect(regionFromIcao('LOWI')).toBe('at')
    expect(regionsForIcaos(['LOWW', 'LOWI', 'LOWS', 'LOWG', 'LOAN'])).toEqual(['at'])
  })

  it('resolves major Austrian aerodromes inside Austria land outline', () => {
    expect(countryAt(48.1103, 16.5697)).toBe('at') // LOWW Vienna
    expect(countryAt(47.2602, 11.3440)).toBe('at') // LOWI Innsbruck
    expect(countryAt(47.7933, 13.0043)).toBe('at') // LOWS Salzburg
    expect(countryAt(46.9911, 15.4396)).toBe('at') // LOWG Graz
    expect(countryAt(46.6425, 14.3377)).toBe('at') // LOWK Klagenfurt
    expect(countryAt(47.8433, 16.2600)).toBe('at') // LOAN Wr. Neustadt/Ost
  })

  it('scopes country data and regional NOTAMs for Austrian and cross-border routes', () => {
    const viennaToInnsbruck = [
      { name: 'LOWW', lat: 48.1103, lng: 16.5697 },
      { name: 'LOWS', lat: 47.7933, lng: 13.0043 },
      { name: 'LOWI', lat: 47.2602, lng: 11.3440 },
    ]
    expect(countriesInScope({ served: ['se', 'de', 'at', 'sk'], route: viennaToInnsbruck, home: 'at' })).toContain('at')
    expect(notamRegionsFor({ selected: ['at'], route: viennaToInnsbruck })).toContain('at')
    expect(routeCountriesAlong(viennaToInnsbruck)).toContain('at')

    const viennaToBudapest = [
      { name: 'LOWW', lat: 48.1103, lng: 16.5697 },
      { name: 'LHPR', lat: 47.6272, lng: 17.8083 },
      { name: 'LHBP', lat: 47.4369, lng: 19.2556 },
    ]
    expect(routeCountriesAlong(viennaToBudapest)).toEqual(['at', 'hu'])
    expect(notamRegionsFor({ selected: ['at'], route: viennaToBudapest })).toEqual(['at', 'hu'])
  })

  it('auto-selects Austria for de-AT locale when served', () => {
    expect(regionFromLocale('de-AT')).toBe('at')
    const available = [{ code: 'se', name: 'Sweden' }, { code: 'at', name: 'Austria' }]
    expect(resolveSelectedCountries([], available, 'at')).toEqual(['at'])
  })

  it('covers Austria in the EGM96 geoid grid', () => {
    const u = geoidHeightM(47.26, 11.34) // Innsbruck (~48 m)
    expect(u).not.toBeNull()
    expect(u!).toBeGreaterThan(40)
    expect(u!).toBeLessThan(56)
  })

  it('parses an Austro Control eAIP Austria charts index and credits Austro Control', () => {
    const parsed = parseChartsIndex({
      schema: 'openvfr.charts/1',
      country: 'at',
      cycle: '2026-12-25',
      source: { name: 'Austro Control · eAIP Austria', url: 'https://eaip.austrocontrol.at/', attribution: '© Austro Control GmbH' },
      display: { document: true, overlay: false },
      aerodromes: {
        LOWW: {
          name: 'Wien-Schwechat',
          info_url: 'https://eaip.austrocontrol.at/lo/261225/ad_2_loww.htm',
          charts: [{
            id: 'LO_AD_2_LOWW_1-1_en_20261225',
            key: 'LOWW-LO_AD_2_LOWW_1-1_en',
            title: 'Flugplatzkarte - ICAO Aerodrome Chart - ICAO',
            kind: 'ADC',
            url: 'https://eaip.austrocontrol.at/lo/261225/Charts/LOWW/LO_AD_2_LOWW_1-1_en.pdf',
            effective: '2026-12-25',
          }],
        },
        LOAN: {
          name: 'Wr. Neustadt/Ost',
          info_url: 'https://eaip.austrocontrol.at/lo/261225/ad_2_loan.htm',
          charts: [{
            id: 'LO_AD_2_LOAN_14-2_en_20261225',
            key: 'LOAN-LO_AD_2_LOAN_14-2_en',
            title: 'Sichtflugkarte WR. NEUSTADT/OST Chart for VFR flights WR. NEUSTADT/OST',
            kind: 'VAC',
            url: 'https://eaip.austrocontrol.at/lo/261225/Charts/SECONDARY_%20LOAN/LO_AD_2_LOAN_14-2_en.pdf',
            effective: '2026-12-25',
          }],
        },
      },
    })
    expect(parsed).not.toBeNull()
    expect(parsed!.country).toBe('at')
    expect(parsed!.aerodromes['LOWW']?.charts[0]?.kind).toBe('ADC')
    expect(parsed!.aerodromes['LOAN']?.charts[0]?.kind).toBe('VAC')
    expect(ATTRIBUTION_SOURCES.some(s => s.name === 'Austro Control')).toBe(true)
  })
})
