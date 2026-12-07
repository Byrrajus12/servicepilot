import { test, expect } from '@playwright/test'

const dealership = process.env.SERVICEPILOT_LIVE_DEALERSHIP ?? 'cedar-ridge-motors'
const username = process.env.SERVICEPILOT_LIVE_USERNAME
const password = process.env.SERVICEPILOT_LIVE_PASSWORD

test('live advisor resumes after staff input and both interfaces show the result', async ({ page, context }) => {
  test.skip(!username || !password, 'Set SERVICEPILOT_LIVE_USERNAME and SERVICEPILOT_LIVE_PASSWORD for an authorized local demo account.')
  test.setTimeout(240_000)
  await page.goto('/inbox')
  await page.getByLabel('Dealership slug').fill(dealership)
  await page.getByLabel('Username').fill(username!)
  await page.getByLabel('Password').fill(password!)
  await page.getByRole('button', { name: 'Sign in' }).click()
  const [phone] = await Promise.all([context.waitForEvent('page'), page.getByRole('link', { name: 'Customer SMS demo' }).click()])
  await phone.getByRole('button', { name: 'Create synthetic customer' }).click()
  const inbound = 'Do you have a loaner available for me this coming Friday? Could you check with staff?'
  await phone.getByRole('textbox', { name: 'Customer SMS' }).fill(inbound)
  await phone.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(phone.getByText(inbound, { exact: true })).toBeVisible()
  const employeeLink = phone.getByRole('link', { name: 'Open in employee Inbox' })
  await expect(employeeLink).toBeVisible()
  await page.goto((await employeeLink.getAttribute('href'))!)
  await expect(page.getByLabel('Conversation timeline').getByText(inbound, { exact: true })).toBeVisible()
  await expect(phone.locator('.phone-message.outbound')).toHaveCount(1, { timeout: 100_000 })
  await expect(page.getByRole('textbox', { name: 'Approved answer' })).toBeVisible({ timeout: 100_000 })
  await page.getByRole('textbox', { name: 'Approved answer' }).fill('A loaner is available Friday from 10 AM.')
  await page.getByRole('button', { name: 'Submit approved answer' }).click()
  await expect(phone.locator('.phone-message.outbound')).toHaveCount(2, { timeout: 100_000 })
  await expect(phone.locator('.phone-message.outbound').last()).toContainText(/loaner/i)
  await page.getByRole('button', { name: 'Take over' }).click()
  await expect(page.getByRole('button', { name: 'Return to AI' })).toBeVisible()
  await page.getByRole('textbox', { name: 'Customer reply' }).fill('Ask for the service desk when you arrive.')
  await page.getByRole('button', { name: 'Send SMS' }).click()
  await expect(phone.getByText('Ask for the service desk when you arrive.')).toBeVisible({ timeout: 35_000 })
  await page.getByRole('button', { name: 'Return to AI' }).click()
  await expect(page.getByText('AI handles replies')).toBeVisible()
  await page.getByRole('navigation').getByRole('link', { name: 'Appointments' }).click()
  await expect(page.getByRole('heading', { name: 'Appointments', exact: true })).toBeVisible()
})
