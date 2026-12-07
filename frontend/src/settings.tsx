import { useState } from 'react'
import type { FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Plus, Trash2 } from 'lucide-react'
import { api, ApiError, change, STAFF, useStaffPages, useWrite } from './api'
import { ThemeButton, useWorkspace } from './app'
import type { Employee, ServiceSettings } from './types'
import { Avatar, Busy, Empty, LoadMore, PageHeading, Panel, Problem } from './ui'

const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const sections = [
  ['profile', 'Profile and appearance'], ['employees', 'Employee accounts'], ['services', 'Service catalog'],
  ['policies', 'Dealership policies'], ['hours', 'Hours and closures'],
] as const
type SettingsSection = typeof sections[number][0]

export function Settings() {
  const { profile, workspace } = useWorkspace()
  const [section, setSection] = useState<SettingsSection>('profile')
  const manager = profile.role === 'manager'
  const hours = <Panel title="Operating hours">
    <div className="section-body"><strong>{workspace.service_days.map(day => days[day]).join(', ')}</strong>
      <p>{workspace.opens_at.slice(0, 5)}–{workspace.closes_at.slice(0, 5)} · {workspace.timezone}</p></div>
  </Panel>
  return <div className="page settings-page">
    <PageHeading title="Settings" />
    <div className="settings-layout">
      <nav className="settings-nav" aria-label="Settings sections">
        {sections.filter(([id]) => manager || id === 'profile' || id === 'hours').map(([id, label]) =>
          <button key={id} type="button" aria-current={section === id ? 'true' : undefined} onClick={() => setSection(id)}>{label}</button>)}
      </nav>
      <div className="settings-content">
        <div hidden={section !== 'profile'}>
          <Panel title="My profile" action={<ThemeButton />}>
            <div className="profile-block"><Avatar name={profile.display_name} /><div><strong>{profile.display_name}</strong><p>{profile.username} · {manager ? 'Manager' : 'Service advisor'}</p></div></div>
          </Panel>
        </div>
        <div hidden={section !== 'hours'}>{hours}</div>
        {manager && <>
          <div hidden={section !== 'employees'}><Employees /></div>
          <div hidden={section === 'profile' || section === 'employees'}><Catalog section={section} showSection={setSection} /></div>
        </>}
      </div>
    </div>
  </div>
}

function Employees() {
  const { profile } = useWorkspace()
  const path = STAFF + '/employees'
  const accounts = useStaffPages<Employee>(path)
  const create = useWrite<Employee, FormData>(data => change(path, 'POST', {
    display_name: data.get('display_name'), username: data.get('username'), role: data.get('role'), password: data.get('password'),
  }), [path])
  const edit = useWrite<Employee, Employee>(employee => change(path + '/' + employee.id, 'PATCH', { disabled: !employee.disabled }), [path])
  const [adding, setAdding] = useState(false)
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!create.isPending) create.mutate(new FormData(event.currentTarget), { onSuccess: () => setAdding(false) })
  }
  return <Panel title="Employee accounts" action={<button className="button secondary" aria-expanded={adding} onClick={() => {
    create.reset()
    setAdding(value => !value)
  }}><Plus size={16} /> {adding ? 'Close form' : 'Add employee'}</button>}>
    {adding && <form className="section-body employee-form" onSubmit={submit}>
      <label>Display name<input name="display_name" maxLength={120} required /></label>
      <label>Username<input name="username" maxLength={100} required autoComplete="off" /></label>
      <label>Temporary password<input name="password" type="password" minLength={12} maxLength={128} required autoComplete="new-password" /></label>
      <label>Role<select name="role"><option value="advisor">Service advisor</option><option value="manager">Manager</option></select></label>
      {create.error && <Problem error={create.error} compact />}
      <button className="button primary" disabled={create.isPending}>{create.isPending ? 'Creating…' : 'Create account'}</button>
    </form>}
    {create.isSuccess && <p className="inline-success section-body" role="status">Employee account created.</p>}
    {edit.error && <Problem error={edit.error} compact />}
    {edit.isSuccess && <p className="inline-success section-body" role="status">Account status saved.</p>}
    {accounts.isPending && <Busy />}
    {accounts.error && <Problem error={accounts.error} retry={() => void accounts.refetch()} />}
    <ul className="record-list">{accounts.data?.pages.flat().map(employee => <li key={employee.id}>
      <Avatar name={employee.display_name} small /><div><strong>{employee.display_name}</strong><p>{employee.username} · {employee.role === 'manager' ? 'Manager' : 'Service advisor'}</p></div>
      <span className={'badge ' + (employee.disabled ? 'badge-failed' : 'badge-delivered')}><span />{employee.disabled ? 'Disabled' : 'Active'}</span>
      {employee.id !== profile.id && <button className="button secondary" disabled={edit.isPending} onClick={() => edit.mutate(employee)}>{employee.disabled ? 'Enable' : 'Disable'}</button>}
    </li>)}</ul>
    {accounts.hasNextPage && <LoadMore busy={accounts.isFetching} onClick={() => void accounts.fetchNextPage({ cancelRefetch: false })} />}
  </Panel>
}

