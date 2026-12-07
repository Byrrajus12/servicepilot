import { outreachNames } from './lifecycle'
import { Fragment, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ArrowLeft, ArrowUpRight, Plus, Settings2, Smartphone } from 'lucide-react'
import { chronological, change, DEMO, HUB, unique, useHistory, usePages, useWrite } from './api'
import { ThemeButton, useWorkspace } from './app'
import type { Customer, DemoMessage, DemoPage, DemoReceipt } from './types'
import { Avatar, Busy, Composer, Empty, HistoryScroller, label, LoadMore, localDay, Mark, Problem, stamp, timeOnly } from './ui'

const receiptLabels: Record<string, string> = {
  suppressed: 'Message received. SMS replies are opted out.', control: 'SMS control message received.',
  rate_limited: 'Message received. Advisor processing was rate limited.',
  loop_guard: 'Message received. Automatic reply was skipped.',
}
function feedbackLink(body: string) {
  const match = /https?:\/\/[^\s]+\/feedback#[A-Za-z0-9_-]{43}(?=\s|$)/.exec(body)
  if (!match) return body
  try {
    const url = new URL(match[0])
    if (url.username || url.password || url.pathname !== '/feedback' || url.search ||
        (url.protocol !== 'https:' && (url.protocol !== 'http:' || !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)))) return body
    return <>{body.slice(0, match.index)}<a href={url.href} target="_blank" rel="noreferrer">Open feedback form</a>{body.slice(match.index + match[0].length)}</>
  } catch {
    return body
  }
}
export function Demo() {
  const { id } = useParams()
  const { workspace, drafts } = useWorkspace()
  const [configure, setConfigure] = useState(!id)
  const layout = useRef<HTMLElement>(null)
  useEffect(() => {
    const viewport = window.visualViewport
    if (!viewport) return
    const resize = () => layout.current?.style.setProperty('--visible-height', viewport.height + 'px')
    resize()
    viewport.addEventListener('resize', resize)
    return () => viewport.removeEventListener('resize', resize)
  }, [])
  const navigate = useNavigate()
  const identities = usePages<Customer>(DEMO, {}, undefined, workspace.demo_enabled)
  const customers = unique(identities.data?.pages.flatMap(page => page.items) ?? [])
  const provision = useWrite<Customer, void>(() => change(DEMO, 'POST'), [DEMO, HUB + '/customers'])
  function select(customerId: string) {
    setConfigure(!customerId)
    navigate(customerId ? '/demo/' + customerId : '/demo')
  }
  return <main className="demo-layout" ref={layout}>
    <header className="demo-top"><Link className="brand" to="/inbox"><Mark /><div><strong>ServicePilot</strong><span>Customer SMS demo</span></div></Link>
      <div className="demo-top-actions"><Link className="button secondary" to="/inbox" aria-label="Employee workspace"><ArrowLeft size={16} /><span>Employee workspace</span></Link><ThemeButton /></div>
    </header>
    {!workspace.demo_enabled ? <Empty title="SMS demo is disabled" detail="This workspace does not have development customer simulation enabled." /> : <div className="demo-main">
      <div className="demo-toolbar">
        <div className="icon-text"><Smartphone size={16} /><strong>SMS simulator</strong></div>
        <button className="button secondary" aria-expanded={configure} aria-controls="demo-controls" onClick={() => setConfigure(value => !value)}>
          <Settings2 size={16} /> Test identity
        </button>
        <aside className="demo-controls surface" id="demo-controls" hidden={!configure} aria-label="Test identity">
          <div className="section-body">
            {identities.isPending && <Busy text="Loading synthetic customers." />}
            {identities.error && <Problem error={identities.error} retry={() => void identities.refetch()} compact />}
            <label>Synthetic customer<select value={id ?? ''} onChange={event => select(event.target.value)}>
              <option value="">Select a synthetic customer</option>
              {id && !customers.some(person => person.id === id) && <option value={id}>Current synthetic customer</option>}
              {customers.map(person => <option value={person.id} key={person.id}>{person.name} · {person.phone_number}</option>)}
            </select></label>
            {identities.hasNextPage && <LoadMore busy={identities.isFetching} text="Load more customers" onClick={() => void identities.fetchNextPage({ cancelRefetch: false })} />}
            <button className="button secondary" disabled={provision.isPending} onClick={() => provision.mutate(undefined, {
              onSuccess: customer => select(customer.id),
            })}><Plus size={16} /> {provision.isPending ? 'Creating…' : 'Create synthetic customer'}</button>
            {provision.error && <Problem error={provision.error} compact />}
          </div>
        </aside>
      </div>
      <div className="phone-frame">
        {id ? <Phone key={id} path={DEMO + '/' + id + '/messages'} timezone={workspace.timezone}
          dealership={workspace.name} number={workspace.demo_number} drafts={drafts} /> : <>
          <header className="phone-header"><Avatar name={workspace.name} /><div><strong>{workspace.name}</strong><span>{workspace.demo_number} · SMS</span></div></header>
          <Empty title="Choose a synthetic customer" detail="Select an existing identity or create one to start texting." />
        </>}
      </div>
    </div>}
  </main>
}

