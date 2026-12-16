import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { LockKeyhole, LogOut, UserPlus } from 'lucide-react'
import { client, errorText } from '../services/api'
import { clearDrafts } from '../services/drafts'
import { invalidateSession } from '../services/session'

export type User = { id: string; username: string; role: 'admin' | 'analyst' | 'viewer'; disabled?: boolean }
export type Session = { user: User | null; authentication_enabled: boolean; registration_enabled?: boolean }

export function LoginScreen({ onLogin, mode='signin', registrationEnabled=false, onMode, onHome }: { onLogin: () => void; mode?:'signin'|'signup'; registrationEnabled?:boolean; onMode?:(mode:'signin'|'signup')=>void;onHome?:()=>void }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirmation,setConfirmation]=useState('')
  const signingUp=mode==='signup'
  useEffect(()=>{setPassword('');setConfirmation('');setError('');document.title=`${mode==='signup'?'Create an account':'Sign in'} · Stratum Analytics`},[mode])
  async function submit(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError('')
    if(signingUp&&password!==confirmation){setError('The passwords do not match.');setBusy(false);return}
    try { await client.post(signingUp?'/auth/register':'/auth/login', { username, password }); setPassword('');setConfirmation(''); onLogin() }
    catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  return <main className="login-page"><section className="panel"><div className="auth-brand"><LockKeyhole size={22}/>Stratum Analytics</div><h1>{signingUp?'Create your account':'Sign in to Stratum Analytics'}</h1><p className="muted login-context">{signingUp?'Get a separate workspace for your datasets, queries, and analysis.':'Sign in to upload a CSV, connect a database, or return to your analysis.'}</p>
    {error && <p className="notice error" role="alert">{error}</p>}
    {signingUp&&!registrationEnabled?<p className="notice">Registration is currently unavailable. Sign in with an existing account or ask the administrator for access.</p>:<form onSubmit={submit} className="login-form"><label>Username<input autoComplete="username" value={username} onChange={event => setUsername(event.target.value)} minLength={3} maxLength={64} pattern="[A-Za-z0-9][A-Za-z0-9_.\-]{2,63}" required autoFocus /></label>
      <label>Password<input type="password" autoComplete={signingUp?'new-password':'current-password'} minLength={signingUp?12:1} maxLength={1024} value={password} onChange={event => setPassword(event.target.value)} required /></label>
      {signingUp&&<label>Confirm password<input type="password" autoComplete="new-password" minLength={12} maxLength={1024} required value={confirmation} onChange={event=>setConfirmation(event.target.value)}/></label>}
      <button className="primary" disabled={busy}>{busy?(signingUp?'Creating account…':'Signing in…'):(signingUp?'Create account':'Sign in')}</button></form>}
    {signingUp&&<p className="signup-note">Choose a username and a password of at least 12 characters. This demo uses username accounts, not email accounts. Keep your password safe; contact the administrator if you lose access.</p>}
    <div className="auth-public-links"><button onClick={onHome}>Back to home</button>{(signingUp||registrationEnabled)&&<button onClick={()=>onMode?.(signingUp?'signin':'signup')}>{signingUp?'Already have an account? Sign in':'New here? Create an account'}</button>}</div>
  </section></main>
}

