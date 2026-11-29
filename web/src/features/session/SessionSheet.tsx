import './session.css'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'

import { api, type SessionSettings, type SessionStatus } from '@/api/client'
import { queries } from '@/api/queries'
import { Sheet } from '@/components/Sheet'
import { useToast } from '@/components/toast'
import { formatDuration, formatRough } from '@/lib/format'

import { chip, episodes, heading, nextStart, unitCount, units } from './model'

/** The GPU chip (docs/ui.md §4.6): what transcription is doing, at the right of every
 * top-level header. Tapping it opens the Session sheet. */
export function GpuChip() {
  const status = useQuery(queries.session())
  const [open, setOpen] = useState(false)
  if (!status.data) return null
  const c = chip(status.data)
  return (
    <>
      {c && (
        <button
          type="button"
          className={c.alert ? 'gpu-chip alert' : 'gpu-chip'}
          onClick={() => setOpen(true)}
        >
          {c.label}
          {c.progress !== null && (
            <span className="gpu-chip-line" aria-hidden>
              <span style={{ width: `${Math.round(c.progress * 100)}%` }} />
            </span>
          )}
        </button>
      )}
      {open && <SessionSheet status={status.data} onClose={() => setOpen(false)} />}
    </>
  )
}

function SessionSheet({ status, onClose }: { status: SessionStatus; onClose: () => void }) {
  const [settings, setSettings] = useState(false)
  return (
    <Sheet title={heading(status)} onClose={onClose}>
      <div className="session-sheet">
        {settings ? (
          <SettingsForm onDone={() => setSettings(false)} />
        ) : (
          <>
            <Now status={status} />
            <Waiting status={status} />
            <Budget status={status} />
            <Actions status={status} />
            <button type="button" className="btn quiet" onClick={() => setSettings(true)}>
              Session settings
            </button>
          </>
        )}
      </div>
    </Sheet>
  )
}

/** The session itself: what it's doing, on which GPU, for how long. */
function Now({ status }: { status: SessionStatus }) {
  const now = useNow(30_000)
  const { session, current, step, error } = status
  if (!session) return error ? <p className="alert">{error}</p> : null
  const pct = current?.status === 'running' ? Math.round(current.progress * 100) : null
  const up = (now - new Date(session.started_at).getTime()) / 1000
  return (
    <section className="session-block" aria-label="Session">
      {step && <p>{step}…</p>}
      {current && (
        <>
          <p className="session-current">
            <span>
              {current.feed_title ? `${current.feed_title}: ` : ''}
              {current.title ?? 'Untitled episode'}
            </span>
            <span className="session-pct">
              {pct !== null ? `${pct}%` : current.status === 'uploading' ? 'Sending' : 'Next'}
            </span>
          </p>
          {pct !== null && (
            <div
              className="progress-line"
              role="progressbar"
              aria-label="Transcription"
              aria-valuenow={pct}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <span style={{ width: `${pct}%` }} />
            </div>
          )}
        </>
      )}
      <p className="row-note">
        {session.gpu}, running for {formatDuration(up)}
        {status.done > 0 && `, ${episodes(status.done)} done`}
      </p>
    </section>
  )
}

/** The time, again every `ms`. */
function useNow(ms: number): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(id)
  }, [ms])
  return now
}

function Waiting({ status }: { status: SessionStatus }) {
  const { waiting, estimate } = status
  if (waiting.episodes === 0) {
    return <p className="session-block">Nothing is waiting.</p>
  }
  const known = waiting.seconds > 0 ? `, about ${formatRough(waiting.seconds)}` : ''
  return (
    <section className="session-block" aria-label="Waiting">
      <p>
        Waiting: {episodes(waiting.episodes)}
        {known}
      </p>
      {waiting.seconds > 0 && (
        <p className="row-note">
          About {formatRough(estimate.gpu_seconds)} of GPU time, {units(estimate.units)}
        </p>
      )}
      {waiting.unknown > 0 && (
        <p className="row-note">{episodes(waiting.unknown)} without a length aren't counted.</p>
      )}
    </section>
  )
}

function Budget({ status }: { status: SessionStatus }) {
  const { budget } = status
  const spent = unitCount(budget.spent)
  return (
    <section className="session-block" aria-label="Budget">
      {budget.cap !== null ? (
        <>
          <p>
            This month: {spent} of {budget.cap} compute units
          </p>
          <div
            className={budget.over_cap ? 'meter over' : 'meter'}
            role="meter"
            aria-label="This month's budget"
            aria-valuenow={budget.spent}
            aria-valuemin={0}
            aria-valuemax={budget.cap}
          >
            <span style={{ width: `${Math.min(100, (budget.spent / budget.cap) * 100)}%` }} />
          </div>
        </>
      ) : (
        <p>This month: {units(budget.spent)}, no budget set</p>
      )}
      {budget.balance !== null && (
        <p className="row-note">
          Account balance: {Math.round(budget.balance)} units
          {budget.min_balance > 0 && `, keeping ${budget.min_balance} in reserve`}
        </p>
      )}
    </section>
  )
}

