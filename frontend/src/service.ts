import type { HistoryEntry, Meeting, Reply, Service, Slot, Step, User } from './types'

const calendar = '/api/v1'
const conversations = '/agent/api/v1/conversations'
const timezone = () => Intl.DateTimeFormat().resolvedOptions().timeZone
const route = (item: Meeting) => `${calendar}/appointments/${encodeURIComponent(item.id)}`
const windowBody = ({ start_at, end_at, timezone }: Slot) => ({ start_at, end_at, timezone })

class RequestError extends Error {
  readonly uncertain: boolean
  constructor(message: string, uncertain = false) {
    super(message)
    this.uncertain = uncertain
  }
}

type Options = { method?: string; body?: unknown; key?: string; signal?: AbortSignal }

function validUser(user: User) {
  return typeof user?.id === 'string' && !!user.id && typeof user.name === 'string' && !!user.name.trim()
}

/** A live session keeps its bearer token and unconfirmed operation IDs in memory only. */
export async function connect(input: string, signal?: AbortSignal): Promise<Service> {
  const token = input.trim().replace(/^Bearer\s+/i, '')
  if (!token || /\s/.test(token)) throw new Error('Enter your access token.')

  async function request<T>(path: string, options: Options = {}): Promise<T> {
    const { method = 'GET', body, key, signal } = options
    const headers: Record<string, string> = { Authorization: `Bearer ${token}` }
    if (key) headers['Idempotency-Key'] = key
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    try {
      const timeout = AbortSignal.timeout(75_000)
      const response = await fetch(path, {
        method,
        headers,
        body: JSON.stringify(body),
        credentials: 'omit',
        cache: 'no-store',
        redirect: 'error',
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      })
      if (!response.ok) {
        const detail = (await response.json().catch(() => null))?.error
        const reason =
          response.status === 401
            ? 'Invalid or expired token. Connect with a fresh token.'
            : response.status === 429
              ? 'Too many requests. Please wait a minute and try again.'
              : detail?.message || `Request failed (HTTP ${response.status}).`
        throw new RequestError(reason, response.status >= 500 || detail?.code === 'busy')
      }
      return await response.json()
    } catch (error) {
      if (error instanceof RequestError) throw error
      throw new RequestError('Could not reach the scheduling service. Check your connection.', true)
    }
  }

  // A failed response can hide a committed write. Reuse its key on the same retry.
  const pending = new Map<string, string>()
  async function write<T>(path: string, method: string, body?: unknown): Promise<T> {
    const fingerprint = JSON.stringify([method, path, body])
    const key = pending.get(fingerprint) ?? crypto.randomUUID()
    pending.set(fingerprint, key)
    try {
      const result = await request<T>(path, { method, body, key })
      pending.delete(fingerprint)
      return result
    } catch (error) {
      if (error instanceof RequestError && error.uncertain) {
        const saved = await request<{ result: T }>(`${calendar}/operations/${key}`).catch(() => null)
        if (saved) {
          pending.delete(fingerprint)
          return saved.result
        }
        throw new Error(
          `Could not confirm the result. Check your calendar or retry the same request. Reference: ${key}`,
        )
      }
      pending.delete(fingerprint)
      throw error
    }
  }

  const workspace = await request<{ me: User; users: User[] }>(`${calendar}/workspace`, { signal })
  if (!validUser(workspace?.me) || !Array.isArray(workspace.users) || !workspace.users.every(validUser)) {
    throw new Error('Could not load the live account. Check the service and reconnect.')
  }
  const { me, users } = workspace
  return {
    mode: 'live',
    users,
    me,

    get(id, signal) {
      return request<Meeting>(`${calendar}/appointments/${encodeURIComponent(id)}`, { signal })
    },
    async list(from, to, signal) {
      const params = new URLSearchParams({
        start_at: from.toISOString(),
        end_at: to.toISOString(),
        limit: '100',
      })
      const all: Meeting[] = []
      const seen = new Set<string>()
      while (true) {
        const page = await request<{ appointments: Meeting[]; next_cursor: string | null }>(
          `${calendar}/appointments?${params}`,
          { signal },
        )
        all.push(...page.appointments)
        if (!page.next_cursor) return all
        if (seen.has(page.next_cursor)) {
          throw new Error('The calendar returned a repeated page. Please refresh.')
        }
        seen.add(page.next_cursor)
        params.set('cursor', page.next_cursor)
      }
    },
    async available(slot, memberIds) {
      const data = await request<{ available: boolean }>(`${calendar}/availability/check`, {
        method: 'POST',
        body: { ...windowBody(slot), member_ids: memberIds },
      })
      return data.available
    },
    book(data) {
      return write<Meeting>(`${calendar}/appointments`, 'POST', {
        ...windowBody(data),
        title: data.title,
        member_ids: data.member_ids,
      })
    },
    reschedule(item, slot) {
      return write<Meeting>(
        `${route(item)}/reschedule?expected_version=${item.version}`,
        'PATCH',
        windowBody(slot),
      )
    },
    cancel(item) {
      return write<Meeting>(`${route(item)}/cancel?expected_version=${item.version}`, 'POST')
    },
    changeMember(item, action, userId, role = 'required') {
      const base = `${route(item)}/members`
      const options = `?expected_version=${item.version}`
      if (action === 'add') return write<Meeting>(base + options, 'POST', { user_id: userId, role })
      const path = `${base}/${encodeURIComponent(userId)}${options}`
      return action === 'update' ? write<Meeting>(path, 'PATCH', { role }) : write<Meeting>(path, 'DELETE')
    },
    async history(item) {
      const entries: HistoryEntry[] = []
      let before: number | undefined
      while (true) {
        const query = before === undefined ? '' : `?before_version=${before}`
        const page = await request<{ events: HistoryEntry[]; next_before_version: number | null }>(
          `${route(item)}/history${query}`,
        )
        entries.push(...page.events)
        const next = page.next_before_version
        if (next === null) return entries
        if (!Number.isSafeInteger(next) || next <= 0 || (before !== undefined && next >= before)) {
          throw new Error('Meeting history returned an invalid page. Please retry.')
        }
        before = next
      }
    },
    async start() {
      const conversation = await request<{ id: string }>(conversations, {
        method: 'POST',
        body: { timezone: timezone() },
      })
      return conversation.id
    },
    async send(id, message, proposalId, turnKey = crypto.randomUUID()) {
      // Identical text can refer to a different meeting after a new turn.
      try {
        return await request<Reply>(`${conversations}/${encodeURIComponent(id)}/messages`, {
          method: 'POST',
          body: { message, proposal_id: proposalId },
          key: turnKey,
        })
      } catch (error) {
        if (error instanceof RequestError && error.uncertain) {
          throw new Error(
            `Could not confirm the result. Check your calendar before retrying. Reference: ${turnKey}`,
          )
        }
        throw error
      }
    },
    runs(id) {
      return request<Step[]>(`${conversations}/${encodeURIComponent(id)}/runs`)
    },
  }
}
