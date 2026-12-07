import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, ArrowUpRight, Bot, CalendarDays, CarFront, CircleAlert, History, LockKeyhole, MessageSquare, PanelRightClose, PanelRightOpen, UserRound } from 'lucide-react'
import { api, change, chronological, guidedWorkspace, HUB, STAFF, unique, useHistory, usePages, useStaffPages, useWrite } from './api'
import { useWorkspace } from './app'
import { outreachNames } from './lifecycle'
import { canAnswerConsultation, staffFollowupFailed, useConsultationAnswer } from './consultations'
import { CollaborationGuide, collaborationAction } from './guided-progress'
import type { CollaborationRecords } from './guided-progress'
import type { AgendaItem, Consultation, Employee, InboxFilter, InboxItem, Owner, Thread, ThreadDetail, TimelineItem, TimelinePage } from './types'
import { Avatar, Badge, Busy, Composer, Empty, inDay, label, LoadMore, localDay, Problem, SearchBox, HistoryScroller, stamp, timeOnly, useSearch, VehicleName } from './ui'

const filters: Record<InboxFilter, string> = {
  all: 'All conversations', mine: 'Assigned to me', unassigned: 'Unassigned',
  attention: 'Needs employee input', ai: 'AI-owned', human: 'Human-owned',
}

export function Inbox() {
  const { id } = useParams()
  const { workspace } = useWorkspace()
  const [searchParams, setSearchParams] = useSearchParams()
  const filterValue = searchParams.get('filter') ?? 'all'
  const filter = Object.hasOwn(filters, filterValue) ? filterValue as InboxFilter : 'all'
  const [input, setInput] = useState('')
  const q = useSearch(input)
  const threads = usePages<InboxItem>(HUB + '/inbox', { filter, q }, 6500)
  const employeesQuery = useStaffPages<Employee>(STAFF + '/employees')
  const employees = employeesQuery.data?.pages.flat() ?? []
  const items = unique(threads.data?.pages.flatMap(page => page.items) ?? [])
  const query = searchParams.toString()
  const inboxPath = '/inbox' + (query ? '?' + query : '')
  const [defaultSelection, setDefaultSelection] = useState<{ id: string; list: string }>()
  const firstItem = items[0]?.id
  const list = filter + ':' + q
  useEffect(() => {
    if (firstItem) setDefaultSelection(current => current?.list === list ? current : { id: firstItem, list })
  }, [firstItem, list])
  const selection = id ?? (defaultSelection?.list === list ? defaultSelection.id : firstItem)
  const entry = items.find(row => row.id === selection)
  return <div className={'inbox-page ' + (id ? 'inbox-selected' : '')}>
    <div className="inbox-grid">
      <section className="inbox-list" aria-label="Conversation list">
        <div className="list-controls"><h1>Inbox</h1>
          <SearchBox title="Search conversations" placeholder="Search conversations…" value={input} onChange={setInput} />
          <div className="queue-views" aria-label="Conversation views">
            <button aria-pressed={filter === 'all'} onClick={() => setSearchParams({})}>All</button>
            <button aria-pressed={filter === 'attention'} onClick={() => setSearchParams({ filter: 'attention' })}>Needs input</button>
            <button aria-pressed={filter === 'mine'} onClick={() => setSearchParams({ filter: 'mine' })}>Mine</button>
          </div>
          <select className="inbox-filter" aria-label="Filter conversations" value={filter} onChange={e => {
            setSearchParams(e.target.value === 'all' ? {} : { filter: e.target.value })
          }}>{Object.entries(filters).map(([key, value]) => <option key={key} value={key}>{value}</option>)}</select>
        </div>
        <div className="list-results">
          {threads.isPending && <Busy text="Loading conversations…" />}
          {threads.error && <Problem error={threads.error} retry={() => void threads.refetch()} compact />}
          {threads.data && !items.length && <Empty title="No conversations found" detail={filter === 'attention' ? 'New consultation requests will appear here.' : 'Try a different search or filter.'} />}
          {items.map(item => {
            const name = item.customer_name ?? item.sender_number ?? 'Unknown customer'
            const employee = employees.find(person => person.id === item.assigned_employee_id)
            return <Link to={'/inbox/' + item.id + (query ? '?' + query : '')} key={item.id} aria-current={selection === item.id ? 'page' : undefined} className={'thread-row' + (selection === item.id ? ' selected' : '')}>
              <Avatar name={name} /><div className="thread-row-text"><div className="thread-row-top"><strong>{name}</strong><time dateTime={item.last_activity}>{inDay(item.last_activity, workspace.timezone)}</time></div>
                <p>{item.preview ?? 'No messages yet'}</p>
                <div className="thread-row-status"><span className={'row-owner row-owner-' + item.owner} title={label(item.owner)}>{item.owner === 'ai' ? <Bot size={14} /> : <UserRound size={14} />}
                    <span className="sr-only">{label(item.owner)}</span></span>{employee && <span className="assignee">{employee.display_name}</span>}
                  {item.waiting_for_staff && <span className="row-attention" title="Staff consultation"><CircleAlert size={15} /><span className="sr-only">Staff consultation</span></span>}
                  {['failed','uncertain'].includes(item.delivery_status ?? '') && <Badge status={item.delivery_status!} />}
                </div>
              </div>
            </Link>
          })}
          {threads.hasNextPage && <LoadMore busy={threads.isFetching} onClick={() => void threads.fetchNextPage({ cancelRefetch: false })} />}
        </div>
      </section>
      {selection ? <ThreadView key={selection} id={selection} entry={entry} employees={employees} inboxPath={inboxPath}
        moreEmployees={employeesQuery.hasNextPage ? () => void employeesQuery.fetchNextPage({ cancelRefetch: false }) : undefined} />
        : <div className="inbox-placeholder"><Empty title="Select a conversation" detail="Customer messages and private staff activity appear here." /></div>}
    </div>
  </div>
}

