import { QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import { createClient } from '../api'
import { Phone } from '../demo'
import { Guided } from '../guided'

function view(children: ReactNode) {
  const client = createClient()
  client.setDefaultOptions({ queries: { retry: false } })
  return render(<QueryClientProvider client={client}><MemoryRouter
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