/** Stop the session, or start one for everything waiting (confirming past the budget). */
function Actions({ status }: { status: SessionStatus }) {
  const qc = useQueryClient()
  const [confirm, setConfirm] = useState(false)
  const refresh = () => qc.invalidateQueries({ queryKey: queries.session().queryKey })
  const stop = useMutation({ mutationFn: api.stopSession, onSuccess: refresh })
  const start = useMutation({
    mutationFn: (overBudget: boolean) => api.startSession(overBudget),
    onSuccess: async () => {
      setConfirm(false)
      await refresh()
    },
  })
  const { session, waiting, budget } = status
  const next = nextStart(status)
  const error = stop.error ?? start.error

  let action
  if (session) {
    action = (
      <button
        type="button"
        className="btn"
        disabled={stop.isPending || session.state === 'stopping'}
        onClick={() => stop.mutate()}
      >
        Stop session
      </button>
    )
  } else if (waiting.episodes > 0 && !budget.below_reserve && !status.rules.requested) {
    action = confirm ? (
      <div className="session-confirm">
        <p>This will use about {units(status.estimate.units)} beyond your budget.</p>
        <div className="show-actions">
          <button
            type="button"
            className="btn primary"
            disabled={start.isPending}
            onClick={() => start.mutate(true)}
          >
            Transcribe anyway
          </button>
          <button type="button" className="btn quiet" onClick={() => setConfirm(false)}>
            Cancel
          </button>
        </div>
      </div>
    ) : (
      <button
        type="button"
        className="btn primary"
        disabled={start.isPending}
        onClick={() => (budget.over_cap ? setConfirm(true) : start.mutate(false))}
      >
        Transcribe now
      </button>
    )
  }
  return (
    <section className="session-block">
      {next && <p className={status.paused ? 'alert' : 'row-note wrap'}>{next}</p>}
      {action}
      {error && <p className="form-error">{error.message}</p>}
    </section>
  )
}

// ── settings ─────────────────────────────────────────────────────────────────────────────────

const GPUS = ['T4', 'L4', 'A100']

interface Draft {
  batchHours: string
  waitHours: string
  idleMinutes: string
  gpu: string
  cap: string
  reserve: string
}

function draftOf(s: SessionSettings): Draft {
  return {
    batchHours: String(s.scheduler.min_batch_minutes / 60),
    waitHours: String(s.scheduler.max_wait_hours),
    idleMinutes: String(s.scheduler.idle_grace_minutes),
    gpu: s.scheduler.gpus[0] ?? 'T4',
    cap: s.budget.units_per_month === null ? '' : String(s.budget.units_per_month),
    reserve: String(s.budget.min_balance),
  }
}

function SettingsForm({ onDone }: { onDone: () => void }) {
  const settings = useQuery(queries.settings())
  if (settings.isPending) return <p className="loading">Loading</p>
  if (settings.isError) return <p className="form-error">{settings.error.message}</p>
  return <SettingsFields settings={settings.data} onDone={onDone} />
}

function SettingsFields({ settings, onDone }: { settings: SessionSettings; onDone: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [draft, setDraft] = useState(() => draftOf(settings))
  const save = useMutation({
    mutationFn: api.saveSettings,
    onSuccess: async (saved) => {
      qc.setQueryData(queries.settings().queryKey, saved)
      await qc.invalidateQueries({ queryKey: queries.session().queryKey })
      toast('Settings saved')
      onDone()
    },
  })
  const set = (key: keyof Draft) => (value: string) => setDraft((d) => ({ ...d, [key]: value }))

  const submit = () => {
    const gpus = [draft.gpu, ...settings.scheduler.gpus.filter((g) => g !== draft.gpu)]
    save.mutate({
      scheduler: {
        min_batch_minutes: Number(draft.batchHours) * 60,
        max_wait_hours: Number(draft.waitHours),
        idle_grace_minutes: Number(draft.idleMinutes),
        gpus,
      },
      budget: {
        units_per_month: draft.cap.trim() === '' ? null : Number(draft.cap),
        min_balance: Number(draft.reserve || 0),
      },
    })
  }

  return (
    <form
      className="session-settings"
      onSubmit={(e) => {
        e.preventDefault()
        submit()
      }}
    >
      <Field
        label="Start when this much is waiting"
        unit="hours"
        value={draft.batchHours}
        onChange={set('batchHours')}
        note="A session starts once this much audio is ready. Bigger batches spend less on starting up."
      />
      <Field
        label="Longest wait"
        unit="hours"
        value={draft.waitHours}
        onChange={set('waitHours')}
        note="No episode waits longer than this for a session, however little is waiting."
      />
      <Field
        label="Stop when idle for"
        unit="minutes"
        value={draft.idleMinutes}
        onChange={set('idleMinutes')}
        note="How long a session waits for more work before it stops."
      />
      <label className="field">
        <span>GPU</span>
        <select value={draft.gpu} onChange={(e) => set('gpu')(e.target.value)}>
          {[...new Set([...GPUS, ...settings.scheduler.gpus])].map((g) => (
            <option key={g}>{g}</option>
          ))}
        </select>
        <span className="row-note wrap">
          Tried first; the others when Colab has none. A T4 is the cheapest, and enough.
        </span>
      </label>
      <Field
        label="Monthly budget"
        unit="units"
        value={draft.cap}
        onChange={set('cap')}
        placeholder="None"
        note="Automatic sessions pause once Hearsay has used this many compute units in a month. Leave it empty for no budget."
      />
      <Field
        label="Reserve"
        unit="units"
        value={draft.reserve}
        onChange={set('reserve')}
        note="No session starts while the account has fewer units than this, so they're left for your other projects."
      />
      {save.error && <p className="form-error">{save.error.message}</p>}
      <div className="show-actions">
        <button type="submit" className="btn primary" disabled={save.isPending}>
          Save
        </button>
        <button type="button" className="btn quiet" onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  )
}

function Field({
  label,
  unit,
  value,
  onChange,
  note,
  placeholder,
}: {
  label: string
  unit: string
  value: string
  onChange: (value: string) => void
  note: string
  placeholder?: string
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <span className="field-input">
        <input
          type="number"
          inputMode="decimal"
          min={0}
          step="any"
          value={value}
          placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
        <span className="row-note">{unit}</span>
      </span>
      <span className="row-note wrap">{note}</span>
    </label>
  )
}
