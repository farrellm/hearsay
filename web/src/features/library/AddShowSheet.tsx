import './library.css'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useEffectEvent, useState } from 'react'

import { api, type FeedPreview, type Policy } from '@/api/client'
import { queries } from '@/api/queries'
import { Sheet } from '@/components/Sheet'
import { useToast } from '@/components/toast'
import { units } from '@/features/session/model'
import { estimate } from '@/lib/estimate'
import { formatRough } from '@/lib/format'

const DEFAULT_BACKFILL = 10

interface Props {
  /** A link typed elsewhere (the empty Library), looked up as the sheet opens. */
  initialUrl?: string
  onClose: () => void
  onOpenShow: (id: number) => void
}

/** What a show is looked up from: a feed's link, or a folder on the server. */
type Source = { url: string } | { folder: string }

/**
 * Add a show (docs/ui.md §4.2): paste a link, or pick a folder on the server, then see the show
 * and choose what to transcribe.
 */
export function AddShowSheet({ initialUrl = '', onClose, onOpenShow }: Props) {
  const [url, setUrl] = useState(initialUrl)
  const [picking, setPicking] = useState(false)
  const preview = useMutation({
    mutationFn: (source: Source) =>
      'folder' in source ? api.previewFolder(source.folder) : api.previewFeed(source.url),
  })
  const lookUpInitial = useEffectEvent(() => {
    if (initialUrl) preview.mutate({ url: initialUrl })
  })
  useEffect(() => lookUpInitial(), [])

  if (picking) {
    return (
      <Sheet title="Add a show" onClose={onClose}>
        {preview.data ? (
          <button type="button" className="link" onClick={() => preview.reset()}>
            Pick another folder
          </button>
        ) : (
          <>
            <button type="button" className="link" onClick={() => setPicking(false)}>
              Add a show by its RSS link instead
            </button>
            <FolderPicker busy={preview.isPending} onUse={(folder) => preview.mutate({ folder })} />
          </>
        )}
        {preview.isError && (
          <p className="form-error" role="alert">
            {preview.error.message}
          </p>
        )}
        {preview.data && (
          <SubscribeForm
            key={preview.data.url}
            preview={preview.data}
            onDone={onClose}
            onOpenShow={onOpenShow}
          />
        )}
      </Sheet>
    )
  }

  return (
    <Sheet title="Add a show" onClose={onClose}>
      <form
        className="add-show-link"
        onSubmit={(e) => {
          e.preventDefault()
          if (url.trim()) preview.mutate({ url: url.trim() })
        }}
      >
        <label htmlFor="feed-url">RSS link</label>
        <div className="field-row">
          <input
            id="feed-url"
            className="text-field"
            type="url"
            inputMode="url"
            autoCapitalize="off"
            autoCorrect="off"
            spellCheck={false}
            placeholder="https://…"
            value={url}
            onChange={(e) => {
              setUrl(e.target.value)
              preview.reset()
            }}
          />
          <button className="btn" type="submit" disabled={!url.trim() || preview.isPending}>
            {preview.isPending ? 'Looking…' : 'Look up'}
          </button>
        </div>
      </form>
      {!preview.data && (
        <button
          type="button"
          className="link"
          onClick={() => {
            preview.reset()
            setPicking(true)
          }}
        >
          Or add a folder on the server
        </button>
      )}
      {preview.isError && (
        <p className="form-error" role="alert">
          {preview.error.message}
        </p>
      )}
      {preview.data && (
        <SubscribeForm
          key={preview.data.url}
          preview={preview.data}
          onDone={onClose}
          onOpenShow={onOpenShow}
        />
      )}
    </Sheet>
  )
}