export function Phone({ path, timezone, dealership, number, drafts, suggestion, suggestAction, awaitOutreach, outreachReady, canSend = true, draftKey }: {
  path: string; timezone: string; dealership: string; number?: string
  drafts: Map<string, string>; suggestion?: string; awaitOutreach?: boolean; outreachReady?: boolean
  canSend?: boolean; draftKey?: string; suggestAction?: boolean
}) {
  const history = useHistory<DemoMessage, DemoPage>(path, 2250)
  const [, updateDraft] = useState(0)
  const key = draftKey ?? path
  const retry = useRef<{ body: string; id: string } | null>(null)
  const send = useWrite<DemoReceipt, string>(body => {
    if (retry.current?.body !== body) retry.current = { body, id: crypto.randomUUID() }
    return change(path, 'POST', { body, request_id: retry.current.id })
  }, [path, HUB + '/inbox'])
  const data = history.data?.pages[0]
  const messages = chronological(history.data?.pages.flatMap(page => page.items) ?? [])
  const delivered = messages.filter(message => message.direction === 'inbound' || message.status === 'delivered')
  const latest = delivered.at(-1)
  const suppressed = data?.sms_suppressed === true
  const pending = Boolean(data?.advisor_pending && !suppressed && !history.error && canSend)
  const held = messages.some(message => message.status === 'held')
  const latestOutbound = messages.filter(message => message.direction === 'outbound').at(-1)
  const failed = latestOutbound && ['failed', 'uncertain'].includes(latestOutbound.status) ? latestOutbound : null
  const canCompose = (canSend || suppressed) && !history.error &&
    (suppressed || !awaitOutreach || (outreachReady ?? delivered.some(message => !!message.outreach_kind)))
  function insertSuggestion() {
    if (!suggestion || drafts.get(key)) return
    drafts.set(key, suggestion)
    updateDraft(count => count + 1)
    document.querySelector<HTMLTextAreaElement>('.phone-compose textarea')?.focus()
  }
  return <>
    <header className="phone-header"><Avatar name={data?.dealership ?? dealership} />
      <div><strong>{data?.dealership ?? dealership}</strong><span>{number ? 'SMS to ' + number : 'Text message'}{data ? ' · ' + data.customer.name : ''}</span></div>
      {number && (data?.conversation_id ?? send.data?.conversation_id) && <a className="icon-button" href={'/inbox/' + (data?.conversation_id ?? send.data?.conversation_id)} target="_blank" rel="noreferrer" title="Open in employee Inbox" aria-label="Open in employee Inbox"><ArrowUpRight size={19} /></a>}
    </header>
    <HistoryScroller latest={latest?.id ?? ''} length={delivered.length} title="Customer SMS history" follow tail={pending}>
      {history.isPending && <Busy text="Loading SMS history…" />}
      {history.error && <Problem error={history.error} retry={() => void history.refetch()} compact />}
      {history.hasNextPage && <LoadMore busy={history.isFetching} text="Load earlier messages" onClick={() => void history.fetchNextPage({ cancelRefetch: false })} />}
      {data && !delivered.length && (awaitOutreach
        ? <Empty title="Waiting for the dealership text" detail={failed ? 'Try resetting this scenario.' : 'The SMS will appear here when it is delivered.'} />
        : <Empty title="Start the conversation" detail="Send a message to the dealership to begin." />)}
      <div className="phone-messages">{delivered.map((message, index) => {
        const previous = delivered[index - 1]
        const next = delivered[index + 1]
        const day = localDay(new Date(message.at), timezone)
        const newDay = !previous || localDay(new Date(previous.at), timezone) !== day
        const joinsPrevious = !newDay && !message.outreach_kind && previous.direction === message.direction &&
          Date.parse(message.at) - Date.parse(previous.at) <= 300_000
        const joinsNext = next && !next.outreach_kind && next.direction === message.direction &&
          Date.parse(next.at) - Date.parse(message.at) <= 300_000 && localDay(new Date(next.at), timezone) === day
        return <Fragment key={message.id}>
          {newDay && <div className="date-divider">{stamp(message.at, timezone, { dateStyle: 'medium' })}</div>}
          <div className={'phone-message ' + message.direction} data-joined={joinsPrevious} data-continues={!!joinsNext}>
            {message.outreach_kind && <small className="phone-outreach">{outreachNames[message.outreach_kind]}</small>}
            <p>{message.outreach_kind === 'feedback' ? feedbackLink(message.body ?? '') : message.body}</p>
            {!joinsNext && <time dateTime={message.delivered_at ?? message.at}>{stamp(message.delivered_at ?? message.at, timezone, timeOnly)}</time>}
          </div>
        </Fragment>
      })}{pending && <div className="phone-message outbound advisor-typing" role="status">
        <span className="sr-only">AI advisor is typing</span>
        <span className="advisor-typing-dots" aria-hidden="true"><i /><i /><i /></span>
      </div>}</div>
    </HistoryScroller>
    <div className="phone-status" aria-live="polite">
      {suppressed && <span>SMS is paused. The advisor won’t reply until you text START.</span>}
      {!suppressed && !pending && held && <span>Waiting for an employee reply</span>}
      {failed && <span>Dealership SMS delivery {label(failed.status).toLowerCase()}</span>}
      {!suppressed && latest?.status === 'failed' && <span>The advisor could not process this message.</span>}
      {!suppressed && send.data?.processing && receiptLabels[send.data.processing] && <span>{receiptLabels[send.data.processing]}</span>}
    </div>
    {send.error && <Problem error={send.error} compact />}
    {data && canCompose && !suppressed && suggestion && !data.customer_has_texted && !send.data &&
      <button type="button" className="guided-suggestion"
        data-guided-action={suggestAction && !drafts.get(key) ? 'suggestion' : undefined}
        aria-disabled={!!drafts.get(key)} onClick={insertSuggestion}>Use suggested message</button>}
    {data && (canCompose || !!drafts.get(key)) && <footer className="phone-compose"><Composer title="Customer SMS" placeholder="Text message…" action="Send" limit={number ? 1600 : 500} busy={send.isPending || !canCompose} enterToSend compactSend draft={drafts.get(key) ?? ''} onDraft={(value, submitted) => {
      if (submitted !== undefined && drafts.get(key) !== submitted) return
      if (value.trim()) drafts.set(key, value)
      else drafts.delete(key)
      updateDraft(count => count + 1)
    }} onSubmit={async body => {
      await send.mutateAsync(body)
      retry.current = null
    }} /></footer>}
  </>
}

