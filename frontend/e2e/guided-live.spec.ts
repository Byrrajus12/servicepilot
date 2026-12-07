import { expect, test } from '@playwright/test'
import type { BrowserContext, Page } from '@playwright/test'

const live = process.env.SERVICEPILOT_GUIDED_LIVE === '1'
// Failure snapshots can include the feedback link's bearer credential.
if (live) process.env.PLAYWRIGHT_NO_COPY_PROMPT = '1'
const deadline = 95_000
const records = (page: Page) => page.getByRole('region', { name: 'Business records' })
const smsHistory = (page: Page) => page.getByLabel('Customer SMS history')

test.use({ trace: 'off', screenshot: 'off', video: 'off' })

test.afterEach(() => {
  for (const error of test.info().errors) {
    // Locator matchers can attach a snapshot even with the fallback snapshot disabled.
    const diagnostic = error as typeof error & { errorContext?: string }
    for (const field of ['message', 'stack', 'value', 'errorContext'] as const) {
      const value = diagnostic[field]
      if (typeof value !== 'string') continue
      const redacted = value.replace(/\/feedback#[A-Za-z0-9_-]{43}/g, '/feedback#[redacted]')
      const invite = process.env.SERVICEPILOT_GUIDED_INVITE
      diagnostic[field] = invite ? redacted.replaceAll(invite, '[redacted]') : redacted
    }
  }
})

function feedbackResponse(context: BrowserContext, origin: string, method: 'GET' | 'POST') {
  // In Vite development, the first Strict Mode effect can abort its GET.
  return context.waitForEvent('response', {
    predicate: response => response.url() === origin + '/api/feedback' && response.request().method() === method,
    timeout: deadline,
  })
}

async function rejectedFeedback(context: BrowserContext, link: URL) {
  const form = await context.newPage()
  try {
    const [response] = await Promise.all([
      feedbackResponse(context, link.origin, 'GET'),
      form.evaluate(href => { window.location.replace(href) }, link.href),
    ])
    expect(response.status(), 'Feedback GET must reject the visitor').toBe(404)
    await expect(form.getByText(/survey link is invalid/i)).toBeVisible()
  } finally {
    await form.close()
  }
}

async function scenarioState(page: Page, scenario: string) {
  const response = await page.request.get('/api/guided/scenarios/' + scenario + mode(page))
  expect(response.status(), 'Guided scenario state').toBe(200)
  return await response.json() as {
    generation: string
    session: { walkthrough: { stage: string; progress: Record<string, string> } | null }
    records: {
      conversation_id: string | null
      appointments: { id: string; service_type: string; status: string; vehicle: string | null; scheduled_start: string }[]
      journey_appointment_id?: string
      original_start: string | null
      vehicles: { make: string; model: string; ownership_reported_at: string | null }[]
      consultations?: { id: string; status: string; question: string; public_fact: string | null }[]
    }
  }
}

function mode(page: Page) {
  return new URL(page.url()).searchParams.get('walkthrough') === '1' ? '?walkthrough=1' : ''
}

async function deliveredReplies(page: Page, scenario: string) {
  const { generation } = await scenarioState(page, scenario)
  const response = await page.request.get(`/api/guided/scenarios/${scenario}/${generation}/messages` + mode(page))
  expect(response.status(), 'Guided message history').toBe(200)
  const { items } = await response.json() as { items: { direction: string; status: string; outreach_kind?: string }[] }
  return items.filter(message => message.direction === 'outbound' && message.status === 'delivered' && !message.outreach_kind).length
}

async function jump(page: Page, id: string, name: string) {
  await page.getByRole('combobox', { name: 'Switch scenario' }).selectOption(id)
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
}

async function openScenario(page: Page, name: string) {
  await page.goto('/experience')
  await expect(page.getByRole('heading', { name: 'Choose a scenario' })).toBeVisible()
  const code = process.env.SERVICEPILOT_GUIDED_INVITE
  if (code && await page.getByLabel('Demo access code').isVisible()) await page.getByLabel('Demo access code').fill(code)
  await page.getByRole('button', { name, exact: true }).click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
}

async function send(page: Page, body: string) {
  await page.getByRole('textbox', { name: 'Customer SMS' }).fill(body, { timeout: deadline })
  async function submit() {
    const [response] = await Promise.all([
      page.waitForResponse(response => response.request().method() === 'POST' &&
        /^\/api\/guided\/scenarios\/[^/]+\/[^/]+\/messages$/.test(new URL(response.url()).pathname), { timeout: deadline }),
      page.getByRole('button', { name: 'Send', exact: true }).click(),
    ])
    return { status: response.status(), receipt: await response.json().catch(() => null) }
  }
  let result = await submit()
  if (result.status === 429 && result.receipt?.detail === 'Too many changes. Try again in a minute.') {
    await expect(page.getByRole('alert').getByText(result.receipt.detail)).toBeVisible()
    // The fixed visitor window starts on the first write. One full window guarantees expiry.
    await new Promise(resolve => setTimeout(resolve, 60_000))
    result = await submit()
  }
  expect(result.status, `Guided SMS "${body}" failed: ${JSON.stringify(result.receipt)}`).toBe(201)
  expect(['persisted', 'duplicate'], `Unexpected SMS receipt for "${body}": ${JSON.stringify(result.receipt)}`).toContain(result.receipt?.status)
  if (result.receipt?.status === 'persisted') expect(result.receipt.processing, `Advisor intake for "${body}"`).toBe('queued')
  await expect(smsHistory(page).getByText(body, { exact: true })).toBeVisible()
}

async function completed(page: Page) {
  await expect(page.getByText('Completed', { exact: true })).toBeVisible({ timeout: deadline })
}

test('live walkthrough advances from each reminder using the same confirmed appointment', async ({ page }) => {
  test.skip(!live, 'Set SERVICEPILOT_GUIDED_LIVE=1 against a live, simulation-only guided demo.')
  test.setTimeout(900_000)
  const dates = new Intl.DateTimeFormat('en-US', { month: 'long', day: 'numeric', timeZone: 'America/Detroit' })
  const day = dates.format(new Date(Date.now() + 8 * 86400_000))
  const nextDay = dates.format(new Date(Date.now() + 10 * 86400_000))

  await page.goto('/experience')
  const code = process.env.SERVICEPILOT_GUIDED_INVITE
  if (code && await page.getByLabel('Demo access code').isVisible()) await page.getByLabel('Demo access code').fill(code)
  await page.getByRole('button', { name: 'Start walkthrough' }).click()
  await expect(page.getByRole('heading', { name: 'Receive a maintenance reminder' })).toBeVisible()
  await completed(page)
  await expect(smsHistory(page).getByText('Maintenance reminder', { exact: true })).toBeVisible()
  expect((await scenarioState(page, 'maintenance-reminder')).records.appointments).toEqual([])
  await send(page, `Can I schedule the tire rotation for my Ford Escape on ${day} at 10 AM?`)
  await expect(page.getByText('Awaiting confirmation')).toBeVisible({ timeout: deadline })
  const beforeBooking = await deliveredReplies(page, 'maintenance-reminder')
  await send(page, 'Yes, please book that tire rotation.')
  await expect.poll(() => deliveredReplies(page, 'maintenance-reminder'), { timeout: deadline }).toBeGreaterThan(beforeBooking)
  const { generation, records: booking, session: bookedSession } = await scenarioState(page, 'maintenance-reminder')
  expect(bookedSession.walkthrough).toMatchObject({ stage: 'maintenance-reminder', progress: { book: 'completed' } })
  expect(booking.journey_appointment_id).toEqual(expect.any(String))
  expect(booking.appointments).toEqual([expect.objectContaining({
    id: booking.journey_appointment_id, service_type: expect.stringMatching(/^tire rotation$/i),
    status: 'scheduled', vehicle: 'Ford Escape',
  })])
  const booked = booking.appointments[0]
  const bookedTime = new Date(booked.scheduled_start)
  expect(dates.format(bookedTime)).toBe(day)
  const localTime = new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'America/Detroit' })
  expect(localTime.format(bookedTime)).toBe('10:00 AM')
  const appointmentTerm = records(page).getByRole('term').filter({ has: page.getByText(/^tire rotation$/i) })
  await expect(appointmentTerm).toContainText('Scheduled')
  const appointmentDetails = records(page).getByRole('definition').filter({ has: page.getByText('Ford Escape', { exact: true }) })
  await expect(appointmentDetails.locator('time')).toHaveAttribute('datetime', booked.scheduled_start)
  await expect(appointmentDetails.locator('time')).toContainText('10:00 AM')
  await expect(page.getByRole('heading', { name: 'Receive a maintenance reminder' })).toBeVisible()
  await page.getByRole('button', { name: 'Next scenario' }).click()
  await expect(page.getByRole('heading', { name: 'Reschedule an appointment' })).toBeVisible()
  expect(await scenarioState(page, 'reschedule')).toMatchObject({ generation, records: { appointments: [booked] } })
  await send(page, `Can you move my tire rotation to ${nextDay} at 11 AM?`)
  await expect(page.getByText('Awaiting confirmation')).toBeVisible({ timeout: deadline })
  expect((await scenarioState(page, 'reschedule')).records.appointments).toEqual([booked])
  await send(page, 'Yes, please move it to that time.')
  await completed(page)
  const move = (await scenarioState(page, 'reschedule')).records
  const moved = move.appointments[0]
  expect(moved).toMatchObject({ id: booked.id, status: 'scheduled' })
  expect(Date.parse(moved.scheduled_start)).not.toBe(Date.parse(booked.scheduled_start))
  expect(Date.parse(move.original_start!)).toBe(Date.parse(booked.scheduled_start))

  await page.getByRole('button', { name: 'Next scenario' }).click()
  await expect(page.getByRole('heading', { name: 'Receive an appointment reminder' })).toBeVisible()
  await completed(page)
  await expect(smsHistory(page).getByText('Appointment reminder', { exact: true })).toBeVisible()
  const reminderTime = new Intl.DateTimeFormat('en-US', { hour: '2-digit', minute: '2-digit', timeZone: 'America/Detroit' })
    .format(new Date(moved.scheduled_start)).replace(/\s/g, ' ')
  await expect(smsHistory(page).getByText(/reminder:.*scheduled/i)).toContainText(reminderTime)
  await send(page, 'Could you cancel my upcoming tire rotation appointment?')
  await expect(page.getByText('Awaiting confirmation')).toBeVisible({ timeout: deadline })
  const beforeCancellation = await deliveredReplies(page, 'appointment-reminder')
  await send(page, 'Yes, please cancel the appointment.')
  await expect.poll(() => deliveredReplies(page, 'appointment-reminder'), { timeout: deadline }).toBeGreaterThan(beforeCancellation)
  await expect.poll(async () => (await scenarioState(page, 'appointment-reminder')).records.appointments[0]?.status,
    { timeout: deadline }).toBe('cancelled')
  expect(await scenarioState(page, 'appointment-reminder')).toMatchObject({
    generation, session: { walkthrough: { stage: 'appointment-reminder', progress: { cancel: 'completed' } } },
    records: { appointments: [{ ...moved, status: 'cancelled' }] },
  })
  await expect(page.getByRole('heading', { name: 'Receive an appointment reminder' })).toBeVisible()
  await expect(records(page).getByText('Canceled', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Next scenario' }).click()
  await expect(page.getByRole('heading', { name: 'Report a sold vehicle' })).toBeVisible()
  await jump(page, 'cancel', 'Cancel an appointment')
  await completed(page)
  expect(await scenarioState(page, 'cancel')).toMatchObject({ generation, records: { appointments: [{ ...moved, status: 'cancelled' }] } })

  await openScenario(page, 'Reschedule an appointment')
  const standalone = await scenarioState(page, 'reschedule')
  expect(standalone.generation).not.toBe(generation)
  expect(standalone.records.appointments).toEqual([expect.objectContaining({
    service_type: expect.stringMatching(/^oil change$/i), status: 'scheduled', vehicle: 'Ford Escape',
  })])
  await page.getByRole('link', { name: 'Scenarios', exact: true }).click()
  await page.getByRole('button', { name: 'Resume walkthrough' }).click()
  await expect(page.getByRole('heading', { name: 'Cancel an appointment' })).toBeVisible()
  page.once('dialog', dialog => void dialog.accept())
  await page.getByRole('button', { name: 'Reset appointment journey' }).click()
  await expect(page.getByRole('heading', { name: 'Receive a maintenance reminder' })).toBeVisible()
  const replacement = await scenarioState(page, 'maintenance-reminder')
  expect(replacement.generation).not.toBe(generation)
  expect(replacement.records.appointments).toEqual([])
  expect((await page.request.get(`/api/guided/scenarios/cancel/${generation}/messages?walkthrough=1`)).status()).toBe(409)
  const standaloneResponse = await page.request.get('/api/guided/scenarios/reschedule')
  expect(standaloneResponse.status()).toBe(200)
  expect(await standaloneResponse.json()).toMatchObject({
    generation: standalone.generation, records: standalone.records,
  })
  page.once('dialog', dialog => void dialog.accept())
  await page.getByRole('button', { name: 'End session' }).click()
  await expect(page.getByRole('heading', { name: 'Choose a scenario' })).toBeVisible()
})

test('live standalone scenarios use the advisor, worker, business records and employee workspace', async ({ page, context }) => {
  test.skip(!live, 'Set SERVICEPILOT_GUIDED_LIVE=1 against a live, simulation-only guided demo.')
  test.setTimeout(900_000)
  await openScenario(page, 'Report a sold vehicle')
  await send(page, 'I sold the Ford Escape two months ago. I still own the Toyota Camry.')
  await completed(page)
  const { records: { vehicles } } = await scenarioState(page, 'sold-vehicle')
  expect(vehicles).toEqual(expect.arrayContaining([
    expect.objectContaining({ make: 'Ford', model: 'Escape', ownership_reported_at: expect.any(String) }),
    expect.objectContaining({ make: 'Toyota', model: 'Camry', ownership_reported_at: null }),
  ]))
  await expect(records(page).getByRole('definition').filter({ hasText: /^Formerly owned/i })).toBeVisible()

  await openScenario(page, 'Report relocation')
  await send(page, "I moved to California permanently and won't use this dealership for routine maintenance anymore.")
  await expect(records(page).getByText(/^Relocated$/i)).toBeVisible({ timeout: deadline })
  await completed(page)

  await openScenario(page, 'Submit online feedback')
  const invitation = page.getByRole('link', { name: 'Open feedback form' })
  await expect(invitation).toBeVisible({ timeout: deadline })
  const surveyLink = new URL(await invitation.getAttribute('href') ?? '', page.url())
  expect(surveyLink.origin, 'Feedback invitation uses the guided browser origin').toBe(new URL(page.url()).origin)
  expect(surveyLink.pathname, 'Feedback invitation path').toBe('/feedback')
  expect(/^#[A-Za-z0-9_-]{43}$/.test(surveyLink.hash), 'Feedback invitation has a valid credential shape').toBe(true)
  const secure = surveyLink.protocol === 'https:'
  const visitorCookieName = secure ? '__Host-servicepilot_guide' : 'servicepilot_guide_local'
  const cookies = await context.cookies(surveyLink.origin + '/api/feedback')
  const hasVisitorCookie = cookies.some(cookie => cookie.name === visitorCookieName &&
    cookie.domain === surveyLink.hostname && cookie.path === '/' &&
    cookie.httpOnly && cookie.secure === secure && cookie.sameSite === 'Lax')
  expect(hasVisitorCookie, 'The visitor cookie is stored for the feedback API').toBe(true)
  const [form, retrieval] = await Promise.all([
    context.waitForEvent('page', { timeout: deadline }),
    feedbackResponse(context, surveyLink.origin, 'GET'),
    invitation.click(),
  ])
  expect(retrieval.frame() === form.mainFrame(), 'The feedback GET came from the opened form').toBe(true)
  expect(retrieval.status(), 'Authorized feedback GET').toBe(200)
  const survey = await retrieval.json()
  expect({ dealership: survey.dealership, service: survey.service_type, submitted: survey.submitted })
    .toEqual({ dealership: 'Maple Crossing Motors', service: expect.stringMatching(/^brake inspection$/i), submitted: false })
  await expect(form.getByRole('heading', { name: 'Service feedback' })).toBeVisible()
  await form.getByRole('group', { name: /overall service experience/ }).getByRole('radio', { name: '4', exact: true }).check()
  await form.getByRole('group', { name: /experience with our staff/ }).getByRole('radio', { name: '5', exact: true }).check()
  await form.getByRole('group', { name: /Would you recommend/ }).getByRole('radio', { name: 'No', exact: true }).check()
  const comment = 'The staff were helpful and explained the service.'
  await form.getByRole('textbox', { name: /anything else/ }).fill(comment)
  const [submission] = await Promise.all([
    feedbackResponse(context, surveyLink.origin, 'POST'),
    form.getByRole('button', { name: 'Submit feedback' }).click(),
  ])
  expect(submission.status(), 'Authorized feedback POST').toBe(200)
  expect(await submission.json()).toEqual({ submitted: true, already_submitted: false })
  await expect(form.getByText('Feedback submitted')).toBeVisible()
  await form.close()
  await completed(page)
  const recordResponse = await page.request.get('/api/guided/scenarios/web-feedback')
  expect(recordResponse.status(), 'Persisted guided feedback records').toBe(200)
  expect(await recordResponse.json()).toMatchObject({
    records: { survey: {
      method: 'web', submitted_at: expect.any(String),
      answers: { overall: 4, staff: 5, recommend: false, comments: comment },
    } },
    session: { progress: { 'web-feedback': 'completed' } },
  })
  await expect(records(page).getByText('Submitted by web form', { exact: true })).toBeVisible()
  await expect(records(page).getByText(comment, { exact: true })).toBeVisible()
  const visitor = await context.browser()!.newContext({ baseURL: new URL(page.url()).origin })
  try {
    await rejectedFeedback(visitor, surveyLink)
    const foreignVisit = await visitor.newPage()
    await openScenario(foreignVisit, 'Book an appointment')
    await rejectedFeedback(visitor, surveyLink)
    foreignVisit.once('dialog', dialog => void dialog.accept())
    await foreignVisit.getByRole('button', { name: 'End session' }).click()
    await expect(foreignVisit.getByRole('heading', { name: 'Choose a scenario' })).toBeVisible()
  } finally {
    await visitor.close()
  }

  await openScenario(page, 'Submit feedback by SMS')
  await send(page, 'My overall rating is 4 out of 5. Everyone was friendly but I waited two hours. Please submit this by text.')
  await completed(page)
  await expect(records(page).getByText('Submitted by SMS', { exact: true })).toBeVisible()

  await openScenario(page, 'Answer a staff request')
  await send(page, 'Do you guys have loaners?')
  await expect(records(page).getByText('Awaiting answer', { exact: true })).toBeVisible({ timeout: deadline })
  await page.getByRole('button', { name: 'Open employee workspace' }).click()
  await expect(page.getByRole('textbox', { name: 'Approved answer' })).toBeFocused({ timeout: deadline })
  await page.getByRole('textbox', { name: 'Approved answer' }).fill("A complimentary loaner is available on Friday with a valid driver's license.")
  await page.getByRole('button', { name: 'Submit approved answer' }).click()
  await page.getByRole('link', { name: 'Back to demo' }).click()
  await completed(page)

  await openScenario(page, 'Take over a conversation')
  await expect(smsHistory(page).getByText('How much for front brake pads on my SUV?', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Open employee workspace' }).click()
  await page.getByRole('button', { name: 'Take over' }).click()
  const reply = 'Front pads are $189 installed.'
  await page.getByRole('textbox', { name: 'Customer reply' }).fill(reply)
  await page.getByRole('button', { name: 'Send SMS' }).click()
  await expect(page.getByRole('button', { name: 'Return to AI' })).toBeEnabled({ timeout: deadline })
  await page.getByRole('button', { name: 'Return to AI' }).click()
  await page.getByRole('link', { name: 'Back to demo' }).click()
  await completed(page)
  await expect(smsHistory(page).getByText(reply, { exact: true })).toBeVisible({ timeout: deadline })
  await page.getByRole('combobox', { name: 'Switch scenario' }).selectOption('web-feedback')
  await expect(page.getByRole('heading', { name: 'Submit online feedback' })).toBeVisible()
  page.once('dialog', dialog => void dialog.accept())
  const [reset] = await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname === '/api/guided/scenarios/web-feedback/reset' &&
      response.request().method() === 'POST'),
    page.getByRole('button', { name: 'Reset scenario' }).click(),
  ])
  expect(reset.status(), 'Feedback scenario reset').toBe(200)
  await expect(page.getByText('Completed', { exact: true })).toHaveCount(0)
  await rejectedFeedback(context, surveyLink)
  page.once('dialog', dialog => void dialog.accept())
  await page.getByRole('button', { name: 'End session' }).click()
  await expect(page.getByRole('heading', { name: 'Choose a scenario' })).toBeVisible()
})

test('live loaner consultation variations create and resolve staff work', async ({ page }) => {
  test.skip(!live, 'Set SERVICEPILOT_GUIDED_LIVE=1 against a live, simulation-only guided demo.')
  test.setTimeout(600_000)
  const questions = [
    'Do you guys have loaners?',
    'Can I get a loaner car?',
    'Do you offer loaner vehicles?',
    'Could I get a loaner when I drop my car off?',
  ]
  await openScenario(page, 'Answer a staff request')
  for (const [index, question] of questions.entries()) {
    await test.step(question, async () => {
      if (index) {
        const { generation: previous } = await scenarioState(page, 'consultation')
        page.once('dialog', dialog => void dialog.accept())
        const [reset] = await Promise.all([
          page.waitForResponse(response => new URL(response.url()).pathname === '/api/guided/scenarios/consultation/reset' &&
            response.request().method() === 'POST'),
          page.getByRole('button', { name: 'Reset scenario' }).click(),
        ])
        expect(reset.status(), 'Consultation reset').toBe(200)
        const { generation, records: resetRecords } = await scenarioState(page, 'consultation')
        expect(generation).not.toBe(previous)
        expect(resetRecords.conversation_id).toBeNull()
        expect(resetRecords.consultations ?? []).toEqual([])
        expect((await page.request.get(`/api/guided/scenarios/consultation/${previous}/messages`)).status()).toBe(409)
        await expect(smsHistory(page).getByText('Start the conversation')).toBeVisible()
        await expect(records(page).getByText(/awaiting answer|reply delivered/i)).toHaveCount(0)
      }
      await send(page, question)
      await expect.poll(() => deliveredReplies(page, 'consultation'), { timeout: deadline }).toBe(1)
      const { records: { consultations } } = await scenarioState(page, 'consultation')
      expect(consultations).toEqual([expect.objectContaining({ status: 'open', question: expect.any(String), public_fact: null })])
      const id = consultations![0].id
      const approved = 'The dealership offers loaner cars subject to availability. Please bring a valid driver’s license.'
      await page.getByRole('button', { name: 'Open employee workspace' }).click()
      await expect(page.getByRole('textbox', { name: 'Approved answer' })).toBeFocused({ timeout: deadline })
      await page.getByRole('textbox', { name: 'Approved answer' }).fill(approved)
      await page.getByRole('button', { name: 'Submit approved answer' }).click()
      await page.getByRole('link', { name: 'Return to customer conversation' }).click()
      await completed(page)
      expect((await scenarioState(page, 'consultation')).records.consultations).toEqual([
        expect.objectContaining({ id, status: 'resolved', public_fact: approved }),
      ])
      expect(await deliveredReplies(page, 'consultation')).toBe(2)
    })
  }
  page.once('dialog', dialog => void dialog.accept())
  await page.getByRole('button', { name: 'End session' }).click()
  await expect(page.getByRole('heading', { name: 'Choose a scenario' })).toBeVisible()
})
