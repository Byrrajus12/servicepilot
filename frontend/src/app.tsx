import { createContext, useContext, useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate, useOutletContext } from 'react-router-dom'
import { ArrowRight, Bot, CalendarDays, ChevronsUpDown, CircleAlert, ExternalLink, Inbox as InboxIcon, LayoutGrid, LogOut, Menu, Moon, PanelLeftClose, PanelLeftOpen, Send, Settings2, Smartphone, Sun, UsersRound, X } from 'lucide-react'
import { api, ApiError, change, clearWorkspace, guidedWorkspace, HUB, sessionKey, setBrowserEmployee, STAFF } from './api'
import { Avatar, Busy, Mark, Problem } from './ui'
import type { Overview as OverviewData, Profile, Workspace } from './types'
import { Inbox } from './inbox'
import { Appointments, Customers, Overview, Advisor } from './operations'
import { Settings } from './settings'
import { Feedback } from './feedback'
import { Outreach } from './lifecycle'
import { Demo } from './demo'
import { Guided } from './guided'

const Theme = createContext({ dark: false, toggle: () => {} })
export function ThemeProvider({ children }: { children: ReactNode }) {
  const [dark, setDark] = useState(() => localStorage.getItem('servicepilot-appearance') === 'dark')
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
    localStorage.setItem('servicepilot-appearance', dark ? 'dark' : 'light')
  }, [dark])
  return <Theme.Provider value={{ dark, toggle: () => setDark(value => !value) }}>{children}</Theme.Provider>
}
export function ThemeButton({ menu = false }: { menu?: boolean }) {
  const { dark, toggle } = useContext(Theme)
  const Icon = dark ? Sun : Moon
  const text = dark ? 'Use light theme' : 'Use dark theme'
  return <button type="button" className={menu ? 'menu-item' : 'icon-button'} title={text} aria-label={text} onClick={toggle}><Icon size={17} />{menu && text}</button>
}
const navigation = [
  { path: '/overview', title: 'Overview', icon: LayoutGrid },
  { path: '/inbox', title: 'Inbox', icon: InboxIcon },
  { path: '/appointments', title: 'Appointments', icon: CalendarDays },
  { path: '/customers', title: 'Customers', icon: UsersRound },
  { path: '/outreach', title: 'Outreach', icon: Send },
  { path: '/advisor', title: 'AI Advisor', icon: Bot },
  { path: '/settings', title: 'Settings', icon: Settings2 },
]
const validPath = /^\/(overview|inbox|appointments|customers|outreach|advisor|settings|demo)(\/|\?|$)/
type WorkspaceContext = { profile: Profile; workspace: Workspace; drafts: Map<string, string> }
export function useWorkspace() { return useOutletContext<WorkspaceContext>() }

function Login({ expired }: { expired: boolean }) {
  const client = useQueryClient()
  const login = useMutation({
    mutationFn: async (form: FormData) => {
      await change<void>(STAFF + '/browser-session', 'POST', {
        dealership: String(form.get('dealership')).trim().toLowerCase(),
        username: String(form.get('username')).trim(), password: form.get('password'),
      })
      return api<Profile>(STAFF + '/me')
    },
    gcTime: 0,
    onSuccess: profile => {
      clearWorkspace(client)
      setBrowserEmployee(profile.id)
      client.setQueryData(sessionKey, profile)
    },
  })
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!login.isPending) login.mutate(new FormData(event.currentTarget))
  }
  return <main className="login-layout">
    <section className="login-main">
      <div className="login-theme"><ThemeButton /></div>
      <form className="login-form" onSubmit={submit}>
        <div className="brand login-brand"><Mark /><strong>ServicePilot</strong></div>
        <h1>Employee sign in</h1>
        <p>{expired ? 'Your session ended. Sign in to continue.' : 'Use your dealership employee account.'}</p>
        <label>Dealership slug<input autoComplete="organization" name="dealership" placeholder="your-dealership" required maxLength={100} /></label>
        <label>Username<input autoComplete="username" name="username" required maxLength={100} /></label>
        <label>Password<input autoComplete="current-password" name="password" type="password" required maxLength={128} /></label>
        {login.error && <Problem error={login.error} compact />}
        <button className="button primary" disabled={login.isPending}>{login.isPending ? 'Signing in…' : 'Sign in'}<ArrowRight size={17} /></button>
      </form>
    </section>
  </main>
}
function Protected() {
  const location = useLocation()
  const client = useQueryClient()
  const session = useQuery({
    queryKey: sessionKey,
    queryFn: async ({ signal }) => {
      try {
        const profile = await api<Profile>(STAFF + '/me', { signal })
        const prior = client.getQueryData<Profile | null>(sessionKey)
        if (prior && prior.id !== profile.id) client.removeQueries({ predicate: query => query.queryKey[0] !== 'session' })
        setBrowserEmployee(profile.id)
        return profile
      } catch (error) {
        if (error instanceof ApiError && (error.status === 401 || (guidedWorkspace() && error.status === 410))) {
          setBrowserEmployee(null)
          return null
        }
        throw error
      }
    },
    staleTime: 30_000,
    refetchInterval: 30_000,
  })
  const destination = validPath.test(location.pathname) ? location.pathname + location.search : '/inbox'
  const hadSession = useRef(false)
  useEffect(() => {
    if (session.data) hadSession.current = true
    else if (session.data === null) client.removeQueries({ predicate: query => query.queryKey[0] !== 'session' })
  }, [client, session.data])
  if (session.data) return <WorkspaceGate key={session.data.id} profile={session.data} />
  if (session.isPending) return <div className="centered"><Busy text="Restoring your session…" /></div>
  if (session.error) return <div className="centered"><Problem error={session.error} retry={() => void session.refetch()} /></div>
  if (guidedWorkspace()) return <Navigate replace to="/experience" />
  if (location.pathname !== '/login') return <Navigate replace to="/login" state={{ destination, expired: hadSession.current }} />
  return <Login expired={Boolean(location.state?.expired)} />
}

