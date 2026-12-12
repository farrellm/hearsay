import './transcript.css'

import { useQuery } from '@tanstack/react-query'
import { useWindowVirtualizer } from '@tanstack/react-virtual'
import {
  Fragment,
  type KeyboardEvent,
  memo,
  type MouseEvent,
  type PointerEvent,
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react'

import type { Ad, EpisodeDetail, Speaker, Transcript as TranscriptData } from '@/api/client'
import { queries } from '@/api/queries'
import { type Player, usePlayer } from '@/features/player/context'
import { useAutoDismiss } from '@/hooks/useAutoDismiss'
import { formatClock } from '@/lib/format'

import { FindBar } from './FindBar'
import {
  buildRows,
  findAll,
  fold,
  locate,
  type Match,
  type Now,
  NOWHERE,
  type Piece,
  pieces,
  type Row,
  speakerName,
} from './model'
import { SegmentSheet } from './SegmentSheet'
import { SpeakerSheet } from './SpeakerSheet'

/** Holding this long on a word plays from it; on the gutter, opens the segment's actions. */
const LONG_PRESS_MS = 500
/** A finger that moves this far is scrolling, not pressing. */
const MOVE_SLOP_PX = 10

/**
 * The transcript, read along with playback (docs/ui.md §4.1): the marker on the segment and
 * word being heard, kept a third of the way down while following, and every line a way to
 * play from it. `at` is a deep link's time.
 */
export function Transcript({
  episode,
  version,
  speakers,
  at,
}: {
  episode: EpisodeDetail
  version: number
  speakers: Speaker[]
  at: number | undefined
}) {
  const transcript = useQuery(queries.transcript(episode.id, version))
  if (transcript.isPending)
    return (
      <section className="transcript-state" aria-label="Transcript">
        <p className="loading">Loading</p>
      </section>
    )
  if (transcript.isError)
    return (
      <section className="transcript-state" aria-label="Transcript">
        <p className="alert">Couldn't load the transcript: {transcript.error.message}</p>
        <button type="button" className="btn" onClick={() => void transcript.refetch()}>
          Try again
        </button>
      </section>
    )
  return (
    <TranscriptView episode={episode} transcript={transcript.data} speakers={speakers} at={at} />
  )
}

function TranscriptView({
  episode,
  transcript,
  speakers,
  at,
}: {
  episode: EpisodeDetail
  transcript: TranscriptData
  speakers: Speaker[]
  at: number | undefined
}) {
  const player = usePlayer()
  const current = player.episode?.id === episode.id
  const rows = useMemo(() => buildRows(transcript), [transcript])
  const ads = useMemo(() => adsByRow(rows, episode.ads), [rows, episode.ads])
  const now = useNow(rows, current, player)
  const listRef = useRef<HTMLDivElement>(null)
  const margin = useOffsetTop(listRef)
  // There's no React Compiler in this app to skip it: the virtualizer re-renders this as it
  // scrolls, which is what's wanted.
  // oxlint-disable-next-line react/incompatible-library
  const virtualizer = useWindowVirtualizer({
    count: rows.length,
    estimateSize: (i) => estimateHeight(rows[i]),
    overscan: 8,
    scrollMargin: margin ?? 0,
    // Following aligns the line being heard here. An option, not set at the scroll: the
    // virtualizer reapplies its options each render while it settles a scroll.
    scrollPaddingStart: followLine(),
  })

  // ── Following along ──
  const [following, setFollowing] = useState(true)
  useStopFollowingOnScroll(current, () => setFollowing(false))
  useEffect(() => {
    if (margin === null || !current || !following || now.row < 0) return
    if (holdStill(listRef.current)) return
    const pad = virtualizer.options.scrollPaddingStart
    const item = virtualizer.measurementsCache[now.row]
    // Small moves sweep; a jump (opening the screen, a long seek) doesn't animate a whole page.
    const far = !item || Math.abs(item.start - pad - window.scrollY) > window.innerHeight * 1.5
    virtualizer.scrollToIndex(now.row, {
      align: 'start',
      behavior: far || reducedMotion() ? 'auto' : 'smooth',
    })
  }, [margin, current, following, now.row, virtualizer])

  // A link to a moment of an episode that isn't playing: that line, centered.
  const linked = at !== undefined && !current ? locate(rows, at).row : -1
  const linkShown = useRef(false)
  useEffect(() => {
    if (margin === null || linked < 0 || linkShown.current) return
    linkShown.current = true
    virtualizer.scrollToIndex(linked, { align: 'center' })
  }, [margin, linked, virtualizer])

  // ── Find in transcript ──
  const [find, setFind] = useState<{ query: string; at: number } | null>(null)
  const finding = find !== null
  const folded = useMemo(() => (finding ? rows.map((r) => fold(r.text)) : []), [rows, finding])
  const query = find?.query ?? ''
  const matches = useMemo(() => findAll(folded, query), [folded, query])
  const matchAt = find?.at ?? 0
  const marks = useMemo(() => marksByRow(matches, matchAt), [matches, matchAt])
  useEffect(() => {
    const m = matches[matchAt]
    if (!m || margin === null) return
    setFollowing(false)
    virtualizer.scrollToIndex(m.row, { align: 'center' })
  }, [matches, matchAt, margin, virtualizer])

  // ── Gestures (docs/ui.md §4.1) ──
  const [sheet, setSheet] = useState<number | null>(null)
  const [renaming, setRenaming] = useState<string | null>(null)
  const [flash, setFlash] = useState<{ row: number; word: number } | null>(null)
  useAutoDismiss(flash, 600, () => setFlash(null))
  const playFrom = useCallback(
    (t: number) => {
      player.load(episode, { at: t, play: true })
      setFollowing(true)
    },
    [player, episode],
  )
  const skipAd = (ad: Ad) =>
    current ? player.seek(ad.end) : player.load(episode, { at: ad.end, play: true })
  const gestures = useGestures(rows, {
    tap: (row) => playFrom(rows[row]?.start ?? 0),
    tapSpeaker: (row) => setRenaming(rows[row]?.speaker ?? null),
    holdWord: (row, word) => {
      const w = rows[row]?.words[word]
      if (!w) return
      playFrom(w.s)
      setFlash({ row, word })
    },
    holdGutter: setSheet,
  })

  const names = useMemo(() => {
    const map = new Map<string, { name: string; guessed: boolean }>()
    for (const label of new Set(rows.map((r) => r.speaker)))
      if (label !== null) map.set(label, speakerName(label, speakers))
    return map
  }, [rows, speakers])
  const sheetRow = sheet === null ? undefined : rows[sheet]

  return (
    <section className="transcript" aria-label="Transcript">
      <div className="transcript-head">
        <h3>Transcript</h3>
        {!finding && (
          <button
            type="button"
            className="btn quiet small"
            onClick={() => setFind({ query: '', at: 0 })}
          >
            Find in transcript
          </button>
        )}
      </div>
      {find && (
        <FindBar
          query={find.query}
          at={find.at}
          count={matches.length}
          onQuery={(q) => setFind({ query: q, at: 0 })}
          onMove={(step) =>
            matches.length > 0 &&
            setFind({ ...find, at: (find.at + step + matches.length) % matches.length })
          }
          onClose={() => setFind(null)}
        />
      )}
      <div
        ref={listRef}
        className="transcript-list"
        lang={transcript.language}
        style={{ height: virtualizer.getTotalSize() }}
        {...gestures}
      >
        {virtualizer.getVirtualItems().map((item) => {
          const row = rows[item.index]
          if (!row) return null
          const speaker = row.speaker === null ? undefined : names.get(row.speaker)
          const isNow = current && item.index === now.row
          const ad = ads.get(item.index)
          return (
            <div
              key={item.key}
              data-index={item.index}
              ref={virtualizer.measureElement}
              className="seg-slot"
              style={{
                transform: `translateY(${item.start - virtualizer.options.scrollMargin}px)`,
              }}
            >
              {ad?.first && <AdBand ad={ad.ad} onSkip={() => skipAd(ad.ad)} />}
              <SegmentRow
                index={item.index}
                row={row}
                inAd={ad !== undefined}
                speaker={speaker}
                isNow={isNow}
                word={isNow ? now.word : -1}
                linked={item.index === linked}
                flash={flash?.row === item.index ? flash.word : -1}
                marks={marks.get(item.index)}
              />
              {item.index === linked && at !== undefined && (
                <button
                  type="button"
                  className="btn primary small play-from"
                  onClick={() => playFrom(at)}
                >
                  Play from {formatClock(at)}
                </button>
              )}
            </div>
          )
        })}
      </div>
      {current && !following && now.row >= 0 && (
        <button type="button" className="back-to-now" onClick={() => setFollowing(true)}>
          Back to now
        </button>
      )}
      {sheet !== null && sheetRow && (
        <SegmentSheet
          episode={episode}
          row={sheetRow}
          speaker={sheetRow.speaker === null ? undefined : names.get(sheetRow.speaker)}
          onRename={() => {
            setSheet(null)
            setRenaming(sheetRow.speaker)
          }}
          onClose={() => setSheet(null)}
        />
      )}
      {renaming !== null && (
        <SpeakerSheet
          episode={episode}
          label={renaming}
          speakers={speakers}
          onClose={() => setRenaming(null)}
        />
      )}
    </section>
  )
}

/** For each row inside an ad, the ad, and whether the row is its first (where its band is). */
function adsByRow(rows: Row[], ads: Ad[]): Map<number, { ad: Ad; first: boolean }> {
  const out = new Map<number, { ad: Ad; first: boolean }>()
  for (const ad of ads) {
    let first = true
    rows.forEach((r, k) => {
      if (r.start < ad.start || r.start >= ad.end || out.has(k)) return
      out.set(k, { ad, first })
      first = false
    })
  }
  return out
}

/** Where an ad starts (docs/ui.md §4.1): a hatched band naming it, with Skip ad. It is never
 * skipped by itself. */
function AdBand({ ad, onSkip }: { ad: Ad; onSkip: () => void }) {
  return (
    <div className="ad-band">
      <span className="stamp">{formatClock(ad.start)}</span>
      <span className="ad-band-body">
        <span className="ad-band-name">{ad.sponsor ? `Ad: ${ad.sponsor}` : 'Ad'}</span>
        <button type="button" className="btn small" onClick={onSkip}>
          Skip ad
        </button>
      </span>
    </div>
  )
}

type Marks = Map<number, { from: number; to: number; current: boolean }[]>

function marksByRow(matches: Match[], at: number): Marks {
  const out: Marks = new Map()
  matches.forEach((m, k) => {
    const list = out.get(m.row) ?? []
    list.push({ from: m.from, to: m.to, current: k === at })
    out.set(m.row, list)
  })
  return out
}

const NO_MARKS: { from: number; to: number; current: boolean }[] = []

const SegmentRow = memo(function SegmentRow({
  index,
  row,
  inAd,
  speaker,
  isNow,
  word,
  linked,
  flash,
  marks = NO_MARKS,
}: {
  index: number
  row: Row
  inAd: boolean
  speaker: { name: string; guessed: boolean } | undefined
  isNow: boolean
  word: number
  linked: boolean
  flash: number
  marks: { from: number; to: number; current: boolean }[] | undefined
}) {
  const clock = formatClock(row.start)
  const label = `${speaker ? `${speaker.name}, ` : ''}${clock}: ${row.text}`
  const className = ['seg', isNow && 'now', linked && 'linked', row.turn && 'turn', inAd && 'ad']
    .filter(Boolean)
    .join(' ')

  // The text, cut into words (which the marker moves over) and the spaces between.
  const runs: { word: number; parts: ReactNode[] }[] = []
  for (const [k, p] of pieces(row, marks).entries()) {
    const last = runs.at(-1)
    if (p.word >= 0 && last?.word === p.word) last.parts.push(piece(row.text, p, k))
    else runs.push({ word: p.word, parts: [piece(row.text, p, k)] })
  }
  const parts = runs.map(({ word: w, parts: inner }, k) => {
    if (w < 0) return <Fragment key={`s${k}`}>{inner}</Fragment>
    const cls = ['w', w === word && 'now', w === flash && 'flash'].filter(Boolean).join(' ')
    return (
      <span key={`w${w}`} className={cls} data-w={w}>
        {inner}
      </span>
    )
  })

  return (
    <div
      role="button"
      tabIndex={0}
      className={className}
      data-row={index}
      aria-label={label}
      aria-current={isNow ? 'true' : undefined}
    >
      <span className="seg-gutter" aria-hidden>
        {row.stamp && <span className="stamp">{clock}</span>}
      </span>
      <div className="seg-body" aria-hidden>
        {row.turn && speaker && (
          <span className={speaker.guessed ? 'speaker guessed' : 'speaker'}>
            {speaker.name}
            {speaker.guessed && '?'}
          </span>
        )}
        <p className="seg-text">{parts}</p>
      </div>
    </div>
  )
})

function piece(text: string, p: Piece, key: number): ReactNode {
  const s = text.slice(p.from, p.to)
  if (!p.match) return s
  return (
    <span key={key} className={p.match === 'current' ? 'find current' : 'find'}>
      {s}
    </span>
  )
}

/** A guess at a row's height before it's measured, so the list's length starts out close. */
function estimateHeight(row: Row | undefined): number {
  if (!row) return 56
  const lines = Math.max(1, Math.ceil(row.text.length / 36))
  return lines * 28 + (row.turn ? 32 : 4)
}

/** Where now is in the transcript, to the word. While playing it's read every frame, since
 * `time` only moves about 4 times a second; paused, `time` is exact. */
function useNow(rows: Row[], current: boolean, player: Player): Now {
  const { playing, time, now: clock } = player
  const paused = useMemo(() => locate(rows, time), [rows, time])
  // Null until the first frame of this stretch of playing.
  const [frame, setFrame] = useState<Now | null>(null)

  useEffect(() => {
    if (!current || !playing) return
    let id = requestAnimationFrame(function tick() {
      const next = locate(rows, clock())
      setFrame((prev) => (prev?.row === next.row && prev.word === next.word ? prev : next))
      id = requestAnimationFrame(tick)
    })
    return () => {
      cancelAnimationFrame(id)
      setFrame(null)
    }
  }, [current, playing, rows, clock])

  if (!current) return NOWHERE
  return playing && frame ? frame : paused
}

/** The element's top in the document, kept up as what's above it changes; null until laid
 * out. The list is virtualized against the window, from here. */
function useOffsetTop(ref: RefObject<HTMLElement | null>): number | null {
  const [top, setTop] = useState<number | null>(null)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => setTop(Math.round(el.getBoundingClientRect().top + window.scrollY))
    measure()
    window.addEventListener('resize', measure)
    const observer =
      typeof ResizeObserver === 'undefined' || !el.parentElement?.parentElement
        ? null
        : new ResizeObserver(measure)
    // The episode screen: anything above the list that opens or loads moves it.
    if (el.parentElement?.parentElement) observer?.observe(el.parentElement.parentElement)
    return () => {
      window.removeEventListener('resize', measure)
      observer?.disconnect()
    }
  }, [ref])
  return top
}

