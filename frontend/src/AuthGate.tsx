import { useEffect, useState, type ReactNode, type FormEvent, type CSSProperties } from 'react'
import { Capacitor } from '@capacitor/core'
import { SplashScreen } from '@capacitor/splash-screen'
import {
  biometricUnlockStatus, authenticateBiometricUnlock,
  enableBiometricUnlock, disableBiometricUnlock,
  clearDemoWriteToken, clearSiftingIoCredential,
} from './market-data/secure-credentials'
import {
  authJson, restoreAuthSession, saveAuthSession, logoutTradeSight,
  hasKnownTradeSightUser, hasLocalTradeSightProfile, markReturningUserLaunch,
  type TradeSightUser, type TradeSightWorkspace,
} from './authClient'

type Props = { children: ReactNode }

const inputStyle: CSSProperties = {
  width: '100%', minHeight: 48, borderRadius: 12, border: '1px solid #334155',
  background: '#0b1420', color: '#f8fafc', padding: '0 14px', fontSize: 16,
  boxSizing: 'border-box',
}
const buttonStyle: CSSProperties = {
  width: '100%', minHeight: 48, border: 0, borderRadius: 12,
  background: '#20b486', color: '#04130e', fontWeight: 800, fontSize: 15,
}

export default function AuthGate({ children }: Props) {
  const [ready, setReady] = useState(false)
  const [signedIn, setSignedIn] = useState(false)
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [name, setName] = useState('')
  const [pin, setPin] = useState('')
  const [startingBalance, setStartingBalance] = useState('300000')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [user, setUser] = useState<TradeSightUser | null>(null)
  const [workspaces, setWorkspaces] = useState<TradeSightWorkspace[]>([])
  const [biometricLocked, setBiometricLocked] = useState(false)
  const [startupMessage, setStartupMessage] = useState('Preparing your secure session…')

  const syncDashboardProfileName = (displayName: string, force = false) => {
    const cleanName = String(displayName || '').trim().slice(0, 40)
    if (!cleanName) return
    try {
      const current = window.localStorage.getItem('tradesight-profile-name-v1')?.trim() || ''
      if (force || !current || current.toLowerCase() === 'trader') {
        window.localStorage.setItem('tradesight-profile-name-v1', cleanName)
      }
    } catch {}
  }

  useEffect(() => {
    // The native launch screen is configured not to auto-hide. AuthGate now
    // owns the first visible UI, so dismiss it here rather than waiting for
    // App (which is intentionally not mounted until authentication succeeds).
    if (Capacitor.isNativePlatform()) {
      void SplashScreen.hide().catch((error) => {
        console.warn('TradeSight native splash could not be dismissed by AuthGate:', error)
      })
    }
    let mounted = true
    void (async () => {
      try {
        const localProfileExists = await hasLocalTradeSightProfile()
        if (!localProfileExists) {
          // Android may retain Keystore aliases after app storage is cleared.
          // Remove credentials and biometric gates that no longer belong to a profile.
          await Promise.all([
            disableBiometricUnlock().catch(() => undefined),
            clearDemoWriteToken().catch(() => undefined),
            clearSiftingIoCredential().catch(() => undefined),
          ])
        }
        const biometric = localProfileExists
          ? await biometricUnlockStatus()
          : { enabled: false, available: false }
        if (biometric.enabled) {
          setStartupMessage('Waiting for fingerprint verification…')
          try {
            await authenticateBiometricUnlock()
          } catch {
            if (mounted) {
              setBiometricLocked(true)
              setReady(true)
            }
            return
          }
        }
        setStartupMessage('Restoring your local device profile…')
        const session = await restoreAuthSession()
        if (!mounted) return
        if (session) {
          syncDashboardProfileName(session.user.name)
          setUser(session.user)
          setWorkspaces(session.workspaces)
          setSignedIn(true)
        } else {
          setMode(await hasLocalTradeSightProfile() ? "login" : "register")
        }
      } catch {
        if (mounted) setMessage('Could not restore local data. Create or sign in to the account saved on this device.')
      } finally {
        if (mounted) setReady(true)
      }
    })()
    const handleSignOut = () => {
      void logoutTradeSight().finally(() => {
        setUser(null); setWorkspaces([]); setSignedIn(false); setMessage('You have signed out.')
      })
    }
    const handleExpired = () => {
      setUser(null); setWorkspaces([]); setSignedIn(false)
      setMessage('Your local session ended. Sign in with the name and PIN saved on this device.')
    }
    window.addEventListener('tradesight-sign-out', handleSignOut)
    window.addEventListener('tradesight-auth-expired', handleExpired)
    return () => {
      mounted = false
      window.removeEventListener('tradesight-sign-out', handleSignOut)
      window.removeEventListener('tradesight-auth-expired', handleExpired)
    }
  }, [])

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setMessage('')
    try {
      if (mode === 'register') {
        const amount = Number(startingBalance)
        if (!Number.isFinite(amount) || amount <= 0 || amount > 1_000_000_000_000) {
          throw new Error('Enter a starting balance greater than ₦0 and no more than ₦1 trillion.')
        }
        const result = await authJson('/api/v1/auth/register', {
          name: name.trim(), pin, starting_balance: amount,
        })
        await saveAuthSession(result, result.active_workspace_id)
        syncDashboardProfileName(result.user.name, true)
        setUser(result.user)
        setWorkspaces(result.workspaces || [])
        setSignedIn(true)
      } else {
        const result = await authJson('/api/v1/auth/login', { name: name.trim(), pin })
        markReturningUserLaunch()
        await saveAuthSession(result, result.workspace_migrated ? result.active_workspace_id : undefined)
        syncDashboardProfileName(result.user.name)
        setUser(result.user)
        setWorkspaces(result.workspaces || [])
        setSignedIn(true)
      }
      setPin('')
      setMessage('')
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'TradeSight could not complete this request.')
    } finally { setBusy(false) }
  }

  if (!ready) {
    if (Capacitor.isNativePlatform()) {
      return <main role="status" aria-live="polite" aria-label="TradeSight is restoring your secure session" style={{
        minHeight: '100dvh', display: 'grid', placeItems: 'center', padding: 24,
        boxSizing: 'border-box', background: 'radial-gradient(ellipse at top, #132b3a, #07111d 58%)',
        color: '#e2e8f0', fontFamily: 'Inter,system-ui,sans-serif',
      }}>
        <section style={{ width: '100%', maxWidth: 340, display: 'grid', justifyItems: 'center', textAlign: 'center' }}>
          <div style={{ width: 58, height: 58, display: 'grid', placeItems: 'center', borderRadius: 18, background: '#143b35', color: '#42d6a6', fontSize: 27, fontWeight: 900, boxShadow: '0 10px 36px #0005' }}>T</div>
          <h1 style={{ margin: '18px 0 7px', fontSize: 25, letterSpacing: '.2px' }}>TradeSight</h1>
          <p style={{ margin: '0 0 24px', color: '#9aacc0', fontSize: 13 }}>Your trading workspace</p>
          <div aria-hidden="true" style={{ width: 28, height: 28, borderRadius: '50%', border: '3px solid #294253', borderTopColor: '#42d6a6', animation: 'tradesight-auth-spin .9s linear infinite' }} />
          <p style={{ margin: '18px 0 0', color: '#cbd5e1', fontSize: 14 }}>{startupMessage}</p>
        </section>
        <style>{'@keyframes tradesight-auth-spin { to { transform: rotate(360deg); } }'}</style>
      </main>
    }
    if (hasKnownTradeSightUser()) {
      return <main role="status" aria-live="polite" style={{ minHeight: '100dvh', display: 'grid', placeItems: 'center', background: '#07111d', color: '#cbd5e1' }}>Restoring TradeSight…</main>
    }
    return <main style={{ minHeight: '100dvh', display: 'grid', placeItems: 'center', background: '#07111d', color: '#cbd5e1' }}>Loading TradeSight…</main>
  }

  if (biometricLocked) {
    return <main style={{ minHeight: '100dvh', display: 'grid', placeItems: 'center', padding: 20, background: '#07111d', color: '#e2e8f0', fontFamily: 'Inter,system-ui,sans-serif' }}>
      <section style={{ width: '100%', maxWidth: 380, padding: 24, borderRadius: 22, border: '1px solid #24384b', background: '#0b1724', textAlign: 'center' }}>
        <div style={{ fontSize: 42, marginBottom: 12 }}>◉</div>
        <h1 style={{ fontSize: 23 }}>Unlock TradeSight</h1>
        <p style={{ color: '#9aacc0', lineHeight: 1.5 }}>Use your enrolled fingerprint to restore this device’s secure session.</p>
        <button type="button" style={buttonStyle} onClick={async () => {
          setBusy(true); setMessage('')
          try {
            await authenticateBiometricUnlock()
            const session = await restoreAuthSession()
            if (session) {
              syncDashboardProfileName(session.user.name)
              setUser(session.user)
              setWorkspaces(session.workspaces)
              setSignedIn(true)
            } else {
              setMode(await hasLocalTradeSightProfile() ? "login" : "register")
              setBiometricLocked(false)
            }
          } catch (error) {
            setMessage(error instanceof Error ? error.message : 'Fingerprint unlock failed.')
          } finally { setBusy(false) }
        }}>{busy ? 'Verifying…' : 'Unlock with fingerprint'}</button>
        <button type="button" onClick={async () => {
          try { await disableBiometricUnlock() } catch {}
          setBiometricLocked(false)
          setMessage('Fingerprint unlock disabled on this device. Sign in with your name and PIN.')
        }} style={{ marginTop: 12, width: '100%', minHeight: 44, border: '1px solid #334155', borderRadius: 12, background: 'transparent', color: '#cbd5e1', fontWeight: 700 }}>Use PIN instead</button>
        {message ? <p role="status" style={{ color: '#fbbf24', fontSize: 13 }}>{message}</p> : null}
      </section>
    </main>
  }

  if (signedIn) {
    return <div data-tradesight-user={user?.id || ''} data-workspace-count={workspaces.length}>{children}</div>
  }

  return <main style={{ minHeight: '100dvh', display: 'grid', placeItems: 'center', padding: 20, background: 'radial-gradient(ellipse at top, #132b3a, #07111d 55%)', color: '#e2e8f0', fontFamily: 'Inter,system-ui,sans-serif' }}>
    <section style={{ width: '100%', maxWidth: 420, padding: 24, borderRadius: 22, border: '1px solid #24384b', background: '#0b1724', boxShadow: '0 24px 80px #0008' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 26 }}>
        <div style={{ width: 46, height: 46, borderRadius: 14, display: 'grid', placeItems: 'center', background: '#143b35', color: '#42d6a6', fontWeight: 900, fontSize: 20 }}>T</div>
        <div><div style={{ fontSize: 20, fontWeight: 900, letterSpacing: '.2px' }}>TradeSight</div><div style={{ color: '#94a3b8', fontSize: 12 }}>Your trading workspace</div></div>
      </div>
      <div style={{ display: 'flex', padding: 4, gap: 4, borderRadius: 12, background: '#111f2e', marginBottom: 22 }}>
        <button type="button" onClick={() => { setMode('login'); setMessage('') }} style={{ flex: 1, minHeight: 40, border: 0, borderRadius: 9, background: mode === 'login' ? '#24394a' : 'transparent', color: '#f8fafc', fontWeight: 700 }}>Sign in</button>
        <button type="button" onClick={() => { setMode('register'); setMessage('') }} style={{ flex: 1, minHeight: 40, border: 0, borderRadius: 9, background: mode === 'register' ? '#24394a' : 'transparent', color: '#f8fafc', fontWeight: 700 }}>Create account</button>
      </div>
      <h1 style={{ margin: '0 0 8px', fontSize: 24 }}>{mode === 'login' ? 'Welcome back' : 'Create your account'}</h1>
      <p style={{ color: '#9aacc0', lineHeight: 1.55, margin: '0 0 20px', fontSize: 13 }}>
        {mode === 'login' ? 'Sign in with the name and 4-digit PIN saved on this device.' : 'Your profile, PIN, workspaces and demo account are stored on this phone. No email or cloud account required.'}
      </p>
      <form onSubmit={submit} style={{ display: 'grid', gap: 14 }}>
        <label style={{ display: 'grid', gap: 7, fontSize: 13, color: '#cbd5e1', fontWeight: 700 }}>
          Name
          <input style={inputStyle} autoComplete="name" value={name} onChange={e => setName(e.target.value)} placeholder="Enter your name" maxLength={40} required />
        </label>
        <label style={{ display: 'grid', gap: 7, fontSize: 13, color: '#cbd5e1', fontWeight: 700 }}>
          4-digit PIN
          <input style={inputStyle} type="password" inputMode="numeric" autoComplete={mode === 'register' ? 'new-password' : 'current-password'} pattern="[0-9]{4}" minLength={4} maxLength={4} value={pin} onChange={e => setPin(e.target.value.replace(/\D/g, '').slice(0, 4))} placeholder="••••" required />
        </label>
        {mode === 'register' && <label style={{ display: 'grid', gap: 7, fontSize: 13, color: '#cbd5e1', fontWeight: 700 }}>
          Starting demo balance (NGN)
          <input style={inputStyle} type="number" inputMode="decimal" min="1" max="1000000000000" value={startingBalance} onChange={e => setStartingBalance(e.target.value)} required />
          <small style={{ color: '#8496aa', lineHeight: 1.45, fontWeight: 400 }}>Your demo account will start with this amount and be stored only on this device. Android Clear storage removes it.</small>
        </label>}
        <button type="submit" disabled={busy} style={{ ...buttonStyle, opacity: busy ? .65 : 1, marginTop: 6 }}>{busy ? 'Please wait…' : mode === 'login' ? 'Sign in securely' : 'Create TradeSight account'}</button>
      </form>
      {message ? <p role="status" style={{ margin: '16px 0 0', color: '#fbbf24', fontSize: 13, lineHeight: 1.5 }}>{message}</p> : null}
      <p style={{ color: '#73869b', fontSize: 11, lineHeight: 1.5, margin: '18px 0 0' }}>Your 4-digit PIN protects this device profile. There is no email or server-based recovery. Export a backup before clearing app storage or changing phones.</p>
    </section>
  </main>
}

