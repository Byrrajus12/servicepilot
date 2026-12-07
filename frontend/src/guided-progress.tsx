import { Bot, Check, MessageSquare } from 'lucide-react'
import type { ReactNode } from 'react'
import { staffFollowupFailed } from './consultations'
import type { Owner } from './types'

export type CollaborationRecords = {
  owner?: Owner
  employee_sms_status?: string | null
  consultations?: { id?: string; status: string; question: string; followup_status?: string | null }[]
}

export function collaborationAction(scenario: string, records: CollaborationRecords, complete: boolean) {
  if (scenario === 'takeover') {
    if (records.owner === 'human') {
      if (records.employee_sms_status === 'delivered') return 'return-ai'
      if (['pending', 'sending'].includes(records.employee_sms_status ?? '')) return undefined
      return 'employee-sms'
    }
    return complete ? 'return' : 'takeover'
  }
  if (scenario === 'consultation') {
    if (records.consultations?.some(item => item.status === 'open')) return 'answer'
    if (complete || records.consultations?.some(item => ['answered', 'resolved'].includes(item.status))) return 'return'
  }
}

export function CollaborationGuide({ scenario, records, complete, workspace, action }: {
  scenario: string; records: CollaborationRecords; complete: boolean; workspace?: boolean; action?: ReactNode
}) {
  const takeover = scenario === 'takeover'
  const open = takeover ? undefined : records.consultations?.find(item => item.status === 'open')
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
    detail = open.question
  } else if (consultation) {
    heading = followupFailed ? 'Advisor follow-up unsuccessful'
      : followupDelivered ? 'Advisor reply delivered' : response ? 'Awaiting advisor follow-up' : 'Ask about a loaner'
    detail = response && !followupDelivered ? 'The approved answer is saved.' : undefined
  } else if (records.owner === 'human') {
    heading = delivered ? 'Employee reply delivered' : pending ? 'Wait for the SMS to be delivered' : 'Employee owns this conversation'
    detail = delivered ? 'Keep texting or return control to the advisor.' : pending
      ? 'Handback is available after delivery.' : workspace
        ? 'Send a direct reply to the customer. For example, "Front pads are $189 installed."' : undefined
  } else {
    heading = complete ? 'AI advisor is back in control' : 'The customer is asking for a brake quote'
    detail = complete ? (workspace ? 'Return to the customer conversation to see the reply.' : undefined) : workspace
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
