import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const token = 'A'.repeat(43)
const customer = { id: 'cc', name: 'Maya Chen', phone_number: '+14255550108' }
const vehicle = { id: 'v1', make: 'Ford', model: 'Escape', model_year: 2022, ownership: 'former', ownership_ended_on: '2026-11-25' }
const at = '2026-11-25T14:00:00Z'
const dealership = 'Cedar Ridge Motors'
const thread = { id: 'tt', customer_id: 'cc', owner: 'ai', status: 'open', ownership_version: 0, assigned_employee_id: null, waiting_for_staff: false, updated_at: at }

async function capture(page: Page, name: string) {
  const destination = process.env.SERVICEPILOT_SCREENSHOTS
  if (!destination) return
  await mkdir(destination, { recursive: true })
  await page.screenshot({ path: resolve(destination, name + '.png') })
}

test('feedback invitation opens the public form and staff see lifecycle outcomes', async ({ page, context, baseURL }) => {
  const origin = new URL(baseURL!).origin
  let submitted = false
  if (process.env.SERVICEPILOT_FIXTURE_BUILD === '1') {
    await context.route(origin + '/**', route => {
      const path = new URL(route.request().url()).pathname
      if (path.startsWith('/api/')) return route.fallback()
      return route.fulfill({ path: resolve('dist', /^\/assets\/[\w.-]+$/.test(path) ? path.slice(1) : 'index.html') })
    })
  }

  const invitation = 'Tell us about your visit at ' + origin + '/feedback#' + token + '\nYou can also reply by text.'
  const appointment = { id: 'a', at, kind: 'outreach_appointment', body: 'Your Oil change is on Friday at 10:00 AM.', status: 'delivered', employee_id: null }
  const maintenance = { id: 'b', at, kind: 'outreach_maintenance', body: 'Your Ford Escape is due for a tire rotation.', status: 'delivered', employee_id: null }
  const feedback = { id: 'c', at, kind: 'outreach_feedback', body: 'Tell us about your visit at /feedback [private link]', status: 'delivered', employee_id: null }
  const pageOf = (items: unknown[]) => ({ items, next_offset: null })
  await context.route('**/api/**', route => {
    const request = route.request()
    const path = new URL(request.url()).pathname.slice(4)
    const reply = (json: unknown) => route.fulfill({ json })
    if (path === '/feedback') {
      expect(request.headers().authorization).toBe('Bearer ' + token)
      expect(request.headers()['x-servicepilot-employee']).toBeUndefined()
      if (request.method() === 'POST') {
        expect(request.postDataJSON()).toEqual({ overall: 4, comments: 'Friendly staff. Long wait.' })
        submitted = true
        return reply({ submitted: true })
      }
      return reply({
        dealership, service_type: 'Brake inspection', completed_on: '2026-11-25', submitted, draft: {},
        questions: [
          { key: 'overall', kind: 'rating', label: 'How was your overall service experience?', required: true, min: 1, max: 5 },
          { key: 'staff', kind: 'rating', label: 'How was your experience with our staff?', required: false },
          { key: 'recommend', kind: 'boolean', label: 'Would you recommend this dealership?', required: false },
          { key: 'comments', kind: 'text', label: 'Is there anything else you’d like us to know?', max_length: 2000 },
        ],
      })
    }
    if (path.endsWith('/me')) return reply({ id: 'ee', username: 'avery', display_name: 'Avery Walsh', role: 'manager', tenant_id: 'one', disabled: false })
    if (path.endsWith('/workspace')) return reply({ id: 'one', slug: 'cedar-ridge-motors', name: dealership, timezone: 'America/Detroit', demo_enabled: true, demo_number: '+12065550100' })
    if (path.endsWith('/overview')) return reply({ ai: 1, human: 0, open_consultations: 0, attention: 0, today: 0, upcoming: [] })
    if (path === '/staff/demo/customers') return reply(pageOf([customer]))
    if (path.endsWith('/cc/messages')) return reply({
      customer, dealership, conversation_id: 'tt', before: null,
      items: [appointment, maintenance, { ...feedback, body: invitation }].map(item => ({
        ...item, direction: 'outbound', delivered_at: at, outreach_kind: item.kind.slice(9),
      })),
    })
    if (path.endsWith('/timeline')) return reply({
      items: [appointment, maintenance, feedback,
        { ...feedback, id: 'd', kind: 'lifecycle', body: 'Ford Escape marked formerly owned', status: null },
        { ...feedback, id: 'e', kind: 'lifecycle', body: 'Customer relocated', status: null }],
      before: null,
    })
    if (path.endsWith('/conversations/tt')) return reply({ ...thread, context: { customer, vehicles: [vehicle], upcoming_appointments: [], customer_resolution: 'resolved' } })
    if (path.endsWith('/inbox')) return reply(pageOf([{ ...thread, customer_name: customer.name, sender_number: customer.phone_number, last_activity: at, preview: feedback.body }]))
    if (path.endsWith('/customers/cc')) return reply({
      ...customer, relationship: 'relocated', preferences: { appointment: true, maintenance: true, feedback: true },
      vehicles: pageOf([vehicle]),
    })
    if (path.endsWith('/service-history')) return reply(pageOf([{
      id: 'visit', service_type: 'Brake inspection', completed_at: at, vehicle,
      feedback: { status: submitted ? 'submitted' : 'pending', invitation: 'delivered', method: 'web', submitted_at: submitted ? at : null,
        answers: submitted ? { overall: 4, comments: 'Friendly staff. Long wait.' } : null },
    }]))
    if (path.endsWith('/maintenance')) return reply(pageOf([{ id: 'due', vehicle, service_type: 'Tire rotation', due_date: '2026-11-25', completed: false, outreach_suppressed_for_former_vehicle: true }]))
    if (path.endsWith('/outreach')) return reply(pageOf([
      { id: 'job-1', customer, vehicle, kind: 'appointment', status: 'delivered', scheduled_at: at, delivered_at: at, appointment_start: at, conversation_id: 'tt' },
      { id: 'job-2', customer, vehicle, kind: 'maintenance', status: 'suppressed', scheduled_at: at, reason: 'former_vehicle' },
      { id: 'job-3', customer, vehicle, kind: 'feedback', status: 'delivered', scheduled_at: at, delivered_at: at, conversation_id: 'tt' },
    ]))
    if (path.endsWith('/appointments')) return reply(pageOf([]))
    return reply([])
  })

  await page.goto('/demo/cc')
  await expect(page.getByText('Appointment reminder', { exact: true })).toBeVisible()
  await expect(page.getByText('Maintenance reminder', { exact: true })).toBeVisible()
  await capture(page, '01-sms-invitations')
  const [survey] = await Promise.all([context.waitForEvent('page'), page.getByRole('link', { name: 'Open feedback form' }).click()])
  await survey.setViewportSize({ width: 390, height: 844 })
  await expect(survey.getByRole('heading', { name: 'Service feedback' })).toBeVisible()
  const overall = survey.getByRole('group', { name: /overall service experience/ })
  await overall.getByRole('radio', { name: '4', exact: true }).check()
  await survey.getByRole('textbox', { name: /anything else/ }).fill('Friendly staff. Long wait.')
  await expect.poll(() => survey.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  await capture(survey, '02-survey-mobile')
  await survey.getByRole('button', { name: 'Submit feedback' }).click()
  await expect(survey.getByText('Feedback submitted')).toBeVisible()
  await survey.reload()
  await expect(survey.getByText('Feedback submitted')).toBeVisible()
  await capture(survey, '03-survey-submitted')

  await page.goto('/inbox/tt')
  await expect(page.getByText('Ford Escape marked formerly owned')).toBeVisible()
  await expect(page.getByText('Customer relocated')).toBeVisible()
  await expect(page.getByText('Feedback invitation', { exact: true })).toBeVisible()
  await page.goto('/customers/cc')
  await expect(page.getByText('Relocated', { exact: true })).toBeVisible()
  await expect(page.getByText('Formerly owned · Ended 2026-11-25')).toBeVisible()
  await expect(page.getByText('Friendly staff. Long wait.')).toBeVisible()
  await expect(page.getByText('Tire rotation', { exact: true })).toBeVisible()
  await expect(page.getByText('Due', { exact: true })).toBeVisible()
  await expect(page.getByText('Outreach suppressed for formerly owned vehicle')).toBeVisible()
  await capture(page, '04-customer-record')
  await page.goto('/outreach')
  await expect(page.getByText('Former vehicle', { exact: true })).toBeVisible()
  await expect(page.getByText('Delivered', { exact: true })).toHaveCount(2)
  await capture(page, '05-outreach')
});
