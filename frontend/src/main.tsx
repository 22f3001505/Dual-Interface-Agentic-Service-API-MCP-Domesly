import { useEffect, useMemo, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  Activity as Pulse,
  ArrowUpRight,
  CalendarDays,
  ChevronDown,
  CircleHelp,
  Clock3,
  Layers,
  List,
  Menu,
  Moon,
  PanelLeft,
  Plus,
  RefreshCw,
  Sparkles,
  Sun,
  X,
} from 'lucide-react'
import { addDays, addMonths, format, isSameMonth, startOfMonth } from 'date-fns'
import {
  Calendar,
  CalendarFilters,
  CalendarHead,
  category,
  MiniCalendar,
  MobileAgenda,
  type Filters,
} from './Calendar'
import { MeetingDialog } from './MeetingDialog'
import { Assistant } from './Assistant'
import { Account, Activity, Integration, MeetingList, type RecordItem } from './Panels'
import {
  dateKey,
  monday,
  nextSlot,
  people,
  sampleWeek,
  viewDays,
  visibleView,
  zone,
  type View,
} from './dates'
import { demo, storageKey } from './sandbox'
import type { Meeting, MeetingTarget, Service, Step } from './types'
import './style.css'

const tabs = [
  { name: 'Calendar', icon: CalendarDays },
  { name: 'Meetings', icon: List },
  { name: 'Activity', icon: Pulse },
  { name: 'Integrations', icon: Layers },
] as const
type Tab = (typeof tabs)[number]['name']
const narrow = () => window.innerWidth < 820
const initialService = () => demo(sampleWeek(), people)
function storedTheme() {
  try {
    return localStorage.getItem('domesly.theme') === 'dark'
  } catch {
    return false
  }
}
function Brand() {
  return (
    <div className="brand">
      <svg width="34" height="34" viewBox="0 0 36 36" aria-hidden="true" fill="currentColor">
        <path d="M2 3h15a15 15 0 0 1 0 30H2l10-10h5a5 5 0 0 0 0-10h-5Z" />
        <path d="M2 8 12 18 2 28Z" />
      </svg>
      Domesly
    </div>
  )
}

