import { useEffect, useRef, useState } from 'react'
import {
  ArrowUp,
  ArrowUpRight,
  CalendarClock,
  CalendarDays,
  Check,
  ChevronDown,
  Clock3,
  Plus,
  Sparkles,
  X,
} from 'lucide-react'
import { decision } from './decision'
import type { Meeting, Reply, Service, Step } from './types'

// A ribbon of closed curves, with no raster image or third-party assets.
function Ribbon() {
  return (
    <svg className="ribbon" aria-hidden="true" viewBox="-95 -90 190 180" fill="none">
      {Array.from({ length: 56 }, (_, i) => {
        const theta = (i * Math.PI) / 56
        const offset = 22 * Math.sin(2 * theta)
        const r = 51 + 13 * Math.cos(4 * theta)
        return (
          <ellipse
            key={i}
            cx={offset}
            cy={8 * Math.cos(2 * theta)}
            rx={r}
            ry={27 + 8 * Math.sin(2 * theta)}
            transform={'rotate(' + ((i * 180) / 56 - 30) + ')'}
            stroke="currentColor"
            strokeWidth="0.92"
          />
        )
      })}
    </svg>
  )
}

function suggestions({ users, me }: Service) {
  const guests = users.filter((user) => user.id !== me.id && user.name !== me.name)
  const guest = (preferred: string) =>
    guests.find((user) => user.name === preferred)?.name ??
    guests.find((user) => /^\p{L}+$/u.test(user.name))?.name
  const check = guest('Rahul')
  const invite = guest('Priya')
  return [
    { icon: CalendarDays, label: 'Show today’s schedule', prompt: 'List my meetings today.' },
    {
      icon: Clock3,
      label: 'Check availability',
      prompt: `${check ? 'Is ' + check : 'Am I'} free tomorrow at 3 PM?`,
    },
    {
      icon: CalendarClock,
      label: 'Book a meeting',
      prompt: `Book a meeting${invite ? ' with ' + invite : ''} tomorrow at 10 AM for 30 minutes.`,
    },
  ]
}

type Exchange = {
  key: string
  question: string
  proposal?: string
  response?: Reply
  steps?: Step[]
  error?: string
}
type Props = {
  service: Service
  open: boolean
  modalOpen: boolean
  close: () => void
  onAnswer: (startAt?: string) => void
  showMeeting: (item: Meeting) => void
  record: (steps: Step[]) => void
}

// Open only a verified ID from a committed step. Always read the current
// version, since the original message might describe an older appointment.
function MeetingLink({
  service,
  showMeeting,
  steps,
}: Pick<Props, 'service' | 'showMeeting'> & { steps: Step[] }) {
  const id = steps.find((s) => s.event.status === 'committed')?.event.result?.id
  const lookup = useRef<AbortController | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => () => lookup.current?.abort(), [])
  if (!id) return null
  async function view(id: string) {
    const controller = new AbortController()
    lookup.current = controller
    setError('')
    setLoading(true)
    try {
      const item = await service.get(id, controller.signal)
      if (!controller.signal.aborted) showMeeting(item)
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : 'Could not open the meeting.')
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }
  return (
    <div className="decision">
      <button disabled={loading} onClick={() => void view(id)}>
        <CalendarDays size={15} />
        {loading ? 'Opening…' : 'View meeting'}
      </button>
      {error && <small role="alert">{error}</small>}
    </div>
  )
}

