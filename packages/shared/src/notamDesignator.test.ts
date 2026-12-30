import { describe, it, expect } from 'vitest'
import { extractDesignators } from './notamDesignator'

describe('extractDesignators', () => {
  it('extracts a single designator from real NOTAM free text', () => {
    expect(extractDesignators('DANGER AREA ESD873 OPTAND COMPLETELY WITHDRAWN')).toEqual(['ESD873'])
  })

  it('extracts a temporary-restricted-area designator', () => {
    expect(extractDesignators('TEMPORARY RESTRICTED AREA ESR374 KRAKERED ESTABLISHED')).toEqual(['ESR374'])
  })

  it('dedupes a designator repeated in the same text', () => {
    expect(extractDesignators('ESR448 ACTIVE. SEE ALSO ESR448 NOTE.')).toEqual(['ESR448'])
  })

  it('returns an empty array for text with no designator', () => {
    // Real example: Copenhagen (EKCH) runway-closure NOTAM text -- no
    // designator at all, only an airport ops notice. groupRegionalNotamHits()
    // in AirspacePopup.tsx relies on this returning [] so it falls through
    // to its own lat/lon/radiusNm grouping key instead.
    expect(extractDesignators('RWY 12/30 CLSD BTN RWY 04R/22L AND TWY B DUE TO WIP.')).toEqual([])
  })

  it('does not match a 1-2 digit number without R/D as the third char', () => {
    expect(extractDesignators('SEE AIP ENR 2.2 ITEM 7.')).toEqual([])
  })

  it('extracts Slovak restricted, danger, prohibited, TRA and TSA designators', () => {
    expect(extractDesignators('LZR24 LEST AND LZD1 SKLENE ACT')).toEqual(['LZR24', 'LZD1'])
    expect(extractDesignators('PROHIBITED AREA LZP1 MOCHOVCE AND LZP29 JASLOVSKE BOHUNICE')).toEqual(['LZP1', 'LZP29'])
    expect(extractDesignators('LZTRA4A AND LZTRA 7Y AND LZTSA1 ACT')).toEqual(['LZTRA4A', 'LZTRA7Y', 'LZTSA1'])
  })

  it('extracts Czech, Hungarian, and Austrian designators including hyphenated and space-separated forms', () => {
    expect(extractDesignators('LKR9 PRAHA, LKD8 OTVICE, LKP2 TEMELIN, LKTRA36 AND LKTSA42 ACT')).toEqual([
      'LKR9', 'LKD8', 'LKP2', 'LKTRA36', 'LKTSA42',
    ])
    expect(extractDesignators('LHR1 BUDAPEST, LH-D52 KOSZEG, LHP1 PAKS AND LH-TRA11A ACT')).toEqual([
      'LHR1', 'LHD52', 'LHP1', 'LHTRA11A',
    ])
    expect(extractDesignators('RESTRICTED AREA LO R 18 RHEINDELTA AND LO D 21 LIZUM ACT')).toEqual([
      'LOR18', 'LOD21',
    ])
  })

  it('does not treat generic 3-letter P abbreviations like SUP199 or AIP24 as prohibited areas', () => {
    expect(extractDesignators('SEE SUP199 AND AIP24 AND EXP12.')).toEqual([])
  })
})
