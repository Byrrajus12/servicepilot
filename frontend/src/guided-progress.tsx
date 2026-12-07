import { Bot, Check, MessageSquare } from 'lucide-react'
import type { ReactNode } from 'react'
import { staffFollowupFailed } from './consultations'
import type { Owner } from './types'

export type CollaborationRecords = {
  owner?: Owner
  employee_sms_status?: string | null
  consultations?: { id?: string; status: string; question: string; followup_status?: string | null }[]
}

export function CollaborationGuide({ scenario, records, complete, workspace, action }: {
  scenario: string; records: CollaborationRecords; complete: boolean; workspace?: boolean; action?: ReactNode
}) {
  const open = records.consultations?.find(item => item.status === 'open')
  const response = records.consultations?.find(item => ['answered', 'resolved'].includes(item.status))
  if (!open && scenario !== 'consultation' && scenario !== 'takeover') return null
  const followupDelivered = response?.status === 'resolved' && response.followup_status === 'delivered'
  const followupFailed = staffFollowupFailed(response?.followup_status)
  const delivered = records.employee_sms_status === 'delivered'
  const pending = ['pending', 'sending'].includes(records.employee_sms_status ?? '')
  const consultation = scenario === 'consultation'
  let heading: string
  let detail: string | undefined
  if (open) {
    heading = 'Awaiting employee answer'
    detail = scenario === 'takeover' && workspace
      ? open.question + ' Take over to send the customer a direct reply.'
      : open.question
  } else if (consultation) {
    heading = followupFailed ? 'Advisor follow-up unsuccessful'
      : followupDelivered ? 'Advisor reply delivered' : response ? 'Awaiting advisor follow-up' : 'Ask about a loaner'
    detail = response && !followupDelivered ? 'The approved answer is saved.' : undefined
  } else if (records.owner === 'human') {
    heading = delivered ? 'Employee reply delivered' : pending ? 'Wait for the SMS to be delivered' : 'Employee owns this conversation'
    detail = delivered ? 'Keep texting or return control to the advisor.' : pending
      ? 'Handback is available after delivery.' : workspace && !complete && !records.employee_sms_status
        ? 'Example employee reply: “Front pads are $189 installed.”' : undefined
  } else {
    heading = complete ? 'AI advisor is back in control' : 'The customer is asking for a brake quote'
    detail = complete ? undefined : workspace
      ? 'Take over to reply directly. AI replies pause while you’re in control.'
      : 'The service team needs to provide the price. Open the employee workspace to take over and reply.'
  }
  const Icon = !open && (followupDelivered || delivered || (complete && !consultation && records.owner !== 'human'))
    ? Check : open || consultation ? Bot : MessageSquare
  return <section className="collaboration-guide" data-awaiting={!!open}
    aria-label={open || consultation ? 'Staff request progress' : 'Takeover progress'}>
    <Icon size={17} aria-hidden="true" />
    <div><strong>{heading}</strong>{detail && <p>{detail}</p>}</div>
    {action}
  </section>
}
