/**
 * The GeoJSON file URIs the map sources get (geoJsonCache.mapDataUri): a file that is not a FeatureCollection
 * must never be handed to MapLibre Native — it reads the file itself, so a broken one makes the whole source
 * silently empty (no error anywhere on the map side). The parsed loaders already protect themselves
 * (loadLocalOnce); these tests pin the same rule for the map path: a broken stored copy is discarded and the
 * network copy served instead, a truncated download is refused, and a leftover broken map-cache file of the
 * current version is re-downloaded. The native modules are mocked (in-memory file system).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

const disk = new Map<string, string>()
let downloadBody = ''
/** fileName -> URI (null = none) */
let storedCurrent: Record<string, string | null> = {}
let storedOld: Record<string, string | null> = {}

const FC = '{"type":"FeatureCollection","features":[{"type":"Feature","geometry":{"type":"Point","coordinates":[18,59]},"properties":{"icao":"ESSB"}}]}'

vi.mock('react-native', () => ({ AppState: { currentState: 'active', addEventListener: () => ({ remove() {} }) } }))
vi.mock('./connectivity', () => ({ onTileHostOnline: () => () => {} }))

vi.mock('expo-file-system', () => {
  const join = (...p: Array<string | { uri: string }>) => {
    const [head, ...rest] = p.map(x => (typeof x === 'string' ? x : x.uri))
    return [head.replace(/\/+$/, ''), ...rest.map(r => r.replace(/^\/+|\/+$/g, ''))].join('/')
  }
  class Directory {
    uri: string
    constructor(...p: Array<string | { uri: string }>) { this.uri = join(...p) }
    get exists() { return disk.has(this.uri + '/.dir') }
    create() { disk.set(this.uri + '/.dir', '') }
    list() {
      const names = new Set<string>()
      for (const k of disk.keys()) if (k.startsWith(this.uri + '/') && !k.endsWith('/.dir')) names.add(k.slice(this.uri.length + 1).split('/')[0])
      return [...names].map(n => new File(this, n))
    }
  }
  class File {
    uri: string
    name: string
    constructor(...p: Array<string | { uri: string }>) { this.uri = join(...p); this.name = this.uri.split('/').pop()! }
    get exists() { return disk.has(this.uri) }
    get size() { return disk.get(this.uri)?.length ?? 0 }
    get modificationTime() { return 1 }
    delete() { disk.delete(this.uri) }
    writeSync(t: string) { disk.set(this.uri, t) }
    async text() { return disk.get(this.uri) ?? '' }
    moveSync(to: File) { disk.set(to.uri, disk.get(this.uri)!); disk.delete(this.uri) }
    copySync(to: File) { disk.set(to.uri, disk.get(this.uri)!) }
  }
  return { File, Directory, Paths: { document: { uri: 'file:///doc' }, cache: { uri: 'file:///cache' } }, FileMode: { ReadWrite: 'rw' } }
})

vi.mock('../config', () => ({
  TILE_BASE: 'https://tiles.example',
  onTileDataChange: () => () => {},
  tileFileUrl: (n: string) => `https://tiles.example/${n}`,
  tileFileUrlReady: async (n: string) => `https://tiles.example/${n}`,
}))

vi.mock('@open-vfr/shared/tileManifest', () => ({
  onTileManifestChanged: () => () => {},
  waitForTileManifest: async () => {},
  getCachedTileManifest: () => manifest,
}))

let manifest: { files: Record<string, { sha256: string; bytes: number }> } = { files: {} }

vi.mock('@open-vfr/shared/dailyUsePlan', () => ({ configureDailyUsePlans: () => {}, invalidateDailyUsePlans: () => {} }))
vi.mock('@open-vfr/shared/fetchWithRetry', () => ({ fetchWithRetry: vi.fn() }))
vi.mock('@open-vfr/shared/geojsonText', () => ({ joinFeatureCollectionTexts: (texts: string[]) => texts.join('') }))
vi.mock('@open-vfr/shared/countryScope', () => ({ retainRecentCountries: () => ({ lastSeen: {}, countries: [] }) }))
vi.mock('@open-vfr/shared/countryData', () => ({
  countryDatasetFile: (cc: string, key: string) => (key === 'aerodromeDetails' ? `${cc}-aerodrome-details.geojson` : `${cc}-${key}.geojson`),
  getActiveCountries: () => ['se'],
  getSafetyCountries: () => ['se'],
  mergeFeatureCollections: (...fcs: object[]) => fcs[0]!,
  onActiveCountriesChange: () => () => {},
  onSafetyCountriesChange: () => () => {},
}))

