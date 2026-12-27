/**
 * Server selection UI (see ../environment.ts for the rules).
 *
 *  - useEnvironmentSwitch(): the switch flow (sign out first when signed
 *    in, save, ask for a restart). Every environment can be picked,
 *    including a custom server whose URL is typed by hand (this fork's
 *    feature).
 *  - <ServerPickerModal />: the picker itself: the build's backends plus
 *    "Custom server…" with a URL field and a connection test. A Modal, not
 *    an Alert: Android's Alert has at most three buttons.
 *  - useEnvironmentDeepLink(): `openvfr://environment/<id>` asks to switch
 *    (development and opted-in test builds only; production/staging only —
 *    the custom URL can never arrive through a link).
 *  - <EnvironmentBanner />: always visible while running on staging, or
 *    while a switch waits for the restart.
 */
import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { Alert, DevSettings, Linking, Modal, Pressable, Text, TextInput, TouchableOpacity, View } from 'react-native'
import { useSafeAreaInsets } from 'react-native-safe-area-context'
import { MODAL_ORIENTATIONS } from '../utils/modalOrientations'
import { theme, useThemedStyles, type ScaledTheme } from '../styles/theme'
import { parseEnvironmentLink } from '@open-vfr/shared/appEnvironment'
import { API_BASE } from '../config'
import {
  ACTIVE_CUSTOM_API_BASE, ACTIVE_ENVIRONMENT, STAGING_AVAILABLE, appEnvironmentLabel,
  activeServerLabel, nextCustomApiBase, nextEnvironment, nextServerLabel, parseCustomApiBase,
  restartPending, saveEnvironment, subscribeEnvironment, type AppEnvironmentId,
} from '../environment'
import { useAuthContext } from '../context/AuthContext'
import { flushBeforeSignOut } from '../sync/cloudSync'

/** Re-renders when a switch is saved. */
export function useNextEnvironment(): AppEnvironmentId {
  return useSyncExternalStore(subscribeEnvironment, nextEnvironment)
}

export function useRestartPending(): boolean {
  useNextEnvironment()
  return restartPending()
}

/**
 * Base URLs are read once per app start, so a switch needs a fresh start. Dev
 * builds reload the JS bundle; release builds can't restart themselves
 * without an extra native module, so the user closes and reopens the app.
 * Until then the login screen blocks sign-in and the banner says why.
 * `label` names the server to continue on (see nextServerLabel()).
 */
export function promptRestart(label: string): void {
  if (__DEV__) {
    DevSettings.reload()
    return
  }
  Alert.alert(
    'Restart OpenVFR',
    `Close OpenVFR completely (swipe it away in the app switcher) and open it again to continue on ${label}.`,
  )
}

function confirmText(target: AppEnvironmentId, customApiBase: string | undefined, signedIn: boolean): string {
  const name = target === 'custom' ? `custom server ${customApiBase}` : appEnvironmentLabel(target)
  const parts = [
    signedIn
      ? `Accounts are separate per server: you will be signed out here and sign in again on ${name}. Unsynced changes are sent first.`
      : `The app connects to ${name} after a restart.`,
  ]
  if (target === 'staging') {
    parts.push('Staging is for testing. NOTAMs and other data there can be test data: never use it for flight planning.')
  }
  if (target === 'custom') {
    parts.push('Only connect to servers you trust: the app sends your sign-in, routes, aircraft and flight logs to whatever server you pick.')
  }
  return parts.join('\n\n')
}

/** Running the target's server would take a restart (another id, or a custom URL that changed). */
function needsRestart(id: AppEnvironmentId, customApiBase?: string): boolean {
  return id !== ACTIVE_ENVIRONMENT
    || (id === 'custom' && parseCustomApiBase(customApiBase ?? '') !== ACTIVE_CUSTOM_API_BASE)
}

