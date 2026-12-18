const KEY = 'airport-intelligence.session'

// Storage can be blocked by browser settings; the page then works without restoring on reload.
export function loadSessionId(): string | null {
  try {
    return localStorage.getItem(KEY)
  } catch {
    return null
  }
}

export function saveSessionId(id: string | null) {
  try {
    if (id) localStorage.setItem(KEY, id)
    else localStorage.removeItem(KEY)
  } catch {
    // Nothing to do.
  }
}
