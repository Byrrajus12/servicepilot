import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { CheckCircle2, Link2Off } from 'lucide-react'
import { Busy, Mark, PageHeading, Problem } from './ui'
import { ApiError } from './api'

interface Question {
  key: string
  kind: 'rating' | 'boolean' | 'text'
  label: string
  required: boolean
  min?: number
  max?: number
  max_length?: number
}
interface Survey {
  dealership: string
  service_type: string
  completed_on: string
  submitted: boolean
  questions: Question[]
  draft: Record<string, number | boolean | string>
}

async function requestSurvey<T>(token: string, options: RequestInit = {}): Promise<T> {
  if (!/^[A-Za-z0-9_-]{43}$/.test(token)) throw new ApiError(404, 'This survey link is invalid.')
  const response = await fetch('/api/feedback', {
    ...options, cache: 'no-store', credentials: 'same-origin', referrerPolicy: 'no-referrer',
    headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
  })
  const body = await response.json().catch(() => null)
  if (!response.ok) throw new ApiError(response.status, typeof body?.detail === 'string' ? body.detail : 'Could not load your feedback.')
  return body as T
}

export function Feedback() {
  const token = location.hash.slice(1)
  const [survey, setSurvey] = useState<Survey | null>(null)
  const [error, setError] = useState<Error | null>(null)
  const [submitError, setSubmitError] = useState<Error | null>(null)
  const [sending, setSending] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    requestSurvey<Survey>(token, { signal: controller.signal }).then(setSurvey, (failure: Error) => {
      if (!controller.signal.aborted) setError(failure)
    })
    return () => controller.abort()
  }, [token])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!survey || sending) return
    const data = new FormData(event.currentTarget)
    const answers = Object.fromEntries(survey.questions.flatMap(question => {
      const value = data.get(question.key)
      const answer = typeof value !== 'string' || !value.trim() ? null
        : question.kind === 'rating' ? Number(value) : question.kind === 'boolean' ? value === 'yes' : value
      return answer === (survey.draft[question.key] ?? null) ? [] : [[question.key, answer]]
    }))
    setSending(true)
    setSubmitError(null)
    try {
      await requestSurvey(token, { method: 'POST', body: JSON.stringify(answers) })
      setSurvey({ ...survey, submitted: true })
    } catch (failure) {
      setSubmitError(failure instanceof Error ? failure : new Error('Could not submit your feedback.'))
    } finally {
      setSending(false)
    }
  }

  const visit = survey && new Intl.DateTimeFormat(undefined, { dateStyle: 'long', timeZone: 'UTC' })
    .format(new Date(survey.completed_on + 'T00:00:00Z'))
  const unavailable = error instanceof ApiError && [401, 403, 404, 410].includes(error.status)
  return <main className="survey-page">
    <article className="survey-card">
      <div className="survey-brand"><Mark /><strong>{survey?.dealership ?? 'ServicePilot'}</strong></div>
      <PageHeading title="Service feedback" caption={survey && visit ? survey.service_type + ' · ' + visit : undefined} />
      {unavailable ? <div className="survey-result" role="alert">
        <Link2Off size={23} /><div><h2>{error.status === 410 ? 'This link has expired' : 'This survey is unavailable'}</h2>
          <p>{error.message}</p>
          <p>{error.status === 410 ? 'Contact the dealership if you’d still like to share feedback.' : 'Open the original feedback link from your dealership’s text message.'}</p></div>
      </div> : error ? <Problem error={error} /> : !survey ? <Busy text="Loading your survey." /> : survey.submitted ?
        <div className="survey-result survey-success" role="status"><CheckCircle2 size={23} /><div><h2>Feedback submitted</h2><p>{survey.dealership} received your feedback for this visit.</p></div></div> :
        <form className="survey-form" onSubmit={submit}>
          {survey.questions.map(question => {
            const value = survey.draft[question.key]
            if (question.kind === 'text') return <label key={question.key} className="survey-text">
              <span>{question.label} <small>{question.required ? 'Required' : 'Optional'}</small></span>
              <textarea name={question.key} defaultValue={typeof value === 'string' ? value : ''} required={question.required} maxLength={question.max_length} rows={4} />
            </label>
            const options = question.kind === 'rating'
              ? Array.from({ length: (question.max ?? 5) - (question.min ?? 1) + 1 }, (_, index) => String(index + (question.min ?? 1)))
              : ['yes', 'no']
            return <fieldset key={question.key}>
              <legend>{question.label} <small>{question.required ? 'Required' : 'Optional'}</small></legend>
              <div className={'survey-options' + (question.kind === 'rating' ? ' rating-scale' : '')}>{(question.required ? options : [...options, '']).map(option => <label key={option}>
                <input type="radio" name={question.key} value={option} required={question.required}
                  defaultChecked={String(value === true ? 'yes' : value === false ? 'no' : value ?? '') === option} />
                <span>{option === '' ? 'Skip' : option === 'yes' ? 'Yes' : option === 'no' ? 'No' : option}</span>
              </label>)}</div>
              {question.kind === 'rating' && <div className="survey-scale-labels"><span>{options[0]} · Lowest</span><span>{options.at(-1)} · Highest</span></div>}
            </fieldset>
          })}
          {submitError && <Problem error={submitError} compact />}
          <button className="button primary" type="submit" disabled={sending}>{sending ? 'Submitting…' : 'Submit feedback'}</button>
        </form>}
    </article>
  </main>
}