const discardStored = vi.fn()
const downloadWithStallGuard = vi.fn(async (_url: string, dest: { writeSync: (t: string) => void }) => {
  dest.writeSync(downloadBody)
})
vi.mock('./offlineCache', () => ({
  currentLocalUri: (fileName: string) => storedCurrent[fileName] ?? null,
  localUriIfCached: (fileName: string) => storedOld[fileName] ?? null,
  discardStored: (...a: unknown[]) => discardStored(...a),
  downloadWithStallGuard: (...a: unknown[]) => downloadWithStallGuard(...a),
  onDeviceDataChange: () => () => {},
  readLocalJson: async () => null,
}))

let mapDataUri!: (key: string, countries: readonly string[]) => Promise<string | null>

beforeEach(async () => {
  vi.resetModules()
  disk.clear()
  downloadBody = ''
  storedCurrent = {}
  storedOld = {}
  manifest = { files: {} }
  discardStored.mockClear()
  downloadWithStallGuard.mockClear()
  ;({ mapDataUri } = await import('./geoJsonCache'))
})

describe('mapDataUri: only a real FeatureCollection reaches the map', () => {
  it('a valid stored copy is served without a download', async () => {
    disk.set('file:///doc/ovfr-offline/se-aerodromes.geojson', FC)
    storedCurrent['se-aerodromes.geojson'] = 'file:///doc/ovfr-offline/se-aerodromes.geojson'
    const uri = await mapDataUri('aerodromes', ['se'])
    expect(downloadWithStallGuard).not.toHaveBeenCalled()
    expect(discardStored).not.toHaveBeenCalled()
    expect(uri).toMatch(/^file:\/\/\/cache\/ovfr-map\/L.+se-aerodromes\.geojson$/)
    expect(JSON.parse(disk.get(uri!)!)).toHaveProperty('features')
  })

  it('a truncated stored copy is discarded and the network copy serves the map instead', async () => {
    disk.set('file:///doc/ovfr-offline/se-aerodromes.geojson', '{"type":"FeatureColl')
    storedCurrent['se-aerodromes.geojson'] = 'file:///doc/ovfr-offline/se-aerodromes.geojson'
    downloadBody = FC
    manifest.files['se-aerodromes.geojson'] = { sha256: 'aabbccddeeff0011', bytes: FC.length }
    const uri = await mapDataUri('aerodromes', ['se'])
    expect(downloadWithStallGuard).toHaveBeenCalledTimes(1)
    expect((downloadWithStallGuard.mock.calls[0] as unknown[])[0]).toBe('https://tiles.example/se-aerodromes.geojson')
    expect(discardStored).toHaveBeenCalledWith('se-aerodromes.geojson', expect.stringContaining('FeatureCollection'))
    expect(uri).toBe('file:///cache/ovfr-map/aabbccddeeff-se-aerodromes.geojson')
    expect(JSON.parse(disk.get(uri!)!)).toHaveProperty('features')
  })

  it('a download shorter than the manifest says is refused, not cached and not served', async () => {
    downloadBody = FC.slice(0, 20)
    manifest.files['se-aerodromes.geojson'] = { sha256: 'aabbccddeeff0011', bytes: FC.length }
    const uri = await mapDataUri('aerodromes', ['se'])
    expect(uri).toBeNull()
    expect([...disk.keys()].filter(k => k.includes('se-aerodromes.geojson'))).toEqual([])
  })

  it('a leftover map-cache file of the current version that is broken is re-downloaded', async () => {
    disk.set('file:///cache/ovfr-map/aabbccddeeff-se-aerodromes.geojson', '<html>not geojson</html>')
    downloadBody = FC
    manifest.files['se-aerodromes.geojson'] = { sha256: 'aabbccddeeff0011', bytes: FC.length }
    const uri = await mapDataUri('aerodromes', ['se'])
    expect(uri).toBe('file:///cache/ovfr-map/aabbccddeeff-se-aerodromes.geojson')
    expect(JSON.parse(disk.get(uri!)!)).toHaveProperty('features')
  })

  it('an optional file with no published version serves nothing when the old stored copy is broken', async () => {
    disk.set('file:///doc/ovfr-offline/se-aerodrome-details.geojson', '{"type"')
    storedOld['se-aerodrome-details.geojson'] = 'file:///doc/ovfr-offline/se-aerodrome-details.geojson'
    const uri = await mapDataUri('aerodromeDetails', ['se'])
    expect(uri).toBeNull()
    expect(discardStored).toHaveBeenCalledWith('se-aerodrome-details.geojson', expect.stringContaining('FeatureCollection'))
  })
})