export function useEnvironmentSwitch() {
  const { state, signOut } = useAuthContext()
  const signedIn = state.status === 'authenticated'

  const doSwitch = useCallback(async (target: AppEnvironmentId, customApiBase?: string) => {
    if (signedIn) {
      const flushed = await flushBeforeSignOut()
      if (!flushed) {
        const proceed = await new Promise<boolean>(resolve => Alert.alert(
          'Unsynced changes',
          'Some routes, aircraft, waypoints or flight logs on this device have not reached the cloud yet (no connection?). Switching signs you out and deletes them from this device.',
          [
            { text: 'Cancel', style: 'cancel', onPress: () => resolve(false) },
            { text: 'Switch anyway', style: 'destructive', onPress: () => resolve(true) },
          ],
          { cancelable: true, onDismiss: () => resolve(false) },
        ))
        if (!proceed) return
      }
      await signOut()
    }
    saveEnvironment(target, customApiBase)
    if (needsRestart(target, customApiBase)) promptRestart(nextServerLabel())
  }, [signedIn, signOut])

  /** Ask, then switch. An invalid custom URL, or staging in a build without it, is a no-op. */
  const requestSwitch = useCallback((target: AppEnvironmentId, customApiBase?: string) => {
    if (target === 'staging' && !STAGING_AVAILABLE) return
    // A custom switch without a URL means the custom server already running
    // (the login screen's "Stay on" button while a different custom URL waits).
    const base = target === 'custom'
      ? parseCustomApiBase(customApiBase ?? ACTIVE_CUSTOM_API_BASE)
      : undefined
    if (target === 'custom' && !base) return
    // The server the next start already uses: nothing to ask for.
    if (nextEnvironment() === target && (target !== 'custom' || base === nextCustomApiBase())) {
      if (restartPending()) promptRestart(nextServerLabel())
      else Alert.alert('Server', `Already using ${activeServerLabel()}.`)
      return
    }
    // Back to the server still running: nothing to sign out of or restart.
    if (target === ACTIVE_ENVIRONMENT && (target !== 'custom' || base === ACTIVE_CUSTOM_API_BASE)) {
      saveEnvironment(target, base)
      return
    }
    Alert.alert(`Switch to ${target === 'custom' ? 'custom server' : appEnvironmentLabel(target)}?`, confirmText(target, base, signedIn), [
      { text: 'Cancel', style: 'cancel' },
      { text: 'Switch', style: target === 'production' ? 'default' : 'destructive', onPress: () => { void doSwitch(target, base) } },
    ])
  }, [signedIn, doSwitch])

  return { requestSwitch }
}

/**
 * The deep link is for testers: anyone can send a link, and switching signs the
 * app out. Only production/staging (parseEnvironmentLink rejects everything
 * else); released builds keep only the Settings picker. Development builds,
 * and builds made with EXPO_PUBLIC_ENVIRONMENT_DEEPLINK=1 (e.g. an internal
 * preview profile), also accept `openvfr://environment/<id>`.
 */
const ENVIRONMENT_DEEP_LINK = __DEV__ || process.env.EXPO_PUBLIC_ENVIRONMENT_DEEPLINK === '1'

/** `openvfr://environment/staging` | `/production`: asks before switching. */
export function useEnvironmentDeepLink(): void {
  const { requestSwitch } = useEnvironmentSwitch()
  // Latest callback in a ref: the listener (and the launch URL) must be
  // handled once, not again every time sign-in state changes the callback.
  const requestRef = useRef(requestSwitch)
  requestRef.current = requestSwitch
  useEffect(() => {
    if (!STAGING_AVAILABLE || !ENVIRONMENT_DEEP_LINK) return
    const handle = (url: string | null | undefined) => {
      const target = parseEnvironmentLink(url ?? null)
      if (target) requestRef.current(target)
    }
    Linking.getInitialURL().then(handle).catch(() => {})
    const sub = Linking.addEventListener('url', (e) => handle(e.url))
    return () => sub.remove()
  }, [])
}

/**
 * The server picker: the build's backends, plus a custom server whose URL is
 * typed here. Rendered by the login screen (hidden: logo x7) and Settings
 * (About → Server). Save closes the picker first, then asks; the ask is an
 * Alert, which must not sit on top of a Modal.
 */
