import { useRef, useState, useEffect } from 'react'
import {
  CalendarDays,
  CalendarCheck2,
  ChevronRight,
  Check,
  CircleDashed,
  CornerDownRight,
  Lock,
  LogOut,
  RotateCcw,
  X,
} from 'lucide-react'
import { format } from 'date-fns'
import { connect } from './service'
import { timeRange } from './dates'
import type { Meeting, Service, Step } from './types'
import { Faces } from './Calendar'

export function Account({
  service,
  close,
  useService,
  reset,
}: {
  service: Service
  close: () => void
  useService: (api: Service | null) => void
  reset: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [confirm, setConfirm] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const attempt = useRef<AbortController | null>(null)
  useEffect(() => {
    const node = ref.current!
    node.showModal()
    return () => {
      attempt.current?.abort()
      node.close()
    }
  }, [])
  async function login() {
    if (attempt.current) return
    const controller = new AbortController()
    attempt.current = controller
    setPending(true)
    setError('')
    try {
      const api = await connect(input.current!.value, controller.signal)
      if (!controller.signal.aborted && ref.current?.open) useService(api)
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : 'Could not connect.')
    } finally {
      attempt.current = null
      if (!controller.signal.aborted) setPending(false)
    }
  }
  const live = service.mode === 'live'
  return (
    <dialog
      ref={ref}
      className="account"
      aria-labelledby="account-title"
      onCancel={close}
      onClick={(e) => {
        if (e.target === e.currentTarget) close()
      }}
    >
      <div>
        <div className="row">
          <h2 id="account-title">{live ? 'Connected account' : 'Demo workspace'}</h2>
          <button className="bare" aria-label="Close account" onClick={close}>
            <X />
          </button>
        </div>
        <div className="profile">
          <span className="avatar">{service.me.name[0]}</span>
          <div>
            <b>{service.me.name}</b>
            <p>{live ? 'Live scheduling API' : 'Sample data stored in this browser'}</p>
          </div>
        </div>
        {live ? (
          <>
            <p>Reloading this page ends the live session. Saved meetings stay in the connected account.</p>
            <button className="primary" onClick={() => useService(null)}>
              <LogOut />
              Disconnect
            </button>
          </>
        ) : (
          <>
            <form
              onSubmit={(e) => {
                e.preventDefault()
                void login()
              }}
            >
              <label htmlFor="access">Connect to the live API</label>
              <p>
                Use a short-lived token from the operator. It stays in memory for this session. Use synthetic
                data only.
              </p>
              <input
                id="access"
                placeholder="Bearer token"
                type="password"
                autoComplete="off"
                required
                disabled={pending}
                ref={input}
              />
              {error && <p role="alert">{error}</p>}
              <button type="submit" className="primary" disabled={pending}>
                <Lock />
                {pending ? 'Connecting…' : 'Connect'}
              </button>
            </form>
            {confirm ? (
              <div className="reset">
                <p>Remove local changes and restore the sample meetings?</p>
                <button className="secondary" onClick={() => setConfirm(false)}>
                  Keep changes
                </button>
                <button className="primary" onClick={reset}>
                  Reset demo
                </button>
              </div>
            ) : (
              <button className="reset-trigger" onClick={() => setConfirm(true)}>
                <RotateCcw size={15} /> Reset demo calendar
              </button>
            )}
          </>
        )}
      </div>
    </dialog>
  )
}

export function MeetingList({
  items,
  open,
  date,
  changeMonth,
}: {
  items: Meeting[]
  open: (item: Meeting) => void
  date: Date
  changeMonth: (d: number) => void
}) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('All')
  const filtered = items
    .filter((m) =>
      [m.title, ...m.members.map((p) => p.name)].join(' ').toLowerCase().includes(query.trim().toLowerCase()),
    )
    .filter(
      (m) =>
        filter === 'All' ||
        (filter === 'Cancelled'
          ? m.status === 'cancelled'
          : m.status === 'scheduled' && new Date(m.end_at) > new Date() === (filter === 'Upcoming')),
    )
  return (
    <section className="page">
      <h1>Meetings</h1>
      <div className="list-tools">
        <input
          aria-label="Search meetings"
          placeholder="Search titles or people"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <select aria-label="Meeting status" value={filter} onChange={(e) => setFilter(e.target.value)}>
          {['All', 'Upcoming', 'Past', 'Cancelled'].map((f) => (
            <option key={f}>{f}</option>
          ))}
        </select>
      </div>
      <div className="row">
        <h3>{format(date, 'MMMM yyyy')}</h3>
        <div className="arrows">
          <button className="bare previous" aria-label="Previous list month" onClick={() => changeMonth(-1)}>
            <ChevronRight />
          </button>
          <button className="bare" aria-label="Next list month" onClick={() => changeMonth(1)}>
            <ChevronRight />
          </button>
        </div>
      </div>
      {filtered.length === 0 && <p className="empty">No matching meetings this month.</p>}
      {filtered.map((item) => (
        <button className="meeting-row" key={item.id} onClick={() => open(item)}>
          <div className="when">
            <span>{format(item.start_at, 'EEE')}</span>
            <b>{format(item.start_at, 'd')}</b>
          </div>
          <div className="subject">
            <strong>{item.title}</strong>
            <p>
              {timeRange(item)}
              {item.status === 'cancelled' ? ' · Cancelled' : ''}
            </p>
          </div>
          <Faces item={item} />
          <ChevronRight size={16} />
        </button>
      ))}
    </section>
  )
}

