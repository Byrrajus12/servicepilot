import { render, screen, fireEvent, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { App, ThemeProvider } from '../app'
import { chronological, createClient, sessionKey } from '../api'
import type { Consultation, Profile, ThreadDetail, Workspace } from '../types'

const profile: Profile = { id: 'me', tenant_id: 'dealer', username: 'advisor', display_name: 'Avery Walsh', role: 'advisor', disabled: false }
const workspace: Workspace = {
  id: 'dealer', slug: 'cedar-ridge-motors', name: 'Cedar Ridge Motors', timezone: 'America/Detroit',
  opens_at: '08:00:00', closes_at: '17:00:00', service_days: [0, 1, 2, 3, 4], demo_enabled: true, demo_number: '+12065550100',
}
const customer = { id: 'customer', name: 'Maya Chen', phone_number: '+14255550101' }
const at = '2026-11-25T17:00:00Z'
const consultation: Consultation = {
  id: 'question', conversation_id: 'thread', inbound_id: 'inbound', question: 'Is a loaner available Friday?',
  status: 'open', assigned_id: null, public_fact: null, answered_by: null, answered_at: null, resolved_at: null, created_at: at, updated_at: at,
}

function workspaceFixture({ signedIn = true, manager = false, withConsultation = false, stale = false } = {}) {
  let authenticated = signedIn
  let consultationState = consultation
  let owner: 'ai' | 'human' = 'ai'
  let notes: { id: string; body: string; kind: string; at: string; employee_id: string }[] = []
  const requests: { url: string; method: string; body: unknown }[] = []
  const mock = vi.fn(async (path: string, options?: RequestInit) => {
    const url = new URL(path, 'http://localhost')
    const pathname = url.pathname.replace('/api', '')
    const method = options?.method ?? 'GET'
    const body = options?.body ? JSON.parse(String(options.body)) : null
    requests.push({ url: pathname, method, body })
    if (pathname === '/staff/browser-session') { authenticated = true; return new Response(null, { status: 204 }) }
    if (!authenticated) return Response.json({ detail: 'Invalid employee credentials' }, { status: 401 })
    if (pathname === '/staff/me') return Response.json({ ...profile, role: manager ? 'manager' : 'advisor' })
    if (pathname.endsWith('/workspace')) return Response.json(workspace)
    if (pathname.endsWith('/overview')) return Response.json({ ai: 1, human: 0, attention: 0, today: 1, open_consultations: 0, upcoming: [] })
    if (pathname.endsWith('/employees')) return Response.json([profile])
    if (pathname.endsWith('/service-settings')) return Response.json({ services: [], policies: {}, closed_dates: [], revision: '1' })
    const thread: ThreadDetail = { id: 'thread', status: 'open', owner, assigned_employee_id: owner === 'human' ? 'me' : null,
      ownership_version: owner === 'human' ? 1 : 0, waiting_for_staff: withConsultation, customer_id: customer.id, updated_at: at,
      context: { customer, customer_resolution: 'resolved', vehicles: [], upcoming_appointments: [] } }
    if (pathname.endsWith('/inbox')) return Response.json({ items: [{ ...thread, customer_name: customer.name,
      sender_number: customer.phone_number, preview: 'Could I get a loaner?', last_activity: at, delivery_status: null }], next_offset: null })
    if (pathname.endsWith('/consultations')) return Response.json(withConsultation && (!url.searchParams.has('status') || consultationState.status === 'open') ? [consultationState] : [])
    if (pathname.endsWith('/timeline')) return Response.json({ items: [
      { id: 'inbound', at, kind: 'customer', body: 'Could I get a loaner?', status: null },
      { id: 'outbound', at: '2026-11-25T17:00:01Z', kind: 'advisor', body: 'I’ll check with our team.', status: 'pending' },
      ...notes,
    ], before: null })
    if (pathname.endsWith('/thread')) return Response.json(thread)
    if (pathname.endsWith('/answer')) {
      if (stale) {
        consultationState = { ...consultation, status: 'canceled', updated_at: '2026-11-25T17:00:02Z' }
        return Response.json({ detail: 'Consultation is no longer open' }, { status: 409 })
      }
      consultationState = { ...consultation, status: 'answered', public_fact: body.public_fact, answered_by: profile.id, answered_at: '2026-11-25T17:00:02Z', updated_at: '2026-11-25T17:00:02Z' }
      return Response.json(consultationState)
    }
    if (pathname.endsWith('/ownership/human')) { owner = 'human'; return Response.json({ ...thread, owner, ownership_version: 1 }) }
    if (pathname.endsWith('/notes')) {
      notes = [{ id: 'note', body: body.body, at: '2026-11-25T17:00:04Z', kind: 'note', employee_id: profile.id }]
      return Response.json(notes[0], { status: 201 })
    }
    if (pathname.endsWith('/customers')) return Response.json({ items: [customer], next_offset: null })
    if (pathname.endsWith('/customers/customer')) return Response.json({ ...customer, vehicles: { items: [], next_offset: null } })
    if (pathname.endsWith('/appointments')) return Response.json({ items: [{
      id: 'visit', customer, vehicle: { model_year: 2024, make: 'Ford', model: 'Escape' },
      conversation_id: 'thread', scheduled_start: at, scheduled_end: '2026-11-25T17:45:00Z', service_type: 'Brake inspection', status: 'scheduled',
    }], next_offset: null })
    return Response.json({ detail: 'Missing mock for ' + pathname }, { status: 404 })
  })
  vi.stubGlobal('fetch', mock)
  return { requests, expire: () => { authenticated = false } }
}

function view(path: string) {
  const client = createClient()
  client.setDefaultOptions({ queries: { retry: false } })
  render(<QueryClientProvider client={client}><ThemeProvider><MemoryRouter initialEntries={[path]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><App /></MemoryRouter></ThemeProvider></QueryClientProvider>)
  return client
}

describe('employee workspace', () => {
  it('protects deep links, signs in, shows scoped appointments, and handles expiry', async () => {
    const server = workspaceFixture({ signedIn: false })
    const client = view('/appointments?day=2026-11-25')
    expect(await screen.findByRole('heading', { name: 'Employee sign in' })).toBeTruthy()
    expect(server.requests.every(request => request.url === '/staff/me')).toBe(true)
    fireEvent.change(screen.getByLabelText('Dealership slug'), { target: { value: workspace.slug } })
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'advisor' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'password' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('Brake inspection')).toBeTruthy()
    expect(screen.getByText('45 min')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Open SMS' }).getAttribute('href')).toBe('/inbox/thread')
    server.expire()
    await client.invalidateQueries({ queryKey: sessionKey })
    expect(await screen.findByText('Your session ended. Sign in to continue.')).toBeTruthy()
    expect(screen.queryByText('Brake inspection')).toBeNull()
  })

  it('preserves private staff notes and requires takeover before sending customer SMS', async () => {
    const server = workspaceFixture()
    view('/inbox/thread')
    expect(await screen.findByText('I’ll check with our team.')).toBeTruthy()
    expect(screen.getByText('Queued')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Send SMS' })).toBeNull()
    fireEvent.change(screen.getByRole('textbox', { name: 'Private note' }), { target: { value: 'Verify the key drop process first.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add note' }))
    const timeline = screen.getByLabelText('Conversation timeline')
    expect(await within(timeline).findByText('Verify the key drop process first.')).toBeTruthy()
    expect(within(timeline).getByText('Private note · Avery Walsh')).toBeTruthy()
    expect(server.requests.some(request => request.method === 'POST' && request.url.endsWith('/replies'))).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Take over' }))
    expect(await screen.findByRole('button', { name: 'Send SMS' })).toBeTruthy()
    expect(screen.getByText('AI replies are paused')).toBeTruthy()
  })

  it.each([false, true])('submits an approved consultation fact and handles stale answers (%s)', async stale => {
    const server = workspaceFixture({ withConsultation: true, stale })
    view('/inbox/thread')
    const field = await screen.findByRole('textbox', { name: 'Approved answer' })
    fireEvent.change(field, { target: { value: 'Loaners are available after 10 AM.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Submit approved answer' }))
    if (stale) {
      expect(await screen.findByText('Consultation is no longer open')).toBeTruthy()
      expect(screen.getByText('This request can no longer be answered.')).toBeTruthy()
      expect(screen.getByRole('textbox', { name: 'Unsent draft' })).toHaveProperty('value', 'Loaners are available after 10 AM.')
    }
    else expect(await screen.findByText('Approved answer awaiting advisor follow-up')).toBeTruthy()
    expect(server.requests.find(request => request.url.endsWith('/answer'))?.body).toEqual({ public_fact: 'Loaners are available after 10 AM.' })
    expect(server.requests.some(request => request.url.endsWith('/replies'))).toBe(false)
  })

  it('restricts manager settings and renders the customer directory', async () => {
    const server = workspaceFixture()
    view('/settings')
    fireEvent.click(await screen.findByRole('button', { name: 'Hours and closures' }))
    expect(await screen.findByRole('heading', { name: 'Operating hours' })).toBeTruthy()
    expect(screen.queryByText('Employee accounts')).toBeNull()
    expect(server.requests.some(request => request.url.endsWith('/service-settings'))).toBe(false)
    fireEvent.click(screen.getByRole('link', { name: 'Customers' }))
    fireEvent.click(await screen.findByRole('link', { name: /Maya Chen/ }))
    expect(await screen.findByRole('heading', { name: 'Maya Chen' })).toBeTruthy()
  })

  it('loads employee accounts and service settings for managers', async () => {
    workspaceFixture({ manager: true })
    view('/settings')
    fireEvent.click(await screen.findByRole('button', { name: 'Employee accounts' }))
    expect(await screen.findByRole('heading', { name: 'Employee accounts' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Dealership policies' }))
    expect(await screen.findByText('No approved policies on file')).toBeTruthy()
  })
})

it('orders equal timestamps deterministically and deduplicates overlapping history pages', () => {
  expect(chronological([{ id: 'b', at }, { id: 'c', at: '2026-11-25T18:00:00Z' }, { id: 'a', at }, { id: 'b', at }]).map(item => item.id)).toEqual(['a', 'b', 'c'])
})
