import { describe, it, expect } from 'vitest'
import { classifyIcingRisk, parseCrossSectionSample } from './weatherCrossSection'

describe('weatherCrossSection', () => {
  it('classifies icing risk from cloud cover and supercooled temperature', () => {
    expect(classifyIcingRisk(80, 3)).toBe('none')       // above freezing
    expect(classifyIcingRisk(80, -25)).toBe('none')     // too cold (glaciated)
    expect(classifyIcingRisk(40, -6)).toBe('none')      // insufficient moisture
    expect(classifyIcingRisk(60, -4)).toBe('light')     // broken cloud in icing band
    expect(classifyIcingRisk(85, -1)).toBe('light')     // near 0 C
    expect(classifyIcingRisk(85, -6)).toBe('moderate')  // overcast in peak -2..-12 C band
  })

  it('parses Open-Meteo pressure-level cloud layers and explicit freezing_level_height', () => {
    const col = parseCrossSectionSample({
      freezing_level_height: 1524, // 5000 ft
      temperature_925hPa: 4.2,
      cloud_cover_925hPa: 20,      // below 35% threshold -> omitted
      temperature_850hPa: -0.5,
      cloud_cover_850hPa: 65,      // light icing
      temperature_700hPa: -8.0,
      cloud_cover_700hPa: 90,      // moderate icing
      temperature_600hPa: -16.0,
      cloud_cover_600hPa: 45,      // cloud present, no icing (<55%)
    }, 40)

    expect(col.distNm).toBe(40)
    expect(col.freezingLevelFt).toBe(5000)
    expect(col.clouds.map((c) => c.hPa)).toEqual([850, 700, 600])
    expect(col.clouds[0]!.icing).toBe('light')
    expect(col.clouds[1]!.icing).toBe('moderate')
    expect(col.clouds[2]!.icing).toBe('none')
  })

  it('interpolates freezing level from pressure-level temperatures when freezing_level_height is absent', () => {
    const col = parseCrossSectionSample({
      temperature_925hPa: 4.0,     // 2500 ft
      temperature_850hPa: -4.0,    // 4800 ft -> midpoint = 3650 ft
      cloud_cover_925hPa: 0,
      cloud_cover_850hPa: 0,
    }, 10)
    expect(col.freezingLevelFt).toBe(3650)

    // Already freezing at 925 hPa -> 0 ft
    const subZero = parseCrossSectionSample({
      temperature_925hPa: -2.0,
      temperature_850hPa: -6.0,
    }, 20)
    expect(subZero.freezingLevelFt).toBe(0)
  })
})
