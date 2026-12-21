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
import type { Reply, Service, Step } from './types'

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

const suggestions = [
  { icon: CalendarDays, label: 'Show today’s schedule', prompt: 'List my meetings today.' },
  { icon: Clock3, label: 'Check availability', prompt: 'Is Rahul free tomorrow at 3 PM?' },
  {
    icon: CalendarClock,
    label: 'Book a meeting',
    prompt: 'Book a meeting with Priya tomorrow at 10 AM for 30 minutes.',
  },
]

type Exchange = { question: string; response?: Reply; steps?: Step[]; error?: string; proposal?: string }
type Props = {
  service: Service
  open: boolean
  close: () => void
  onAnswer: (prompt: string) => void
  record: (steps: Step[]) => void
}

export function Assistant({ service, open, close, onAnswer, record }: Props) {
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

  async function send(message: string, proposal?: string) {
    const question = message.trim()
    if (busy || !question) return
    const entry = { question, proposal }
    setBusy(true)
    setThread([...thread, entry])
    setText('')
    try {
      const cid = id || (await service.start())
      setId(cid)
      const response = await service.send(cid, question, proposal)
      setThread([...thread, { ...entry, response }])
      onAnswer(question)
      try {
        const steps = (await service.runs(cid)).filter((s) => s.turn_id === response.turn_id)
        setThread([...thread, { ...entry, response, steps }])
        record(steps)
      } catch {
        /* A trace outage must not turn a completed write into a retry. */
      }
    } catch (e) {
      setThread([
        ...thread,
        { ...entry, error: e instanceof Error ? e.message : 'Could not reach the assistant.' },
      ])
    } finally {
      setBusy(false)
      if (window.innerWidth >= 800) input.current?.focus()
    }
  }
  function submit() {
    const decision = /^(yes|no|confirm|decline)[.!]?$/i.test(text.trim())
    void send(text, decision ? pending : undefined)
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
            {suggestions.map(({ icon: Icon, label, prompt }) => (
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
          {thread.map(({ question, response, error, steps, proposal }, index) => (
            <div className="exchange" key={index}>
              <div className="question">{question}</div>
              {error ? (
                <div role="alert">
                  {error}{' '}
                  <button className="under" onClick={() => void send(question, proposal)} disabled={busy}>
                    Retry
                  </button>
                </div>
              ) : response ? (
                <div className="answer">
                  <Sparkles size={16} />
                  <p>{response.reply}</p>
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
                  {steps && steps.length > 0 && (
                    <details>
                      <summary>
                        {steps.length} {service.mode === 'live' ? 'agent' : 'demo'} steps{' '}
                        <ChevronDown size={13} />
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
