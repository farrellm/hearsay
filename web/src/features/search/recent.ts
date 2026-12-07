// Recent searches (docs/ui.md §4.3): the queries whose results you opened, newest first, kept
// on this device.

const KEY = 'hearsay.recent-searches'
const KEEP = 8

export function loadRecent(): string[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(KEY) ?? '[]')
    return Array.isArray(stored) ? stored.filter((q) => typeof q === 'string').slice(0, KEEP) : []
  } catch {
    return []
  }
}

/** Put `query` first, and return the new list. */
export function addRecent(query: string): string[] {
  const list = [query, ...loadRecent().filter((q) => q !== query)].slice(0, KEEP)
  try {
    localStorage.setItem(KEY, JSON.stringify(list))
  } catch {
    // Private browsing or a full quota: recent searches are a convenience.
  }
  return list
}
