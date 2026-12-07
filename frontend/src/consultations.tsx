import { Bot, MessageSquareText } from 'lucide-react'
import { change, HUB, STAFF, useWrite } from './api'
import type { Consultation, Employee, Profile } from './types'
import { Badge, Composer, Problem, stamp, ThreadLink } from './ui'

export function canAnswerConsultation(consultation: Consultation, profile: Profile, available: boolean) {
  return consultation.status === 'open' && available
    && (!consultation.assigned_id || consultation.assigned_id === profile.id || profile.role === 'manager')
}

export function staffFollowupFailed(status?: string | null) {
  return ['failed', 'undelivered', 'uncertain', 'suppressed'].includes(status ?? '')
}

export function useConsultationAnswer(conversationId: string) {
  const path = STAFF + '/conversations/' + conversationId
  return useWrite<Consultation, { id: string; body: string }>(({ id, body }) =>
    change(path + '/consultations/' + id + '/answer', 'PUT', { public_fact: body }), [STAFF + '/consultations', path, HUB])
}

export function ConsultationCard({ consultation, profile, timezone, employees, customer, canAnswer = true, request, onFailure, expanded, onToggle, draft, onDraft }: {
  consultation: Consultation; profile: Profile; timezone: string; employees?: Employee[]; customer?: string
  canAnswer?: boolean; request?: string; onFailure?: (error: Error) => void
  expanded: boolean; onToggle: () => void; draft: string; onDraft: (text: string, submitted?: string) => void
}) {
  const answer = useConsultationAnswer(consultation.conversation_id)
  const eligible = canAnswerConsultation(consultation, profile, canAnswer)
  const displayed = answer.data && answer.data.updated_at > consultation.updated_at ? answer.data : consultation
  const answeredBy = employees?.find(employee => employee.id === displayed.answered_by)?.display_name
  return <article className="consultation-card">
    <header><span className="consultation-title"><MessageSquareText size={17} />{customer ?? 'Staff consultation'}</span>
      {displayed.status === 'open' ? <span className="consultation-waiting">Awaiting answer</span> : <Badge status={displayed.status} />}
    </header>
    <p className="consultation-question">{consultation.question}</p>
    {request && <blockquote className="consultation-source">{request}</blockquote>}
    {displayed.public_fact && <div className="approved-answer"><strong>Approved answer{answeredBy ? ' · ' + answeredBy : ''}</strong><p>{displayed.public_fact}</p></div>}
    {displayed.status === 'answered' && <p className="muted icon-text" role="status"><Bot size={15} />
      {staffFollowupFailed(displayed.followup_status) ? 'Advisor follow-up unsuccessful. The approved answer is saved.'
        : 'Answer accepted. Waiting for advisor follow-up.'}</p>}
    {displayed.status === 'open' && !eligible && <p className="muted">The assigned employee or a manager can answer while AI owns the conversation.</p>}
    {answer.error && !onFailure && <Problem error={answer.error} compact />}
    <footer className="consultation-actions">
      {customer && <ThreadLink id={consultation.conversation_id} />}
      <time dateTime={consultation.created_at}>{stamp(consultation.created_at, timezone)}</time>
      {displayed.status === 'open' && eligible && <button type="button" className="button secondary" aria-expanded={expanded} disabled={answer.isPending} onClick={onToggle}>{expanded ? 'Close answer' : 'Write approved answer'}</button>}
    </footer>
    {displayed.status === 'open' && eligible && expanded && <Composer title="Approved answer" placeholder="Enter a fact approved for this customer" action="Submit approved answer" limit={500}
      busy={answer.isPending} focus draft={draft} onDraft={onDraft} onSubmit={async body => {
        try { await answer.mutateAsync({ id: consultation.id, body }) } catch (error) { if (error instanceof Error) onFailure?.(error); throw error }
      }}><span className="muted">AI uses this fact to write the customer reply</span></Composer>}
  </article>
}