function ThreadView({ id, entry, employees, inboxPath, moreEmployees }: { id: string; entry?: InboxItem; employees: Employee[]; inboxPath: string; moreEmployees?: () => void }) {
  const { profile, workspace, drafts } = useWorkspace()
  const timezone = workspace.timezone
  const path = STAFF + '/conversations/' + id
  const [search] = useSearchParams()
  const guidedBack = guidedWorkspace()
  const guide = guidedBack?.match(/^\/experience\/(consultation|takeover)(\?walkthrough=1)?$/)
  const guidedScenario = guide?.[1]
  const guidancePath = '/guided/scenarios/' + guidedScenario + (guide?.[2] ?? '')
  const guidance = useQuery({
    queryKey: [guidancePath],
    queryFn: ({ signal }) => api<{ records: CollaborationRecords & { conversation_id: string }; session: { progress: Record<string, string> } }>(guidancePath, { signal }),
    enabled: !!guidedScenario, refetchInterval: 2200,
  })
  const history = useHistory<TimelineItem, TimelinePage<TimelineItem>>(HUB + '/conversations/' + id + '/timeline', 2500)
  const thread = useQuery({
    queryKey: [path], queryFn: ({ signal }) => api<ThreadDetail>(path, { signal }), refetchInterval: 4000,
  })
  const consult = useStaffPages<Consultation>(STAFF + '/consultations', { conversation_id: id }, 4500)
  const openConsult = useStaffPages<Consultation>(STAFF + '/consultations', { conversation_id: id, status: 'open' }, 4500)
  const [showContext, setShowContext] = useState(() => window.innerWidth > 1150)
  useEffect(() => {
    const viewport = window.matchMedia('(min-width: 1151px)')
    function update(event: MediaQueryListEvent) { setShowContext(event.matches) }
    viewport.addEventListener('change', update)
    return () => viewport.removeEventListener('change', update)
  }, [])
  const [composer, setComposer] = useState<'note' | 'sms' | 'answer' | null>(null)
  const [requestId, setRequestId] = useState<string>()
  const [, updateDrafts] = useState(0)
  const contextToggle = useRef<HTMLButtonElement>(null)
  const detailsClose = useRef<HTMLButtonElement>(null)
  const [narrowContext, setNarrowContext] = useState(() => window.innerWidth <= 1150)
  useEffect(() => {
    const viewport = window.matchMedia('(max-width: 1150px)')
    const update = (event: MediaQueryListEvent) => setNarrowContext(event.matches)
    viewport.addEventListener('change', update)
    return () => viewport.removeEventListener('change', update)
  }, [])
  const contextOverlay = showContext && narrowContext
  useEffect(() => {
    if (contextOverlay) detailsClose.current?.focus({ preventScroll: true })
  }, [contextOverlay])
  function closeContext() {
    setShowContext(false)
    requestAnimationFrame(() => contextToggle.current?.focus())
  }
  const [feedback, setFeedback] = useState('')
  const smsRetry = useRef<{ body: string; id: string } | null>(null)
  const writes = [path, HUB, STAFF + '/consultations', ...(guidedScenario ? [guidancePath] : [])]
  const answer = useConsultationAnswer(id)
  const ownership = useWrite<Thread, { owner: Owner; version: number }>(
    input => change(path + '/ownership/' + input.owner, 'PUT', { expected_version: input.version }), writes)
  const assignment = useWrite<Thread, string>(employee => change(path + '/assignment', 'PUT', { employee_id: employee || null }), writes)
  const note = useWrite<unknown, string>(body => change(path + '/notes', 'POST', { body }), writes)
  const reply = useWrite<unknown, string>(body => {
    if (smsRetry.current?.body !== body) smsRetry.current = { body, id: crypto.randomUUID() }
    return change(path + '/replies', 'POST', { body, request_id: smsRetry.current.id })
  }, writes)

  if (!thread.data) return <section className="inbox-placeholder"><Link className="mobile-back text-link" to={inboxPath}><ArrowLeft size={16} /> Conversations</Link>
    {thread.error ? <Problem error={thread.error} retry={() => void thread.refetch()} /> : <Busy text="Loading conversation…" />}</section>
  const data = thread.data
  const customer = data.context.customer
  const name = customer?.name ?? entry?.sender_number ?? 'Unknown customer'
  const allowed = data.status === 'open' && (profile.role === 'manager' || !data.assigned_employee_id || data.assigned_employee_id === profile.id)
  const humanComposer = data.owner === 'human' && allowed
  const owner = employees.find(person => person.id === data.assigned_employee_id)
  const consults = new Map<string, Consultation>()
  for (const item of [...(openConsult.data?.pages.flat() ?? []), ...(consult.data?.pages.flat() ?? []), ...(answer.data ? [answer.data] : [])]) {
    const prior = consults.get(item.id)
    if (!prior || prior.updated_at < item.updated_at ||
      (prior.updated_at === item.updated_at && item.followup_status !== undefined)) consults.set(item.id, item)
  }
  const consultations = [...consults.values()]
  const open = consultations.filter(item => item.status === 'open')
  const eligible = open.filter(item => canAnswerConsultation(item, profile, data.owner === 'ai' && data.status === 'open'))
  const guidedAnswer = guidedScenario === 'consultation' ? eligible.find(item => item.id === search.get('answer')) : undefined
  const guideRecords = guidance.data?.records.conversation_id === id ? guidance.data.records : undefined
  const takeover = guidedScenario === 'takeover' && (!guidance.data || !!guideRecords)
  const activeComposer = composer ?? (humanComposer ? 'sms' : eligible.length && !takeover ? 'answer' : 'note')
  const request = requestId ? consults.get(requestId) : guidedAnswer ?? eligible[0]
  const currentRequest = open.find(item => item.id === request?.id) ?? open[0] ??
    guideRecords?.consultations?.find(item => item.status === 'open' && (!item.id || !consults.has(item.id)))
  const actionableRequest = eligible.find(item => item.id === currentRequest?.id)
  const showStaffRequest = currentRequest && !takeover
  const awaitingEmployeeSMS = takeover && data.owner === 'human' && guideRecords?.employee_sms_status !== 'delivered'
  const guideComplete = !!guidedScenario && guidance.data?.session.progress[guidedScenario] === 'completed'
  const action = guidedScenario && (takeover || (guidedScenario === 'consultation' && !!guideRecords))
    ? collaborationAction(guidedScenario, { ...guideRecords, owner: data.owner,
      consultations: currentRequest ? [currentRequest] : guideRecords?.consultations }, guideComplete) : undefined
  const answering = activeComposer === 'answer' && request && eligible.some(item => item.id === request.id)
  const editing = activeComposer === 'note' ? allowed : activeComposer === 'sms' ? humanComposer : answering
  const smsDraft = drafts.has(id + '/sms')
  const draftKey = id + '/' + (activeComposer === 'answer' ? 'answer/' + request?.id : activeComposer)
  const draft = drafts.get(draftKey) ?? ''
  const busy = note.isPending || reply.isPending || answer.isPending
  const formError = activeComposer === 'note' ? note.error : activeComposer === 'sms' ? reply.error : null
  function startAnswer(consultation: Consultation) {
    answer.reset()
    setFeedback('')
    setRequestId(consultation.id)
    setComposer('answer')
  }
  const messages = chronological(history.data?.pages.flatMap(page => page.items) ?? [])
  const events = chronological([
    ...messages.map(item => ({ id: item.id, at: item.at, item })),
    ...consultations.map(consultation => ({ id: consultation.id, at: consultation.created_at, consultation })),
    ...consultations.filter(item => item.answered_at && item.public_fact).map(consultation => ({
      id: consultation.id + '-answer', at: consultation.answered_at!, answer: consultation,
    })),
  ])
  return <div className={'thread-layout ' + (showContext ? 'context-open' : '')}>
    <section className="thread-view" aria-label="Active conversation" inert={contextOverlay}>
      <div className="thread-header">
        <Link className="icon-button mobile-back" to={inboxPath} aria-label="Back to conversations"><ArrowLeft size={18} /></Link>
        <Avatar name={name} /><div className="thread-heading"><h2>{name}</h2><span>{customer?.phone_number ?? entry?.sender_number ?? 'SMS conversation'}</span></div>
        <div className={'thread-owner row-owner-' + data.owner}>
          {data.owner === 'ai' ? <Bot size={15} /> : <UserRound size={15} />}
          <div><span aria-label={label(data.owner)}>{data.status === 'closed' ? 'Closed' : data.owner === 'ai' ? 'AI in control' : 'Employee in control'}</span>
            {data.status !== 'closed' && <small>{data.owner === 'ai' ? 'AI handles replies' : 'AI replies are paused'}</small>}</div>
        </div>
        {allowed && <button className={'button ownership-action ' + (takeover && !awaitingEmployeeSMS ? 'primary' : 'secondary')}
          data-guided-action={action === 'takeover' || action === 'return-ai' ? action : undefined}
          disabled={ownership.isPending || busy || awaitingEmployeeSMS} onClick={() => {
          setFeedback('')
          ownership.mutate({ owner: data.owner === 'ai' ? 'human' : 'ai', version: data.ownership_version }, {
            onSuccess: result => {
              setComposer(result.owner === 'human' ? 'sms' : null)
              setFeedback(result.owner === 'human' ? 'You took ownership.' : 'Returned to the AI advisor.')
            },
          })
        }}>{data.owner === 'ai' ? 'Take over' : 'Return to AI'}</button>}
        <button ref={contextToggle} className="icon-button" aria-label={showContext ? 'Hide customer details' : 'Show customer details'} aria-expanded={showContext} onClick={() => setShowContext(value => !value)}>
          {showContext ? <PanelRightClose size={19} /> : <PanelRightOpen size={19} />}
        </button>
      </div>
      {ownership.error && <Problem error={ownership.error} compact />}
      {thread.isRefetchError && <Problem error={thread.error} retry={() => void thread.refetch()} compact />}
      <HistoryScroller latest={events.at(-1)?.id ?? ''} length={events.length} title="Conversation timeline">
        {history.isPending && <Busy text="Loading messages…" />}
        {history.error && <Problem error={history.error} retry={() => void history.refetch()} compact />}
        {consult.error && <Problem error={consult.error} retry={() => void consult.refetch()} compact />}
        {history.hasNextPage && <LoadMore busy={history.isFetching} text="Load earlier messages" onClick={() => void history.fetchNextPage({ cancelRefetch: false })} />}
        {consult.hasNextPage && <LoadMore busy={consult.isFetching} text="Load earlier consultations" onClick={() => void consult.fetchNextPage({ cancelRefetch: false })} />}
        {history.data && !events.length && <Empty title="No messages yet" />}
        {openConsult.error && <Problem error={openConsult.error} retry={() => void openConsult.refetch()} compact />}
        {openConsult.hasNextPage && <LoadMore busy={openConsult.isFetching} text="Load more open requests" onClick={() => void openConsult.fetchNextPage({ cancelRefetch: false })} />}
        <div className="timeline">
          {events.map((event, index) => <div key={event.id}>
            {(index === 0 || localDay(new Date(events[index - 1].at), timezone) !== localDay(new Date(event.at), timezone)) &&
              <div className="date-divider"><span />{stamp(event.at, timezone, { dateStyle: 'full' })}<span /></div>}
            {'item' in event ? <TimelineEntry entry={event.item} timezone={timezone} employees={employees} />
              : 'consultation' in event ? <div id={'request-' + event.consultation.id} tabIndex={-1} className={'activity-event' + (event.consultation.status === 'open' ? ' timeline-request' : '')}>
                  <Bot size={17} /><div><strong>AI requested staff input</strong><p>{event.consultation.question}</p>
                    {eligible.some(item => item.id === event.consultation.id) && request?.id !== event.consultation.id &&
                      <button className="text-link" disabled={busy} onClick={() => startAnswer(event.consultation)}>Write approved answer</button>}
                  </div>{event.consultation.status !== 'open' && <Badge status={event.consultation.status} />}
                </div>
                : <div className="activity-event"><Bot size={16} /><div><strong>Approved answer · {employees.find(person => person.id === event.answer.answered_by)?.display_name ?? 'Employee'}</strong><p>{event.answer.public_fact}</p>
                  {event.answer.status === 'answered' && <p className="follow-up">{staffFollowupFailed(event.answer.followup_status)
                    ? 'Advisor follow-up unsuccessful. The approved answer is saved.'
                    : 'Approved answer awaiting advisor follow-up'}</p>}</div></div>}
          </div>)}
        </div>
      </HistoryScroller>
      <footer className={'thread-footer mode-' + activeComposer}>
        {showStaffRequest && <CollaborationGuide scenario={takeover ? 'takeover' : 'consultation'} records={{ consultations: [currentRequest] }} complete={false} workspace
          action={activeComposer !== 'answer' && actionableRequest
            ? <button type="button" className="text-link" disabled={busy} onClick={() => startAnswer(actionableRequest)}>Write approved answer</button> : undefined} />}
        {!showStaffRequest && guidedScenario && (takeover || guideRecords) && <CollaborationGuide scenario={guidedScenario}
          records={{ ...guideRecords, owner: data.owner }} complete={guideComplete} workspace
          action={action === 'return'
            ? <a className="text-link" data-guided-action="return" href={guidedBack ?? '/experience'}>Return to customer conversation</a> : undefined} />}
        {formError && <Problem error={formError} compact />}
        {answer.error && <Problem error={answer.error} compact />}
        {feedback && <div className="inline-success" role="status">{feedback}</div>}
        <div className="composer-tabs" aria-label="Message type">
          {(humanComposer || smsDraft) && <button aria-pressed={activeComposer === 'sms'} disabled={busy}
            data-guided-action={action === 'employee-sms' && activeComposer !== 'sms' ? action : undefined}
            onClick={() => setComposer('sms')}><MessageSquare size={16} />Customer SMS</button>}
          {(allowed || drafts.has(id + '/note')) && <button aria-pressed={activeComposer === 'note'} disabled={busy} onClick={() => setComposer('note')}><LockKeyhole size={15} />Private note</button>}
          {(eligible.length > 0 || activeComposer === 'answer') && <button aria-pressed={activeComposer === 'answer'} disabled={busy}
            data-guided-action={action === 'answer' && (!answering || !draft) ? action : undefined} onClick={() => {
            const selected = eligible.find(item => item.id === requestId) ?? eligible[0]
            if (selected) startAnswer(selected)
          }}><Bot size={16} />Answer AI request{eligible.length > 1 && ' (' + eligible.length + ')'}</button>}
        </div>
        {activeComposer === 'answer' && eligible.length > 1 && <select aria-label="AI request to answer" value={request?.id ?? ''} disabled={busy} onChange={event => {
          const selected = eligible.find(item => item.id === event.target.value)
          if (selected) startAnswer(selected)
        }}>
          {!answering && <option value={request?.id ?? ''} disabled>Choose an open request</option>}
          {eligible.map(item => <option key={item.id} value={item.id}>{item.question}</option>)}
        </select>}
        {editing ? <Composer key={draftKey}
          title={activeComposer === 'answer' ? 'Approved answer' : activeComposer === 'note' ? 'Private note' : 'Customer reply'}
          action={activeComposer === 'answer' ? 'Submit approved answer' : activeComposer === 'note' ? 'Add note' : 'Send SMS'}
          placeholder={activeComposer === 'answer' ? 'Enter a fact approved for this customer' : activeComposer === 'note' ? 'Write a note for your team' : 'Write a reply to the customer'}
          limit={activeComposer === 'answer' ? 500 : 1600} busy={busy} focus={activeComposer === 'answer' && !!composer}
          guidedAction={action === 'employee-sms' && activeComposer === 'sms' ? action :
            action === 'answer' && activeComposer === 'answer' && draft ? action : undefined}
          draft={draft} onDraft={(value, submitted) => {
            if (submitted !== undefined && drafts.get(draftKey) !== submitted) return
            if (value.trim()) drafts.set(draftKey, value)
            else drafts.delete(draftKey)
            updateDrafts(count => count + 1)
          }} onSubmit={async body => {
            setFeedback('')
            if (activeComposer === 'answer' && request) {
              setRequestId(request.id)
              setComposer('answer')
              await answer.mutateAsync({ id: request.id, body })
              setFeedback('Approved answer accepted.')
              setRequestId(undefined)
              setComposer(null)
            } else if (activeComposer === 'note') {
              await note.mutateAsync(body)
              setFeedback('Private note added.')
            } else {
              await reply.mutateAsync(body)
              smsRetry.current = null
              setFeedback('Customer SMS queued for delivery.')
            }
          }}><div className="muted">{activeComposer === 'answer' ? 'AI uses this fact to write the customer reply' : activeComposer === 'note' ? 'Visible to employees only' : 'Sent to the customer'}
            {activeComposer === 'answer' && request && <button type="button" className="text-link review-request" onClick={() => {
              const event = document.getElementById('request-' + request.id)
              event?.focus({ preventScroll: true })
              event?.scrollIntoView({ block: 'nearest' })
            }}>View request</button>}</div>
          </Composer>
          : <p className="muted composer-disabled">{activeComposer === 'answer' ? 'This request can no longer be answered.' : data.status === 'closed' ? 'This conversation is read-only.' : allowed ? 'Take over to send a customer SMS.' : 'Assigned to ' + (owner?.display_name ?? 'another employee') + '.'}
          </p>}
        {!editing && draft && <div className="retained-draft">
          <label>Unsent draft<textarea rows={2} value={draft} readOnly /></label>
          <button className="text-link" onClick={() => { drafts.delete(draftKey); updateDrafts(count => count + 1) }}>Discard draft</button>
        </div>}
      </footer>
    </section>
    {showContext && <button className="context-overlay" aria-label="Dismiss customer details" tabIndex={-1} onClick={closeContext} />}
    {showContext && <aside className="context-panel" aria-label="Customer details" onKeyDown={event => { if (event.key === 'Escape') closeContext() }}>
      <header><h2>Customer details</h2><button ref={detailsClose} className="icon-button context-close" aria-label="Close customer details" onClick={closeContext}><PanelRightClose size={17} /></button></header>
      <div className="context-identity">
        <Avatar name={name} />
        <div><strong>{name}</strong>
          {(customer?.phone_number ?? entry?.sender_number) && <span>{customer?.phone_number ?? entry?.sender_number}</span>}
          {customer && <Link className="text-link" to={'/customers/' + customer.id}>View customer record <ArrowUpRight size={13} aria-hidden="true" /></Link>}
        </div>
      </div>
      <section><h3><UserRound />Assignment</h3>
        {!allowed && <p>{owner?.display_name ?? (data.assigned_employee_id ? 'Assigned employee' : 'Unassigned')}</p>}
        {allowed && <label className="field-label">Assign conversation<select value={data.assigned_employee_id ?? ''} disabled={assignment.isPending} onChange={e => assignment.mutate(e.target.value, {
          onSuccess: () => setFeedback('Assignment updated.'),
        })}>
          <option value="" disabled={data.owner === 'human'}>Unassigned</option>
          {data.assigned_employee_id && !owner && <option value={data.assigned_employee_id} disabled>Assigned employee</option>}
          {unique([profile, ...employees]).filter(person => (person.id === profile.id || profile.role === 'manager') && (!person.disabled || person.id === data.assigned_employee_id))
            .map(person => <option key={person.id} value={person.id}>{person.display_name}{person.id === profile.id ? ' (me)' : ''}</option>)}
        </select></label>}
        {allowed && profile.role === 'manager' && moreEmployees && <button className="text-link" onClick={moreEmployees}>Load more employees</button>}
        {assignment.error && <Problem error={assignment.error} compact />}
      </section>
      <section><h3><CarFront />Vehicles</h3>{data.context.vehicles.length ? data.context.vehicles.map(vehicle => <div className="context-row" key={vehicle.id}><VehicleName vehicle={vehicle} /></div>) : <p className="muted">No vehicles on file.</p>}</section>
      <section><h3><CalendarDays />Upcoming appointments</h3>{data.context.upcoming_appointments.length ? data.context.upcoming_appointments.map(item => <div className="context-row" key={item.id}><strong>{item.service_type}</strong><time dateTime={item.scheduled_start}>{stamp(item.scheduled_start, timezone)}</time></div>) : <p className="muted">No upcoming appointments.</p>}</section>
      {customer && <ContextHistory id={customer.id} timezone={timezone} />}
      <section><h3><Bot />AI consultations</h3>{open.length
        ? <Link className="text-link" to="/advisor">{open.length} open {open.length === 1 ? 'request' : 'requests'}</Link>
        : <p className="muted">No open requests.</p>}</section>
    </aside>}
  </div>
}

