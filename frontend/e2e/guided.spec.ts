import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { expect, test } from '@playwright/test'
import type { BrowserContext, Page } from '@playwright/test'

const at = '2026-12-09T15:00:00Z'
const later = '2026-12-11T19:00:00Z'
const surveyToken = (generation: string) => generation.padEnd(43, 'A')
const visitorCookie = 'servicepilot_guide_local'
const dealer = 'Maple Crossing Motors'
const ford = { make: 'Ford', model: 'Escape', model_year: 2022, ownership_reported_at: null, ownership_ended_on: null }
const toyota = { ...ford, make: 'Toyota', model: 'Camry', model_year: 2023 }
const definitions = [
  ['maintenance-reminder', 'Service appointments', 'Receive a maintenance reminder', 'Arrange a tire rotation.'],
  ['book', 'Service appointments', 'Book an appointment', 'Arrange and confirm an oil change.', 'Can I bring my Ford Escape in for an oil change next week?'],
  ['reschedule', 'Service appointments', 'Reschedule an appointment', 'Move your upcoming oil change.'],
  ['appointment-reminder', 'Service appointments', 'Receive an appointment reminder', 'Reply to the reminder.'],
  ['cancel', 'Service appointments', 'Cancel an appointment', 'Cancel your upcoming oil change.'],
  ['sold-vehicle', 'Customer relationships', 'Report a sold vehicle', 'Tell the dealership you sold the Ford Escape.'],
  ['relocation', 'Customer relationships', 'Report relocation', 'Tell the dealership you moved.'],
  ['web-feedback', 'Customer feedback', 'Submit online feedback', 'Open the feedback form in the text message.'],
  ['sms-feedback', 'Customer feedback', 'Submit feedback by SMS', 'Tell the advisor about your visit.'],
  ['consultation', 'Employee collaboration', 'Answer a staff request', 'Ask about a loaner and then reply as an employee.'],
  ['takeover', 'Employee collaboration', 'Take over a conversation', 'Take ownership, reply and return to AI.'],
]
const scenarios = definitions.map(([id, category, title, instruction, suggestion]) => ({
  id, category, title, instruction, suggestion,
  journey_copy: id === 'book' ? { suggestion: 'Can I book a tire rotation for my Ford Escape?' } : undefined,
}))
const appointment = { id: 'standalone-appointment', vehicle: 'Ford Escape', service_type: 'Oil change', scheduled_start: at, scheduled_end: later, status: 'scheduled' }
const visits = [{ service_type: 'Brake inspection', completed_at: at }]
const threads = { id: 'thread', customer_id: 'customer', owner: 'ai', status: 'open', ownership_version: 0, assigned_employee_id: null, waiting_for_staff: false, updated_at: at }
const person = { id: 'customer', name: 'Maya Chen', phone_number: '+14255550110' }
type Message = { id: string; direction: string; at: string; body: string; status: string; delivered_at: string | null; outreach_kind?: string }
type Run = { generation: string; messages: Message[]; status: string; completed: boolean; answers?: Record<string, unknown> }
const segment = (kind: string, body: string): Message => ({ id: kind, direction: 'outbound', at, body, status: 'delivered', delivered_at: at, outreach_kind: kind })
const rows = (items: unknown[]) => ({ items, next_offset: null })

