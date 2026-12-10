import { useEffect, useRef, useState } from 'react'

const MAX_POINTS = 20
const STORE_KEY = 'portal:trend-history'

function loadStore() {
  try { return JSON.parse(localStorage.getItem(STORE_KEY) || '{}') } catch { return {} }
}

function saveStore(store) {
  try { localStorage.setItem(STORE_KEY, JSON.stringify(store)) } catch { /* storage full/unavailable -- sparkline just won't persist */ }
}

/**
 * Tracks a real, live-observed value over time for a small sparkline --
 * every distinct value seen for `key` is appended (capped at MAX_POINTS)
 * and persisted to localStorage, so the trend is genuine session history,
 * never synthetic/random data. Starts as a single flat point on first load
 * and fills in as the dashboard keeps polling.
 */
export function useHistory(key, value) {
  const [series, setSeries] = useState(() => loadStore()[key] || [])
  const lastValue = useRef(null)

  useEffect(() => {
    if (value == null || key == null) return
    if (lastValue.current === value) return
    lastValue.current = value

    const store = loadStore()
    const next = [...(store[key] || []), value].slice(-MAX_POINTS)
    store[key] = next
    saveStore(store)
    setSeries(next)
  }, [key, value])

  return series
}
