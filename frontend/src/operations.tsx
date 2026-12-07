import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, ArrowRight, Bot, CalendarDays, ChevronLeft, ChevronRight, CircleAlert, UserRound, MessageSquare, ArrowUpRight, CalendarOff, CircleCheck } from 'lucide-react'
import { api, HUB, STAFF, unique, usePages, useStaffPages } from './api'
import { useWorkspace } from './app'
import { CustomerLifecycle } from './lifecycle'
import { ConsultationCard } from './consultations'
import type { Activity, AgendaItem, Customer, CustomerDetail, Employee, InboxItem, Overview as OverviewData, QueueConsultation } from './types'
import { Avatar, Badge, Busy, Empty, inDay, LoadMore, localDay, PageHeading, Panel, Problem, SearchBox, stamp, ThreadLink, timeOnly, useSearch, VehicleName } from './ui'

function AgendaRows({ rows, timezone }: { rows: AgendaItem[]; timezone: string }) {
  if (!rows.length) return <Empty title="No appointments in this view" />
  const days = new Map<string, AgendaItem[]>()
  for (const row of rows) {
    const key = localDay(new Date(row.scheduled_start), timezone)
    const day = days.get(key)
    if (day) day.push(row)
    else days.set(key, [row])
  }
  return <div className="agenda-days">{[...days].map(([day, items]) => <section key={day}>
    <h3 className="agenda-day">{stamp(items[0].scheduled_start, timezone, { weekday: 'long', month: 'short', day: 'numeric' })}</h3>
    <ul className="agenda-list">{items.map(row => <li className="agenda-row" key={row.id}>
    <div className="agenda-time"><time dateTime={row.scheduled_start}>{stamp(row.scheduled_start, timezone, timeOnly)}</time></div>
    <div className="agenda-service"><strong>{row.service_type}</strong><small>{Math.round((Date.parse(row.scheduled_end) - Date.parse(row.scheduled_start)) / 60_000)} min</small></div>
    <div className="agenda-customer"><Link className="text-link" to={'/customers/' + row.customer.id}>{row.customer.name}</Link><small><VehicleName vehicle={row.vehicle} /></small></div>
    <div className="agenda-status"><Badge status={row.status} /></div>
    {row.conversation_id && <div className="agenda-link"><ThreadLink id={row.conversation_id}>Open SMS <ArrowUpRight size={14} /></ThreadLink></div>}
    </li>)}</ul>
  </section>)}</div>
}

export function Overview() {
  const { workspace } = useWorkspace()
  const summary = useQuery({
    queryKey: [HUB + '/overview'], queryFn: ({ signal }) => api<OverviewData>(HUB + '/overview', { signal }),
  })
  const activity = usePages<InboxItem>(HUB + '/inbox', { limit: 5 }, 12_000)
  const queue = usePages<QueueConsultation>(HUB + '/consultations', { status: 'open', limit: 4 }, 4500)
  const today = stamp(new Date().toISOString(), workspace.timezone, { weekday: 'long', month: 'long', day: 'numeric' })
  return <div className="page overview-page">
    <PageHeading title="Overview" caption={workspace.name + ' · ' + today} action={<Link className="button primary" to="/inbox">Open Inbox <ArrowRight size={16} /></Link>} />
    {summary.isPending && <Busy />}
    {summary.error && <Problem error={summary.error} retry={() => void summary.refetch()} />}
    {summary.data && <>
      <div className="metrics">
        {[
          { title: 'Needs employee input', count: summary.data.attention, icon: CircleAlert, path: '/inbox?filter=attention', attention: summary.data.attention > 0 },
          { title: 'AI-owned conversations', count: summary.data.ai, icon: Bot, path: '/inbox?filter=ai' },
          { title: 'Human-owned conversations', count: summary.data.human, icon: UserRound, path: '/inbox?filter=human' },
          { title: 'Appointments today', count: summary.data.today, icon: CalendarDays, path: '/appointments' },
        ].map(({ title, count, icon: Icon, path, attention }) => <Link to={path} className="metric" key={title}>
          <span>{title}</span><Icon className={attention ? 'metric-attention' : undefined} size={16} strokeWidth={1.75} aria-hidden="true" />
          <strong>{count}</strong>
        </Link>)}
      </div>
    </>}
    <div className="overview-stream">
      <div className="overview-work">
        <Panel title="Needs employee input" action={<Link className="text-link" to="/advisor">View requests <ArrowRight size={14} /></Link>}>
          {queue.isPending && <Busy text="Loading requests." />}
          {queue.error && <Problem error={queue.error} retry={() => void queue.refetch()} compact />}
          {queue.data && (queue.data.pages[0].items.length
            ? <ul className="record-list attention-queue">{queue.data.pages[0].items.slice(0, 4).map(item => <li key={item.id}>
              <Bot size={16} strokeWidth={1.75} aria-hidden="true" />
              <div><ThreadLink id={item.conversation_id}>{item.customer_name ?? 'Customer conversation'}</ThreadLink><p>{item.question}</p></div>
            </li>)}</ul>
            : <p className="overview-empty"><CircleCheck size={16} strokeWidth={1.75} aria-hidden="true" />No open requests.</p>)}
        </Panel>
        {summary.data && <Panel title="Upcoming appointments" action={<Link className="text-link" to="/appointments">View agenda <ArrowRight size={14} /></Link>}>
          {summary.data.upcoming.length ? <AgendaRows rows={summary.data.upcoming} timezone={workspace.timezone} />
            : <p className="overview-empty"><CalendarOff size={16} strokeWidth={1.75} aria-hidden="true" />No upcoming appointments.</p>}
        </Panel>}
      </div>
      <Panel title="Recent customer activity" action={<Link className="text-link" to="/inbox">View Inbox <ArrowRight size={14} /></Link>}>
        {activity.isPending && <Busy />}
        {activity.error && <Problem error={activity.error} retry={() => void activity.refetch()} compact />}
        {activity.data && (activity.data.pages[0].items.length
          ? <ul className="record-list overview-activity">{activity.data.pages[0].items.map(item => <li key={item.id}>
            <Avatar name={item.customer_name ?? item.sender_number ?? '?'} small />
            <ThreadLink id={item.id}>{item.customer_name ?? item.sender_number ?? 'Unknown customer'}</ThreadLink>
            <time dateTime={item.last_activity} title={stamp(item.last_activity, workspace.timezone)}>{inDay(item.last_activity, workspace.timezone)}</time>
            <p>{item.preview ?? 'No messages yet'}</p>
          </li>)}</ul>
          : <p className="overview-empty"><MessageSquare size={16} strokeWidth={1.75} aria-hidden="true" />No customer messages yet.</p>)}
      </Panel>
    </div>
  </div>
}