function Shell({
  service,
  changeService,
}: {
  service: Service
  changeService: (service: Service | null) => void
}) {
  const [page, setPage] = useState<Tab>('Calendar')
  const [now, setNow] = useState(() => new Date())
  const [date, setDate] = useState(now)
  const [reveal, setReveal] = useState<Date>()
  const [view, setView] = useState<View>(() => (narrow() ? 'Day' : visibleView(now, 'Work week')))
  const [small, setSmall] = useState(narrow)
  const [left, setLeft] = useState(false)
  const [assistant, setAssistant] = useState(() => !narrow())
  const [profile, setProfile] = useState(false)
  const [dark, setDark] = useState(storedTheme)
  const [target, setTarget] = useState<MeetingTarget | null>(null)
  const [filters, setFilters] = useState<Filters>({ mine: true, invited: true, cancelled: false })
  const [entries, setEntries] = useState<Meeting[]>([])
  const [counter, setCounter] = useState(0)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [notice, setNotice] = useState('')
  const [steps, setSteps] = useState<Step[]>([])
  const [actions, setActions] = useState<RecordItem[]>([])
  const drawer = left ? 'sidebar' : small && assistant ? 'assistant' : undefined
  useEffect(() => {
    if (!drawer) return
    const trigger = drawer === 'assistant' ? '.open-chat' : '.side-toggle'
    const close = document.querySelector<HTMLButtonElement>(
      drawer === 'assistant' ? '.assistant-head .bare:last-child' : '.drawer-header .bare',
    )
    close?.focus()
    return () => document.querySelector<HTMLButtonElement>(trigger)?.focus()
  }, [drawer])
  const lastDate = useRef(dateKey(now))
  const days = viewDays(date, view)
  const monthKey = format(date, 'yyyy-MM')
  const base = startOfMonth(date).getTime()
  const refresh = () => setCounter((v) => v + 1)
  const closeDrawer = () => {
    setLeft(false)
    if (small) setAssistant(false)
  }
  const move = (d: Date) => {
    setReveal(undefined)
    setDate(d)
    setView((v) => visibleView(d, v))
  }
  const select = (d: Date) => {
    move(d)
    setView('Day')
    setPage('Calendar')
    closeDrawer()
  }
  const navigate = (p: Tab) => {
    setPage(p)
    closeDrawer()
  }
  const open = (t: MeetingTarget) => {
    closeDrawer()
    setTarget(t)
  }
  const newMeeting = () => open({ date: nextSlot(date < new Date() ? new Date() : date, entries) })
  useEffect(() => {
    const onResize = () => {
      const next = narrow()
      if (window.innerWidth >= 1180) setLeft(false)
      if (next !== small) {
        setSmall(next)
        setAssistant(!next)
        setLeft(false)
        if (next) setView('Day')
      }
    }
    const timer = setInterval(() => {
      const n = new Date()
      if (lastDate.current !== dateKey(n)) {
        const yesterday = lastDate.current
        setDate((d) => (dateKey(d) === yesterday ? n : d))
        lastDate.current = dateKey(n)
        refresh()
      }
      setNow(n)
    }, 30000)
    window.addEventListener('resize', onResize)
    onResize()
    return () => {
      clearInterval(timer)
      window.removeEventListener('resize', onResize)
    }
  }, [small])
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
    try {
      localStorage.setItem('domesly.theme', dark ? 'dark' : 'light')
    } catch {
      /* session only */
    }
  }, [dark])
  useEffect(() => {
    document.title = page + ' · Domesly'
  }, [page])
  useEffect(() => {
    if (service.mode !== 'demo') return
    const onStorage = (event: StorageEvent) => {
      if (event.key === storageKey || event.key === null) setCounter((v) => v + 1)
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [service])
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setLoading(true)
    setError('')
    const start = new Date(base)
    service
      .list(monday(start), addDays(addMonths(start, 1), 7), signal)
      .then((items) => {
        if (!signal.aborted) setEntries(items.sort((a, b) => Date.parse(a.start_at) - Date.parse(b.start_at)))
      })
      .catch((e) => {
        if (!signal.aborted) {
          setEntries([])
          setError(e.message || 'Could not load appointments.')
        }
      })
      .finally(() => {
        if (!signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [base, service, counter])
  useEffect(() => {
    if (!notice) return
    const t = setTimeout(() => setNotice(''), 3000)
    return () => clearTimeout(t)
  }, [notice])
  useEffect(() => {
    const keyboard = (e: KeyboardEvent) => {
      if (document.querySelector('dialog[open]') || e.metaKey || e.ctrlKey || e.altKey) return
      if (e.key === 'Escape') {
        closeDrawer()
        return
      }
      if (drawer) return
      if (e.target instanceof Element && e.target.closest('input,textarea,select,[contenteditable]')) return
      if (e.key.toLowerCase() === 'c') {
        e.preventDefault()
        newMeeting()
      }
      if (e.key.toLowerCase() === 't') {
        move(new Date())
        navigate('Calendar')
      }
    }
    window.addEventListener('keydown', keyboard)
    return () => window.removeEventListener('keydown', keyboard)
  })
  const items = useMemo(
    () => entries.filter((m) => filters[category(m, service.me.id)]),
    [filters, entries, service],
  )
  function changed(item: Meeting) {
    const prior = entries.find((m) => m.id === item.id)
    const cancelled = item.status === 'cancelled'
    const message = cancelled
      ? 'Meeting cancelled'
      : item.version === 1
        ? 'Meeting created'
        : prior?.start_at !== item.start_at
          ? 'Meeting rescheduled'
          : 'Meeting updated'
    setActions((a) => [
      {
        subject: item.title,
        description: message + ' · Version ' + item.version,
        meetingId: item.id,
        stamp: Date.now(),
      },
      ...a,
    ])
    setNotice(message)
    if (!cancelled) {
      move(new Date(item.start_at))
      setReveal(new Date(item.start_at))
      setFilters((f) => ({ ...f, mine: true }))
    }
    refresh()
  }
  const nav = tabs.map(({ name, icon: Icon }) => (
    <button
      key={name}
      className="nav-item"
      aria-current={name === page ? 'page' : undefined}
      onClick={() => navigate(name)}
    >
      <Icon />
      {name}
    </button>
  ))
  const calProps = {
    date,
    days,
    move,
    view,
    select,
    items,
    me: service.me.id,
    open,
    now,
    reveal,
    changeView: (v: View) => {
      setReveal(undefined)
      if (v === 'Work week' && [0, 6].includes(date.getDay())) setDate(monday(date))
      setView(v)
    },
  }
  const quickCreate = (
    <button className="quick-create" aria-label="New meeting" title="New meeting" onClick={newMeeting}>
      <Plus size={21} />
    </button>
  )
  const zoneText = zone === 'Asia/Calcutta' ? 'Kolkata' : zone.replaceAll('_', ' ').split('/').at(-1)
  return (
    <div className="shell">
      <header className="top" inert={!!drawer}>
        <button className="bare side-toggle" aria-label="Open sidebar" onClick={() => setLeft(true)}>
          {small ? <Menu /> : <PanelLeft />}
        </button>
        <Brand />
        <nav className="desktop-nav" aria-label="Workspace">
          {nav}
        </nav>
        <div className="utilities">
          {!small && quickCreate}
          <button
            className="bare sync"
            title="Refresh meetings"
            aria-label="Refresh meetings"
            onClick={refresh}
          >
            <RefreshCw className={loading ? 'rotating' : ''} />
          </button>
          <button
            className="bare"
            aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'}
            title={dark ? 'Light mode' : 'Dark mode'}
            onClick={() => setDark(!dark)}
          >
            {dark ? <Sun /> : <Moon />}
          </button>
          {!assistant && (
            <button
              className="bare open-chat"
              aria-label="Open assistant"
              title="Assistant"
              onClick={() => setAssistant(true)}
            >
              <Sparkles />
            </button>
          )}
          <div className="rule" />
          <button className="user" aria-label="Account and connections" onClick={() => setProfile(true)}>
            <span className="avatar">{service.me.name[0]}</span>
            <span className="user-info">
              <b>{service.me.name}</b>
              <small>{service.mode === 'live' ? 'Live account' : 'Demo workspace'}</small>
            </span>
            <span className="compact-mode" data-live={service.mode === 'live'}>
              {service.mode === 'live' ? 'Live' : 'Demo'}
            </span>
            <ChevronDown size={15} />
          </button>
        </div>
      </header>
      <div className="body">
        {(left || (small && assistant)) && (
          <button tabIndex={-1} aria-label="Close panel" className="dimmer" onClick={closeDrawer} />
        )}
        <aside className={'side ' + (left ? 'visible' : '')} aria-label="Calendar sidebar">
          <div className="drawer-header">
            <Brand />
            <button aria-label="Close sidebar" className="bare" onClick={closeDrawer}>
              <X />
            </button>
          </div>
          <button className="primary create" onClick={newMeeting}>
            <Plus strokeWidth={2} />
            New meeting<kbd>C</kbd>
          </button>
          <MiniCalendar
            key={monthKey + '-' + date.getDate()}
            date={date}
            select={(d) => {
              move(d)
              navigate('Calendar')
            }}
            items={items}
          />
          <CalendarFilters filters={filters} change={setFilters} />
          <div className="side-foot">
            <a href="/docs" target="_blank" rel="noopener noreferrer">
              <CircleHelp />
              API docs
              <ArrowUpRight size={15} />
            </a>
            <div title={zone}>
              <Clock3 />
              {zoneText} · {format(now, 'h:mm a')}
            </div>
          </div>
        </aside>
        <main inert={!!drawer}>
          {service.storageWarning && (
            <div className="connection-error" role="status">
              {service.storageWarning}
            </div>
          )}
          {error && (
            <div role="alert" className="connection-error">
              {error}
              <button className="under" onClick={refresh}>
                Retry
              </button>
            </div>
          )}
          {page === 'Calendar' && (
            <>
              <CalendarHead {...calProps} />
              {small && view === 'Day' && (
                <div className="mobile-week">
                  {viewDays(date, 'Week').map((d) => (
                    <button
                      key={dateKey(d)}
                      onClick={() => select(d)}
                      aria-pressed={dateKey(d) === dateKey(date)}
                    >
                      {format(d, 'EEEEE')}
                      <span>{d.getDate()}</span>
                    </button>
                  ))}
                </div>
              )}
              {small && (view === 'Work week' || view === 'Week') ? (
                <MobileAgenda {...calProps} />
              ) : (
                <Calendar {...calProps} />
              )}
            </>
          )}
          {page === 'Meetings' && (
            <MeetingList
              items={entries.filter((m) => isSameMonth(m.start_at, date))}
              open={(item) => open({ item })}
              date={date}
              changeMonth={(i) => move(addMonths(date, i))}
            />
          )}
          {page === 'Activity' && <Activity steps={steps} actions={actions} mode={service.mode} />}
          {page === 'Integrations' && <Integration />}
        </main>
        <Assistant
          service={service}
          open={assistant && !left}
          modalOpen={!!target || profile}
          close={() => setAssistant(false)}
          onAnswer={(startAt) => {
            if (startAt && page === 'Calendar') {
              const start = new Date(startAt)
              move(start)
              setReveal(start)
              setFilters((prev) => ({ ...prev, mine: true }))
            }
            refresh()
          }}
          showMeeting={(item) => {
            const start = new Date(item.start_at)
            select(start)
            setReveal(start)
            setFilters((prev) => ({ ...prev, [category(item, service.me.id)]: true }))
            open({ item })
          }}
          record={(rows) => setSteps((prev) => [...prev, ...rows].slice(-500))}
        />
      </div>
      <nav inert={!!drawer} className="mobile-nav" aria-label="Workspace">
        {nav.slice(0, 2)}
        {small && quickCreate}
        {nav.slice(2)}
      </nav>
      {target && (
        <MeetingDialog
          key={'item' in target ? target.item.id : target.date.getTime()}
          service={service}
          target={target}
          onChange={changed}
          onClose={() => setTarget(null)}
        />
      )}
      {profile && (
        <Account
          service={service}
          close={() => setProfile(false)}
          useService={changeService}
          reset={() => {
            try {
              localStorage.removeItem(storageKey)
            } catch {
              /* memory only */
            }
            changeService(null)
          }}
        />
      )}
      {notice && !target && (
        <div className="toast" role="status">
          {notice}
        </div>
      )}
    </div>
  )
}

function App() {
  const [service, setService] = useState(initialService)
  const [session, setSession] = useState(0)
  return (
    <Shell
      service={service}
      key={session}
      changeService={(value) => {
        setService(value ?? initialService())
        setSession((s) => s + 1)
      }}
    />
  )
}

createRoot(document.getElementById('root')!).render(<App />)
