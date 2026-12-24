import { keepPreviousData, queryOptions, useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { useNavigationType } from "react-router";

import { type Area, searched } from "../api/areas";
import { api } from "../api/client";
import { Failed, link, Loading } from "../app/ui";
import { t, tn } from "../messages";

// Loaded when the areas page is first shown: not part of every page's first load

/** How long a search waits after the last key. */
const WAIT_MS = 300;
/** The most areas a search answers with: `SEARCH_LIMIT` of the server. */
const LIMIT = 25;

/** Covered areas by name, ridden or not, with the figures of the season, or of all time when `season` is empty. */
export const searchQuery = (q: string, season: string) =>
  queryOptions({
    queryKey: ["areas", "search", season, q],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/areas", { params: { query: season ? { q, season } : { q } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    refetchOnWindowFocus: "always",
  });

/**
 * The search field. `value` is what is searched for, from the address; `search` puts another one there, a moment after
 * the last key, or at once on the phone's search key and when the field is emptied.
 */
function SearchField({ value, search }: { value: string; search: (text: string) => void }) {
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
          maxLength={100}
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
function SearchResults({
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
      {found.length >= LIMIT && <p className="px-4 pt-3 text-sm text-text-muted">{t("search.more", { count: LIMIT })}</p>}
    </div>
  );
}

/**
 * The field, and below it what a search found. `q` is what is searched for, from the address; `season` is the one of
 * the figures, "" for all time, and missing while the plan isn't known.
 */
export default function AreaSearch({
  q,
  search,
  season,
  renderRows,
}: {
  q: string;
  search: (text: string) => void;
  season: string | undefined;
  renderRows: (areas: Area[]) => ReactNode;
}) {
  const results = useQuery({
    ...searchQuery(q, season ?? ""),
    enabled: q !== "" && season !== undefined,
    // The results for the text before stay until those for this one are there
    placeholderData: keepPreviousData,
  });
  let found = "";
  if (q && results.data && !results.isPlaceholderData) {
    found = results.data.length ? tn("search.count", results.data.length) : t("search.none");
  }
  return (
    <>
      <div className="pb-3 max-sm:pb-2">
        <SearchField value={q} search={search} />
      </div>
      {/* Says what a search brought, to screen readers only */}
      <output data-found className="sr-only">
        {found}
      </output>
      {q && (
        <SearchResults
          found={results.data}
          busy={results.isPlaceholderData}
          error={results.data ? null : results.error}
          retry={() => void results.refetch()}
          renderRows={renderRows}
        />
      )}
    </>
  );
}