function ContextHistory({ id, timezone }: { id: string; timezone: string }) {
  const history = usePages<AgendaItem>(HUB + '/appointments', { customer_id: id, period: 'history', limit: 3 }, 16_000)
  return <section><h3><History />Appointment history</h3>
    {history.isPending && <Busy />}
    {history.error && <Problem error={history.error} compact />}
    {history.data?.pages[0].items.map(item => <div className="context-row" key={item.id}><strong>{item.service_type}</strong><small><time dateTime={item.scheduled_start}>{stamp(item.scheduled_start, timezone)}</time> · {label(item.status)}</small></div>)}
    {history.data && !history.data.pages[0].items.length && <p className="muted">No appointment history.</p>}
    {history.hasNextPage && <Link className="text-link" to={'/customers/' + id}>View full history</Link>}
  </section>
}

function TimelineEntry({ entry, timezone, employees }: { entry: TimelineItem; timezone: string; employees: Employee[] }) {
  const employee = employees.find(person => person.id === entry.employee_id)?.display_name ?? 'Employee'
  const time = <time dateTime={entry.at}>{stamp(entry.at, timezone, timeOnly)}</time>
  if (entry.kind === 'ownership' || entry.kind === 'appointment' || entry.kind === 'lifecycle') return <div className="activity-event">
    {entry.kind === 'ownership' ? <UserRound size={15} /> : <CalendarDays size={15} />}<div>{entry.body}{entry.employee_id && ' · ' + employee}</div>{entry.kind === 'appointment' && entry.status && <Badge status={entry.status} />}{time}</div>
  if (entry.kind === 'note') return <div className="private-note"><header><LockKeyhole size={14} /> Private note · {employee}{time}</header><p>{entry.body}</p></div>
  const outreach = entry.kind.startsWith('outreach_') ? outreachNames[entry.kind.slice(9) as keyof typeof outreachNames] : null
  return <div className={'message message-' + (outreach ? 'advisor' : entry.kind)}>
    <div className="message-meta"><span>{outreach ?? (entry.kind === 'customer' ? 'Customer' : entry.kind === 'advisor' ? 'AI advisor' : employee)}</span>{time}</div>
    <p>{entry.body}</p>{entry.kind !== 'customer' && <span className="message-status">{entry.status ? label(entry.status) : 'Delivery status unavailable'}</span>}
  </div>
}