export function Accounts({ session, onChange, datasetId }: { session: Session; onChange: () => void; datasetId?: string }) {
  const [users, setUsers] = useState<User[]>([])
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [role, setRole] = useState('analyst')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  async function refresh() {
    if (session.authentication_enabled && session.user?.role === 'admin') {
      try { setUsers((await client.get<User[]>('/auth/users')).data) } catch (failure) { setError(errorText(failure)) }
    }
  }
  useEffect(() => { void refresh() }, [session.authentication_enabled])
  async function create(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError(''); setNotice('')
    try {
      await client.post(session.authentication_enabled ? '/auth/users' : '/auth/setup', { username, password, ...(session.authentication_enabled ? { role } : {}) })
      setPassword(''); setUsername(''); setNotice('Account created.')
      if (!session.authentication_enabled) onChange()
      else await refresh()
    } catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  async function share(user: User) {
    setError(''); setBusy(true)
    try { await client.post(`/auth/users/${user.id}/datasets`, { dataset_id: datasetId }); setNotice(`A working copy was shared with ${user.username}.`) }
    catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  const [currentPassword, setCurrentPassword] = useState(''), [nextPassword, setNextPassword] = useState('')
  return <section className="panel accounts-panel" aria-label="Account management"><h2>Account settings</h2><div className="account-body">
    <p>Signed in as <strong>{session.user?.username}</strong> · {session.user?.role}</p>
    {error && <p className="notice error" role="alert">{error}</p>}{notice && <p className="notice success" role="status">{notice}</p>}
    {session.user?.role === 'admin' && <><p className="muted">{session.authentication_enabled ? 'Analysts manage their own datasets. Viewers can read datasets shared with them.' : 'Create an administrator account to enable sign-in. Existing local datasets stay in the administrator workspace.'}</p>
      <form className="tool-form" onSubmit={create}><label>Username<input autoComplete="off" value={username} onChange={event => setUsername(event.target.value)} minLength={3} maxLength={64} required /></label><label>Password<input type="password" autoComplete="new-password" minLength={12} maxLength={1024} value={password} onChange={event => setPassword(event.target.value)} required /></label>
        {session.authentication_enabled && <label>Role<select aria-label="Role" value={role} onChange={event => setRole(event.target.value)}><option value="analyst">Analyst</option><option value="viewer">Viewer</option><option value="admin">Administrator</option></select></label>}
        <button disabled={busy}><UserPlus size={15} />{session.authentication_enabled ? 'Create account' : 'Enable accounts'}</button>
      </form>
      {!!users.length && <><h3>Workspace members</h3><p className="muted">Sharing creates an independent copy of the selected working dataset.</p><div className="workflow-list">{users.map(user => <div key={user.id}><span>{user.username} · {user.role}{user.disabled ? ' · disabled' : ''}</span><MemberAccess user={user} self={user.id === session.user?.id} onSaved={async()=>{await refresh();setNotice('Account access updated; affected sessions were revoked.')}} onError={setError} /><button disabled={busy || !datasetId || user.id === session.user?.id} onClick={() => void share(user)}>Share active working copy</button></div>)}</div></>}
    </>}
    {session.authentication_enabled && <details><summary>Change your password</summary><p>Changing your password signs out every session. Sign in again with the new password.</p><form className="tool-form" onSubmit={event=>{event.preventDefault();setBusy(true);setError('');void client.post('/auth/password',{current_password:currentPassword,new_password:nextPassword}).then(()=>{setCurrentPassword('');setNextPassword('');invalidateSession(session.user?.id);onChange()}).catch(failure=>setError(errorText(failure))).finally(()=>setBusy(false))}}><label>Current password<input type="password" autoComplete="current-password" required value={currentPassword} onChange={event=>setCurrentPassword(event.target.value)} /></label><label>New password<input type="password" autoComplete="new-password" minLength={12} maxLength={1024} required value={nextPassword} onChange={event=>setNextPassword(event.target.value)} /></label><button disabled={busy}>Change password and sign out</button></form></details>}
    {session.authentication_enabled && <button onClick={async () => { try { await client.post('/auth/logout'); invalidateSession(session.user?.id); clearDrafts(session.user?.id); for (const key of Object.keys(sessionStorage)) if (key.startsWith('eda-workspace:')) sessionStorage.removeItem(key); onChange() } catch (failure) { setError(errorText(failure)) } }}><LogOut size={15} />Sign out</button>}
  </div></section>
}

function MemberAccess({user,self,onSaved,onError}:{user:User;self:boolean;onSaved:()=>Promise<void>;onError:(message:string)=>void}) {
  const [role,setRole]=useState(user.role),[disabled,setDisabled]=useState(Boolean(user.disabled)),[password,setPassword]=useState(''),[busy,setBusy]=useState(false)
  async function action(path:string,body:unknown,method='post'){setBusy(true);onError('');try{if(method==='patch')await client.patch(path,body);else await client.post(path,body);setPassword('');await onSaved()}catch(failure){onError(errorText(failure))}finally{setBusy(false)}}
  return <details><summary>Manage access for {user.username}</summary><fieldset className="workspace-controls" disabled={busy||self}><div className="tool-form"><label>Role for {user.username}<select aria-label={`Role for ${user.username}`} value={role} onChange={event=>setRole(event.target.value as User['role'])}><option value="viewer">Viewer</option><option value="analyst">Analyst</option><option value="admin">Administrator</option></select></label><label className="check-label"><input type="checkbox" checked={disabled} onChange={event=>setDisabled(event.target.checked)} />Disable {user.username}</label><button onClick={()=>void action(`/auth/users/${user.id}`,{role,disabled},'patch')}>Save access for {user.username}</button><button onClick={()=>void action(`/auth/users/${user.id}/revoke-sessions`,{})}>Revoke sessions for {user.username}</button></div><form className="tool-form" onSubmit={event=>{event.preventDefault();void action(`/auth/users/${user.id}/reset-password`,{new_password:password})}}><label>Reset password for {user.username}<input type="password" minLength={12} maxLength={1024} required autoComplete="new-password" value={password} onChange={event=>setPassword(event.target.value)} /></label><button>Reset password for {user.username}</button></form></fieldset>{self&&<p className="field-hint">Use Change your password for this account. Another administrator can change your role.</p>}</details>
}