/** Stop following when you scroll the page yourself (a finger, a wheel, the keys), but not
 * for scrolls of ours, or touches on the player's controls or a sheet. */
function useStopFollowingOnScroll(active: boolean, onStop: () => void) {
  const stop = useEffectEvent(onStop)
  useEffect(() => {
    if (!active) return
    const elsewhere = (target: EventTarget | null) =>
      target instanceof Element && target.closest('.dock, [role="dialog"], .find-bar') !== null
    let startY: number | null = null
    const onTouchStart = (e: TouchEvent) => {
      startY = elsewhere(e.target) ? null : (e.touches[0]?.clientY ?? null)
    }
    const onTouchMove = (e: TouchEvent) => {
      const y = e.touches[0]?.clientY
      if (startY !== null && y !== undefined && Math.abs(y - startY) > MOVE_SLOP_PX) {
        startY = null
        stop()
      }
    }
    const onWheel = (e: WheelEvent) => {
      if (!elsewhere(e.target)) stop()
    }
    const onKey = (e: globalThis.KeyboardEvent) => {
      const t = e.target
      const typing = t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement
      if (typing || elsewhere(t)) return
      if (SCROLL_KEYS.has(e.key) || (e.key === ' ' && t === document.body)) stop()
    }
    window.addEventListener('touchstart', onTouchStart, { passive: true })
    window.addEventListener('touchmove', onTouchMove, { passive: true })
    window.addEventListener('wheel', onWheel, { passive: true })
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('touchstart', onTouchStart)
      window.removeEventListener('touchmove', onTouchMove)
      window.removeEventListener('wheel', onWheel)
      window.removeEventListener('keydown', onKey)
    }
  }, [active])
}