function WorkspaceGate({ profile }: { profile: Profile }) {
  const location = useLocation()
  const drafts = useRef(new Map<string, string>())
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      if (!drafts.current.size) return
      event.preventDefault()
      event.returnValue = true
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [])
  const workspace = useQuery({
    queryKey: [HUB + '/workspace'],
    queryFn: ({ signal }) => api<Workspace>(HUB + '/workspace', { signal }),
    staleTime: 60_000,
  })
  if (location.pathname === '/login') {
    const requested = location.state?.destination
    return <Navigate replace to={typeof requested === 'string' && validPath.test(requested) ? requested : '/inbox'} />
  }
  if (!workspace.data) return <div className="centered">{workspace.error
    ? <Problem error={workspace.error} retry={() => void workspace.refetch()} /> : <Busy text="Loading your dealership…" />}</div>
  const context = { workspace: workspace.data, profile, drafts: drafts.current }
  return location.pathname.startsWith('/demo') ? <Outlet context={context} /> : <Shell context={context} />
}

function Shell({ context }: { context: WorkspaceContext }) {
  const { workspace, profile } = context
  const client = useQueryClient()
  const navigate = useNavigate()
  const location = useLocation()
  const [mobile, setMobile] = useState(false)
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('servicepilot-sidebar') === 'collapsed')
  const [offline, setOffline] = useState(!navigator.onLine)
  const account = useRef<HTMLDetailsElement>(null)
  const mobileToggle = useRef<HTMLButtonElement>(null)
  const sidebar = useRef<HTMLElement>(null)
  const shell = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const viewport = window.visualViewport
    if (!viewport) return
    function resize() { shell.current?.style.setProperty('--workspace-viewport', (viewport?.height ?? window.innerHeight) + 'px') }
    resize()
    viewport.addEventListener('resize', resize)
    return () => viewport.removeEventListener('resize', resize)
  }, [])
  function closeNavigation() {
    setMobile(false)
    requestAnimationFrame(() => mobileToggle.current?.focus())
  }
  useEffect(() => {
    if (mobile) sidebar.current?.querySelector<HTMLElement>('nav a.active, nav a')?.focus()
  }, [mobile])
  useEffect(() => {
    const viewport = window.matchMedia('(min-width: 851px)')
    const resize = (event: MediaQueryListEvent) => { if (event.matches) setMobile(false) }
    viewport.addEventListener('change', resize)
    return () => viewport.removeEventListener('change', resize)
  }, [])
  const stats = useQuery({
    queryKey: [HUB + '/overview'],
    queryFn: ({ signal }) => api<OverviewData>(HUB + '/overview', { signal }),
    refetchInterval: 12_000,
  })
  const logout = useMutation({
    mutationFn: () => change<void>(STAFF + '/sessions/current', 'DELETE'),
    onSuccess: () => { navigate(guidedWorkspace() ? '/experience' : '/login', { replace: true }); clearWorkspace(client) },
  })
  useEffect(() => {
    const update = () => setOffline(!navigator.onLine)
    window.addEventListener('online', update)
    window.addEventListener('offline', update)
    return () => { window.removeEventListener('online', update); window.removeEventListener('offline', update) }
  }, [])
  const section = navigation.find(item => location.pathname.startsWith(item.path))?.title ?? 'Inbox'
  return <div ref={shell} className={'app-shell' + (collapsed ? ' nav-collapsed' : '') + (section === 'Inbox' ? ' inbox-shell' : '')}>
    <a className="skip-link" href="#main-content">Skip to content</a>
    {mobile && <button className="mobile-overlay" aria-label="Dismiss navigation" tabIndex={-1} onClick={closeNavigation} />}
    <aside ref={sidebar} id="primary-navigation" className={'sidebar ' + (mobile ? 'sidebar-open' : '')} onKeyDown={event => {
      if (mobile && event.key === 'Escape' && !event.defaultPrevented) closeNavigation()
    }}>
      <div className="sidebar-brand"><NavLink to="/inbox" className="brand" aria-label="ServicePilot" onClick={() => { if (mobile) closeNavigation() }}><Mark /><strong>ServicePilot</strong></NavLink>
          {mobile && <button className="icon-button" aria-label="Close navigation" onClick={closeNavigation}><X size={19} /></button>}
        </div>
      <div className="dealer-chip" title={workspace.name}><Avatar name={workspace.name} small /><div><strong>{workspace.name}</strong></div></div>
      <nav aria-label="Primary">
        {navigation.map(({ path, title, icon: Icon }) => <NavLink to={path} key={path} aria-label={title} title={title} onClick={() => { if (mobile) closeNavigation() }}>
          <Icon size={18} /><span>{title}</span>
        </NavLink>)}
      </nav>
      <div className="sidebar-bottom">
        {workspace.demo_enabled && <a className="demo-launch" href="/demo" target="_blank" rel="noreferrer" aria-label="Customer SMS demo" title="Customer SMS demo"><Smartphone size={17} /><span>Customer SMS demo</span><ExternalLink size={13} /></a>}
        <details className="account-menu" ref={account} onKeyDown={event => {
          if (event.key === 'Escape' && account.current?.open) { event.preventDefault(); account.current?.removeAttribute('open'); account.current?.querySelector('summary')?.focus() }
        }}>
          <summary aria-label={profile.display_name + ' account'}><Avatar name={profile.display_name} small /><div><strong>{profile.display_name}</strong><span>{profile.role === 'manager' ? 'Manager' : 'Service advisor'}</span></div><ChevronsUpDown size={15} /></summary>
          <div className="menu-popup">
            <button className="menu-item" onClick={() => { account.current?.removeAttribute('open'); navigate('/settings') }}><Settings2 size={16} /> Account preferences</button>
            <ThemeButton menu />
            <button className="menu-item" disabled={logout.isPending} onClick={() => logout.mutate()}><LogOut size={16} /> Sign out</button>
            {logout.error && <Problem error={logout.error} compact />}
          </div>
        </details>
      </div>
    </aside>
    <div className="workspace" inert={mobile}>
      <header className="topbar">
        <button ref={mobileToggle} className="icon-button mobile-menu" aria-label="Open navigation" aria-controls="primary-navigation" aria-expanded={mobile} onClick={() => setMobile(true)}><Menu size={21} /></button>
        <button className="icon-button desktop-menu" aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'} onClick={() => {
          localStorage.setItem('servicepilot-sidebar', collapsed ? 'expanded' : 'collapsed')
          setCollapsed(!collapsed)
        }}>{collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}</button>
        {section === 'Inbox' && <span className="mobile-section">Inbox</span>}
        <div className="topbar-actions">
          {guidedWorkspace() && <a className="button secondary" href={guidedWorkspace() ?? '/experience'}
            data-guided-action={section !== 'Inbox' ? 'return' : undefined}><Smartphone size={16} /> Back to demo</a>}
          {!!stats.data?.open_consultations && <NavLink className="attention-link" to="/inbox?filter=attention" aria-label={stats.data.open_consultations + ' open consultations'}><CircleAlert size={15} /><strong>{stats.data.open_consultations}</strong><span>Needs input</span></NavLink>}
          <ThemeButton />
        </div>
      </header>
      {(offline || stats.isRefetchError) && <div className="connection-banner" role="status">Connection interrupted. Showing the last available data.</div>}
      <main id="main-content" className="workspace-content"><Outlet context={context} /></main>
    </div>
  </div>
}
export function App() {
  return <Routes><Route path="feedback" element={<Feedback />} /><Route path="experience/:scenario?" element={<Guided />} /><Route element={<Protected />}>
    <Route index element={<Navigate replace to="/inbox" />} />
    <Route path="login" element={<Navigate replace to="/inbox" />} />
    <Route path="overview" element={<Overview />} />
    <Route path="inbox/:id?" element={<Inbox />} />
    <Route path="appointments" element={<Appointments />} />
    <Route path="customers/:id?" element={<Customers />} />
    <Route path="outreach" element={<Outreach />} />
    <Route path="advisor" element={<Advisor />} />
    <Route path="settings" element={<Settings />} />
    <Route path="demo/:id?" element={<Demo />} />
    <Route path="*" element={<Navigate replace to="/inbox" />} />
  </Route></Routes>
}
