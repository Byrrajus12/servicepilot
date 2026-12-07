import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { test, expect } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { Consultation } from '../src/types'

const profile = { id: 'ee', username: 'local-advisor', display_name: 'Avery Walsh', role: 'manager', tenant_id: 'one', disabled: false }
const customer = { id: 'cc', name: 'Maya Chen', phone_number: '+14255550108' }
const vehicle = { id: 'car', make: 'Ford', model: 'Escape', model_year: 2024 }
const workspace = { id: 'one', slug: 'cedar-ridge-motors', name: 'Cedar Ridge Motors', timezone: 'America/Detroit', opens_at: '08:00:00', closes_at: '17:00:00', service_days: [0, 1, 2, 3, 4], demo_enabled: true, demo_number: '+12065550100' }
const base = '2026-11-25T14:0'
const at = (n: number) => base + n + ':00Z'
const acknowledgment = "I'll check with the service team and get back to you."

async function signIn(page: Page, credentials = { dealership: workspace.slug, username: profile.username, password: 'synthetic-password' }) {
  await page.getByLabel('Dealership slug').fill(credentials.dealership)
  await page.getByLabel('Username').fill(credentials.username)
  await page.getByLabel('Password').fill(credentials.password)
  await page.getByRole('button', { name: 'Sign in' }).click()
}
async function capture(page: Page, name: string) {
  const destination = process.env.SERVICEPILOT_SCREENSHOTS
  if (!destination) return
  await mkdir(destination, { recursive: true })
  await page.screenshot({ path: destination + '/' + name + '.png' })
}

