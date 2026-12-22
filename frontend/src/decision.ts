// Match the proposal vocabulary in app/agent/turn.py. Pass the original words
// to the server so only a cancellation can accept “yes, cancel it”.
export function decision(text: string) {
  const reply = text.trim().toLowerCase().replace(/[.!]$/, '')
  if (['yes', 'confirm', 'yes please'].includes(reply)) return 'approve'
  if (['yes cancel it', 'yes, cancel it'].includes(reply)) return 'cancel'
  if (['no', 'decline', 'no thanks', 'stop', 'never mind', 'nevermind'].includes(reply)) return 'decline'
}