async function fixture(context: BrowserContext, origin: string) {
  const runs = new Map<string, Run>()
  let active: string | null = null
  let started = false
  let expired = false
  let blocked = false
  let generation = 0
  let journey: { run: Run; stage: string; progress: Record<string, string>; appointment?: typeof appointment } | undefined
  let owner = 'ai'
  let version = 0
  let employeeStatus: string | null = null
  let advisorPending = false
  let sendCount = 0
  let sendDelay: Promise<void> | undefined
  const consultation = {
    id: 'request', conversation_id: 'thread', question: 'Is there a loaner available on Friday?',
    status: 'open', assigned_id: null, answered_by: null, answered_at: null, public_fact: null,
    created_at: at, updated_at: at, ownership_version: 0,
  }
  const session = () => started && !expired ? {
    active, expires_at: later, progress: Object.fromEntries([...runs].map(([key, value]) => [key, value.completed ? 'completed' : value.status])),
    walkthrough: journey && { stage: journey.stage, progress: journey.progress },
  } : null
  if (process.env.SERVICEPILOT_FIXTURE_BUILD === '1') {
    await context.route(origin + '/**', route => {
      const path = new URL(route.request().url()).pathname
      if (path.startsWith('/api/')) return route.fallback()
      return route.fulfill({ path: resolve('dist', /^\/assets\/[\w.-]+$/.test(path) ? path.slice(1) : 'index.html') })
    })
  }
  await context.route('**/api/**', async route => {
    const request = route.request()
    const path = new URL(request.url()).pathname.slice(4)
    const method = request.method()
    const json = (value: unknown, status = 200) => route.fulfill({ status, json: value })
    if (path === '/guided/catalog') return json({ scenarios, session: session(), expired, invite_required: false })
    if (path === '/guided/session') {
      if (method === 'DELETE') {
        expired = false; started = false; active = null; runs.clear(); blocked = false; journey = undefined
        return route.fulfill({ status: 204 })
      }
      started = true
      return route.fulfill({ json: session(), headers: { 'Set-Cookie': visitorCookie + '=fixture-visitor; Path=/; HttpOnly; SameSite=Lax' } })
    }
    if (path.startsWith('/guided/scenarios/')) {
      if (expired) return json({ detail: 'This demo session has expired.' }, 410)
      const [, requestedKey, requestedAction, part] = path.slice('/guided/'.length).split('/')
      let key = requestedKey
      let action = requestedAction
      const advancing = action === 'advance'
      const connected = advancing || (new URL(request.url()).searchParams.get('walkthrough') === '1' && definitions.slice(0, 5).some(([id]) => id === key))
      const initial = () => {
        if (key === 'appointment-reminder') return [segment('appointment', 'Your Ford Escape is scheduled for an oil change on Wednesday, Dec 9 at 10:00 AM. Does that still work for you?')]
        if (['maintenance-reminder', 'sold-vehicle', 'relocation'].includes(key)) return [segment('maintenance', 'Our records show your Ford Escape is due for a tire rotation. Would you like to schedule a visit?')]
        if (key.endsWith('feedback')) return [segment('feedback', 'Thanks for visiting ' + dealer +
          '! Tell us about your visit at ' + origin + '/feedback#' + surveyToken('run-' + generation) + '\nYou can also reply by text.')]
        if (key === 'takeover') return [{ id: 'initial', direction: 'inbound', at, body: 'How much for front brake pads on my SUV?', status: 'received', delivered_at: null }]
        return []
      }
      if (advancing) {
        if (!journey || request.postDataJSON().generation !== journey.run.generation) return json({ detail: 'Stale scenario.' }, 409)
        key = key === 'maintenance-reminder'
          ? journey.appointment ? 'reschedule' : 'book'
          : journey.appointment?.status === 'cancelled' ? 'sold-vehicle' : 'cancel'
        action = 'start'
        if (key === 'sold-vehicle') {
          journey.stage = key
          active = key
          runs.set(key, { generation: 'run-' + ++generation, messages: initial(), status: 'started', completed: false })
          return json({ generation: runs.get(key)?.generation, stage: key })
        }
      }
      if (connected && (action === 'start' || action === 'reset')) {
        const stage = action === 'reset' ? 'maintenance-reminder' : key
        if (!journey || action === 'reset') journey = {
          run: { generation: 'journey-' + ++generation, messages: [segment('maintenance', 'Your Ford Escape is due for a tire rotation.')], status: 'started', completed: false },
          progress: { 'maintenance-reminder': 'completed' }, stage,
        }
        journey.stage = stage
        journey.progress[stage] ??= 'started'
        if (stage === 'appointment-reminder' && journey.appointment?.status === 'scheduled') {
          journey.run.messages.push(segment('appointment', 'Your tire rotation is scheduled for Friday, Dec 11 at 2:00 PM.'))
          journey.progress[stage] = 'completed'
        }
        return json({ generation: journey.run.generation, stage })
      }
      if (action === 'start' || action === 'reset') {
        active = key
        if (!runs.has(key) || action === 'reset') runs.set(key, { generation: 'run-' + ++generation, messages: initial(),
          status: 'started', completed: ['appointment-reminder', 'maintenance-reminder'].includes(key) })
        return json({ generation: runs.get(key)?.generation })
      }
      const run = connected ? journey?.run : runs.get(key)
      if (!run) return json({ detail: 'Start this scenario.' }, 404)
      if (action === 'skip') {
        if (connected && journey) journey.progress[key] = 'skipped'
        else run.status = 'skipped'
        return json(session())
      }
      if (action === 'workspace') return json({ destination: '/inbox/thread' + (key === 'consultation' ? '?answer=request' : '') })
      if (part === 'messages') {
        if (method === 'POST') {
          sendCount++
          await sendDelay
          if (blocked) return json({ detail: 'You’ve reached this session’s message limit.' }, 429)
          const { body } = request.postDataJSON() as { body: string }
          run.messages.push({ id: 'in-' + run.messages.length, direction: 'inbound', at: later, body, status: 'received', delivered_at: null })
          return json({ status: 'persisted', processing: 'queued', conversation_id: 'thread' }, 201)
        }
        return json({ dealership: dealer, customer: person, conversation_id: 'thread', items: run.messages, before: null,
          advisor_pending: advisorPending && !(key === 'takeover' && owner === 'human') })
      }
      const surveyDraft = key === 'sms-feedback' && run.messages.length > 1 ? { comments: 'Everyone was helpful, but I waited almost two hours.' } : {}
      return json({ generation: run.generation, session: session(), records: {
        timezone: 'America/Detroit', conversation_id: 'thread',
        vehicles: key === 'sold-vehicle' ? [{ ...ford, ownership_reported_at: at }, toyota] : [ford],
        appointments: connected ? journey?.appointment ? [journey.appointment] : [] : key === 'book' ? run.completed ? [appointment] : [] : key.includes('feedback') ? [] : [{
          ...appointment, scheduled_start: key === 'reschedule' && run.completed ? later : at,
          status: key === 'cancel' && run.completed ? 'cancelled' : 'scheduled',
        }],
        original_start: connected ? journey?.appointment ? at : null : key === 'reschedule' || key === 'cancel' ? at : null,
        journey_appointment_id: connected && journey?.appointment ? 'shared-appointment' : undefined,
        journey_unavailable: connected && ['reschedule', 'appointment-reminder', 'cancel'].includes(key) && !journey?.appointment,
        proposal: key === 'book' && run.messages.some(message => message.direction === 'inbound') && !(connected ? journey?.appointment : run.completed) ? { kind: 'book', service_type: connected ? 'Tire rotation' : 'Oil change', scheduled_start: at } : undefined,
        outreach: run.messages[0]?.outreach_kind ? { kind: key === 'appointment-reminder' ? 'appointment' : run.messages[0].outreach_kind, status: 'delivered', delivered_at: at } : undefined,
        ...(key.endsWith('feedback') ? { visits, survey: { submitted_at: run.completed ? later : null, method: key === 'web-feedback' ? 'web' : 'sms',
          answers: run.completed ? run.answers ?? { overall: 4, ...surveyDraft } : null, draft: surveyDraft } } : {}),
        ...(['maintenance-reminder', 'sold-vehicle', 'relocation'].includes(key) ? { visits, eligible: key === 'maintenance-reminder',
          maintenance: { service_type: 'Tire rotation', due_date: '2026-12-06', completed: false }, sms_opt_out: false, relationship: key === 'relocation' ? 'relocated' : 'active' } : {}),
        ...(key === 'consultation' ? { owner: 'ai', consultations: [consultation] } : {}),
        ...(key === 'takeover' ? { owner, employee_sms_status: employeeStatus } : {}),
      } })
    }
    if (path === '/feedback') {
      const run = runs.get('web-feedback')
      const headers = await request.allHeaders()
      if (!run || headers.authorization !== 'Bearer ' + surveyToken(run.generation) ||
          !headers.cookie?.split('; ').includes(visitorCookie + '=fixture-visitor')) {
        return json({ detail: 'This survey link is invalid.' }, 404)
      }
      if (expired) return json({ detail: 'This demo session has expired.' }, 410)
      if (method === 'POST') {
        run.answers = request.postDataJSON() as Record<string, unknown>
        run.completed = true
        return json({ submitted: true })
      }
      return json({ dealership: dealer, service_type: 'Brake inspection', completed_on: '2026-12-09', submitted: run.completed, draft: {},
        questions: [{ key: 'overall', kind: 'rating', label: 'How was your overall service experience?', required: true, min: 1, max: 5 },
          { key: 'staff', kind: 'rating', label: 'How was your experience with our staff?', required: false, min: 1, max: 5 },
          { key: 'recommend', kind: 'boolean', label: 'Would you recommend this dealership?', required: false },
          { key: 'comments', kind: 'text', label: 'Is there anything else you’d like us to know?', max_length: 2000 }] })
    }
    if (path.startsWith('/staff/')) expect(request.headers()['x-servicepilot-workspace']).toBe('guided')
    if (path === '/staff/me') return json({ id: 'employee', username: 'jordan', display_name: 'Jordan Reed', role: 'advisor', tenant_id: 'one', disabled: false })
    if (path.endsWith('/workspace')) return json({ id: 'one', name: dealer, timezone: 'America/Detroit', demo_enabled: false })
    if (path.endsWith('/overview')) return json({ ai: 1, human: 0, open_consultations: 0, attention: 0, today: 0, upcoming: [] })
    if (path.endsWith('/inbox')) return json(rows([{ ...threads, customer_name: person.name, last_activity: at, preview: 'Is there a loaner available on Friday?' }]))
    if (path.endsWith('/conversations/thread')) return json({ ...threads, owner, ownership_version: version,
      context: { customer: person, vehicles: [ford], upcoming_appointments: [], customer_resolution: 'resolved' } })
    if (path.includes('/ownership/')) {
      owner = path.endsWith('/human') ? 'human' : 'ai'
      if (owner === 'ai' && employeeStatus === 'delivered') runs.get('takeover')!.completed = true
      return json({ ...threads, owner, ownership_version: ++version })
    }
    if (path.endsWith('/replies')) { employeeStatus = 'pending'; return json({}, 201) }
    if (path.endsWith('/timeline')) return json({ items: [{ id: 'initial', at, kind: 'customer',
      body: active === 'takeover' ? 'How much for front brake pads on my SUV?' : 'Is there a loaner available on Friday?', status: null }], before: null })
    if (path.endsWith('/consultations')) {
      // Simulate a cached open request during takeover, then the cancellation after handback.
      return json(active === 'takeover' && version >= 2 ? [] : [consultation])
    }
    if (path.endsWith('/appointments') || path.endsWith('/service-history') || path.endsWith('/maintenance')) return json(rows([]))
    return json([])
  })
  return {
    complete: (key: string) => { const run = runs.get(key); if (run) run.completed = true },
    journeyBooking: () => {
      journey!.appointment = { ...appointment, id: 'shared-appointment', service_type: 'Tire rotation' }
      journey!.progress.book = 'completed'
    },
    journeyMove: () => {
      journey!.appointment = { ...journey!.appointment!, scheduled_start: later }
      journey!.progress.reschedule = 'completed'
    },
    journeyCancel: () => {
      journey!.appointment = { ...journey!.appointment!, status: 'cancelled' }
      journey!.progress.cancel = 'completed'
    },
    delivered: () => { employeeStatus = 'delivered' },
    typing: (value: boolean) => { advisorPending = value },
    sends: () => sendCount,
    delay: () => {
      let release!: () => void
      sendDelay = new Promise<void>(resolve => { release = resolve })
      return release
    },
    block: () => { blocked = true },
    expire: () => { expired = true },
  }
}