test('employee and customer views synchronize consultations and SMS without a refresh', async ({ page, context, baseURL }) => {
  test.setTimeout(60_000)
  if (process.env.SERVICEPILOT_FIXTURE_BUILD === '1') {
    await context.route(new URL('/**', baseURL).href, route => {
      const path = new URL(route.request().url()).pathname
      if (path.startsWith('/api/')) return route.fallback()
      const file = /^\/assets\/[\w.-]+$/.test(path) ? path.slice(1) : 'index.html'
      return route.fulfill({ path: resolve('dist', file) })
    })
  }
  let authenticated = false
  let owner = 'ai'
  let version = 0
  let consultation: Consultation | null = null
  const messages = [{ id: 'old', kind: 'customer', at: at(0), body: 'Can I get a copy of my appointment time?', status: null as string | null }]
  const notes: typeof messages = []
  const serviceSettings = { services: [{ name: 'Brake inspection', minutes: 45, description: 'Inspect pads and rotors.' }],
    policies: { arrival: 'Check in at the service desk.' }, closed_dates: [] as string[], revision: 'rev' }
  const revisions: string[] = []
  const appointment = { id: 'aa', customer, vehicle, conversation_id: 'tt', status: 'scheduled', service_type: 'Brake inspection', scheduled_start: at(5), scheduled_end: '2026-11-25T14:50:00Z' }
  await context.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    const path = url.pathname.slice(4)
    const method = route.request().method()
    const json = (value: unknown, status = 200) => route.fulfill({ status, json: value })
    if (path.endsWith('/browser-session')) { authenticated = true; return route.fulfill({ status: 204 }) }
    if (!authenticated) return json({ detail: 'Sign in required' }, 401)
    const thread = { id: 'tt', customer_id: customer.id, status: 'open', owner, assigned_employee_id: owner === 'human' ? profile.id : null, ownership_version: version, waiting_for_staff: consultation?.status === 'open', updated_at: messages.at(-1)?.at }
    const inbox = { ...thread, customer_name: customer.name, sender_number: customer.phone_number, preview: messages.at(-1)?.body, last_activity: messages.at(-1)?.at, delivery_status: messages.at(-1)?.status }
    if (path.endsWith('/me')) return json(profile)
    if (path.endsWith('/workspace')) return json(workspace)
    if (path.endsWith('/overview')) return json({ ai: owner === 'ai' ? 1 : 0, human: owner === 'human' ? 1 : 0, open_consultations: consultation?.status === 'open' ? 1 : 0, attention: consultation?.status === 'open' ? 1 : 0, today: 1, upcoming: [appointment] })
    if (path.endsWith('/employees')) return json([profile])
    if (path.endsWith('/inbox')) return json({ items: [inbox], next_offset: null })
    if (path.endsWith('/appointments')) return json({ items: [appointment], next_offset: null })
    if (path === '/staff/hub/customers') return json({ items: [customer], next_offset: null })
    if (path === '/staff/hub/customers/cc') return json({ ...customer, vehicles: { items: [vehicle], next_offset: null } })
    if (path.endsWith('/service-history') || path.endsWith('/maintenance')) return json({ items: [], next_offset: null })
    if (path.endsWith('/service-settings')) {
      if (method === 'GET') return json(serviceSettings)
      const revision = route.request().headers()['if-match']
      if (revision !== serviceSettings.revision) return json({ detail: 'Service settings changed.' }, 409)
      revisions.push(revision)
      const body = route.request().postDataJSON()
      Object.assign(serviceSettings, body, { revision: 'rev-' + revisions.length })
      return json(body)
    }
    if (path.endsWith('/advisor-activity')) return json({ items: messages.filter(message => message.kind === 'advisor').map(message => ({ ...message, kind: 'sms', summary: message.body, conversation_id: 'tt', customer_name: customer.name })), next_offset: null })
    if (path.endsWith('/consultations')) {
      const wanted = url.searchParams.get('status')
      const items = consultation && (!wanted || consultation.status === wanted) ? [consultation] : []
      return path.startsWith('/staff/hub/') ? json({ items: items.map(item => ({ ...item, conversation_status: 'open', owner, customer_name: customer.name, customer_request: 'Can I get a loaner on Friday?' })), next_offset: null }) : json(items)
    }
    if (path.endsWith('/conversations/tt')) return json({ ...thread, context: { customer, vehicles: [vehicle], upcoming_appointments: [appointment], customer_resolution: 'resolved' } })
    if (path.endsWith('/timeline')) return json({ items: [...messages, ...notes].reverse(), before: null })
    if (path.endsWith('/answer') && consultation) {
      const approved = route.request().postDataJSON().public_fact as string
      consultation = { ...consultation, public_fact: approved, answered_at: at(3), answered_by: profile.id, status: 'answered', updated_at: at(3) }
      const accepted = consultation
      setTimeout(() => {
        messages.push({ id: 'followup', kind: 'advisor', at: at(4), body: approved, status: 'delivered' })
        consultation = { ...accepted, status: 'resolved', updated_at: at(4), resolved_at: at(4) }
      }, 1000)
      return json(accepted)
    }
    if (path.includes('/ownership/')) { owner = path.split('/').at(-1)!; version++; return json({ ...thread, owner, ownership_version: version }) }
    if (path.endsWith('/notes')) {
      notes.push({ id: 'private', kind: 'note', at: at(5), body: route.request().postDataJSON().body, status: null })
      return json(notes.at(-1), 201)
    }
    if (path.endsWith('/replies')) {
      messages.push({ id: 'employee-reply', kind: 'employee', at: at(6), body: route.request().postDataJSON().body, status: 'delivered' })
      return json(messages.at(-1), 201)
    }
    if (path === '/staff/demo/customers') return json({ items: [customer], next_offset: null })
    if (path.endsWith('/cc/messages') && method === 'POST') {
      const { body } = route.request().postDataJSON()
      messages.push({ id: 'request', kind: 'customer', at: at(1), body, status: null })
      setTimeout(() => {
        consultation = { id: 'consult', conversation_id: 'tt', inbound_id: 'request', question: 'Can we provide Maya a loaner on Friday?', status: 'open', assigned_id: null, public_fact: null, answered_by: null, answered_at: null, resolved_at: null, created_at: at(2), updated_at: at(2) }
        messages.push({ id: 'awaiting', kind: 'advisor', at: at(2), body: acknowledgment, status: 'delivered' })
      }, 600)
      return json({ conversation_id: 'tt', message_id: 'request', status: 'persisted', processing: 'queued' }, 201)
    }
    if (path.endsWith('/cc/messages')) return json({
      customer, dealership: workspace.name, conversation_id: 'tt', before: null,
      items: messages.map(message => ({
        ...message, direction: message.kind === 'customer' ? 'inbound' : 'outbound',
        status: message.status ?? 'received', delivered_at: message.status === 'delivered' ? message.at : null,
      })).reverse(),
    })
    return json({ detail: 'Missing mock for ' + path }, 404)
  })

  await page.goto('/inbox/tt')
  await expect(page.getByRole('heading', { name: 'Employee sign in' })).toBeVisible()
  await capture(page, '01-login')
  await signIn(page)
  await expect(page.getByRole('heading', { name: 'Maya Chen' })).toBeVisible()
  const [phone] = await Promise.all([context.waitForEvent('page'), page.getByRole('link', { name: 'Customer SMS demo' }).click()])
  await phone.getByLabel('Synthetic customer').selectOption('cc')
  await phone.setViewportSize({ width: 390, height: 844 })
  await expect(phone.getByRole('button', { name: 'Send', exact: true })).toBeInViewport({ ratio: 1 })
  await phone.setViewportSize({ width: 390, height: 450 })
  await expect(phone.getByRole('button', { name: 'Send', exact: true })).toBeInViewport({ ratio: 1 })
  await expect.poll(() => phone.evaluate(() => window.scrollY)).toBe(0)
  await phone.getByRole('textbox', { name: 'Customer SMS' }).fill('Can I get a loaner on Friday?')
  await phone.getByRole('button', { name: 'Send', exact: true }).click()
  const timeline = page.getByLabel('Conversation timeline')
  await expect(timeline.getByText(acknowledgment)).toBeVisible()
  await expect(phone.getByText(acknowledgment)).toBeVisible()
  await expect(page.getByRole('complementary', { name: 'Customer details' }).getByText('2024 Ford Escape')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Answer AI request' })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByRole('textbox', { name: 'Approved answer' })).toBeVisible()
  await capture(page, '02-inbox')
  const noteField = page.getByRole('textbox', { name: 'Private note' })
  await page.getByRole('button', { name: 'Private note' }).click()
  await noteField.fill('Draft retained while answering')
  await page.getByRole('button', { name: 'Answer AI request' }).click()
  await page.getByRole('textbox', { name: 'Approved answer' }).fill('A loaner is available Friday after 10 AM.')
  await expect(noteField).toHaveCount(0)
  await page.getByRole('button', { name: 'Private note' }).click()
  await expect(noteField).toHaveValue('Draft retained while answering')
  await page.getByRole('button', { name: 'Answer AI request' }).click()
  await expect(page.getByRole('textbox', { name: 'Approved answer' })).toHaveValue('A loaner is available Friday after 10 AM.')
  await expect(page.getByRole('textbox', { name: 'Approved answer' })).toBeFocused()
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.getByRole('button', { name: 'Submit approved answer' })).toBeInViewport({ ratio: 1 })
  await expect.poll(async () => (await timeline.boundingBox())?.height).toBeGreaterThan(400)
  await capture(page, '03-consultation')
  await page.getByRole('button', { name: 'Submit approved answer' }).click()
  await expect(phone.getByText('A loaner is available Friday after 10 AM.')).toBeVisible()
  await phone.setViewportSize({ width: 1440, height: 900 })
  await page.setViewportSize({ width: 1440, height: 900 })
  await expect(noteField).toHaveValue('Draft retained while answering')
  await capture(phone, '04-customer-sms')
  await expect(timeline.getByText('A loaner is available Friday after 10 AM.').last()).toBeVisible()
  await page.getByRole('textbox', { name: 'Private note' }).fill('Internal note for the service team')
  await page.getByRole('button', { name: 'Add note' }).click()
  await expect(timeline.getByText('Internal note for the service team')).toBeVisible()
  await expect(phone.getByText('Internal note for the service team')).toHaveCount(0)
  await page.getByRole('button', { name: 'Take over' }).click()
  await expect(page.getByText('AI replies are paused')).toBeVisible()
  await page.getByRole('textbox', { name: 'Customer reply' }).fill('Please ask for Avery when you arrive.')
  await page.getByRole('button', { name: 'Send SMS' }).click()
  await expect(phone.getByText('Please ask for Avery when you arrive.')).toBeVisible()
  await page.getByRole('button', { name: 'Return to AI' }).click()
  await expect(page.getByText('AI handles replies')).toBeVisible()

  const nav = page.getByRole('navigation', { name: 'Primary' })
  for (const [name, heading, screenshot] of [
    ['Overview', 'Upcoming appointments', '05-overview'], ['Appointments', 'Appointments', '06-appointments'],
    ['Customers', 'Customers', '07-customers'], ['AI Advisor', 'Recent advisor activity', '08-advisor'],
    ['Settings', 'Approved dealership policies', '09-settings'],
  ] as const) {
    await nav.getByRole('link', { name, exact: name !== 'AI Advisor' }).click()
    if (name === 'Settings') await page.getByRole('button', { name: 'Dealership policies' }).click()
    await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible()
    if (name === 'Customers') {
      await expect(page.getByRole('region', { name: 'Customer directory' }).getByRole('link', { name: /Maya Chen/ })).toBeVisible()
    }
    if (name === 'Appointments') {
      const row = page.locator('.agenda-list').getByRole('listitem').filter({ hasText: 'Brake inspection' })
      await expect(row).toContainText('45 min')
      await expect(row).toContainText('Scheduled')
      const openSms = row.getByRole('link', { name: 'Open SMS' })
      await expect(openSms).toHaveAttribute('href', '/inbox/tt')
      await page.setViewportSize({ width: 390, height: 844 })
      await expect(openSms).toBeInViewport({ ratio: 1 })
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
      await page.setViewportSize({ width: 1440, height: 900 })
    }
    if (name === 'Settings') {
      await page.getByRole('button', { name: 'Service catalog' }).click()
      await page.getByLabel('Minutes').fill('50')
      await page.getByRole('button', { name: 'Dealership policies' }).click()
      await expect(page.getByText('Unsaved dealership changes')).toBeVisible()
      const save = page.getByRole('button', { name: 'Save dealership settings' })
      await save.click()
      await expect(page.getByText('Dealership settings saved.')).toBeVisible()
      await expect(save).toBeDisabled()
      await page.getByRole('button', { name: 'Service catalog' }).click()
      await expect(page.getByLabel('Minutes')).toHaveValue('50')
      await page.getByLabel('Minutes').fill('55')
      await save.click()
      await expect.poll(() => revisions).toEqual(['rev', 'rev-1'])
      await expect(page.getByText('Dealership settings saved.')).toBeVisible()
      await page.getByRole('button', { name: 'Dealership policies' }).click()
    }
    await capture(page, screenshot)
  }
  await page.getByRole('banner').getByRole('button', { name: 'Use dark theme' }).click()
  await nav.getByRole('link', { name: 'Inbox', exact: true }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await capture(page, '10-inbox-dark')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('link', { name: /Maya Chen/ }).click()
  await expect(page.getByRole('button', { name: 'Show customer details' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Back to conversations' })).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await capture(page, '11-inbox-mobile')
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  await openNav.click()
  await nav.getByRole('link', { name: 'Inbox', exact: true }).press('Escape')
  await expect(openNav).toBeFocused()
})