function shiftDay(date: string, days: number) {
  const start = new Date(date + 'T12:00:00Z')
  start.setUTCDate(start.getUTCDate() + days)
  return start.toISOString().slice(0, 10)
}

export function Appointments() {
  const { workspace } = useWorkspace()
  const [search, setSearch] = useSearchParams()
  const today = localDay(new Date(), workspace.timezone)
  const requested = search.get('day')
  const day = requested && /^\d{4}-\d{2}-\d{2}$/.test(requested) && Number.isFinite(Date.parse(requested)) ? requested : today
  const days = search.get('view') === 'week' ? 7 : 1
  const status = search.get('status') ?? ''
  const rows = usePages<AgendaItem>(HUB + '/appointments', { day, days, status }, 10_000)
  function update(name: string, value: string) {
    const next = new URLSearchParams(search)
    if (value) next.set(name, value)
    else next.delete(name)
    setSearch(next)
  }
  const dateCaption = (value: string) => stamp(value + 'T12:00:00Z', 'UTC', { month: 'long', day: 'numeric', year: 'numeric' })
  return <div className="page">
    <PageHeading title="Appointments" caption={'Service agenda · ' + workspace.timezone} />
    <section className="surface" aria-label="Service agenda">
      <div className="toolbar agenda-toolbar">
        <h2>{days === 1 ? dateCaption(day) : dateCaption(day) + ' – ' + dateCaption(shiftDay(day, days - 1))}</h2>
        <div className="date-controls">
          <button className="icon-button" aria-label="Previous period" onClick={() => update('day', shiftDay(day, -days))}><ChevronLeft size={18} /></button>
          <input aria-label="Agenda date" type="date" value={day} onChange={event => update('day', event.target.value)} />
          <button className="icon-button" aria-label="Next period" onClick={() => update('day', shiftDay(day, days))}><ChevronRight size={18} /></button>
          <button className="button secondary" onClick={() => update('day', today)}>Today</button>
        </div>
        <div className="date-controls">
          <select aria-label="Agenda view" value={days === 7 ? 'week' : 'day'} onChange={event => update('view', event.target.value)}><option value="day">Day</option><option value="week">7 days</option></select>
          <select aria-label="Appointment status" value={status} onChange={event => update('status', event.target.value)}><option value="">All statuses</option><option value="scheduled">Scheduled</option><option value="completed">Completed</option><option value="cancelled">Canceled</option></select>
        </div>
      </div>
      {rows.isPending && <Busy text="Loading appointments…" />}
      {rows.error && <Problem error={rows.error} retry={() => void rows.refetch()} />}
      {rows.data && <AgendaRows rows={unique(rows.data.pages.flatMap(page => page.items))} timezone={workspace.timezone} />}
      {rows.hasNextPage && <LoadMore busy={rows.isFetching} onClick={() => void rows.fetchNextPage({ cancelRefetch: false })} />}
    </section>
  </div>
}

