/**
 * Backend environment selection: the default backend, an optional second
 * ("staging") backend configured at build time (EXPO_PUBLIC_STAGING_API_BASE),
 * or a custom server whose URL is typed in Settings and stored on this
 * device (this fork's feature; see ServerPickerModal in EnvironmentSwitch.tsx).
 *
 *  - Accounts, sessions and synced data belong to one backend, so switching
 *    signs out first and the next sign-in is against the other backend.
 *  - The choice is read synchronously when this module loads, before
 *    config.ts derives API_BASE & co., and takes effect at the next app
 *    start (restartPending() until then; sign-in is blocked meanwhile).
 *  - Downloaded tiles stay on the device, keyed by their URL: a different
 *    server means fresh downloads (STAGING.tileBase defaults to the same
 *    host; a custom server serves tiles from <its url>/tiles).
 */
import { File, Paths } from 'expo-file-system'
import {
  resolveAppEnvironment, isAppEnvironmentId, appEnvironmentLabel, type AppEnvironmentId,
} from '@open-vfr/shared/appEnvironment'
import { applyUpdateChannel } from './appUpdates'

export type { AppEnvironmentId }
export { appEnvironmentLabel }

const trimUrl = (v: string | undefined): string => (v ?? '').trim().replace(/\/+$/, '')

/** Staging backend, from build-time env. Empty apiBase = no staging in this build. */
export const STAGING = {
  apiBase:     trimUrl(process.env.EXPO_PUBLIC_STAGING_API_BASE),
  /** Empty = same tile host as the default backend. */
  tileBase:    trimUrl(process.env.EXPO_PUBLIC_STAGING_TILE_BASE),
  /** Empty = the staging api. */
  trafficBase: trimUrl(process.env.EXPO_PUBLIC_STAGING_TRAFFIC_BASE),
  /** Operator notices document for this backend (empty = none). */
  statusUrl:   (process.env.EXPO_PUBLIC_STAGING_STATUS_URL ?? '').trim(),
} as const

export const STAGING_AVAILABLE = STAGING.apiBase !== ''

/** EXPO_PUBLIC_DEFAULT_ENVIRONMENT=staging makes a build start on the second backend. */
const BUILD_DEFAULT = process.env.EXPO_PUBLIC_DEFAULT_ENVIRONMENT

// Document directory: removed with the app (unlike the iOS keychain), so a
// reinstall starts from the build's default again.
const STORE_FILE = 'environment.json'

/** `http://` is allowed only for a dev workstation on this machine or the
 *  local network: the app sends the signed-in session and synced data to
 *  whatever host it is pointed at, so anything off-LAN must use `https://`. */
function isLocalHttpHost(hostWithPort: string): boolean {
  const h = hostWithPort.toLowerCase()
  if (h === 'localhost' || h.startsWith('localhost:')) return true
  if (h.startsWith('127.') || h.startsWith('[::1]')) return true
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(:\d+)?$/.exec(h)
  if (!m) return false
  const a = Number(m[1]), b = Number(m[2])
  return a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31)
}

/**
 * A server URL typed into the custom-server dialog, normalized: trimmed, no
 * trailing slash. Accepts `https://host[:port][/path]`, and `http://` only
 * on localhost / loopback / private-LAN addresses (a workstation behind
 * `adb reverse`). Returns '' when the URL is not acceptable.
 */
export function parseCustomApiBase(value: string): string {
  const v = trimUrl(value)
  const m = /^(https?):\/\/([^/?#\s]+)(\/[^\s?#]*)?$/i.exec(v)
  if (!m) return ''
  if (m[1].toLowerCase() === 'http' && !isLocalHttpHost(m[2])) return ''
  return v
}

type StoredEnvironment = { environment?: unknown; customApiBase?: unknown }

function readStored(): { environment: AppEnvironmentId | null; customApiBase: string } {
  try {
    const f = new File(Paths.document, STORE_FILE)
    if (!f.exists) return { environment: null, customApiBase: '' }
    const parsed = JSON.parse(f.textSync()) as StoredEnvironment
    return {
      environment: isAppEnvironmentId(parsed.environment) ? parsed.environment : null,
      customApiBase: typeof parsed.customApiBase === 'string' ? parseCustomApiBase(parsed.customApiBase) : '',
    }
  } catch {
    return { environment: null, customApiBase: '' }
  }
}

const stored = readStored()

/** The custom server URL this process runs with ('' unless it runs on one). */
export const ACTIVE_CUSTOM_API_BASE: string =
  stored.environment === 'custom' && stored.customApiBase !== '' ? stored.customApiBase : ''

/** The environment this app process runs with (fixed until the next start). */
export const ACTIVE_ENVIRONMENT: AppEnvironmentId = resolveAppEnvironment({
  saved: stored.environment,
  buildDefault: BUILD_DEFAULT,
  stagingAvailable: STAGING_AVAILABLE,
  customAvailable: stored.customApiBase !== '',
})

/** The running server, for dialogs: "Production", "Staging" or "custom server <url>". */
export function activeServerLabel(): string {
  return ACTIVE_ENVIRONMENT === 'custom'
    ? `custom server ${ACTIVE_CUSTOM_API_BASE}`
    : appEnvironmentLabel(ACTIVE_ENVIRONMENT)
}

// What the next start will use; changes only through saveEnvironment().
let next: AppEnvironmentId = ACTIVE_ENVIRONMENT
let nextCustom: string = ACTIVE_ENVIRONMENT === 'custom' ? ACTIVE_CUSTOM_API_BASE : ''

/** The environment the next app start will use. */
export function nextEnvironment(): AppEnvironmentId {
  return next
}

/** The custom server URL the next start will use ('' unless it runs on one). */
export function nextCustomApiBase(): string {
  return next === 'custom' ? nextCustom : ''
}

/** The server the next start will use, for dialogs while a switch waits for it. */
export function nextServerLabel(): string {
  const id = nextEnvironment()
  return id === 'custom' ? `custom server ${nextCustom}` : appEnvironmentLabel(id)
}

// The update channel follows the environment (src/appUpdates.ts; custom
// uses the default channel). Also run at startup: repairs a mismatch, e.g. a
// tester already on staging when the first build with updates was installed.
applyUpdateChannel(ACTIVE_ENVIRONMENT)

/** A switch was saved but the app hasn't restarted yet. */
export function restartPending(): boolean {
  return next !== ACTIVE_ENVIRONMENT || (next === 'custom' && ACTIVE_ENVIRONMENT === 'custom' && nextCustom !== ACTIVE_CUSTOM_API_BASE)
}

const listeners = new Set<() => void>()

/** Notified after saveEnvironment() (for useSyncExternalStore). */
export function subscribeEnvironment(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** Persist the choice for the next app start. Callers sign out first. */
export function saveEnvironment(id: AppEnvironmentId, customApiBase?: string): void {
  if (id === 'staging' && !STAGING_AVAILABLE) throw new Error('This build has no staging environment')
  let custom = ''
  if (id === 'custom') {
    custom = parseCustomApiBase(customApiBase ?? '')
    if (!custom) throw new Error('A custom server needs a valid https:// address (http:// only on localhost)')
  }
  const f = new File(Paths.document, STORE_FILE)
  if (f.exists) f.delete()  // same write pattern as offlineCache.ts's sidecar
  const body: StoredEnvironment = { environment: id }
  if (custom) body.customApiBase = custom
  f.writeSync(JSON.stringify(body))
  next = id
  nextCustom = custom
  applyUpdateChannel(id)
  listeners.forEach(l => l())
}