function Catalog({ section, showSection }: { section: SettingsSection; showSection: (section: SettingsSection) => void }) {
  const path = STAFF + '/service-settings'
  const result = useQuery({ queryKey: [path], queryFn: ({ signal }) => api<ServiceSettings>(path, { signal }) })
  const [form, setForm] = useState(0)
  const [saved, setSaved] = useState(false)
  if (!result.data) return <Panel title="Dealership service settings">{result.error
    ? <Problem error={result.error} retry={() => void result.refetch()} /> : <Busy />}</Panel>
  return <>
    {result.isRefetchError && <Problem error={result.error} retry={() => void result.refetch()} />}
    <CatalogForm key={form} section={section} showSection={showSection} path={path} initial={result.data} latest={result.data.revision}
      saved={saved} setSaved={setSaved} reload={async () => {
      const refreshed = await result.refetch()
      if (refreshed.isSuccess) setForm(value => value + 1)
      return refreshed.isSuccess
    }} />
  </>
}

function CatalogForm({ section, showSection, path, initial, latest, saved, setSaved, reload }: {
  section: SettingsSection; showSection: (section: SettingsSection) => void
  path: string; initial: ServiceSettings; latest: string; saved: boolean; setSaved: (value: boolean) => void; reload: () => Promise<boolean>
}) {
  const [revision] = useState(initial.revision)
  const [refreshing, setRefreshing] = useState(false)
  const [needsReload, setNeedsReload] = useState(false)
  const [services, setServices] = useState(() => initial.services.map(service => ({ ...service, key: crypto.randomUUID() })))
  const [policies, setPolicies] = useState(() => Object.entries(initial.policies).map(([name, fact]) => ({ name, fact, key: crypto.randomUUID() })))
  const [dates, setDates] = useState(() => initial.closed_dates.map(date => ({ date, key: crypto.randomUUID() })))
  const [validation, setValidation] = useState('')
  const [dirty, setDirty] = useState(false)
  const save = useWrite<Omit<ServiceSettings, 'revision'>, Omit<ServiceSettings, 'revision'>>(body => change(path, 'PUT', body, { 'If-Match': revision }), [path])
  const busy = save.isPending || refreshing
  const stale = needsReload || latest !== revision || (save.error instanceof ApiError && save.error.status === 409)
  function markDirty() { setSaved(false); setDirty(true) }
  async function refresh() {
    setRefreshing(true)
    try { setNeedsReload(!(await reload())) }
    finally { setRefreshing(false) }
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!dirty || stale || busy) return
    setValidation('')
    const entries = policies.map(policy => [policy.name.trim(), policy.fact.trim()])
    if (new Set(entries.map(([name]) => name.toLowerCase())).size !== entries.length || entries.some(([name, fact]) => !name || !fact)) {
      showSection('policies')
      setValidation('Policy names must be unique and each policy needs an approved answer.')
      return
    }
    save.mutate({
      services: services.map(({ name, description, minutes }) => ({ name, description, minutes })),
      policies: Object.fromEntries(entries), closed_dates: dates.map(entry => entry.date),
    }, { onSuccess: () => { setSaved(true); setDirty(false); void refresh() } })
  }
  return <form className="settings-form" onSubmit={submit} onChange={markDirty} onInvalidCapture={event => {
    const field = event.target
    if (!(field instanceof HTMLInputElement)) return
    const group = field.closest<HTMLElement>('[data-settings-group]')
    if (!group?.hidden) return
    event.preventDefault()
    if (field !== event.currentTarget.querySelector('input:invalid')) return
    showSection(group.dataset.settingsGroup as SettingsSection)
    requestAnimationFrame(() => { field.focus(); field.reportValidity() })
  }}>
    <fieldset disabled={busy} hidden={section !== 'services'} data-settings-group="services"><Panel title="Service catalog" action={<button className="button secondary" type="button" disabled={services.length >= 40 || busy} onClick={() => {
      setServices(list => [...list, { name: '', description: '', minutes: 30, key: crypto.randomUUID() }]); markDirty()
    }}><Plus size={15} /> Add service</button>}>
      {!services.length && <Empty title="No services configured" />}
      <div className="section-body settings-rows">{services.map((service, index) => <div className="setting-row service-row" key={service.key}>
        <label>Service<input required maxLength={120} value={service.name} onChange={e => setServices(list => list.map((item, i) => i === index ? { ...item, name: e.target.value } : item))} /></label>
        <label>Description<input required maxLength={500} value={service.description} onChange={e => setServices(list => list.map((item, i) => i === index ? { ...item, description: e.target.value } : item))} /></label>
        <label>Minutes<input type="number" min={1} max={720} required value={service.minutes || ''} onChange={e => setServices(list => list.map((item, i) => i === index ? { ...item, minutes: Number(e.target.value) } : item))} /></label>
        <button type="button" className="icon-button" aria-label={'Remove ' + (service.name || 'service')} onClick={() => { setServices(list => list.filter(item => item.key !== service.key)); markDirty() }}><Trash2 size={16} /></button>
      </div>)}</div>
    </Panel></fieldset>
    <fieldset disabled={busy} hidden={section !== 'policies'} data-settings-group="policies"><Panel title="Approved dealership policies" action={<button className="button secondary" type="button" disabled={policies.length >= 30 || busy} onClick={() => {
      setPolicies(list => [...list, { name: '', fact: '', key: crypto.randomUUID() }]); markDirty()
    }}><Plus size={15} /> Add policy</button>}>
      <p className="settings-section-note">The advisor can use these approved facts in customer replies.</p>
      {!policies.length && <Empty title="No approved policies on file" detail="The advisor has no verified policy information for this dealership." />}
      <div className="section-body settings-rows">{policies.map((policy, index) => <div className="setting-row policy-row" key={policy.key}>
        <label>Policy<input required maxLength={500} value={policy.name} onChange={e => setPolicies(list => list.map((item, i) => i === index ? { ...item, name: e.target.value } : item))} /></label>
        <label>Approved fact<input required maxLength={500} value={policy.fact} onChange={e => setPolicies(list => list.map((item, i) => i === index ? { ...item, fact: e.target.value } : item))} /></label>
        <button type="button" className="icon-button" aria-label={'Remove ' + (policy.name || 'policy')} onClick={() => { setPolicies(list => list.filter(item => item.key !== policy.key)); markDirty() }}><Trash2 size={16} /></button>
      </div>)}</div>
    </Panel></fieldset>
    <fieldset disabled={busy} hidden={section !== 'hours'} data-settings-group="hours"><Panel title="Closure dates" action={<button className="button secondary" type="button" disabled={dates.length >= 366 || busy} onClick={() => {
      setDates(list => [...list, { date: '', key: crypto.randomUUID() }]); markDirty()
    }}><Plus size={15} /> Add date</button>}>
      {!dates.length && <Empty title="No closure dates on file" />}
      <div className="section-body closure-dates">{dates.map(item => <div key={item.key}>
        <input aria-label="Closure date" required type="date" value={item.date} onChange={e => setDates(values => values.map(value => value.key === item.key ? { ...value, date: e.target.value } : value))} />
        <button type="button" className="icon-button" aria-label={'Remove closure date ' + item.date} onClick={() => { setDates(values => values.filter(value => value.key !== item.key)); markDirty() }}><Trash2 size={16} /></button>
      </div>)}</div>
    </Panel></fieldset>
    {validation && <Problem error={new Error(validation)} compact />}
    {save.error && <Problem error={save.error} compact />}
    {stale && !busy && <div className="notice error" role="alert">Service settings changed. Reload before saving. <button type="button" className="button secondary" disabled={busy} onClick={() => { setSaved(false); void refresh() }}>Reload settings</button></div>}
    <div className="settings-save">
      {saved && <span className="inline-success" role="status">Dealership settings saved.</span>}
      {dirty && <span className="muted" role="status">Unsaved dealership changes</span>}
      <button className="button primary" disabled={!dirty || stale || busy}>{busy ? 'Saving…' : 'Save dealership settings'}</button>
    </div>
  </form>
}
