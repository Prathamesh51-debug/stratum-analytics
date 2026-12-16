import { Activity, Layers3, BarChart3, ChevronRight, Database, GitMerge, LayoutDashboard, Menu, MessageSquare, PanelLeftClose, ShieldCheck, SlidersHorizontal, Table2, TerminalSquare, UserRound, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import type { Session } from './Accounts'
import type { Health } from '../types'

export const destinations = [
  { id: 'overview', label: 'Overview', title: 'Analytics overview', description: 'Understand your data before making a decision.', icon: LayoutDashboard, viewer: true },
  { id: 'data', label: 'Data preview', title: 'Data preview', description: 'Inspect the working data. Search records and review the source values.', icon: Table2, viewer: true },
  { id: 'cleaning', label: 'Clean data', title: 'Clean data', description: 'Review a change, apply it to the working copy, and undo it when needed.', icon: SlidersHorizontal },
  { id: 'analysis', label: 'Analyst & canvas', title: 'Analyst & canvas', description: 'Ask a question, inspect the evidence, and build your analysis canvas.', icon: MessageSquare },
  { id: 'sql', label: 'SQL workspace', title: 'SQL workspace', description: 'Query your uploaded tables or an approved PostgreSQL reporting source.', icon: TerminalSquare },
  { id: 'joins', label: 'Join datasets', title: 'Join datasets', description: 'Check matching keys and reconcile totals before combining your data.', icon: GitMerge },
  { id: 'reports', label: 'Business reports', title: 'Business reports', description: 'Define your metrics, validate the data, and save a repeatable report.', icon: BarChart3 },
  { id: 'metrics', label: 'Metric library', title: 'Metric library', description: 'Define a shared KPI, inspect contributing records, and reconcile the result.', icon: BarChart3 },
  { id: 'decisions', label: 'Decisions & evidence', title: 'Decisions & evidence', description: 'Explain business changes and track decisions, outcomes, and customer acceptance.', icon: ShieldCheck },
  { id: 'deployment', label: 'Deployment controls', title: 'Deployment controls', description: 'Inspect service readiness, manage customer connections, and verify recovery.', icon: Database, admin: true },
  { id: 'activity', label: 'Jobs & activity', title: 'Jobs & activity', description: 'Follow report jobs, inspect activity, and verify analytical calculations.', icon: Activity },
] as const
export type View = typeof destinations[number]['id'] | 'accounts'
export function readView(viewer: boolean): View {
  const route = window.location.hash.slice(1)
  if (route === 'accounts') return route
  return destinations.find(item => item.id === route && (!viewer || ('viewer' in item && item.viewer)))?.id ?? 'overview'
}

export function AppShell({ children, view, onNavigate, menuOpen, onMenu, session, health, datasetCount }: {
  children: ReactNode; view: View; onNavigate: (view: View) => void; menuOpen: boolean; onMenu: (open: boolean) => void
  session: Session; health?: Health; datasetCount: number
}) {
  const current = destinations.find(item => item.id === view)
  const viewer = session.user?.role === 'viewer'
  const menuButton = useRef<HTMLButtonElement>(null)
  function dismissMenu() { onMenu(false); window.requestAnimationFrame(() => menuButton.current?.focus()) }
  const sidebar = useRef<HTMLElement>(null)
  const [mobile, setMobile] = useState(() => window.matchMedia('(max-width: 860px)').matches)
  useEffect(() => {
    const query = window.matchMedia('(max-width: 860px)')
    const changed = () => { setMobile(query.matches); if (!query.matches) onMenu(false) }
    query.addEventListener('change', changed)
    return () => query.removeEventListener('change', changed)
  }, [onMenu])
  useEffect(() => { if (sidebar.current) sidebar.current.inert = mobile && !menuOpen }, [mobile, menuOpen])
  useEffect(() => {
    if (!menuOpen) return
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const close = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { onMenu(false); menuButton.current?.focus() }
      if (event.key === 'Tab') {
        const links = [...document.querySelectorAll<HTMLElement>('#app-navigation a, #app-navigation button')]
        const first = links[0], last = links[links.length - 1]
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
      }
    }
    document.getElementById('app-navigation')?.querySelector<HTMLElement>('a')?.focus()
    window.addEventListener('keydown', close)
    return () => { document.body.style.overflow = previousOverflow; window.removeEventListener('keydown', close) }
  }, [menuOpen, onMenu])
  return <div className="app-shell">
    <a className="skip-main" href="#main-content" onClick={event => { event.preventDefault(); document.getElementById('main-content')?.focus() }}>Skip to content</a>
    <header className="app-header">
      <div className="header-start"><button ref={menuButton} className="mobile-menu icon-button" aria-label={menuOpen ? 'Close navigation' : 'Open navigation'} aria-expanded={menuOpen} aria-controls="app-navigation" onClick={() => onMenu(!menuOpen)}>{menuOpen ? <X size={20} /> : <Menu size={20} />}</button>
        <a className="brand" href="#overview" onClick={() => onNavigate('overview')} aria-label="Stratum Analytics workspace"><span className="brand-mark"><Layers3 size={21} /></span><span>Stratum Analytics</span></a>
        <span className="header-divider" /><span className="header-location">Analytics workspace <ChevronRight size={14} /> <strong>{view === 'accounts' ? 'Accounts and access' : current?.label}</strong></span>
      </div>
      <div className="header-end"><span className={`connection-pill ${health ? 'connected' : ''}`} title={health?.analyst === 'openai' ? `OpenAI model: ${health.model}. Provider access is verified when you ask a question.` : undefined}><i />{health?.analyst === 'openai' ? health.model === 'gpt-6-luna' ? 'GPT-6 Luna' : health.model || 'OpenAI analysis' : health ? 'Local analysis' : 'Connecting'}</span>
        <button className={`account-trigger ${view === 'accounts' ? 'selected' : ''}`} aria-label="Accounts and access" aria-pressed={view === 'accounts'} onClick={() => onNavigate('accounts')}><span className="avatar"><UserRound size={17} /></span><span className="account-name">{session.user?.username}<small>{session.user?.role === 'admin' ? 'Administrator' : session.user?.role}</small></span><ChevronRight size={14} /></button>
      </div>
    </header>
    {menuOpen && <button className="nav-scrim" aria-label="Close navigation overlay" onClick={dismissMenu} />}
    <aside ref={sidebar} className={`app-sidebar ${menuOpen ? 'is-open' : ''}`} id="app-navigation">
      <div className="sidebar-intro"><Database size={19} /><div>Your workspace<small>{datasetCount} saved dataset{datasetCount === 1 ? '' : 's'}</small></div><button className="mobile-menu icon-button" aria-label="Close navigation" onClick={dismissMenu}><PanelLeftClose size={18} /></button></div>
      <nav aria-label="Main navigation">{destinations.filter(item => (!viewer || ('viewer' in item && item.viewer)) && (!('admin' in item && item.admin) || session.user?.role === 'admin')).map((item, index) => <a key={item.id} href={`#${item.id}`} aria-current={view === item.id ? 'page' : undefined} className={index === 4 ? 'nav-group-start' : ''} onClick={() => onNavigate(item.id)}><item.icon size={18} /><span>{item.label}</span>{view === item.id && <ChevronRight className="nav-indicator" size={14} />}</a>)}</nav>
      <div className="sidebar-footer"><ShieldCheck size={18} /><div>Originals preserved<p>Cleaning updates your working copy.</p></div></div>
    </aside>
    <main className="app-main" id="main-content" tabIndex={-1}>{children}</main>
  </div>
}