const SCROLL_KEYS = new Set(['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End'])

/** Following holds still while you're selecting text in the transcript, or a sheet is open. */
function holdStill(list: HTMLElement | null): boolean {
  if (document.querySelector('[role="dialog"]')) return true
  const selection = window.getSelection()
  return (
    !!list &&
    !!selection &&
    !selection.isCollapsed &&
    selection.anchorNode !== null &&
    list.contains(selection.anchorNode)
  )
}

/** Where the line being heard sits while following: a third of the way down the space
 * between the header (and find bar) and the player's controls. */
function followLine(): number {
  const top = Math.max(bottomOf('.app-header') ?? 0, bottomOf('.find-bar') ?? 0)
  const dock = document.querySelector('.dock')?.getBoundingClientRect().top
  const bottom = dock !== undefined && dock > top ? dock : window.innerHeight
  return Math.round(top + (bottom - top) / 3)
}

function bottomOf(selector: string): number | undefined {
  return document.querySelector(selector)?.getBoundingClientRect().bottom
}

function reducedMotion(): boolean {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
}

interface GestureActions {
  tap: (row: number) => void
  /** A tap on the speaker's name at the start of a turn. */
  tapSpeaker: (row: number) => void
  holdWord: (row: number, word: number) => void
  holdGutter: (row: number) => void
}

