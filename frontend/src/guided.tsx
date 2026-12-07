import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { ArrowLeft, ArrowRight, CalendarDays, Check, ClipboardList, ExternalLink, MessageSquare, RotateCcw, UsersRound } from 'lucide-react'
import { api, ApiError, change } from './api'
import { ThemeButton } from './app'
import { Phone } from './demo'
import { CollaborationGuide } from './guided-progress'
import { Busy, label, Mark, Problem, stamp } from './ui'
import './guided.css'

const ROOT = '/guided'
const CATALOG = ROOT + '/catalog'
const REFERRAL_STORAGE = 'servicepilot-guided-referral'
const privacy = 'Demo interactions may be logged for evaluation and troubleshooting. Please use fictional information.'

function storedReferral() {
  try { return sessionStorage.getItem(REFERRAL_STORAGE) } catch { return null }
}
const categories = [
  { name: 'Service appointments', icon: CalendarDays, description: 'Follow a service visit from maintenance reminder to cancellation.' },
  { name: 'Customer relationships', icon: UsersRound, description: 'Update vehicle ownership or service preferences.' },
  { name: 'Customer feedback', icon: ClipboardList, description: 'Complete a survey online or by SMS.' },
  { name: 'Employee collaboration', icon: MessageSquare, description: 'Answer advisor requests and take over conversations.' },
]

type Scenario = { id: string; category: string; title: string; instruction: string; suggestion: string | null; journey_copy?: Partial<Pick<Scenario, 'instruction' | 'suggestion'>> }
const appointmentStages = ['maintenance-reminder', 'book', 'reschedule', 'appointment-reminder', 'cancel']
type Progress = 'started' | 'completed' | 'skipped'
type Visit = { active: string | null; expires_at: string; progress: Record<string, Progress | undefined>; walkthrough?: { stage: string; progress: Record<string, Progress | undefined> } | null }

function effectiveProgress(session?: Visit | null) {
  const progress = { ...session?.progress }
  for (const id of appointmentStages) {
    const connected = session?.walkthrough?.progress[id]
    if (connected === 'completed' || !progress[id]) progress[id] = connected
  }
  return progress
}
type Catalog = { scenarios: Scenario[]; public: boolean; invite_required: boolean; session: Visit | null; expired: boolean }
type Appointment = { id?: string; vehicle?: string; service_type: string; scheduled_start: string; scheduled_end: string; status: string }
type SurveyAnswers = { overall?: number; staff?: number; recommend?: boolean; comments?: string }
type Records = {
  timezone: string
  conversation_id: string | null
  vehicles: { make: string; model: string; model_year: number; ownership_reported_at: string | null; ownership_ended_on: string | null }[]
  appointments: Appointment[]
  original_start: string | null
  proposal?: { kind: string; service_type: string; scheduled_start: string | null }
  outreach?: { kind: string; status: string; delivered_at: string | null }
  maintenance?: { service_type: string; due_date: string; completed: boolean }
  relationship?: string; eligible?: boolean; sms_opt_out?: boolean
  visits?: { service_type: string; completed_at: string }[]
  survey?: { draft: SurveyAnswers; answers: SurveyAnswers | null; submitted_at: string | null; method: string | null }
  owner?: 'human' | 'ai'
  consultations?: { status: string; question: string; public_fact: string | null; followup_status?: string | null }[]
  employee_sms_status?: string | null
  journey_appointment_id?: string
  journey_unavailable?: boolean
  journey_problem?: string
}
type ScenarioState = { generation: string; session: Visit; records: Records }

function ProgressText({ value }: { value?: Progress }) {
  if (value === 'completed') return <span className="guided-done"><Check size={14} /> Completed</span>
  if (value === 'skipped') return <span className="guided-muted">Skipped</span>
  if (value === 'started') return <span className="guided-muted">In progress</span>
  return null
}