export function Customers() {
  const { id } = useParams()
  return id ? <CustomerRecord key={id} id={id} /> : <Directory />
}

function Directory() {
  const [input, setInput] = useState('')
  const q = useSearch(input)
  const search = usePages<Customer>(HUB + '/customers', { q })
  const customers = unique(search.data?.pages.flatMap(page => page.items) ?? [])
  return <div className="page directory-page">
    <PageHeading title="Customers" action={<SearchBox title="Search customers" placeholder="Search name or phone…" value={input} onChange={setInput} />} />
    <section className="surface" aria-label="Customer directory">
      {search.isPending && <Busy text="Loading customers…" />}
      {search.error && <Problem error={search.error} retry={() => void search.refetch()} />}
      {search.data && !customers.length && <Empty title="No customers found" />}
      <ul className="record-list directory">{customers.map(customer => <li key={customer.id}><Link className="directory-link" to={'/customers/' + customer.id}>
        <Avatar name={customer.name} /><div><strong>{customer.name}</strong><p>{customer.phone_number}</p></div><ChevronRight size={18} />
      </Link></li>)}</ul>
      {search.hasNextPage && <LoadMore busy={search.isFetching} onClick={() => void search.fetchNextPage({ cancelRefetch: false })} />}
    </section>
  </div>
}

function CustomerRecord({ id }: { id: string }) {
  const { workspace } = useWorkspace()
  const [vehicleOffset, setVehicleOffset] = useState(0)
  const [previousVehicles, setPreviousVehicles] = useState<CustomerDetail['vehicles']['items']>([])
  const record = useQuery({
    queryKey: [HUB + '/customers/' + id, vehicleOffset],
    queryFn: ({ signal }) => api<CustomerDetail>(HUB + '/customers/' + id + '?offset=' + vehicleOffset, { signal }),
    placeholderData: data => data, refetchInterval: 5000,
  })
  const threads = usePages<InboxItem>(HUB + '/inbox', { customer_id: id }, 10_000)
  const [period, setPeriod] = useState<'upcoming' | 'history'>('upcoming')
  const appointments = usePages<AgendaItem>(HUB + '/appointments', { customer_id: id, period }, 10_000)
  return <div className="page">
    <Link className="text-link page-back" to="/customers"><ArrowLeft size={16} /> Customers</Link>
    {record.isPending && <Busy />}
    {record.error && <Problem error={record.error} retry={() => void record.refetch()} />}
    {record.data && <>
      <header className="customer-profile">
        <Avatar name={record.data.name} />
        <PageHeading title={record.data.name} caption={record.data.phone_number} />
        {record.data.relationship && <Badge status={record.data.relationship} />}
      </header>
      <div className="two-panels">
        <Panel title="Vehicles">
          {!previousVehicles.length && !record.data.vehicles.items.length && <Empty title="No vehicles on file" />}
          <ul className="record-list">{unique([...previousVehicles, ...record.data.vehicles.items]).map(vehicle => <li key={vehicle.id}>
            <div><VehicleName vehicle={vehicle} />{vehicle.ownership === 'former' && <p>Formerly owned{vehicle.ownership_ended_on ? ' · Ended ' + vehicle.ownership_ended_on : vehicle.ownership_reported_at && ' · Reported ' + stamp(vehicle.ownership_reported_at, workspace.timezone, { dateStyle: 'medium' })}</p>}</div>
          </li>)}</ul>
          {record.data.vehicles.next_offset !== null && <LoadMore busy={record.isFetching} onClick={() => {
            setPreviousVehicles(values => unique([...values, ...record.data.vehicles.items]))
            setVehicleOffset(record.data.vehicles.next_offset!)
          }} />}
        </Panel>
        <Panel title="Conversations">
          {threads.isPending && <Busy />}
          {threads.error && <Problem error={threads.error} retry={() => void threads.refetch()} />}
          {threads.data && !threads.data.pages[0].items.length && <Empty title="No conversations yet" />}
          <ul className="record-list">{unique(threads.data?.pages.flatMap(page => page.items) ?? []).map(thread => <li key={thread.id}><MessageSquare size={18} />
            <div><ThreadLink id={thread.id}>{thread.preview ?? 'SMS conversation'}</ThreadLink><p>{stamp(thread.last_activity, workspace.timezone)}</p></div><Badge status={thread.owner} /></li>)}</ul>
          {threads.hasNextPage && <LoadMore busy={threads.isFetching} onClick={() => void threads.fetchNextPage({ cancelRefetch: false })} />}
        </Panel>
      </div>
      {record.data.preferences && <Panel title="Outreach preferences"><p className="outreach-preferences">
        {record.data.sms_suppressed ? 'SMS opted out' : record.data.outreach_enabled === false ? 'Proactive outreach disabled for this dealership' :
          <>Appointment reminders {record.data.preferences.appointment ? 'on' : 'off'} · Maintenance reminders {record.data.preferences.maintenance && record.data.relationship === 'active' ? 'on' : 'off'} · Feedback requests {record.data.preferences.feedback ? 'on' : 'off'}</>}
      </p></Panel>}
      <CustomerLifecycle id={id} />
      <Panel title="Appointments" action={<div className="segmented"><button aria-pressed={period === 'upcoming'} onClick={() => setPeriod('upcoming')}>Upcoming</button><button aria-pressed={period === 'history'} onClick={() => setPeriod('history')}>History</button></div>}>
        {appointments.isPending && <Busy />}
        {appointments.error && <Problem error={appointments.error} retry={() => void appointments.refetch()} />}
        {appointments.data && <AgendaRows rows={unique(appointments.data.pages.flatMap(page => page.items))} timezone={workspace.timezone} />}
        {appointments.hasNextPage && <LoadMore busy={appointments.isFetching} onClick={() => void appointments.fetchNextPage({ cancelRefetch: false })} />}
      </Panel>
    </>}
  </div>
}