/**
 * Tap a row to play from it; hold a word to play from that word; hold the gutter (the
 * timestamp) for the segment's actions (docs/ui.md §4.1). One set of handlers on the list,
 * so rows stay plain. Right-click or the context-menu key opens the actions too.
 */
function useGestures(rows: Row[], actions: GestureActions) {
  const press = useRef<{ x: number; y: number; timer: number; touch: boolean } | null>(null)
  const held = useRef(false)

  const cancel = () => {
    if (press.current) window.clearTimeout(press.current.timer)
    press.current = null
  }
  useEffect(() => cancel, [])

  const rowOf = (target: EventTarget): number | null => {
    if (!(target instanceof Element)) return null
    const el = target.closest<HTMLElement>('[data-row]')
    const row = el ? Number(el.dataset.row) : Number.NaN
    return Number.isInteger(row) && rows[row] ? row : null
  }

  return {
    onPointerDown: (e: PointerEvent<HTMLElement>) => {
      cancel()
      held.current = false
      const row = rowOf(e.target)
      if (row === null || e.button !== 0) return
      const target = e.target as Element
      const wordEl = target.closest<HTMLElement>('[data-w]')
      const gutter = target.closest('.seg-gutter') !== null
      const timer = window.setTimeout(() => {
        press.current = null
        if (!gutter && !wordEl) return
        held.current = true
        if (gutter) actions.holdGutter(row)
        else if (wordEl) actions.holdWord(row, Number(wordEl.dataset.w))
      }, LONG_PRESS_MS)
      press.current = { x: e.clientX, y: e.clientY, timer, touch: e.pointerType === 'touch' }
    },
    onPointerMove: (e: PointerEvent<HTMLElement>) => {
      const p = press.current
      if (p && Math.hypot(e.clientX - p.x, e.clientY - p.y) > MOVE_SLOP_PX) cancel()
    },
    onPointerUp: cancel,
    onPointerCancel: cancel,
    onClick: (e: MouseEvent<HTMLElement>) => {
      if (held.current) {
        held.current = false
        return
      }
      const row = rowOf(e.target)
      // A click that ends a text selection is selecting, not seeking.
      if (row === null || !window.getSelection()?.isCollapsed) return
      // A speaker's name opens the rename sheet.
      if (e.target instanceof Element && e.target.closest('.speaker')) actions.tapSpeaker(row)
      else actions.tap(row)
    },
    onKeyDown: (e: KeyboardEvent<HTMLElement>) => {
      if (e.key !== 'Enter' && e.key !== ' ') return
      const row = rowOf(e.target)
      if (row === null) return
      e.preventDefault()
      actions.tap(row)
    },
    onContextMenu: (e: MouseEvent<HTMLElement>) => {
      const row = rowOf(e.target)
      if (row === null) return
      e.preventDefault()
      // A finger's hold is the timer's to handle.
      if (press.current?.touch || held.current) return
      cancel()
      actions.holdGutter(row)
    },
  }
}