export type RecordItem = { stamp: number; subject: string; description: string; meetingId?: string }
export function Activity({
  steps,
  actions,
  mode,
}: {
  steps: Step[]
  actions: RecordItem[]
  mode: Service['mode']
}) {
  const list: RecordItem[] = steps.map((s) => ({
    stamp: new Date(s.created_at).getTime(),
    subject: s.event.tool?.replaceAll('_', ' ') || 'Assistant',
    description: [s.event.status, s.event.summary].filter(Boolean).join(' · '),
  }))
  list.push(...actions)
  return (
    <section className="page">
      <h1>Activity</h1>
      <p>
        {mode === 'live' ? 'Live' : 'Simulated'} scheduling changes and assistant steps from this session.
      </p>
      {list.length === 0 && (
        <div className="empty">
          <CalendarCheck2 />
          <h3>No activity yet</h3>
          <p>Book a meeting or ask the assistant a question. For earlier edits, open a meeting’s history.</p>
        </div>
      )}
      {list
        .sort((a, b) => b.stamp - a.stamp)
        .map((row, i) => (
          <div className="activity-row" key={i}>
            {row.meetingId ? <CalendarDays size={18} /> : <CornerDownRight size={18} />}
            <div className="subject">
              <strong>{row.subject}</strong>
              <p>{row.description}</p>
            </div>
            <time>{format(row.stamp, 'h:mm a')}</time>
          </div>
        ))}
    </section>
  )
}

type Report = {
  verified: boolean
  webhook: { tampered: number; accepted: number; duplicate: number }
  partner_http: number[]
  token_grants: number
  retry_after_respected: boolean
  before_redrive: string
  after_redrive: string
  delivered_events: number
}
export function Integration() {
  const [report, setReport] = useState<Report>()
  const [loading, setLoading] = useState(false)
  const [message, setMessage] = useState('')
  async function run() {
    setLoading(true)
    setMessage('')
    setReport(undefined)
    try {
      const response = await fetch('/demo/integrations', {
        cache: 'no-store',
        credentials: 'omit',
        signal: AbortSignal.timeout(20000),
      })
      if (response.status === 429) throw new Error('The simulator is busy. Try again in a moment.')
      if (!response.ok) throw new Error('The integration simulator is unavailable.')
      const data = await response.json()
      if (!data.webhook || !Array.isArray(data.partner_http)) throw new Error('Incomplete response.')
      setReport(data)
    } catch (e) {
      setMessage(e instanceof Error ? e.message : 'Unable to run the simulation.')
    } finally {
      setLoading(false)
    }
  }
  const steps = report && [
    [
      'Webhook signatures',
      'Tampered ' +
        report.webhook.tampered +
        ' · Accepted ' +
        report.webhook.accepted +
        ' · Duplicate ' +
        report.webhook.duplicate,
    ],
    ['Token refresh', report.token_grants + ' access tokens issued'],
    ['Partner API', report.partner_http.join(' → ')],
    ['Rate limiting', report.retry_after_respected ? 'Retry interval respected' : 'Retry interval missed'],
    [
      'Dead-letter recovery',
      report.before_redrive +
        ' → ' +
        report.after_redrive +
        ' · ' +
        report.delivered_events +
        ' event delivered',
    ],
  ]
  return (
    <section className="page">
      <h1>Integrations</h1>
      <h2>Calendar partner</h2>
      <p>
        Test one signed event against a simulated partner. This isolated run uses synthetic data and leaves
        your calendar untouched.
      </p>
      <button className="primary" onClick={run} disabled={loading}>
        {loading ? 'Running checks…' : 'Run integration test'}
      </button>
      {message && <p role="alert">{message}</p>}
      <div aria-live="polite">
        {steps && (
          <>
            <h3>{report?.verified ? 'All checks passed' : 'Check failed'}</h3>
            {steps.map(([title, body]) => (
              <div key={title} className="activity-row">
                {report?.verified ? <Check size={18} /> : <CircleDashed size={18} />}
                <div>
                  <strong>{title}</strong>
                  <p>{body}</p>
                </div>
              </div>
            ))}
          </>
        )}
      </div>
    </section>
  )
}