export function ServerPickerModal({ visible, onClose }: { visible: boolean; onClose: () => void }) {
  const styles = useThemedStyles(makeStyles)
  const { requestSwitch } = useEnvironmentSwitch()
  useNextEnvironment()  // re-renders when a switch is saved
  const [custom, setCustom] = useState(false)
  const [draft, setDraft] = useState('')
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<string | null>(null)
  const base = parseCustomApiBase(draft)

  // Open fresh: the list, the current custom server as the draft, no test result.
  useEffect(() => {
    if (!visible) return
    setCustom(false)
    setDraft(ACTIVE_ENVIRONMENT === 'custom' ? ACTIVE_CUSTOM_API_BASE : '')
    setTesting(false)
    setTestResult(null)
  }, [visible])

  const pick = (id: AppEnvironmentId, url?: string) => {
    onClose()
    requestSwitch(id, url)
  }

  const testConnection = async () => {
    if (!base || testing) return
    setTesting(true)
    setTestResult(null)
    try {
      const ctrl = new AbortController()
      const timer = setTimeout(() => ctrl.abort(), 8000)
      const res = await fetch(`${base}/health`, { cache: 'no-store', signal: ctrl.signal })
      clearTimeout(timer)
      setTestResult(res.ok ? 'Server reachable' : `Server answered HTTP ${res.status}`)
    } catch {
      setTestResult('No answer from this address')
    } finally {
      setTesting(false)
    }
  }

  const running = ACTIVE_ENVIRONMENT === 'custom'
    ? ACTIVE_CUSTOM_API_BASE
    : `${appEnvironmentLabel(ACTIVE_ENVIRONMENT)} \u00b7 ${API_BASE}`
  const next = nextEnvironment()

  const item = (label: string, onPress: () => void, testID?: string, checked = false) => (
    <TouchableOpacity
      style={styles.item}
      onPress={onPress}
      accessibilityRole="button"
      accessibilityLabel={label}
      testID={testID}
    >
      <Text style={styles.itemText}>{label}{checked ? ' \u2713' : ''}</Text>
    </TouchableOpacity>
  )

  return (
    <Modal
      visible={visible}
      transparent
      animationType="fade"
      onRequestClose={onClose}
      supportedOrientations={MODAL_ORIENTATIONS}
    >
      <Pressable style={styles.backdrop} onPress={onClose} accessibilityLabel="Close" accessibilityRole="button">
        <Pressable style={styles.menu} onPress={() => {}}>
          {!custom ? (
            <>
              <Text style={styles.title}>Server</Text>
              <Text style={styles.hint}>Running on {running}.</Text>
              {item('Production', () => pick('production'), 'server-production', next === 'production')}
              {STAGING_AVAILABLE && item('Staging', () => pick('staging'), 'server-staging', next === 'staging')}
              {item('Custom server\u2026', () => setCustom(true), 'server-custom-open')}
            </>
          ) : (
            <>
              <Text style={styles.title}>Custom server</Text>
              <Text style={styles.hint}>
                The server's own address, e.g. https://openvfr.example.org. Map and aviation data load from the same address under /tiles.
              </Text>
              <TextInput
                style={styles.input}
                value={draft}
                onChangeText={(t) => { setDraft(t); setTestResult(null) }}
                placeholder="https://openvfr.example.org"
                placeholderTextColor={theme.textFaint}
                autoCapitalize="none"
                autoCorrect={false}
                keyboardType="url"
                textContentType="URL"
                autoFocus
                accessibilityLabel="Server address"
                testID="server-custom-url"
              />
              {draft !== '' && !base && (
                <Text style={styles.error}>
                  Enter a valid https:// address (http:// only on this machine or your local network).
                </Text>
              )}
              {testResult && <Text style={styles.result}>{testResult}</Text>}
              <View style={styles.actions}>
                <TouchableOpacity
                  style={[styles.action, (!base || testing) && styles.actionDisabled]}
                  disabled={!base || testing}
                  onPress={() => { void testConnection() }}
                  accessibilityRole="button"
                  testID="server-custom-test"
                >
                  <Text style={styles.actionText}>{testing ? 'Testing\u2026' : 'Test connection'}</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  style={[styles.action, !base && styles.actionDisabled]}
                  disabled={!base}
                  onPress={() => pick('custom', base)}
                  accessibilityRole="button"
                  testID="server-custom-save"
                >
                  <Text style={styles.actionText}>Save</Text>
                </TouchableOpacity>
              </View>
              {item('\u2190 Back', () => setCustom(false), 'server-custom-back')}
            </>
          )}
        </Pressable>
      </Pressable>
    </Modal>
  )
}

