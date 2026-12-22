export type User = { id: string; name: string; timezone: string }
export type GuestRole = 'required' | 'optional'
export type Member = Pick<User, 'id' | 'name'> & { role: 'organizer' | GuestRole }
export type Slot = { start_at: string; end_at: string; timezone: string }
export type Booking = Slot & { title: string; member_ids: string[] }
export type Meeting = Slot & {
  id: string
  title: string
  members: Member[]
  organizer_id: string
  status: 'scheduled' | 'cancelled'
  version: number
}
export type HistoryEntry = {
  tool: string
  created_at: string
  version: number
  actor_id: string
  changes: Record<string, unknown>
}
export type HistoryPage = { events: HistoryEntry[]; next_before_version: number | null }
export type Step = {
  turn_id: string
  step: number
  event: {
    recovered?: boolean
    tool?: string | null
    summary?: string
    status?: string
    result?: { id?: string }
  }
  created_at: string
}
export type Reply = {
  turn_id: string
  reply: string
  status: 'completed' | 'unknown'
  proposal_id?: string | null
  demoStart?: string
}
export interface Service {
  mode: 'demo' | 'live'
  readonly storageWarning?: string
  me: User
  users: User[]
  get(id: string, signal?: AbortSignal): Promise<Meeting>
  list(from: Date, to: Date, signal?: AbortSignal): Promise<Meeting[]>
  available(slot: Slot, memberIds: string[]): Promise<boolean>
  book(data: Booking): Promise<Meeting>
  reschedule(item: Meeting, slot: Slot): Promise<Meeting>
  cancel(item: Meeting): Promise<Meeting>
  changeMember(
    item: Meeting,
    action: 'add' | 'update' | 'remove',
    userId: string,
    role?: GuestRole,
  ): Promise<Meeting>
  history(item: Meeting, beforeVersion?: number): Promise<HistoryPage>
  start(): Promise<string>
  send(id: string, message: string, proposalId?: string, turnKey?: string): Promise<Reply>
  runs(id: string): Promise<Step[]>
}
export type MeetingTarget = { item: Meeting } | { date: Date }
export type DialogProps = {
  service: Service
  target: MeetingTarget
  onClose: () => void
  onChange: (item: Meeting) => void
}