export function Guided() {
  const { scenario: key } = useParams()
  const location = useLocation()
  const navigate = useNavigate()
  const client = useQueryClient()
  const drafts = useRef(new Map<string, string>())
  const observedReferrals = useRef(new Set<string>())
  const [invite, setInvite] = useState('')
  const [mobile, setMobile] = useState<'customer' | 'records'>('customer')
  const layout = useRef<HTMLElement>(null)
  useEffect(() => {
    sessionStorage.removeItem('servicepilot-guided-workspace')
    const viewport = window.visualViewport
    const resize = () => { if (viewport) layout.current?.style.setProperty('--guided-viewport', viewport.height + 'px') }
    resize()
    viewport?.addEventListener('resize', resize)
    return () => viewport?.removeEventListener('resize', resize)
  }, [])
  const catalog = useQuery({ queryKey: [CATALOG], queryFn: () => api<Catalog>(CATALOG), staleTime: 0 })
  const refreshCatalog = catalog.refetch
  useEffect(() => {
    if (!key) void refreshCatalog()
  }, [key, refreshCatalog])
  const referral = new URLSearchParams(location.search).get('ref') ?? storedReferral()
  useEffect(() => {
    if (!catalog.isSuccess || !referral || !/^[a-z0-9][a-z0-9_-]{0,31}$/.test(referral) ||
      observedReferrals.current.has(referral)) return
    try { sessionStorage.setItem(REFERRAL_STORAGE, referral) } catch { /* The browser may restrict storage. */ }
    observedReferrals.current.add(referral)
    void change(ROOT + '/opening', 'POST', { referral }).catch(() => observedReferrals.current.delete(referral))
  }, [catalog.isSuccess, catalog.dataUpdatedAt, referral])
  const selected = catalog.data?.scenarios.find(scenario => scenario.id === key)
  const walkthrough = new URLSearchParams(location.search).get('walkthrough') === '1'
  const connected = walkthrough && appointmentStages.includes(key ?? '')
  const connectedReminder = connected && (key === 'maintenance-reminder' || key === 'appointment-reminder')
  const mode = walkthrough ? '?walkthrough=1' : ''
  const path = ROOT + '/scenarios/' + key
  const current = useQuery({
    queryKey: [path + mode],
    queryFn: ({ signal }) => api<ScenarioState>(path + mode, { signal }),
    enabled: Boolean(selected && (connected ? catalog.data?.session?.walkthrough?.progress[key ?? ''] : catalog.data?.session?.progress[key ?? ''])),
    refetchInterval: query => query.state.error ? false : 2300,
  })
  const session = current.data?.session ?? catalog.data?.session
  const url = (id: string, guided = walkthrough) => '/experience/' + id + (guided ? '?walkthrough=1' : '')
  const start = useMutation({
    mutationFn: async ({ id, guided = walkthrough, employee = false, advance = false }: {
      id: string; guided?: boolean; employee?: boolean; advance?: boolean
    }) => {
      if (!catalog.data?.session) await change(ROOT + '/session', 'POST', { invite })
      if (advance && connectedReminder && current.data) {
        const result = await change<{ stage: string }>(path + '/advance', 'POST', { generation: current.data.generation })
        return { id: result.stage, guided, employee }
      }
      const endpoint = ROOT + '/scenarios/' + id
      const run = await change<{ generation: string }>(endpoint + '/start' + (guided ? '?walkthrough=1' : ''), 'POST')
      if (employee) {
        await change(endpoint + '/workspace' + (guided ? '?walkthrough=1' : ''), 'POST', run)
        sessionStorage.setItem('servicepilot-guided-workspace', url(id, guided))
        window.location.assign('/overview')
      }
      return { id, guided, employee }
    },
    onSuccess: async ({ id, guided, employee }) => {
      if (employee) return
      setInvite('')
      setMobile('customer')
      await client.invalidateQueries({ queryKey: [CATALOG] })
      await client.invalidateQueries({ queryKey: [ROOT + '/scenarios/' + id + (guided ? '?walkthrough=1' : '')] })
      navigate(url(id, guided))
    },
  })
  const operation = useMutation({
    mutationFn: async (action: 'reset' | 'skip' | 'workspace' | 'end') => {
      if (action === 'end') {
        await change(ROOT + '/session', 'DELETE')
        return { action }
      }
      const body = { generation: current.data?.generation }
      if (action === 'workspace') {
        const workspace = await change<{ destination: string }>(path + '/workspace' + mode, 'POST', body)
        sessionStorage.setItem('servicepilot-guided-workspace', url(key ?? 'book'))
        window.location.assign(workspace.destination)
      } else {
        const result = await change<{ stage?: string }>(path + '/' + action + mode, 'POST', body)
        return { action, stage: result.stage }
      }
      return { action }
    },
    onSuccess: async ({ action, stage }) => {
      if (action === 'end') {
        drafts.current.clear()
        client.removeQueries({ predicate: query => String(query.queryKey[0]).startsWith(ROOT + '/scenarios/') })
        observedReferrals.current.clear()
        await client.invalidateQueries({ queryKey: [CATALOG] })
        navigate('/experience')
      }
      if (action === 'reset' || action === 'skip') {
        if (action === 'reset' && current.data?.generation) {
          for (const draft of drafts.current.keys()) if (draft.includes(current.data.generation)) drafts.current.delete(draft)
        }
        await client.invalidateQueries({ queryKey: [CATALOG] })
        if (stage && stage !== key) {
          await client.invalidateQueries({ queryKey: [ROOT + '/scenarios/' + stage + mode] })
          navigate(url(stage))
        } else await current.refetch()
        if (action === 'reset') setMobile('customer')
        if (action === 'skip' && next) start.mutate({ id: next.id, advance: true })
        if (action === 'skip' && !next) navigate('/experience')
      }
    },
  })
  const next = selected && catalog.data?.scenarios[catalog.data.scenarios.indexOf(selected) + 1]
  const busy = operation.isPending || start.isPending
  const error = operation.error ?? start.error ?? current.error
  const expired = catalog.data?.expired || (error instanceof ApiError && error.status === 410)
  const progress = effectiveProgress(session)
  const activeProgress = connected ? session?.walkthrough?.progress : session?.progress
  const status = selected ? activeProgress?.[selected.id] : undefined
  const awaitingWorkspace = key === 'takeover' ? status !== 'completed'
    : current.data?.records.consultations?.some(item => item.status === 'open')
  const recommendNext = status === 'completed' && !awaitingWorkspace
  const journeyAppointment = current.data?.records.appointments.find(item => item.id && item.id === current.data?.records.journey_appointment_id)
  const suggestion = connected && journeyAppointment && key === 'reschedule'
    ? 'Can we move my ' + journeyAppointment.service_type + ' to Friday afternoon?'
    : connected && journeyAppointment && key === 'cancel' ? 'I need to cancel my ' + journeyAppointment.service_type + '.'
      : connected ? selected?.journey_copy?.suggestion ?? selected?.suggestion : selected?.suggestion
  const complete = Object.values(progress).filter(value => value === 'completed').length
  const completedStages = appointmentStages.filter(id => session?.walkthrough?.progress[id] === 'completed').length
  const resume = catalog.data?.session?.walkthrough?.stage
  const first = catalog.data?.scenarios[0]?.id
  return <main ref={layout} className={'guided-layout' + (key && current.data && !expired ? ' guided-active' : '')}>
    <header className="guided-header">
      <div className="guided-header-content">
        <Link className="brand" to="/experience" aria-label="ServicePilot scenario selection"><Mark /><strong>ServicePilot</strong></Link>
        <span className="guided-product-label">Interactive demo</span>
        <div className="guided-header-actions">
          {session && !expired && <button type="button" className="button subtle" disabled={busy}
            onClick={() => { if (window.confirm('End this demo session and clear your progress?')) operation.mutate('end') }}>End session</button>}
          <ThemeButton />
        </div>
      </div>
    </header>
    {catalog.isPending && <div className="guided-entry"><Busy text="Loading scenarios." /></div>}
    {catalog.error && <div className="guided-entry"><Problem error={catalog.error} retry={() => void catalog.refetch()} /></div>}
    {catalog.data && expired && <div className="guided-entry guided-notice">
      <h1>This demo session has expired.</h1>
      <p>Start a fresh session to continue.</p>
      {operation.error && <Problem error={operation.error} compact />}
      <button type="button" className="button primary" disabled={busy} onClick={() => operation.mutate('end')}>Start a new session</button>
    </div>}
    {catalog.data && !expired && !selected && <div className="guided-entry">
      <div className="guided-entry-title">
        <div><h1>Choose a scenario</h1>{session && <p>{complete} of {catalog.data.scenarios.length} completed</p>}</div>
        {first && <button className="button subtle" disabled={busy} onClick={() => start.mutate({ id: session?.active ?? first, guided: false, employee: true })}>
          Open workspace <ExternalLink size={15} />
        </button>}
      </div>
      <section className="guided-journey">
        <CalendarDays size={22} aria-hidden="true" />
        <div><h2>Appointment walkthrough</h2><p>Follow one service visit across five connected steps.</p></div>
          {first && <button className="button primary" disabled={busy} onClick={() => start.mutate({ id: resume ?? first, guided: true })}>
            {resume ? 'Resume walkthrough' : 'Start walkthrough'}<ArrowRight size={16} />
          </button>}
      </section>
      {key && <p role="status">That scenario is unavailable. Choose one below.</p>}
      {catalog.data.invite_required && !session && <label className="guided-invite">Demo access code
        <input type="password" value={invite} maxLength={256} onChange={event => setInvite(event.target.value)} />
      </label>}
      {error && <Problem error={error} compact />}
      <div className="guided-categories">
        {categories.map(({ name, icon: Icon, description }) => <section className="guided-category" key={name}>
          <div className="guided-category-heading"><div className="guided-category-icon"><Icon size={19} /></div>
            <div><h2>{name}</h2><p>{description}</p></div>
          </div>
          <div className="guided-category-links">{catalog.data.scenarios.filter(item => item.category === name).map(item =>
            <button key={item.id} className="guided-scenario-link" type="button" disabled={busy}
              onClick={() => start.mutate({ id: item.id, guided: false })}>
              <span>{item.title}</span><ProgressText value={progress[item.id]} /><ArrowRight size={16} />
            </button>)}
          </div>
        </section>)}
      </div>
      <p className="guided-privacy">{privacy}</p>
    </div>}
    {selected && !expired && (!current.data ? <div className="guided-entry guided-notice">
      <Link className="guided-back" to="/experience"><ArrowLeft size={16} /> All scenarios</Link>
      <h1>{selected.title}</h1><p>{selected.instruction}</p>
      {catalog.data?.invite_required && !session && <label className="guided-invite">Demo access code
        <input type="password" value={invite} maxLength={256} onChange={event => setInvite(event.target.value)} />
      </label>}
      {error && <Problem error={error} compact />}
      <button className="button primary" disabled={busy} onClick={() => start.mutate({ id: selected.id })}>Start scenario <ArrowRight size={16} /></button>
      <p className="guided-privacy">{privacy}</p>
    </div> : <div className="guided-scenario">
      <div className="guided-scenario-nav">
        <Link className="guided-back" to="/experience"><ArrowLeft size={16} /> Scenarios</Link>
        {connected ? <div className="guided-progress">
          <span>{completedStages} of {appointmentStages.length} completed</span>
          <progress aria-label="Completed walkthrough steps" value={completedStages} max={appointmentStages.length} />
        </div> : <span className="guided-muted">{complete} of {catalog.data?.scenarios.length} completed</span>}
        <label className="guided-jump"><span className="sr-only">Switch scenario</span><select aria-label="Switch scenario" value={selected.id} disabled={busy}
          onChange={event => start.mutate({ id: event.target.value })}>{catalog.data?.scenarios.map(item =>
            <option key={item.id} value={item.id}>{item.title}</option>)}</select></label>
      </div>
      <div className="guided-task">
        <div><h1>{selected.title}</h1></div>
        <div role="status"><ProgressText value={status === 'started' ? undefined : status} /></div>
      </div>
      {error && <Problem error={error} compact />}
      {current.data.records.journey_unavailable && <div className="guided-next-action" role="status">
        <strong>{current.data.records.journey_problem ? 'The appointment reminder is unavailable.' : 'This step needs a current appointment.'}</strong>
        <p>{current.data.records.journey_problem ?? (current.data.records.journey_appointment_id
          ? 'The journey appointment is no longer upcoming.' : 'Book an appointment in this journey to continue.')}</p>
        <div className="guided-actions">
          {!current.data.records.journey_appointment_id && <button className="button primary" disabled={busy}
            onClick={() => start.mutate({ id: 'book' })}>Go to booking</button>}
          <button className="button secondary" disabled={busy} onClick={() => start.mutate({ id: selected.id, guided: false })}>Open standalone scenario</button>
        </div>
      </div>}
      <div className="guided-tabs" aria-label="Scenario views">
        <button aria-pressed={mobile === 'customer'} onClick={() => setMobile('customer')}>Customer SMS</button>
        <button aria-pressed={mobile === 'records'} onClick={() => setMobile('records')}>Business records</button>
      </div>
      <div className="guided-grid" data-mobile={mobile}>
        <div className="guided-aside">
          <div className="guided-aside-top">
            <CollaborationGuide scenario={selected.id} records={current.data.records} complete={status === 'completed'} />
            {status !== 'completed' && !['takeover', 'consultation'].includes(selected.id) && !current.data.records.journey_unavailable &&
              <p className="guided-instruction">{connected ? selected.journey_copy?.instruction ?? selected.instruction : selected.instruction}</p>}
            <button type="button" className={'button ' + (awaitingWorkspace ? 'primary' : 'subtle')} disabled={busy}
              data-guided-action={awaitingWorkspace ? 'workspace' : undefined}
              onClick={() => operation.mutate('workspace')}>Open employee workspace <ExternalLink size={14} /></button>
          </div>
          <section className="guided-records" aria-label="Business records">
            <header><h2>Business records</h2></header>
            <RecordPanel key={current.data.generation} scenario={selected.id} records={current.data.records} complete={status === 'completed'} />
          </section>
        </div>
        <section className="guided-phone phone-frame" aria-label="Customer SMS">
          <Phone key={selected.id + current.data.generation} path={path + '/' + current.data.generation + '/messages' + mode}
            timezone={current.data.records.timezone} dealership="Maple Crossing Motors"
            drafts={drafts.current} draftKey={connected ? 'journey/' + current.data.generation : undefined}
            suggestion={connected && status === 'completed' && ['book', 'reschedule', 'cancel'].includes(selected.id)
              ? undefined : suggestion ?? undefined}
            suggestAction={!awaitingWorkspace && status !== 'completed'}
            canSend={!current.data.records.journey_unavailable}
            outreachReady={connected ? current.data.records.outreach?.status === 'delivered' || status === 'completed' : undefined}
            awaitOutreach={['appointment-reminder', 'maintenance-reminder', 'sold-vehicle', 'relocation', 'web-feedback', 'sms-feedback'].includes(selected.id)} />
        </section>
      </div>
      <div className="guided-scenario-footer">
        <button type="button" className="button subtle" disabled={busy}
          onClick={() => { if (window.confirm(connected ? 'Reset all five appointment stages and start again with a fresh maintenance reminder?' : 'Reset this scenario and start with fresh records?')) operation.mutate('reset') }}>
          <RotateCcw size={15} /> {connected ? 'Reset appointment journey' : 'Reset scenario'}
        </button>
        <div className="guided-actions">
          {status !== 'completed' && <button type="button" className="button subtle" disabled={busy} onClick={() => operation.mutate('skip')}>Skip scenario</button>}
          {next ? <button type="button" className={'button ' + (recommendNext ? 'primary' : 'secondary')}
            data-guided-action={recommendNext ? 'next' : undefined}
            disabled={busy} onClick={() => start.mutate({ id: next.id, advance: true })}>
            {!connectedReminder && (walkthrough && appointmentStages.includes(next.id)
              ? session?.walkthrough?.progress[next.id] : session?.progress[next.id]) === 'completed'
              ? 'Review completed step' : 'Next scenario'} <ArrowRight size={16} />
          </button> : <Link className="button secondary" data-guided-action={recommendNext ? 'next' : undefined} to="/experience">All scenarios <ArrowRight size={16} /></Link>}
        </div>
      </div>
      <p className="guided-privacy">{privacy}</p>
    </div>)}
  </main>
}

