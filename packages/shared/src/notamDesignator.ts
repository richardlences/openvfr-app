/**
 * notamDesignator — shared designator-code extraction for NOTAM free text.
 *
 * NMS-API NOTAM text references restricted/danger/prohibited/temporary-reserved
 * areas by designator (e.g. "DANGER AREA ESD873 OPTAND COMPLETELY WITHDRAWN",
 * "TEMPORARY RESTRICTED AREA ESR374 KRAKERED...", "LZP1 MOCHOVCE",
 * "LZTRA4A ACTIVE", "LZTSA1"). European naming convention: 2-letter ICAO
 * country prefix + R(estricted)/D(anger)/P(rohibited)/TRA/TSA + 1-4 digit
 * number + optional sector letter.
 *
 * Used by:
 *  - useNotamAirspaceMatch.ts (web) — matches a designator against a
 *    charted <cc>-airspace.geojson polygon's own `name` property.
 *  - AirspacePopup.tsx (web) — groups ad-hoc regional-NOTAM circles/points
 *    that reference the SAME designator but have no charted polygon yet
 *    (e.g. recurring daily-activation notices for one temporary area,
 *    each published as its own NOTAM number) into a single popup card,
 *    instead of one card per NOTAM number.
 */
import { REGION_ICAO_PREFIXES } from './notamRelevance'

// Known European 2-letter ICAO prefixes (for Prohibited areas, so generic 3-letter
// words ending in P like "SUP12" or "AIP24" are never misread as prohibited areas).
const EURO_PREFIXES = [...new Set(Object.values(REGION_ICAO_PREFIXES).flat())].join('|')

// Optional trailing sector letter: "ESR15A", "EFR143B", "LZP1", "LZTRA4A", "LZTSA1",
// "LKR9", "LKTSA42", "LH-D52", "LH-TRA11A", "LO R 18", "LO D 21".
// Known European prefixes also allow an optional hyphen or space separator (e.g.
// Hungary's "LH-D52", Austria's "LO R 18" / "LO D 21"), and TRA/TSA allows a single
// space between prefix and number ("LZTRA 4A" -> "LZTRA4A").
const DESIGNATOR_RE = new RegExp(
  `\\b([A-Z]{2}[RD]\\d{1,4}[A-Z]?|(?:${EURO_PREFIXES})[\\s-](?:[RDP]|T[RS]A)[\\s-]?\\d{1,4}[A-Z]?|(?:${EURO_PREFIXES})P\\d{1,4}[A-Z]?|[A-Z]{2}T[RS]A\\s?\\d{1,4}[A-Z]?)\\b`,
  'g',
)

export function extractDesignators(text: string): string[] {
  const hits = text.match(DESIGNATOR_RE) ?? []
  return [...new Set(hits.map(h => h.replace(/[\s-]+/g, '')))]
}
