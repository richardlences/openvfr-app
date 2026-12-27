/**
 * Which backend the native app talks to: the default ("production") one, an
 * optional second ("staging") one configured at build time, or — in this
 * fork — a "custom" server whose URL is typed in Settings and stored on the
 * device (apps/native/src/environment.ts).
 *
 * Production and staging URLs are baked in at build time, so a deep link can
 * only ever pick one of those two (parseEnvironmentLink deliberately rejects
 * everything else, and the custom URL can never arrive through a link): a
 * link must not be able to talk a user into pointing the app at someone
 * else's server. Pure helpers here; the native app stores the choice and
 * applies it at startup.
 */

export type AppEnvironmentId = 'production' | 'staging' | 'custom'

export const APP_ENVIRONMENT_IDS: readonly AppEnvironmentId[] = ['production', 'staging', 'custom']

export function isAppEnvironmentId(value: unknown): value is AppEnvironmentId {
  return value === 'production' || value === 'staging' || value === 'custom'
}

export function appEnvironmentLabel(id: AppEnvironmentId): string {
  return id === 'staging' ? 'Staging' : id === 'custom' ? 'Custom server' : 'Production'
}

/**
 * The environment to run with: the saved choice when it is still possible,
 * else the build's default, else production. `stagingAvailable` is false in
 * builds without a staging api configured; `customAvailable` is false when no
 * valid custom server URL is stored (self-hosted builds, forks).
 */
export function resolveAppEnvironment(opts: {
  saved: unknown
  buildDefault: unknown
  stagingAvailable: boolean
  customAvailable: boolean
}): AppEnvironmentId {
  const usable = (v: unknown): v is AppEnvironmentId =>
    isAppEnvironmentId(v) && (
      v === 'production'
      || (v === 'staging' && opts.stagingAvailable)
      || (v === 'custom' && opts.customAvailable)
    )
  if (usable(opts.saved)) return opts.saved
  if (usable(opts.buildDefault)) return opts.buildDefault
  return 'production'
}

/**
 * Environment switch deep link: `<scheme>://environment/<id>`, e.g.
 * `openvfr://environment/staging`. Returns null for any other URL —
 * including `custom`, whose URL must be typed by hand in Settings and can
 * never be injected via a link — so callers can ignore everything else.
 */
export function parseEnvironmentLink(url: string | null | undefined, scheme = 'openvfr'): AppEnvironmentId | null {
  if (!url) return null
  const prefix = `${scheme.toLowerCase()}://environment/`
  if (!url.toLowerCase().startsWith(prefix)) return null
  const id = url.slice(prefix.length).split(/[/?#]/)[0]?.toLowerCase()
  return id === 'production' || id === 'staging' ? id : null
}
