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

describe('Czechia (cz / LKAA) support', () => {
  it('is registered as a supported European region with LK ICAO prefix', () => {
    expect(isSupportedRegion('cz')).toBe(true)
    const cz = EUROPEAN_REGIONS.find(r => r.code === 'cz')
    expect(cz).toBeDefined()
    expect(cz!.name).toBe('Czechia')
    expect(REGION_ICAO_PREFIXES['cz']).toEqual(['LK'])
    expect(regionFromIcao('LKPR')).toBe('cz')
    expect(regionFromIcao('LKTB')).toBe('cz')
    expect(regionsForIcaos(['LKPR', 'LKTB', 'LKMT', 'LKKV'])).toEqual(['cz'])
  })

  it('resolves major Czech aerodromes inside Czechia land outline', () => {
    expect(countryAt(50.1008, 14.2600)).toBe('cz') // LKPR Prague Ruzyne
    expect(countryAt(49.1513, 16.6944)).toBe('cz') // LKTB Brno Turany
    expect(countryAt(49.6963, 18.1111)).toBe('cz') // LKMT Ostrava Mosnov
    expect(countryAt(50.2030, 12.9150)).toBe('cz') // LKKV Karlovy Vary
    expect(countryAt(48.9464, 14.4275)).toBe('cz') // LKCS Ceske Budejovice
  })

  it('scopes country data and regional NOTAMs for Czech and cross-border routes', () => {
    const pragueToOstrava = [
      { name: 'LKPR', lat: 50.1008, lng: 14.2600 },
      { name: 'LKTB', lat: 49.1513, lng: 16.6944 },
      { name: 'LKMT', lat: 49.6963, lng: 18.1111 },
    ]
    expect(countriesInScope({ served: ['se', 'de', 'cz', 'sk'], route: pragueToOstrava, home: 'cz' })).toContain('cz')
    expect(notamRegionsFor({ selected: ['cz'], route: pragueToOstrava })).toEqual(['cz'])
    expect(routeCountriesAlong(pragueToOstrava)).toEqual(['cz'])

    const pragueToBratislava = [
      { name: 'LKPR', lat: 50.1008, lng: 14.2600 },
      { name: 'LKTB', lat: 49.1513, lng: 16.6944 },
      { name: 'LZIB', lat: 48.1700, lng: 17.2128 },
    ]
    expect(routeCountriesAlong(pragueToBratislava)).toEqual(['cz', 'sk'])
    expect(notamRegionsFor({ selected: ['cz'], route: pragueToBratislava })).toEqual(['cz', 'sk'])
  })

  it('auto-selects Czechia for cs-CZ locale when served', () => {
    expect(regionFromLocale('cs-CZ')).toBe('cz')
    const available = [{ code: 'se', name: 'Sweden' }, { code: 'cz', name: 'Czechia' }]
    expect(resolveSelectedCountries([], available, 'cz')).toEqual(['cz'])
  })

  it('covers Czechia in the EGM96 geoid grid', () => {
    const u = geoidHeightM(50.10, 14.26) // Prague (~44 m)
    expect(u).not.toBeNull()
    expect(u!).toBeGreaterThan(38)
    expect(u!).toBeLessThan(52)
  })

  it('parses an ANS CR Czechia charts index and credits ANS CR in attribution sources', () => {
    const parsed = parseChartsIndex({
      schema: 'openvfr.charts/1',
      country: 'cz',
      cycle: '2026-12-24',
      source: { name: 'ANS CR · eAIP & VFR Manual Czech Republic', url: 'https://aim.rlp.cz/', attribution: '© ŘLP ČR, s. p.' },
      display: { document: true, overlay: false },
      aerodromes: {
        LKPR: {
          name: 'PRAHA / Ruzyně',
          info_url: 'https://aim.rlp.cz/ais_data/www_main_control/frm_en_aip.htm',
          charts: [{
            id: 'a2-pr-vfrc_20261224',
            key: 'LKPR-a2-pr-vfrc',
            title: 'VFRC — VFR Arrivals and Departures Chart',
            kind: 'VAC',
            url: 'https://aim.rlp.cz/ais_data/aip/data/valid/a2-pr-vfrc.pdf',
            effective: '2026-12-24',
          }],
        },
        LKBE: {
          name: 'Benešov',
          info_url: 'https://aim.rlp.cz/vfrmanual/actual/lkbe_text_en.html',
          charts: [{
            id: 'ad-lkbe_map_en_20261224',
            key: 'LKBE-ad-lkbe_map_en',
            title: 'VFR Manual Aerodrome Chart (VAC/VOC)',
            kind: 'VAC',
            url: 'https://aim.rlp.cz/vfrmanual/actual/pdf/ad-lkbe_map_en.pdf',
            effective: '2026-12-24',
          }],
        },
      },
    })
    expect(parsed).not.toBeNull()
    expect(parsed!.country).toBe('cz')
    expect(parsed!.aerodromes['LKPR']?.charts[0]?.kind).toBe('VAC')
    expect(parsed!.aerodromes['LKBE']?.charts[0]?.kind).toBe('VAC')
    expect(ATTRIBUTION_SOURCES.some(s => s.url === 'https://aim.rlp.cz/')).toBe(true)
  })
})