export function SignOutButton() {
  return <button type="button" className="refresh" onClick={() => window.dispatchEvent(new Event('tradesight-sign-out'))}>Sign out</button>
}

export function BiometricUnlockControl() {
  const [status, setStatus] = useState({ enabled: false, available: false })
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  useEffect(() => {
    if (!Capacitor.isNativePlatform() || Capacitor.getPlatform() !== 'android') return
    void biometricUnlockStatus().then(setStatus).catch(() => setMessage('Fingerprint status is unavailable.'))
  }, [])

  if (!Capacitor.isNativePlatform() || Capacitor.getPlatform() !== 'android') return null

  const toggle = async () => {
    setBusy(true); setMessage('')
    try {
      if (status.enabled) {
        await disableBiometricUnlock()
        setStatus(current => ({ ...current, enabled: false }))
        setMessage('Fingerprint unlock disabled. Name and PIN sign-in remain active.')
      } else {
        await enableBiometricUnlock()
        setStatus(current => ({ ...current, enabled: true }))
        setMessage('Fingerprint unlock enabled on this device.')
      }
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Could not update fingerprint unlock.')
    } finally { setBusy(false) }
  }

  return <div className="settings-group">
    <span>Fingerprint unlock</span>
    <p className="muted">{status.available
      ? status.enabled ? 'Enabled. This Android device can unlock the local TradeSight profile with its enrolled fingerprint.' : 'Use the enrolled fingerprint to unlock TradeSight on this Android device.'
      : 'No supported, enrolled fingerprint was detected on this device.'}</p>
    <button type="button" className="refresh" disabled={!status.available || busy} onClick={() => void toggle()}>
      {busy ? 'Verifying…' : status.enabled ? 'Disable fingerprint unlock' : 'Enable fingerprint unlock'}
    </button>
    {message ? <p className="muted" role="status">{message}</p> : null}
  </div>
}

