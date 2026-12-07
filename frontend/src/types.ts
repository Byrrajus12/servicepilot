export interface Employee {
  id: string
  username: string
  display_name: string
  role: 'manager' | 'advisor'
  disabled: boolean
}
export interface Profile extends Employee { tenant_id: string }
export interface Workspace {
  id: string
  slug: string
  name: string
  timezone: string
  opens_at: string
  closes_at: string
  service_days: number[]
  demo_enabled: boolean
  demo_number: string
}
export interface Customer { id: string; name: string; phone_number: string }
export interface Vehicle { id: string; make: string; model: string; model_year: number; ownership?: 'current' | 'former'; ownership_ended_on?: string | null; ownership_reported_at?: string | null }
export interface Page<T> { items: T[]; next_offset: number | null }
export interface CustomerDetail extends Customer {
  vehicles: Page<Vehicle>
  relationship?: 'active' | 'relocated' | 'services_elsewhere'
  outreach_enabled?: boolean
  sms_suppressed?: boolean
  preferences?: { appointment: boolean; maintenance: boolean; feedback: boolean }
}
export type Owner = 'ai' | 'human'
export type InboxFilter = 'all' | 'mine' | 'unassigned' | 'attention' | Owner
export interface Thread {
  id: string
  status: 'open' | 'closed'
  owner: Owner
  assigned_employee_id: string | null
  ownership_version: number
  waiting_for_staff: boolean
  customer_id: string | null
  updated_at: string
}
export interface InboxItem extends Thread {
  customer_name: string | null
  sender_number: string | null
  preview: string | null
  last_activity: string
  delivery_status: string | null
}
export interface Appointment {
  id: string
  customer_id: string
  vehicle_id: string
  service_type: string
  scheduled_start: string
  scheduled_end: string
  status: 'scheduled' | 'completed' | 'cancelled'
}
export interface AgendaItem extends Appointment {
  customer: Customer
  vehicle: Vehicle
  conversation_id: string | null
}
export interface ThreadDetail extends Thread {
  context: {
    customer: Customer | null
    customer_resolution: 'resolved' | 'stale' | 'unmatched' | 'ambiguous'
    vehicles: Vehicle[]
    upcoming_appointments: Appointment[]
  }
}
export interface TimelineItem {
  id: string
  at: string
  kind: 'customer' | 'advisor' | 'employee' | 'note' | 'ownership' | 'appointment' | 'lifecycle' | 'outreach_appointment' | 'outreach_maintenance' | 'outreach_feedback'
  body: string
  employee_id: string | null
  status: string | null
}
export interface Cursor { before_at: string; before_id: string }
export interface TimelinePage<T> { items: T[]; before: Cursor | null }
export interface Consultation {
  id: string
  conversation_id: string
  inbound_id: string
  question: string
  status: 'open' | 'answered' | 'resolved' | 'canceled'
  followup_status?: string | null
  assigned_id: string | null
  public_fact: string | null
  answered_by: string | null
  answered_at: string | null
  resolved_at: string | null
  created_at: string
  updated_at: string
}
export interface QueueConsultation extends Consultation {
  owner: Owner
  conversation_status: Thread['status']
  customer_name: string | null
  customer_request: string
}
export interface Overview {
  ai: number
  human: number
  open_consultations: number
  attention: number
  today: number
  upcoming: AgendaItem[]
}
export interface Activity {
  id: string
  conversation_id: string
  customer_name: string | null
  at: string
  kind: 'sms' | 'appointment'
  summary: string
  status: string
}
export interface ServiceEntry { name: string; description: string; minutes: number }
export interface ServiceSettings { services: ServiceEntry[]; policies: Record<string, string>; closed_dates: string[]; revision: string }
export interface DemoMessage {
  id: string
  at: string
  direction: 'inbound' | 'outbound'
  outreach_kind?: 'appointment' | 'maintenance' | 'feedback' | null
  body: string | null
  status: string
  delivered_at: string | null
}
export interface DemoPage extends TimelinePage<DemoMessage> {
  customer: Customer
  dealership: string
  conversation_id: string | null
  advisor_pending?: boolean
  sms_suppressed?: boolean
  customer_has_texted?: boolean
}
export interface DemoReceipt {
  conversation_id: string
  message_id: string
  status: 'persisted' | 'duplicate'
  processing: 'queued' | 'suppressed' | 'control' | 'rate_limited' | 'loop_guard' | null
}