function SubscribeForm({
  preview,
  onDone,
  onOpenShow,
}: {
  preview: FeedPreview
  onDone: () => void
  onOpenShow: (id: number) => void
}) {
  const client = useQueryClient()
  const toast = useToast()
  const count = preview.durations.length
  const folder = preview.folder
  // A folder has no back catalog to be wary of: all of it, unless you say otherwise.
  const [backfill, setBackfill] = useState(folder ? count : Math.min(DEFAULT_BACKFILL, count))
  const [none, setNone] = useState(count === 0)
  const [policy, setPolicy] = useState<Policy>('auto')
  const session = useQuery(queries.session())
  const subscribe = useMutation({
    mutationFn: api.subscribe,
    onSuccess: async (feed) => {
      toast(`${folder ? 'Added' : 'Subscribed to'} ${feed.title ?? 'the show'}`)
      await client.invalidateQueries(queries.feeds())
      onDone()
    },
  })

  const existing = preview.feed_id
  if (existing !== null) {
    return (
      <section className="add-show-step">
        <ShowHeading preview={preview} />
        <p>
          {folder ? `You already have ${preview.title}.` : 'You already subscribe to this show.'}
        </p>
        <button
          className="btn"
          type="button"
          onClick={() => {
            onOpenShow(existing)
            onDone()
          }}
        >
          Open {preview.title}
        </button>
      </section>
    )
  }

  const n = none ? 0 : backfill
  const measured = session.data?.estimate
  const est = estimate(preview.durations.slice(0, n), measured?.real_time_factor, measured?.rate)

  return (
    <form
      className="add-show-step"
      onSubmit={(e) => {
        e.preventDefault()
        const source = folder ? { folder } : { url: preview.url }
        subscribe.mutate({ ...source, policy, backfill_n: n })
      }}
    >
      <ShowHeading preview={preview} />

      <fieldset>
        <legend>Transcribe now</legend>
        <label className="choice">
          <input type="radio" name="backfill" checked={!none} onChange={() => setNone(false)} />
          <span>{!folder ? 'The newest' : backfill === count ? 'All' : 'The first'}</span>
          <Stepper
            value={backfill}
            min={1}
            max={Math.max(count, 1)}
            onChange={(v) => {
              setBackfill(v)
              setNone(false)
            }}
          />
          <span>{(folder ? 'file' : 'episode') + (backfill === 1 ? '' : 's')}</span>
        </label>
        <label className="choice">
          <input type="radio" name="backfill" checked={none} onChange={() => setNone(true)} />
          <span>None</span>
        </label>
        <p className="hint" aria-live="polite">
          {n === 0
            ? folder
              ? 'Nothing is transcribed until a new file is added.'
              : 'Nothing is transcribed until a new episode comes out.'
            : `About ${formatRough(est.audioSeconds)} of audio, roughly ${formatRough(est.gpuSeconds)} on the GPU and ${units(est.units, 'compute unit')}.`}
          {n > 0 && est.unknown > 0 && ` (${est.unknown} of them don't list a length.)`}
        </p>
      </fieldset>

      <fieldset>
        <legend>New episodes</legend>
        <label className="choice">
          <input
            type="radio"
            name="policy"
            checked={policy === 'auto'}
            onChange={() => setPolicy('auto')}
          />
          <span>Transcribe automatically</span>
        </label>
        <label className="choice">
          <input
            type="radio"
            name="policy"
            checked={policy === 'manual'}
            onChange={() => setPolicy('manual')}
          />
          <span>Only when I choose</span>
        </label>
      </fieldset>

      {subscribe.isError && (
        <p className="form-error" role="alert">
          {subscribe.error.message}
        </p>
      )}
      <button className="btn primary" type="submit" disabled={subscribe.isPending}>
        {folder
          ? subscribe.isPending
            ? 'Adding…'
            : 'Add this folder'
          : subscribe.isPending
            ? 'Subscribing…'
            : 'Subscribe'}
      </button>
    </form>
  )
}

function ShowHeading({ preview }: { preview: FeedPreview }) {
  const count = preview.durations.length
  return (
    <div className="add-show-heading">
      <h3>{preview.title}</h3>
      <p>
        {preview.author ? `${preview.author}, ` : ''}
        {plural(count, preview.folder ? 'file' : 'episode')}
      </p>
    </div>
  )
}

/** "1 file", "24 files". */
function plural(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? '' : 's'}`
}

/**
 * The folder picker (docs/ui.md §4.2): the shared folders on the server, then their subfolders,
 * each with how many audio files it holds, and Use this folder.
 */
function FolderPicker({ busy, onUse }: { busy: boolean; onUse: (path: string) => void }) {
  const [path, setPath] = useState<string | null>(null)
  const browse = useQuery(queries.folders(path))

  if (browse.isPending) return <p className="loading">Loading</p>
  if (browse.isError)
    return (
      <p className="form-error" role="alert">
        {browse.error.message}
      </p>
    )
  const here = browse.data
  return (
    <section className="add-show-step folder-picker" aria-label="Folders on the server">
      <nav className="folder-crumbs" aria-label="Where you are">
        {here.path === null ? (
          <span aria-current="page">Shared folders</span>
        ) : (
          <button type="button" className="link" onClick={() => setPath(null)}>
            Shared folders
          </button>
        )}
        {here.parents.map((p) => (
          <span key={p.path}>
            {' › '}
            <button type="button" className="link" onClick={() => setPath(p.path)}>
              {p.name}
            </button>
          </span>
        ))}
        {here.name !== null && (
          <span>
            {' › '}
            <span aria-current="page">{here.name}</span>
          </span>
        )}
      </nav>
      {here.folders.length > 0 && (
        <ul className="rows">
          {here.folders.map((f) => (
            <li key={f.path}>
              <button
                type="button"
                className="row"
                aria-label={`${f.name}, ${plural(f.files, 'file')}`}
                onClick={() => setPath(f.path)}
              >
                <span className="row-text">
                  <span className="row-title">{f.name}</span>
                  <span className="row-note">{plural(f.files, 'file')}</span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {here.path !== null &&
        (here.files === 0 ? (
          <p className="hint">There are no audio files in {here.name}.</p>
        ) : (
          <button
            type="button"
            className="btn primary"
            disabled={busy}
            onClick={() => onUse(here.path ?? '')}
          >
            {busy ? 'Looking…' : 'Use this folder'}
          </button>
        ))}
    </section>
  )
}

function Stepper({
  value,
  min,
  max,
  onChange,
}: {
  value: number
  min: number
  max: number
  onChange: (value: number) => void
}) {
  return (
    <span className="stepper">
      <button
        type="button"
        className="btn quiet"
        aria-label="Fewer"
        disabled={value <= min}
        onClick={() => onChange(value - 1)}
      >
        −
      </button>
      <output aria-label="Episodes to transcribe">{value}</output>
      <button
        type="button"
        className="btn quiet"
        aria-label="More"
        disabled={value >= max}
        onClick={() => onChange(value + 1)}
      >
        +
      </button>
    </span>
  )
}