export function Assistant({ service, open, modalOpen, close, onAnswer, showMeeting, record }: Props) {
  const [id, setId] = useState('')
  const [thread, setThread] = useState<Exchange[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const bottom = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const latest = thread.at(-1)
  const pending = latest?.response?.proposal_id || undefined

  useEffect(() => {
    if (open && bottom.current) bottom.current.scrollTop = bottom.current.scrollHeight
  }, [thread, open, busy])

  function reset() {
    setId('')
    setThread([])
    setText('')
    input.current?.focus()
  }

  function update(key: string, patch: Partial<Exchange>) {
    setThread((rows) => rows.map((row) => (row.key === key ? { ...row, ...patch } : row)))
  }
  async function loadSteps(cid: string, key: string, turn: string) {
    try {
      const steps = (await service.runs(cid)).filter((s) => s.turn_id === turn)
      if (!steps.length) return
      update(key, { steps })
      record(steps)
      return steps
    } catch {
      /* A trace outage must not block a new turn or make a successful write retryable. */
    }
  }

  async function send(message: string, proposal?: string, retryKey?: string) {
    const question = message.trim()
    if (busy || !question) return
    if (retryKey && (!latest?.error || latest.key !== retryKey)) return
    const entry = { question, proposal, key: retryKey ?? crypto.randomUUID() }
    setBusy(true)
    setThread((rows) => [...(retryKey ? rows.slice(0, -1) : rows), entry])
    if (!retryKey) setText('')
    let cid = id
    let response: Reply
    try {
      cid ||= await service.start()
      setId(cid)
      response = await service.send(cid, question, proposal, entry.key)
    } catch (e) {
      update(entry.key, { error: e instanceof Error ? e.message : 'Could not reach the assistant.' })
      return
    } finally {
      setBusy(false)
      if (window.innerWidth >= 800) input.current?.focus()
    }
    update(entry.key, { response })
    const trace = loadSteps(cid, entry.key, response.turn_id)
    if (response.proposal_id) return
    // Do not let a stalled activity log hide a committed change. For
    // ordinary reads a timely trace saves refetching every calendar page.
    if (
      response.demoStart ||
      response.status === 'unknown' ||
      (proposal && decision(question) !== 'decline')
    ) {
      onAnswer(service.mode === 'demo' ? response.demoStart : undefined)
      return
    }
    let refreshed = false
    const refresh = () => {
      if (!refreshed) onAnswer()
      refreshed = true
    }
    const fallback = window.setTimeout(refresh, 1500)
    const steps = await trace
    window.clearTimeout(fallback)
    if (
      !steps?.length ||
      steps.some(
        ({ event }) => ['running', 'committed', 'unknown'].includes(event.status ?? '') || event.recovered,
      )
    )
      refresh()
  }
  function submit() {
    void send(text, decision(text) ? pending : undefined)
  }
  return (
    <aside className="assistant" aria-label="Scheduling assistant" hidden={!open}>
      <div className="assistant-head">
        <Sparkles size={19} strokeWidth={1.8} />
        <strong>Assistant</strong>
        {thread.length > 0 && (
          <button
            className="bare"
            title="New conversation"
            aria-label="New conversation"
            disabled={busy}
            onClick={reset}
          >
            <Plus />
          </button>
        )}
        <button className="bare" title="Close assistant" aria-label="Close assistant" onClick={close}>
          <X />
        </button>
      </div>
      {thread.length === 0 ? (
        <div className="assistant-intro">
          <div className="welcome">
            <Ribbon />
            <h2>How can I help?</h2>
            <p>
              Plan your day, find a time or
              <br /> manage your meetings.
            </p>
          </div>
          <div className="suggestions">
            {suggestions(service).map(({ icon: Icon, label, prompt }) => (
              <button
                key={label}
                onClick={() => {
                  if (service.mode === 'live' && prompt.startsWith('Book')) {
                    setText(prompt)
                    input.current?.focus()
                  } else void send(prompt)
                }}
                title={prompt}
              >
                <Icon size={16} />
                {label}
                <ArrowUpRight size={15} />
              </button>
            ))}
          </div>
        </div>
      ) : (
        <div className="chat-log" ref={bottom} aria-live="polite">
          {thread.map(({ key, question, response, error, steps, proposal }, index) => (
            <div className="exchange" key={key}>
              <div className="question">{question}</div>
              {error ? (
                <div role="alert">
                  {error}{' '}
                  {index === thread.length - 1 && (
                    <button
                      className="under"
                      onClick={() => void send(question, proposal, key)}
                      disabled={busy}
                    >
                      Retry
                    </button>
                  )}
                </div>
              ) : response ? (
                <div className="answer">
                  <Sparkles size={16} />
                  <p>
                    {response.proposal_id
                      ? response.reply.replace(
                          'Reply yes or no within 5 minutes and include the returned proposal_id.',
                          'Confirm or decline within 5 minutes.',
                        )
                      : response.reply}
                  </p>
                  {response.status === 'unknown' && (
                    <small>Check your calendar before sending another request.</small>
                  )}
                  {response.proposal_id && index === thread.length - 1 && (
                    <div className="decision">
                      <button disabled={busy} onClick={() => void send('Yes', response.proposal_id!)}>
                        <Check size={15} />
                        Confirm
                      </button>
                      <button disabled={busy} onClick={() => void send('No', response.proposal_id!)}>
                        Decline
                      </button>
                    </div>
                  )}
                  {open && !modalOpen && steps && (
                    <MeetingLink service={service} showMeeting={showMeeting} steps={steps} />
                  )}
                  {steps && steps.length > 0 && (
                    <details>
                      <summary>
                        {steps.length} {service.mode === 'live' ? 'agent' : 'demo'}{' '}
                        {steps.length === 1 ? 'step' : 'steps'} <ChevronDown size={13} />
                      </summary>
                      {steps.map((s) => (
                        <div className="step" key={s.step}>
                          <strong>{s.event.tool?.replaceAll('_', ' ') || s.event.status}</strong>
                          {s.event.summary}
                        </div>
                      ))}
                    </details>
                  )}
                </div>
              ) : (
                <div className="loading">
                  <span />
                  Working…
                </div>
              )}
            </div>
          ))}
        </div>
      )}
      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        <textarea
          ref={input}
          aria-label="Ask Domesly"
          placeholder="Ask Domesly…"
          rows={2}
          maxLength={4000}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              submit()
            }
          }}
        />
        <div>
          <span>{service.mode === 'live' ? 'Agent connected' : 'Demo mode'}</span>
          <button type="submit" aria-label="Send message" disabled={busy || !text.trim()}>
            <ArrowUp size={18} strokeWidth={2.2} />
          </button>
        </div>
      </form>
    </aside>
  )
}