async function capture(page: Page, name: string) {
  const directory = process.env.SERVICEPILOT_GUIDED_SCREENSHOTS
  if (!directory) return
  await mkdir(directory, { recursive: true })
  await page.screenshot({ path: resolve(directory, name + '.png'), animations: 'disabled' })
}

async function choose(page: Page, name: string) {
  await page.getByRole('link', { name: 'ServicePilot scenario selection' }).click()
  await page.getByRole('button', { name: new RegExp(name) }).click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Business records' })).toBeVisible()
}

test('guided scenario list, booking, navigation, reset and session controls', async ({ page, context, baseURL }) => {
  const data = await fixture(context, new URL(baseURL!).origin)
  await page.goto('/experience')
  await expect(page.getByRole('heading', { name: 'Choose a scenario' })).toBeVisible()
  await expect(page.locator('.guided-scenario-link')).toHaveCount(11)
  await capture(page, '01-scenario-selection')
  await page.getByRole('button', { name: 'Book an appointment' }).click()
  await expect(page.getByRole('heading', { name: 'Book an appointment' })).toBeVisible()
  await expect(page.getByText('No scheduled appointments')).toBeVisible()
  await capture(page, '02-book-appointment')
  await page.getByRole('button', { name: 'Use suggested message' }).click()
  const message = page.getByRole('textbox', { name: 'Customer SMS' })
  await expect(message).toHaveValue(/Ford Escape/)
  await message.fill('Could I schedule an oil change next week?')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(page.getByText('Could I schedule an oil change next week?')).toBeVisible()
  await expect(page.getByText('Awaiting confirmation')).toBeVisible()
  data.complete('book')
  await expect(page.getByText('Completed', { exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Business records' })).toContainText('Scheduled')
  await capture(page, '03-appointment-completed')
  page.once('dialog', dialog => void dialog.accept())
  await page.getByRole('button', { name: 'Reset scenario' }).click()
  await expect(page.getByText('No scheduled appointments')).toBeVisible()
  await expect(page.getByText('Completed', { exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'Skip scenario' }).click()
  await expect(page.getByRole('heading', { name: 'Reschedule an appointment' })).toBeVisible()
  await expect(page.getByText('Original time')).toBeVisible()
  data.complete('reschedule')
  await expect(page.getByText('Completed', { exact: true })).toBeVisible()
  await capture(page, '17-rescheduled-appointment')
  await page.getByRole('link', { name: 'Scenarios', exact: true }).click()
  await expect(page.getByRole('button', { name: /Book an appointment Skipped/ })).toBeVisible()
  await page.getByRole('button', { name: /Book an appointment/ }).click()
  data.block()
  await message.fill('Can I come in tomorrow?')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(page.getByText('You’ve reached this session’s message limit.')).toBeVisible()
  data.expire()
  await expect(page.getByRole('heading', { name: 'This demo session has expired.' })).toBeVisible()
  await page.getByRole('button', { name: 'Start a new session' }).click()
  await expect(page.getByRole('button', { name: 'Start walkthrough' })).toBeVisible()
  await choose(page, 'Cancel an appointment')
  await expect(page.getByText('Original time')).toBeVisible()
  data.complete('cancel')
  await expect(page.getByRole('region', { name: 'Business records' })).toContainText('Canceled')
  await capture(page, '18-cancelled-appointment')
})

test('guided feedback requires the original visitor and current generation', async ({ page, context, baseURL }) => {
  const data = await fixture(context, new URL(baseURL!).origin)
  await page.goto('/experience')
  await choose(page, 'Submit online feedback')
  const invitation = page.getByRole('link', { name: 'Open feedback form' })
  const previousLink = await invitation.getAttribute('href')
  const cookies = await context.cookies()
  await context.clearCookies({ name: visitorCookie })
  const form = await context.newPage()
  await form.goto(previousLink!)
  await expect(form.getByText('This survey link is invalid.')).toBeVisible()
  await context.addCookies(cookies.map(cookie => cookie.name === visitorCookie ? { ...cookie, value: 'another-visitor' } : cookie))
  await form.reload()
  await expect(form.getByText('This survey link is invalid.')).toBeVisible()
  await context.addCookies(cookies)

  page.once('dialog', dialog => void dialog.accept())
  await page.getByRole('button', { name: 'Reset scenario' }).click()
  await expect(invitation).not.toHaveAttribute('href', previousLink!)
  await form.reload()
  await expect(form.getByText('This survey link is invalid.')).toBeVisible()

  await expect(invitation).toBeVisible()
  const currentLink = await invitation.getAttribute('href')
  const expiredForm = await context.newPage()
  await expiredForm.goto(currentLink!)
  await expect(expiredForm.getByRole('button', { name: 'Submit feedback' })).toBeVisible()
  data.expire()
  await expiredForm.reload()
  await expect(expiredForm.getByText('This demo session has expired.')).toBeVisible()
})

test('real components render feedback, customer records, collaboration and mobile views', async ({ page, context, baseURL }) => {
  test.setTimeout(90_000)
  const data = await fixture(context, new URL(baseURL!).origin)
  await page.goto('/experience')
  await choose(page, 'Receive an appointment reminder')
  await expect(page.getByText(/Does that still work for you/)).toBeVisible()
  await expect(page.locator('.guided-task').getByText('Completed', { exact: true })).toBeVisible()
  await page.getByRole('textbox', { name: 'Customer SMS' }).fill('Thanks, that still works.')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(page.getByText('Thanks, that still works.')).toBeVisible()
  await capture(page, '04-appointment-reminder')
  await choose(page, 'Receive a maintenance reminder')
  await expect(page.locator('.guided-task').getByText('Completed', { exact: true })).toBeVisible()
  await expect(page.getByText('Eligible', { exact: true })).toBeVisible()
  await capture(page, '05-maintenance-reminder')
  await choose(page, 'Report a sold vehicle')
  await expect(page.getByText('Formerly owned', { exact: true })).toBeVisible()
  await capture(page, '06-former-vehicle')
  await choose(page, 'Report relocation')
  await expect(page.getByText('Relocated', { exact: true })).toBeVisible()
  await capture(page, '07-relocated-customer')
  await choose(page, 'Submit online feedback')
  const [form] = await Promise.all([context.waitForEvent('page'), page.getByRole('link', { name: 'Open feedback form' }).click()])
  await expect(form.getByRole('heading', { name: 'Service feedback' })).toBeVisible()
  await capture(form, '08-feedback-form')
  await form.getByRole('group', { name: /overall service experience/ }).getByRole('radio', { name: '4', exact: true }).check()
  await form.getByRole('group', { name: /Would you recommend/ }).getByRole('radio', { name: 'No', exact: true }).check()
  await form.getByRole('textbox', { name: /anything else/ }).fill('Helpful staff.')
  await form.getByRole('button', { name: 'Submit feedback' }).click()
  await expect(form.getByText('Feedback submitted')).toBeVisible()
  await form.close()
  await expect(page.getByText('Submitted by web form')).toBeVisible()
  await expect(page.getByText('Helpful staff.', { exact: true })).toBeVisible()
  await expect(page.locator('.guided-task').getByText('Completed', { exact: true })).toBeVisible()
  await choose(page, 'Submit feedback by SMS')
  await page.getByRole('textbox', { name: 'Customer SMS' }).fill('Everyone was helpful, but I waited almost two hours.')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(page.getByText('Draft', { exact: true })).toBeVisible()
  await capture(page, '09-sms-feedback-draft')
  data.complete('sms-feedback')
  await expect(page.getByText('Submitted by SMS')).toBeVisible()
  await capture(page, '10-sms-feedback-completed')
  await choose(page, 'Answer a staff request')
  await expect(page.getByRole('region', { name: 'Staff request progress' })).toContainText('Is there a loaner available on Friday?')
  await capture(page, '11-consultation')
  await page.getByRole('button', { name: 'Open employee workspace' }).click()
  await expect(page.getByRole('link', { name: 'Back to demo' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Maya Chen' })).toBeVisible()
  await expect(page.getByRole('textbox', { name: 'Approved answer' })).toBeFocused()
  await capture(page, '12-isolated-employee-workspace')
  await page.getByRole('link', { name: 'Back to demo' }).click()
  await choose(page, 'Take over a conversation')
  await expect(page.getByText('How much for front brake pads on my SUV?', { exact: true })).toBeVisible()
  await capture(page, '13-takeover')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: 'Business records', exact: true }).click()
  await expect(page.getByText('Conversation ownership')).toBeVisible()
  await capture(page, '14-mobile-records')
  await page.getByRole('button', { name: 'Customer SMS', exact: true }).click()
  await expect(page.getByRole('textbox', { name: 'Customer SMS' })).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  await capture(page, '15-mobile-sms')
  await page.getByRole('button', { name: 'Use dark theme' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await capture(page, '16-dark-mode')
})

test('walkthrough uses shared records and resets independently from standalone stages', async ({ page, context, baseURL }) => {
  test.setTimeout(60_000)
  const data = await fixture(context, new URL(baseURL!).origin)
  await page.goto('/experience')
  await page.getByRole('button', { name: 'Start walkthrough' }).click()
  await expect(page.getByRole('heading', { name: 'Receive a maintenance reminder' })).toBeVisible()
  await page.getByRole('button', { name: 'Next scenario' }).click()
  await expect(page.getByRole('heading', { name: 'Book an appointment' })).toBeVisible()
  const switcher = page.getByRole('combobox', { name: 'Switch scenario' })
  await switcher.selectOption('reschedule')
  await expect(page.getByText('This step needs a current appointment.')).toBeVisible()
  await page.getByRole('button', { name: 'Open standalone scenario' }).click()
  const records = page.getByRole('region', { name: 'Business records' })
  await expect(records.getByText('Oil change', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'Scenarios', exact: true }).click()
  await page.getByRole('button', { name: 'Resume walkthrough' }).click()
  await page.getByRole('button', { name: 'Go to booking' }).click()
  await expect(page.getByRole('heading', { name: 'Book an appointment' })).toBeVisible()
  await expect(records).toContainText('No scheduled appointments')
  await page.getByRole('button', { name: 'Use suggested message' }).click()
  await expect(page.getByRole('textbox', { name: 'Customer SMS' })).toHaveValue(/tire rotation/i)
  await page.getByRole('textbox', { name: 'Customer SMS' }).press('Enter')
  await expect(records).toContainText('Awaiting confirmation')
  data.journeyBooking()
  await expect(page.getByText('Completed', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Next scenario' }).click()
  await expect(records).toContainText('10:00 AM')
  await expect(records).toContainText('Tire rotation')
  data.journeyMove()
  await expect(records).toContainText('2:00 PM')
  await page.getByRole('button', { name: 'Next scenario' }).click()
  await expect(page.getByLabel('Customer SMS history')).toContainText('Friday, Dec 11 at 2:00 PM')
  data.journeyCancel()
  await expect(records).toContainText('Canceled')
  await expect(page.getByRole('heading', { name: 'Receive an appointment reminder' })).toBeVisible()
  await expect(page.getByRole('progressbar')).toHaveAttribute('value', '5')
  await page.getByRole('button', { name: 'Next scenario' }).click()
  await expect(page.getByRole('heading', { name: 'Report a sold vehicle' })).toBeVisible()
  await page.getByRole('combobox', { name: 'Switch scenario' }).selectOption('cancel')
  await expect(records).toContainText('Canceled')
  page.once('dialog', dialog => void dialog.accept())
  await page.getByRole('button', { name: 'Reset appointment journey' }).click()
  await expect(page.getByRole('heading', { name: 'Receive a maintenance reminder' })).toBeVisible()
  await expect(records).toContainText('No scheduled appointments')
  const message = page.getByRole('textbox', { name: 'Customer SMS' })
  await message.fill('Please book my tire rotation.')
  await message.press('Enter')
  await expect(page.getByLabel('Customer SMS history')).toContainText('Please book my tire rotation.')
  data.journeyBooking()
  await expect(records).toContainText('10:00 AM')
  await expect(page.getByRole('heading', { name: 'Receive a maintenance reminder' })).toBeVisible()
  await expect(page.getByRole('progressbar')).toHaveAttribute('value', '2')
  const [advance] = await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname === '/api/guided/scenarios/maintenance-reminder/advance' &&
      response.request().method() === 'POST'),
    page.getByRole('button', { name: 'Next scenario' }).click(),
  ])
  expect(advance.ok()).toBe(true)
  expect(await advance.json()).toMatchObject({ stage: 'reschedule', generation: advance.request().postDataJSON().generation })
  await expect(page.getByRole('heading', { name: 'Reschedule an appointment' })).toBeVisible()
  await expect(records).toContainText('Tire rotation')
  await expect(records).toContainText('10:00 AM')
  await expect(page.getByLabel('Customer SMS history')).toContainText('Please book my tire rotation.')
  await choose(page, 'Reschedule an appointment')
  await expect(records.getByText('Oil change', { exact: true })).toBeVisible()
})

test('customer keyboard sending preserves multiline drafts and follows advisor activity', async ({ page, context, baseURL }) => {
  const data = await fixture(context, new URL(baseURL!).origin)
  await page.goto('/experience')
  await choose(page, 'Book an appointment')
  const field = page.getByRole('textbox', { name: 'Customer SMS' })
  const history = page.getByLabel('Customer SMS history')
  await field.press('Enter')
  await expect(field).toHaveValue('')
  expect(data.sends()).toBe(0)
  await field.fill('Hello')
  await field.press('Shift+Enter')
  await field.pressSequentially('Is Friday open?')
  await expect(field).toHaveValue('Hello\nIs Friday open?')
  await field.dispatchEvent('compositionstart')
  await field.dispatchEvent('keydown', { key: 'Enter', isComposing: true })
  await field.dispatchEvent('compositionend')
  expect(data.sends()).toBe(0)
  const release = data.delay()
  data.typing(true)
  await field.press('Enter')
  await field.press('Enter')
  await expect.poll(data.sends).toBe(1)
  release()
  await expect(history).toContainText('Is Friday open?')
  await expect(history.getByRole('status')).toContainText('AI advisor is typing')
  data.typing(false)
  await expect(history.getByText('AI advisor is typing')).toHaveCount(0)
  data.block()
  await field.fill('Please keep this draft')
  await field.press('Enter')
  await expect(page.getByRole('alert')).toContainText(/message limit/i)
  await expect(field).toHaveValue('Please keep this draft')
})

test('guided employee handback waits for delivered SMS and needs no extra customer message', async ({ page, context, baseURL }) => {
  const data = await fixture(context, new URL(baseURL!).origin)
  await page.goto('/experience')
  await choose(page, 'Take over a conversation')
  await page.getByRole('button', { name: 'Open employee workspace' }).click()
  await page.getByRole('button', { name: 'Take over' }).click()
  await expect(page.getByRole('textbox', { name: 'Customer reply' })).toBeFocused()
  const handback = page.getByRole('button', { name: 'Return to AI' })
  await expect(handback).toBeDisabled()
  await page.getByRole('textbox', { name: 'Customer reply' }).fill('Front pads are $189 installed.')
  await page.getByRole('button', { name: 'Send SMS' }).click()
  await expect(page.getByText('Wait for the SMS to be delivered')).toBeVisible()
  await expect(handback).toBeDisabled()
  await page.getByRole('link', { name: 'Back to demo' }).click()
  data.typing(true)
  await expect(page.getByRole('textbox', { name: 'Customer SMS' })).toBeVisible()
  await expect(page.getByText('AI advisor is typing')).toHaveCount(0)
  await page.getByRole('button', { name: 'Open employee workspace' }).click()
  await expect(handback).toBeDisabled()
  data.delivered()
  await expect(handback).toBeEnabled()
  await handback.click()
  await page.getByRole('link', { name: 'Return to customer conversation' }).click()
  await expect(page.getByText('Completed', { exact: true })).toBeVisible()
  await expect(page.getByRole('textbox', { name: 'Customer SMS' })).toBeVisible()
  expect(data.sends()).toBe(0)
})
