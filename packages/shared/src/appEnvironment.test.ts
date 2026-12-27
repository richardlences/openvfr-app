import { describe, expect, it } from 'vitest'
import { appEnvironmentLabel, parseEnvironmentLink, resolveAppEnvironment } from './appEnvironment'

describe('resolveAppEnvironment', () => {
  it('uses the saved choice', () => {
    expect(resolveAppEnvironment({ saved: 'staging', buildDefault: 'production', stagingAvailable: true, customAvailable: false })).toBe('staging')
    expect(resolveAppEnvironment({ saved: 'production', buildDefault: 'staging', stagingAvailable: true, customAvailable: false })).toBe('production')
    expect(resolveAppEnvironment({ saved: 'custom', buildDefault: 'production', stagingAvailable: true, customAvailable: true })).toBe('custom')
  })
  it('falls back to the build default, then production', () => {
    expect(resolveAppEnvironment({ saved: null, buildDefault: 'staging', stagingAvailable: true, customAvailable: false })).toBe('staging')
    expect(resolveAppEnvironment({ saved: undefined, buildDefault: undefined, stagingAvailable: true, customAvailable: false })).toBe('production')
    expect(resolveAppEnvironment({ saved: 'bogus', buildDefault: 'nope', stagingAvailable: true, customAvailable: false })).toBe('production')
  })
  it('never selects staging when the build has no staging api', () => {
    expect(resolveAppEnvironment({ saved: 'staging', buildDefault: 'staging', stagingAvailable: false, customAvailable: false })).toBe('production')
  })
  it('never selects custom when no valid custom URL is stored', () => {
    expect(resolveAppEnvironment({ saved: 'custom', buildDefault: 'production', stagingAvailable: true, customAvailable: false })).toBe('production')
  })
  it('still selects custom when this build has no staging api', () => {
    expect(resolveAppEnvironment({ saved: 'custom', buildDefault: 'production', stagingAvailable: false, customAvailable: true })).toBe('custom')
  })
})

describe('appEnvironmentLabel', () => {
  it('labels all three environments', () => {
    expect(appEnvironmentLabel('production')).toBe('Production')
    expect(appEnvironmentLabel('staging')).toBe('Staging')
    expect(appEnvironmentLabel('custom')).toBe('Custom server')
  })
})

describe('parseEnvironmentLink', () => {
  it('reads openvfr://environment/<id>', () => {
    expect(parseEnvironmentLink('openvfr://environment/staging')).toBe('staging')
    expect(parseEnvironmentLink('openvfr://environment/production')).toBe('production')
    expect(parseEnvironmentLink('OPENVFR://environment/Staging/')).toBe('staging')
    expect(parseEnvironmentLink('openvfr://environment/staging?x=1')).toBe('staging')
  })
  it('ignores other links and unknown environments', () => {
    expect(parseEnvironmentLink(null)).toBeNull()
    expect(parseEnvironmentLink('openvfr://?ad=ESSB')).toBeNull()
    expect(parseEnvironmentLink('openvfr://environment/evil.example.org')).toBeNull()
    expect(parseEnvironmentLink('https://openvfr.org/environment/staging')).toBeNull()
    expect(parseEnvironmentLink('openvfr://environment/')).toBeNull()
  })
  it('never links to the custom environment, whatever URL it carries', () => {
    expect(parseEnvironmentLink('openvfr://environment/custom')).toBeNull()
    expect(parseEnvironmentLink('openvfr://environment/custom/https://evil.example.org')).toBeNull()
  })
})
