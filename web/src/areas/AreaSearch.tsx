import { type ReactNode, useEffect, useRef, useState } from "react";
import { useNavigationType } from "react-router";

import { type Area, SEARCH_LIMIT } from "../api/areas";
import { Failed, link, Loading } from "../app/ui";
import { t } from "../messages";

/** From how many characters on there is a search, and how long it waits after the last key. */
const MIN = 2;
const WAIT_MS = 300;
const MAX = 100;

/** What a typed text looks for: nothing below two characters. Counted as the server counts them. */
export function searched(text: string): string {
  const characters = [...text.trim()].slice(0, MAX);
  return characters.length < MIN ? "" : characters.join("");
}

/**
 * The search field. `value` is what is searched for, from the address; `search` puts another one there, a moment after
 * the last key, or at once on the phone's search key and when the field is emptied.
 */
export function SearchField({ value, search }: { value: string; search: (text: string) => void }) {
  const [text, setText] = useState(value);
  const [seen, setSeen] = useState(value);
  // Back, Forward and links set the field. The search's own writes replace the entry: they never do, as more may have
  // been typed since
  const replaced = useNavigationType() === "REPLACE";
  if (value !== seen) {
    setSeen(value);
    if (!replaced && value !== searched(text)) setText(value);
  }
  const input = useRef<HTMLInputElement>(null);
  const next = searched(text);

  useEffect(() => {
    if (next === value) return;
    const timer = setTimeout(() => search(next), text ? WAIT_MS : 0);
    return () => clearTimeout(timer);
  }, [next, value, text, search]);

  return (
    <search>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (next !== value) search(next);
          // Closes the phone's keyboard, which covers the results
          input.current?.blur();
        }}
        className="flex min-h-11 items-center rounded-xl border border-border-strong bg-bg-card focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-link"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true" className="ml-3 size-5 shrink-0 fill-none stroke-current stroke-2 text-text-muted">
          <circle cx="10.5" cy="10.5" r="6.5" />
          <path d="m15.5 15.5 5 5" />
        </svg>
        <input
          ref={input}
          type="search"
          enterKeyHint="search"
          autoComplete="off"
          maxLength={MAX}
          aria-label={t("search.label")}
          placeholder={t("search.label")}
          value={text}
          onChange={(event) => setText(event.target.value)}
          // The form draws the ring; the button below clears, so the browser's own cross is off
          className="min-h-11 min-w-0 flex-1 bg-transparent px-3 text-base text-text-primary outline-hidden placeholder:text-text-muted [&::-webkit-search-cancel-button]:appearance-none"
        />
        {text && (
          <button
            type="button"
            aria-label={t("search.clear")}
            onClick={() => {
              setText("");
              input.current?.focus();
            }}
            className="grid size-11 shrink-0 place-content-center rounded-lg text-text-secondary focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true" className="size-5 fill-none stroke-current stroke-2">
              <path d="m6 6 12 12M18 6 6 18" />
            </svg>
          </button>
        )}
      </form>
    </search>
  );
}

const card = "mt-4 rounded-xl border border-border bg-bg-card px-4 py-3";

/**
 * What a search found, in place of the totals and the list. `found` is missing until there is an answer; while the next
 * text is asked for, it is the answer to the one before, and `busy`. `renderRows` draws the areas as the list does.
 */
export function SearchResults({
  found,
  busy,
  error,
  retry,
  renderRows,
}: {
  found: Area[] | undefined;
  busy: boolean;
  error: unknown;
  retry: () => void;
  renderRows: (areas: Area[]) => ReactNode;
}) {
  if (error) {
    return (
      // `Failed` brings its own room above and below
      <div className="mt-4 rounded-xl border border-border bg-bg-card px-4">
        <Failed error={error} texts={{}} retry={retry} />
      </div>
    );
  }
  // "Nothing found" for the text before would read as said of this one
  if (!found || (busy && !found.length)) return <Loading />;
  if (!found.length) {
    return (
      <div className={card}>
        <p className="font-semibold">{t("search.none")}</p>
        <a className={link} href="/coverage/">
          {t("day.coverage")}
        </a>
      </div>
    );
  }
  return (
    // Dimmed while they answer the text before
    <div aria-busy={busy || undefined} className={busy ? "opacity-60" : ""}>
      {renderRows(found)}
      {found.length >= SEARCH_LIMIT && <p className="px-4 pt-3 text-sm text-text-muted">{t("search.more", { count: SEARCH_LIMIT })}</p>}
    </div>
  );
}
