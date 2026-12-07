import { Link } from 'react-router-dom'
import { HUB, unique, usePages } from './api'
import { useWorkspace } from './app'
import { Badge, Busy, Empty, label, LoadMore, PageHeading, Panel, Problem, stamp, VehicleName } from './ui'
import type { Customer, Vehicle } from './types'

export const outreachNames = {
  appointment: 'Appointment reminder',
  maintenance: 'Maintenance reminder',
  feedback: 'Feedback invitation',
}

interface OutreachItem {
  id: string
  customer: Customer
  vehicle: Vehicle
  kind: keyof typeof outreachNames
  status: string
  scheduled_at: string
  delivered_at: string | null
  appointment_start: string | null
  reason: string | null
  conversation_id: string | null
}
interface ServiceVisit {
  id: string
  vehicle: Vehicle
  service_type: string
  completed_at: string
  feedback: {
    status: string
    invitation: string | null
    method: 'sms' | 'web' | null
    submitted_at: string | null
    answers: { overall?: number; staff?: number; recommend?: boolean; comments?: string } | null
  } | null
}
interface Due {
  id: string
  vehicle: Vehicle
  service_type: string
  due_date: string
  completed: boolean
  outreach_suppressed_for_former_vehicle: boolean
}

export function Outreach() {
  const { workspace } = useWorkspace()
  const query = usePages<OutreachItem>(HUB + '/outreach', {}, 4000)
  const rows = unique(query.data?.pages.flatMap(page => page.items) ?? [])
  return <div className="page"><PageHeading title="Outreach" caption="Scheduled reminders and feedback invitations" />
    <Panel title="Recent outreach">
      {query.isPending && <Busy />}
      {query.error && <Problem error={query.error} retry={() => void query.refetch()} />}
      {query.data && !rows.length && <Empty title="No outreach yet" />}
      <ul className="outreach-list">{rows.map(row => <li key={row.id}>
        <div className="lifecycle-record outreach-recipient">
          <strong>{outreachNames[row.kind]}</strong>
          <p><Link className="text-link" to={'/customers/' + row.customer.id}>{row.customer.name}</Link> · <VehicleName vehicle={row.vehicle} /></p>
        </div>
        <div className="lifecycle-record outreach-delivery">
          <Badge status={row.status} />
          {row.reason && <small>{label(row.reason)}</small>}
          {row.delivered_at && <small>Delivered {stamp(row.delivered_at, workspace.timezone)}</small>}
        </div>
        <div className="lifecycle-record outreach-schedule">
          <small>Scheduled {stamp(row.scheduled_at, workspace.timezone)}</small>
          {row.appointment_start && <small>Appointment {stamp(row.appointment_start, workspace.timezone)}</small>}
          {row.conversation_id && <Link className="text-link" to={'/inbox/' + row.conversation_id}>Open conversation</Link>}
        </div>
      </li>)}</ul>
      {query.hasNextPage && <LoadMore busy={query.isFetching} onClick={() => void query.fetchNextPage()} />}
    </Panel>
  </div>
}

export function CustomerLifecycle({ id }: { id: string }) {
  const { workspace } = useWorkspace()
  const visits = usePages<ServiceVisit>(HUB + '/customers/' + id + '/service-history', {}, 5000)
  const maintenance = usePages<Due>(HUB + '/customers/' + id + '/maintenance', {}, 5000)
  const visitsRows = unique(visits.data?.pages.flatMap(page => page.items) ?? [])
  const maintenanceRows = unique(maintenance.data?.pages.flatMap(page => page.items) ?? [])
  return <div className="two-panels">
    <Panel title="Service history and feedback">
      {visits.isPending && <Busy />}
      {visits.error && <Problem error={visits.error} retry={() => void visits.refetch()} />}
      {visits.data && !visitsRows.length && <Empty title="No completed service visits" />}
      <ul className="record-list">{visitsRows.map(visit => <li key={visit.id}><div className="lifecycle-record">
        <strong>{visit.service_type}</strong><p><VehicleName vehicle={visit.vehicle} /> · {stamp(visit.completed_at, workspace.timezone)}</p>
        {visit.feedback && <div className="feedback-record">
          <small>Feedback {label(visit.feedback.status).toLowerCase()}{visit.feedback.invitation && ' · Invitation ' + label(visit.feedback.invitation).toLowerCase()}</small>
          {visit.feedback.submitted_at && <small>{visit.feedback.method === 'web' ? 'Online form' : 'SMS assisted'} · {stamp(visit.feedback.submitted_at, workspace.timezone)}</small>}
          {visit.feedback.answers?.overall !== undefined && <p>Overall experience {visit.feedback.answers.overall}/5</p>}
          {visit.feedback.answers?.staff !== undefined && <p>Staff experience {visit.feedback.answers.staff}/5</p>}
          {visit.feedback.answers?.recommend !== undefined && <p>Would recommend {visit.feedback.answers.recommend ? 'Yes' : 'No'}</p>}
          {visit.feedback.answers?.comments && <p>{visit.feedback.answers.comments}</p>}
        </div>}
      </div></li>)}</ul>
      {visits.hasNextPage && <LoadMore busy={visits.isFetching} onClick={() => void visits.fetchNextPage()} />}
    </Panel>
    <Panel title="Maintenance">
      {maintenance.isPending && <Busy />}
      {maintenance.error && <Problem error={maintenance.error} retry={() => void maintenance.refetch()} />}
      {maintenance.data && !maintenanceRows.length && <Empty title="No maintenance recommendations" />}
      <ul className="record-list">{maintenanceRows.map(row => <li key={row.id}>
        <div className="lifecycle-record">
          <strong>{row.service_type}</strong><p><VehicleName vehicle={row.vehicle} /> · {stamp(row.due_date + 'T12:00:00Z', 'UTC', { dateStyle: 'medium' })}</p>
          {row.outreach_suppressed_for_former_vehicle && <small>Outreach suppressed for formerly owned vehicle</small>}
        </div>
        <Badge status={row.completed ? 'completed' : 'due'} />
      </li>)}</ul>
      {maintenance.hasNextPage && <LoadMore busy={maintenance.isFetching} onClick={() => void maintenance.fetchNextPage()} />}
    </Panel>
  </div>
}
