import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { AlertCircle, ArrowDown, ArrowUp, CarFront, Inbox, LoaderCircle, Navigation, Search } from 'lucide-react'
import { Link } from 'react-router-dom'
import { ApiError } from './api'
import type { Vehicle } from './types'

export function Mark() { return <span className="brand-mark" aria-hidden="true"><Navigation size={19} fill="currentColor" /></span> }
export function Avatar({ name, small = false }: { name: string; small?: boolean }) {
  const initials = name.trim().split(/\s+/).slice(0, 2).map(word => word[0]).join('').toUpperCase()
  const hue = Array.from(name).reduce((sum, char) => sum + char.charCodeAt(0), 0) % 5
  return <span aria-hidden="true" className={'avatar avatar-' + hue + (small ? ' small' : '')}>{initials || '?'}</span>
}
const labels: Record<string, string> = {
  ai: 'AI-owned', human: 'Human-owned', cancelled: 'Canceled', pending: 'Queued',
  answered: 'Answer accepted', held: 'Held for employee', succeeded: 'Completed',
}
export function label(status: string) { return labels[status] ?? status.replaceAll('_', ' ').replace(/^./, char => char.toUpperCase()) }
export function Badge({ status }: { status: string }) {
  return <span className={'badge badge-' + status}><span />{label(status)}</span>
}
export function Busy({ text = 'Loading…' }: { text?: string }) {
  return <div className="state" role="status"><LoaderCircle className="spin" size={22} />{text}</div>
}
export function Empty({ title, detail }: { title: string; detail?: string }) {
  return <div className="state"><span className="empty-icon"><Inbox size={22} /></span><strong>{title}</strong>{detail && <span>{detail}</span>}</div>
}
export function Problem({ error, retry, compact = false }: { error: Error; retry?: () => void; compact?: boolean }) {
  return <div className={compact ? 'notice error' : 'state error-state'} role="alert">
    <AlertCircle size={18} /><div><strong>{error instanceof ApiError && error.status === 403 ? 'Permission denied' : error instanceof ApiError && error.status === 409 ? 'State changed' : 'Unable to complete request'}</strong>
    <div>{error instanceof TypeError ? 'Connection unavailable. Reconnect and try again.' : error.message}</div></div>
    {retry && <button className="button secondary" onClick={retry}>Retry</button>}
  </div>
}
export function LoadMore({ busy, onClick, text = 'Load more' }: { busy: boolean; onClick: () => void; text?: string }) {
  return <div className="load-more"><button className="button secondary" disabled={busy} onClick={onClick}>{busy ? 'Loading…' : text}</button></div>
}
export function SearchBox({ value, onChange, title, placeholder }: { value: string; onChange: (text: string) => void; title: string; placeholder?: string }) {
  return <label className="searchbox"><Search size={16} /><input type="search" aria-label={title} value={value} maxLength={120} onChange={e => onChange(e.target.value)} placeholder={placeholder ?? title} /></label>
}
export function useSearch(value: string) {
  const [search, setSearch] = useState(value)
  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(value.trim()), 220)
    return () => window.clearTimeout(timer)
  }, [value])
  return search
}
export function PageHeading({ title, caption, action }: { title: string; caption?: string; action?: ReactNode }) {
  return <header className="page-heading"><div><h1>{title}</h1>{caption && <p>{caption}</p>}</div>{action}</header>
}
export function Panel({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return <section className="surface"><header className="section-heading"><h2>{title}</h2>{action}</header>{children}</section>
}
export function VehicleName({ vehicle }: { vehicle: Vehicle }) {
  return <span className="icon-text"><CarFront size={16} />{vehicle.model_year} {vehicle.make} {vehicle.model}</span>
}
export function stamp(at: string, timezone: string, options?: Intl.DateTimeFormatOptions) {
  return new Intl.DateTimeFormat('en-US', { timeZone: timezone, ...(options ?? { dateStyle: 'medium', timeStyle: 'short' }) }).format(new Date(at))
}
export function localDay(at: Date, timezone: string) {
  return new Intl.DateTimeFormat('en-CA', { timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(at)
}
export const timeOnly = { hour: 'numeric', minute: '2-digit' } as const
export function inDay(at: string, timezone: string) {
  return localDay(new Date(at), timezone) === localDay(new Date(), timezone)
    ? stamp(at, timezone, timeOnly) : stamp(at, timezone, { month: 'short', day: 'numeric' })
}
export function ThreadLink({ id, children = 'View conversation' }: { id: string; children?: ReactNode }) {
  return <Link className="text-link" to={'/inbox/' + id}>{children}</Link>
}
export function Composer({ title, placeholder, action, limit = 1600, busy, onSubmit, children, draft, onDraft, focus, enterToSend, compactSend, guidedAction }: {
  title: string; placeholder: string; action: string; limit?: number; busy: boolean
  onSubmit: (body: string) => Promise<unknown>; children?: ReactNode
  draft?: string; onDraft?: (value: string, submitted?: string) => void; focus?: boolean; enterToSend?: boolean; compactSend?: boolean; guidedAction?: string
}) {
  const [local, setLocal] = useState('')
  const body = draft ?? local
  const setBody = onDraft ?? setLocal
  const locked = useRef(false)
  const composing = useRef(false)
  const field = useRef<HTMLTextAreaElement>(null)
  useEffect(() => { if (focus) field.current?.focus({ preventScroll: true }) }, [focus])
  async function submit(event: FormEvent) {
    event.preventDefault()
    const text = body.trim()
    if (!text || busy || locked.current || composing.current) return
    locked.current = true
    try {
      await onSubmit(text)
      if (onDraft) onDraft('', body)
      else setLocal('')
    } catch { /* The mutation renders its own error. */ }
    finally { locked.current = false }
  }
  return <form className="composer" onSubmit={submit}>
    <label><span className="sr-only">{title}</span><textarea ref={field} rows={2} placeholder={placeholder} maxLength={limit} value={body} readOnly={busy}
      data-guided-action={body.trim() ? undefined : guidedAction}
      onCompositionStart={() => { composing.current = true }} onCompositionEnd={() => { composing.current = false }}
      onKeyDown={event => {
        if (!enterToSend || event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing || composing.current) return
        event.preventDefault()
        if (!event.repeat && !busy && !locked.current && body.trim()) event.currentTarget.form?.requestSubmit()
      }} onChange={event => setBody(event.target.value)} /></label>
    <div className="composer-bar">{children}<button className="button primary" aria-label={compactSend ? action : undefined} disabled={busy || !body.trim()}
      data-guided-action={body.trim() ? guidedAction : undefined}>
      {compactSend ? <ArrowUp size={20} aria-hidden="true" /> : busy ? 'Submitting…' : action}
    </button></div>
  </form>
}

export function HistoryScroller({ latest, length, children, title, follow = false, tail = false }: {
  latest: string; length: number; children: ReactNode; title: string; follow?: boolean; tail?: boolean
}) {
  const pane = useRef<HTMLDivElement>(null)
  const nearBottom = useRef(true)
  const previous = useRef({ latest: '', height: 0, length: 0 })
  const [newItems, setNewItems] = useState(false)
  useEffect(() => {
    const node = pane.current
    if (!node || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => {
      if (nearBottom.current) node.scrollTop = node.scrollHeight
      previous.current.height = node.scrollHeight
    })
    observer.observe(node)
    return () => observer.disconnect()
  }, [])
  useLayoutEffect(() => {
    const node = pane.current
    if (!node) return
    const changed = latest !== previous.current.latest
    if (previous.current.length === 0 || (changed && (nearBottom.current || follow))) node.scrollTop = node.scrollHeight
    else if (changed) setNewItems(true)
    else if (length > previous.current.length && !nearBottom.current) node.scrollTop += node.scrollHeight - previous.current.height
    else if (tail && nearBottom.current) node.scrollTop = node.scrollHeight
    previous.current = { latest, height: node.scrollHeight, length }
  }, [latest, length, follow, tail])
  return <div className="scroller-wrap">
    <div className="history-scroller" aria-label={title} tabIndex={0} ref={pane} onScroll={() => {
      const node = pane.current
      if (!node) return
      nearBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < 86
      if (nearBottom.current) setNewItems(false)
    }}>{children}</div>
    {newItems && <button className="new-messages button primary" onClick={() => {
      if (pane.current) pane.current.scrollTop = pane.current.scrollHeight
      setNewItems(false)
    }}><ArrowDown size={15} /> New messages</button>}
  </div>
}
