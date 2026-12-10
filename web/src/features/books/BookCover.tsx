import { type BookState, imageUrl } from '@/api/client'

/** A book's cached cover, or a plain one while there's none; a book Open Library didn't match
 * has a "?" on it (docs/ui.md §4.4, principle 5). */
export function BookCover({
  image,
  state,
  size,
}: {
  image: string | null
  state: BookState
  size: 'small' | 'large'
}) {
  return (
    <span className={`cover cover-${size}`}>
      {image !== null && (
        <img
          src={imageUrl(image, size === 'large' ? 512 : 128)}
          alt=""
          loading="lazy"
          decoding="async"
        />
      )}
      {state === 'unresolved' && (
        <span className="cover-mark" title="Not matched on Open Library">
          ?
        </span>
      )}
    </span>
  )
}