export function Advisor() {
  const { workspace, profile, drafts } = useWorkspace()
  const [status, setStatus] = useState('open')
  const [expanded, setExpanded] = useState<string>()
  const [, updateDrafts] = useState(0)
  const [answerError, setAnswerError] = useState<Error | null>(null)
  const queue = usePages<QueueConsultation>(HUB + '/consultations', { status }, 4500)
  const employees = useStaffPages<Employee>(STAFF + '/employees')
  const activity = usePages<Activity>(HUB + '/advisor-activity', {}, 10_000)
  const items = unique(queue.data?.pages.flatMap(page => page.items) ?? [])
  return <div className="page advisor-page">
    <PageHeading title="AI Advisor" />
    <div className="two-panels advisor-grid">
      <Panel title="Employee assistance" action={<select aria-label="Consultation status" value={status} onChange={event => {
        setAnswerError(null)
        setStatus(event.target.value)
      }}><option value="open">Open requests</option><option value="answered">Answer accepted</option><option value="resolved">Resolved</option><option value="canceled">Canceled</option></select>}>
        {queue.isPending && <Busy text="Loading consultations…" />}
        {queue.error && <Problem error={queue.error} retry={() => void queue.refetch()} />}
        {answerError && <Problem error={answerError} retry={() => { setAnswerError(null); void queue.refetch() }} compact />}
        {queue.data && !items.length && <Empty title="No consultations in this view" />}
        <div className="cards-list">{items.map(item => {
          const key = item.conversation_id + '/answer/' + item.id
          return <ConsultationCard key={item.id} consultation={item} profile={profile}
            timezone={workspace.timezone} employees={employees.data?.pages.flat() ?? []}
            customer={item.customer_name ?? 'Customer conversation'} request={item.customer_request}
            canAnswer={item.owner === 'ai' && item.conversation_status === 'open'} onFailure={setAnswerError}
            expanded={expanded === item.id} onToggle={() => setExpanded(expanded === item.id ? undefined : item.id)}
            draft={drafts.get(key) ?? ''} onDraft={(value, submitted) => {
              if (submitted !== undefined && drafts.get(key) !== submitted) return
              if (value.trim()) drafts.set(key, value)
              else drafts.delete(key)
              updateDrafts(count => count + 1)
            }} />
        })}</div>
        {queue.hasNextPage && <LoadMore busy={queue.isFetching} onClick={() => void queue.fetchNextPage({ cancelRefetch: false })} />}
      </Panel>
      <Panel title="Recent advisor activity">
        {activity.isPending && <Busy />}
        {activity.error && <Problem error={activity.error} retry={() => void activity.refetch()} />}
        {activity.data && !activity.data.pages[0].items.length && <Empty title="No advisor activity yet" />}
        <ul className="record-list">{unique(activity.data?.pages.flatMap(page => page.items) ?? []).map(item => <li key={item.id}>
          <span className="record-icon">{item.kind === 'sms' ? <Bot size={18} /> : <CalendarDays size={18} />}</span>
          <div><ThreadLink id={item.conversation_id}>{item.customer_name ?? 'SMS conversation'}</ThreadLink><p>{item.summary}</p><small>{stamp(item.at, workspace.timezone)}</small></div>
          <Badge status={item.status} />
        </li>)}</ul>
        {activity.hasNextPage && <LoadMore busy={activity.isFetching} onClick={() => void activity.fetchNextPage({ cancelRefetch: false })} />}
      </Panel>
    </div>
  </div>
}