function RecordGroup({ title, children }: { title: string; children: ReactNode }) {
  return <section className="guided-record-group"><h3>{title}</h3><dl>{children}</dl></section>
}

function RecordRow({ name, children }: { name: string; children: ReactNode }) {
  return <div className="guided-record-row"><dt>{name}</dt><dd>{children}</dd></div>
}

function RecordPanel({ scenario, records, complete }: { scenario: string; records: Records; complete: boolean }) {
  const date = (value: string) => stamp(value, records.timezone, { dateStyle: 'medium', timeStyle: 'short' })
  const answers = records.survey?.answers ?? records.survey?.draft
  const serialized = JSON.stringify(records)
  const previous = useRef(serialized)
  const [changed, setChanged] = useState(false)
  useEffect(() => {
    if (previous.current === serialized) return
    previous.current = serialized
    const set = window.setTimeout(() => setChanged(true), 0)
    const clear = window.setTimeout(() => setChanged(false), 1700)
    return () => { window.clearTimeout(set); window.clearTimeout(clear) }
  }, [serialized])
  const collaboration = scenario === 'consultation' || scenario === 'takeover'
  const appointments = ['book', 'reschedule', 'cancel', 'appointment-reminder', 'maintenance-reminder'].includes(scenario)
  const rescheduled = scenario === 'reschedule' && complete && (records.journey_appointment_id
    ? records.appointments.find(item => item.id === records.journey_appointment_id)
    : records.appointments.length === 1 ? records.appointments[0] : undefined)
  return <div className={'guided-record-body' + (changed ? ' guided-record-changed' : '')}>
    {collaboration && <RecordGroup title={scenario === 'consultation' ? 'Staff request' : 'Conversation ownership'}>
      <RecordRow name="Current owner">{records.owner === 'human' ? 'Employee' : 'AI advisor'}</RecordRow>
      {scenario === 'takeover' && records.employee_sms_status &&
        <RecordRow name="Employee SMS">{label(records.employee_sms_status)}</RecordRow>}
      {records.consultations?.map((item, index) =>
        <RecordRow key={index} name={item.status === 'open' ? 'Awaiting answer'
          : item.followup_status === 'delivered' ? 'Reply delivered'
            : item.status === 'answered' || item.status === 'resolved' ? label(item.followup_status ?? item.status) : label(item.status)}>
          {item.question}{item.public_fact && <p>{item.public_fact}</p>}
        </RecordRow>)}
    </RecordGroup>}
    {records.outreach && <RecordGroup title="Dealership message">
      <RecordRow name={label(records.outreach.kind)}>{label(records.outreach.status)}{records.outreach.delivered_at && <p>{date(records.outreach.delivered_at)}</p>}</RecordRow>
    </RecordGroup>}
    {appointments && <RecordGroup title="Appointments">
      {records.original_start && <RecordRow name="Original time">{date(records.original_start)}</RecordRow>}
      {records.proposal && <RecordRow name="Awaiting confirmation">{label(records.proposal.kind)}
        {records.proposal.scheduled_start && <p>{date(records.proposal.scheduled_start)}</p>}</RecordRow>}
      {records.appointments.length ? records.appointments.map((item, index) =>
        <div className="guided-appointment" key={item.id ?? index}>
          <dt><strong>{item.service_type}</strong><span>{label(item.status)}</span></dt>
          <dd>{rescheduled === item && item.status === 'scheduled' && records.original_start &&
            Date.parse(item.scheduled_start) !== Date.parse(records.original_start) && <span className="guided-confirmed-time">Confirmed new time</span>}
          <time dateTime={item.scheduled_start}>{date(item.scheduled_start)}</time>{item.vehicle && <small>{item.vehicle}</small>}</dd>
        </div>) : <RecordRow name="Status">No scheduled appointments</RecordRow>}
    </RecordGroup>}
    {records.survey && <RecordGroup title={records.survey.submitted_at ? 'Submitted feedback' : 'Survey answers'}>
      <RecordRow name="Status">{records.survey.submitted_at ? 'Submitted by ' + (records.survey.method === 'web' ? 'web form' : 'SMS')
        : Object.keys(records.survey.draft).length ? 'Draft' : 'Awaiting feedback'}</RecordRow>
      <RecordRow name="Overall rating">{answers?.overall ? answers.overall + ' / 5' : 'Unanswered'}</RecordRow>
      <RecordRow name="Staff rating">{answers?.staff ? answers.staff + ' / 5' : 'Unanswered'}</RecordRow>
      <RecordRow name="Would recommend">{answers?.recommend == null ? 'Unanswered' : answers.recommend ? 'Yes' : 'No'}</RecordRow>
      <RecordRow name="Comments">{answers?.comments ?? 'Unanswered'}</RecordRow>
    </RecordGroup>}
    {records.maintenance && <RecordGroup title="Maintenance">
      <RecordRow name={records.maintenance.service_type}>{records.maintenance.completed ? 'Completed' : 'Due'}<p>{records.maintenance.due_date}</p></RecordRow>
      <RecordRow name="Routine outreach">{records.eligible ? 'Eligible' : 'Ineligible'}</RecordRow>
      <RecordRow name="Service relationship">{label(records.relationship ?? 'active')}</RecordRow>
      <RecordRow name="SMS consent">{records.sms_opt_out ? 'Opted out' : 'Enabled'}</RecordRow>
    </RecordGroup>}
    {(!collaboration && !records.survey) && <RecordGroup title="Vehicles">
      {records.vehicles.map(item => <RecordRow name={item.model_year + ' ' + item.make + ' ' + item.model} key={item.make + item.model}>
        {item.ownership_reported_at ? 'Formerly owned' : 'Active'}{item.ownership_ended_on && <p>{item.ownership_ended_on}</p>}
      </RecordRow>)}
    </RecordGroup>}
    {!!records.visits?.length && <RecordGroup title="Completed service">
      {records.visits.map((item, index) => <RecordRow name={item.service_type} key={index}>{date(item.completed_at)}</RecordRow>)}
    </RecordGroup>}
  </div>
}