/**
 * Thin strip at the top of every screen on staging (or while a switch waits
 * for the restart). Not pressable: it must never cover map controls' touches.
 * A custom server is the operator's own production server, so it gets no
 * permanent warning — only the pending-restart strip.
 */
export function EnvironmentBanner() {
  const insets = useSafeAreaInsets()
  useNextEnvironment()
  const pending = restartPending()
  if (ACTIVE_ENVIRONMENT === 'production' && !pending) return null
  const text = pending
    ? `Restart OpenVFR to switch to ${nextServerLabel()}`
    : 'STAGING \u00b7 test server, not for flight planning'
  return (
    <View
      pointerEvents="none"
      testID="environment-banner"
      style={{
        position: 'absolute', top: 0, left: 0, right: 0, zIndex: 1000, elevation: 1000,
        paddingTop: insets.top, paddingLeft: insets.left, paddingRight: insets.right, backgroundColor: pending ? '#7c2d12' : '#b45309',
      }}
    >
      <Text style={{ color: '#ffffff', fontSize: 11, fontWeight: '700', textAlign: 'center', paddingVertical: 2 }}>
        {text}
      </Text>
    </View>
  )
}

function makeStyles(theme: ScaledTheme) {
  return {
    backdrop: {
      flex:            1,
      justifyContent:  'center',
      alignItems:      'center',
      backgroundColor: 'rgba(0,0,0,0.4)',
      padding:         theme.space4,
    },
    menu: {
      backgroundColor: theme.surfaceSheet,
      borderRadius:    theme.radiusLg,
      borderWidth:     1,
      borderColor:     theme.borderDefault,
      paddingVertical: theme.space2,
      width:           '100%',
      maxWidth:        420,
      maxHeight:       '70%',
    },
    title: {
      color:    theme.textPrimary,
      fontSize: theme.textMd,
      fontWeight: '700',
      paddingHorizontal: theme.space4,
      paddingTop: theme.space2,
    },
    hint: {
      color:    theme.textMuted,
      fontSize: theme.textXs,
      paddingHorizontal: theme.space4,
      paddingBottom: theme.space2,
    },
    item: {
      paddingVertical:   theme.space3,
      paddingHorizontal: theme.space4,
      minHeight:         44,
      justifyContent:    'center',
    },
    itemText: {
      color:    theme.textPrimary,
      fontSize: theme.textSm,
    },
    input: {
      color:             theme.textPrimary,
      backgroundColor:   theme.surfaceBase,
      borderRadius:      theme.radiusSm,
      borderWidth:       1,
      borderColor:       theme.borderSubtle,
      paddingHorizontal: theme.space3,
      paddingVertical:   theme.space2,
      minHeight:         44,
      fontSize:          theme.textSm,
      marginHorizontal:  theme.space4,
      marginTop:         theme.space2,
    },
    error: {
      color:    theme.statusDanger,
      fontSize: theme.textXs,
      paddingHorizontal: theme.space4,
      paddingTop: theme.space2,
    },
    result: {
      color:    theme.textMuted,
      fontSize: theme.textXs,
      paddingHorizontal: theme.space4,
      paddingTop: theme.space2,
    },
    actions: {
      flexDirection:  'row',
      gap:             theme.space2,
      paddingHorizontal: theme.space4,
      paddingTop:      theme.space3,
    },
    action: {
      flex:          1,
      borderRadius:  theme.radiusSm,
      borderWidth:   1,
      borderColor:   theme.borderDefault,
      alignItems:    'center',
      paddingVertical: theme.space2,
      minHeight:     44,
      justifyContent: 'center',
    },
    actionDisabled: { opacity: 0.4 },
    actionText: {
      color:    theme.textPrimary,
      fontSize: theme.textSm,
      fontWeight: '600',
    },
  } as const
}
