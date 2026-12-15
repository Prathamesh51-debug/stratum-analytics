const generationPrefix = 'eda-session-generation:'
const memory = new Map<string, string>()
const eventName = 'eda-session-invalidated'
const channelName = 'eda-session-lifecycle'
export function sessionGeneration(userId: string): string {
  try { return localStorage.getItem(generationPrefix + userId) ?? memory.get(userId) ?? '' } catch { return memory.get(userId) ?? '' }
}
export function invalidateSession(userId?: string) {
  if (!userId) return
  const generation = crypto.randomUUID()
  memory.set(userId, generation)
  try { localStorage.setItem(generationPrefix + userId, generation) } catch {}
  window.dispatchEvent(new CustomEvent(eventName, { detail: { userId, generation } }))
  try { const channel = new BroadcastChannel(channelName); channel.postMessage({ userId, generation }); channel.close() } catch {}
}
export function listenForSessionChanges(onInvalidate: (userId: string) => void) {
  function receive(value: unknown) {
    if (!value || typeof value !== 'object') return
    const { userId, generation } = value as { userId?: unknown; generation?: unknown }
    if (typeof userId !== 'string' || typeof generation !== 'string') return
    memory.set(userId, generation); onInvalidate(userId)
  }
  const local = (event: Event) => receive((event as CustomEvent).detail)
  const storage = (event: StorageEvent) => { if (event.key?.startsWith(generationPrefix) && event.newValue) receive({ userId: event.key.slice(generationPrefix.length), generation: event.newValue }) }
  let channel: BroadcastChannel | undefined
  try { channel = new BroadcastChannel(channelName); channel.onmessage = event => receive(event.data) } catch {}
  window.addEventListener(eventName, local); window.addEventListener('storage', storage)
  return () => { window.removeEventListener(eventName, local); window.removeEventListener('storage', storage); channel?.close() }
}
