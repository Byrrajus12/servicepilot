import { QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import { createClient } from '../api'
import { Phone } from '../demo'
import { Guided } from '../guided'
import { CollaborationGuide, collaborationAction } from '../guided-progress'

function view(children: ReactNode, initialEntries?: string[]) {
  const client = createClient()
  client.setDefaultOptions({ queries: { retry: false } })
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={initialEntries}
    future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>{children}</MemoryRouter></QueryClientProvider>)
}

it('counts connected and standalone completion once per capability in the catalog', async () => {
  const appointments = ['maintenance-reminder', 'book', 'reschedule', 'appointment-reminder', 'cancel']
  const others = ['sold-vehicle', 'relocation', 'web-feedback', 'sms-feedback', 'consultation', 'takeover']
  const walkthrough = { stage: 'cancel', progress: Object.fromEntries(appointments.map(id => [id, 'completed'])) }
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    scenarios: [
      ...appointments.map(id => ({ id, title: id, category: 'Service appointments' })),
      ...others.map(id => ({ id, title: id, category: 'Customer relationships' })),
    ],
    session: {
      active: null, expires_at: '2027-01-01T00:00:00Z', walkthrough,
      progress: { ...Object.fromEntries(others.map(id => [id, 'completed'])), book: 'completed', cancel: 'skipped' },
    },
  })))
  view(<Routes><Route path="/" element={<Guided />} /></Routes>)
  expect(await screen.findByText('11 of 11 completed')).toBeTruthy()
  const group = screen.getByRole('heading', { name: 'Service appointments' }).closest('section')!
  expect(within(group).getAllByText('Completed')).toHaveLength(5)
})

it('records a referral after loading the catalog without creating a visit', async () => {
  const fetch = vi.fn(async (url: string) => url.endsWith('/opening')
    ? new Response(null, { status: 204 })
    : Response.json({ scenarios: [], session: null }))
  vi.stubGlobal('fetch', fetch)
  view(<Routes><Route path="/experience" element={<Guided />} /></Routes>, ['/experience?ref=demo01'])
  await screen.findByText(/Please use fictional information/)
  await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/guided/opening', expect.objectContaining({
    method: 'POST', body: '{"referral":"demo01"}',
  })))
  expect(fetch.mock.calls.map(([url]) => url).filter(url => url.endsWith('/opening'))).toHaveLength(1)
  expect(fetch.mock.calls.map(([url]) => url)).not.toContain('/api/guided/session')
})

it('keeps the suggestion through edits and a failed send, then hides it after acceptance', async () => {
  let attempt = 0
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      attempt += 1
      if (attempt === 1) return Response.json({ detail: 'Try again later.' }, { status: 409 })
      expect(JSON.parse(String(init.body)).body).toBe('Could we do Friday instead?')
      return Response.json({ status: 'persisted', message_id: 'accepted' })
    }
    return Response.json({
      customer: { name: 'Maya Chen' }, before: null, customer_has_texted: attempt > 1,
      items: [{ id: 'prior-stage', direction: 'inbound', body: 'Previous stage', at: '2026-12-07T16:00:00Z', status: 'received' }],
    })
  }))
  const phone = (generation: string) => <Phone path={`/guided/scenarios/reschedule/${generation}/messages?walkthrough=1`} timezone="UTC"
    dealership="Cedar Ridge Motors" drafts={new Map()} draftKey={'journey/' + generation}
    suggestion="Can we move the appointment?" suggestAction />
  const initial = view(phone('run'))
  const opener = await screen.findByRole('button', { name: 'Use suggested message' })
  expect(opener.getAttribute('data-guided-action')).toBe('suggestion')
  fireEvent.click(opener)
  const field = screen.getByRole('textbox', { name: 'Customer SMS' }) as HTMLTextAreaElement
  expect(field.value).toBe('Can we move the appointment?')
  expect(opener.getAttribute('data-guided-action')).toBeNull()
  fireEvent.change(field, { target: { value: 'Could we do Friday instead?' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  await screen.findByText('Try again later.')
  expect(screen.getByRole('button', { name: 'Use suggested message' })).toBe(opener)
  expect(field.value).toBe('Could we do Friday instead?')
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Use suggested message' })).toBeNull())
  initial.unmount()
  const refreshed = view(phone('run'))
  await screen.findByText('Previous stage')
  expect(screen.queryByRole('button', { name: 'Use suggested message' })).toBeNull()
  refreshed.unmount()
  attempt = 0
  view(phone('reset-run'))
  expect(await screen.findByRole('button', { name: 'Use suggested message' })).toBeTruthy()
})

it('prioritizes takeover over consultation and follows delivery and handback', () => {
  const consultations = [{ status: 'open', question: 'Can you confirm a brake quote?' }]
  const records = { owner: 'ai' as const, consultations }
  view(<CollaborationGuide scenario="takeover" records={records} complete={false} workspace />)
  expect(screen.getByText(/Take over to reply directly/)).toBeTruthy()
  expect(screen.queryByText('Awaiting employee answer')).toBeNull()
  expect(collaborationAction('takeover', records, false)).toBe('takeover')
  expect(collaborationAction('consultation', records, false)).toBe('answer')
  expect(collaborationAction('takeover', { owner: 'human' }, false)).toBe('employee-sms')
  expect(collaborationAction('takeover', { owner: 'human', employee_sms_status: 'pending' }, false)).toBeUndefined()
  expect(collaborationAction('takeover', { owner: 'human', employee_sms_status: 'delivered' }, false)).toBe('return-ai')
  expect(collaborationAction('takeover', records, true)).toBe('return')
})

it('shows persisted SMS suspension without typing and lets START through the normal composer', async () => {
  let suppressed = true
  const sent: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      const { body } = JSON.parse(String(init.body))
      sent.push(body)
      if (body === 'START') suppressed = false
      return Response.json({ processing: 'control', status: 'persisted', conversation_id: 'thread', message_id: 'start' })
    }
    return Response.json({
      customer: { name: 'Maya Chen' }, dealership: 'Cedar Ridge Motors', conversation_id: 'thread',
      advisor_pending: suppressed, sms_suppressed: suppressed, before: null,
      items: [{ id: 'stop', direction: 'inbound', body: 'Cancel', at: '2026-12-07T16:00:00Z', status: 'received' }],
    })
  }))
  view(<Phone path="/guided/scenarios/cancel/run/messages" timezone="UTC" dealership="Cedar Ridge Motors"
    drafts={new Map()} canSend={false} awaitOutreach suggestion="Can you cancel my appointment?" />)
  expect(await screen.findByText('SMS is paused. The advisor won’t reply until you text START.')).toBeTruthy()
  expect(screen.queryByText('AI advisor is typing')).toBeNull()
  expect(screen.queryByRole('button', { name: 'Use suggested message' })).toBeNull()
  fireEvent.change(screen.getByRole('textbox', { name: 'Customer SMS' }), { target: { value: 'START' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  await waitFor(() => expect(screen.queryByText(/SMS is paused/)).toBeNull())
  expect(sent).toEqual(['START'])
})
