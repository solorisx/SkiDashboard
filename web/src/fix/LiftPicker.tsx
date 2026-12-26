import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";

import { ApiError } from "../api/client";
import { type NearbyLift, nearbyQuery } from "../api/rides";
import { Failed, link, Loading, secondary } from "../app/ui";
import { formatNumber } from "../format";
import { LiftSign, liftType } from "../lines/signs";
import { noteUrl } from "../map/osm";
import { t, tn } from "../messages/fix";
import { field, quiet } from "./styles";

/** Rows drawn at once; the search covers all of them. */
const PAGE = 50;

/** A lift without a name is told by its type. */
export function liftLabel({ name, type }: { name: string | null; type: string | null }) {
  if (name) return name;
  const { text } = liftType({ type });
  return text ? t("fix.unnamed", { type: text }) : t("day.unnamedLift");
}

export const distance = (metres: number) =>
  metres < 1000
    ? t("fix.metres", { metres: formatNumber(metres) })
    : t("fix.kilometres", { kilometres: formatNumber(metres / 1000, 1) });

/** Letters that Unicode doesn't split into a letter and an accent, as the server's area search folds them. */
const FOLDED: Record<string, string> = { ß: "ss", ø: "o", ł: "l", đ: "d", æ: "ae", œ: "oe", ı: "i" };

/**
 * To compare with, not to show: as the server searches areas, without case, accents and apostrophes, and here also
 * without spaces and hyphens, so that "chair lift" finds a chairlift.
 */
export const plain = (text: string) =>
  text
    .toLowerCase()
    .replace(/[ßøłđæœı]/g, (letter) => FOLDED[letter]!)
    // Apostrophes first: NFKD turns the acute accent that stands for one into a space
    .replace(/['\u2018\u2019\u201b\u02bc\u2032\u00b4`]/g, "")
    .normalize("NFKD")
    .replace(/\p{M}|[ \t\u00a0_\p{Pd}]/gu, "");

// One line each: a word isn't found across the name and the type
const matches = (lift: NearbyLift, words: string) =>
  [liftLabel(lift), liftType(lift).text, lift.type].some((text) => plain(text).includes(words));

/** The name, and what tells equal names apart. */
export function LiftText({ lift }: { lift: { name: string | null; type: string | null; metres?: number; counts?: boolean } }) {
  const facts = [liftType(lift).text, lift.metres === undefined ? "" : distance(lift.metres)].filter(Boolean);
  // The text goes under the sign where large text leaves it no room beside it
  return (
    <span className="flex min-w-0 grow flex-wrap items-center gap-x-2.5 text-left">
      <LiftSign lift={lift} />
      <span className="min-w-0 flex-[1_1_7rem]">
        <span className="block font-semibold">{liftLabel(lift)}</span>
        <span className="block text-sm text-text-muted first-letter:uppercase">{facts.join(" · ")}</span>
        {lift.counts === false && <span className="block text-sm text-text-muted">{t("fix.notCounted")}</span>}
      </span>
    </span>
  );
}

type PickerTexts = {
  label: string;
  /** The field's name once it is known how many there are. */
  searchAll: (count: number) => string;
  found: (count: number) => string;
  noMatch: string;
  noNearby: string;
};

/** The frame of the list while it is read, so that nothing below it jumps far when it arrives. */
function Frame() {
  return (
    <div data-frame className="mt-2 rounded-lg border border-border bg-bg-card">
      <Loading />
      <div aria-hidden="true" className="divide-y divide-border border-t border-border">
        {[0, 1, 2, 3].map((row) => (
          <div key={row} className="flex min-h-14 items-center gap-2.5 px-3">
            <span className="size-7 shrink-0 rounded-md bg-bg-subtle" />
            <span className="h-4 w-2/5 rounded bg-bg-subtle" />
          </div>
        ))}
      </div>
    </div>
  );
}

/** A search field over all that is near the run, the best match first. The field stays in view while the list scrolls. */
export function Picker<T>({
  query,
  keyOf,
  search,
  renderRow,
  texts,
  start,
  choose,
  focus,
  gone,
}: {
  query: UseQueryResult<T[]>;
  keyOf: (item: T) => number;
  /** The items that fit the words, the best first. */
  search: (items: T[], words: string) => T[];
  renderRow: (item: T) => ReactNode;
  texts: PickerTexts;
  start: { lat: number; lon: number };
  choose: (item: T) => void;
  /** Whether the field takes the focus when it appears: not on opening the form, which would open a keyboard. */
  focus: boolean;
  /** The run is not there any more. */
  gone: () => void;
}) {
  const [text, setText] = useState("");
  const [limit, setLimit] = useState(PAGE);
  // The list as it was first shown: a later answer doesn't move rows under the finger. Only a query that was reset,
  // and so has no data, lets go of it
  const [kept, setKept] = useState(query.data);
  if (kept === undefined ? query.data !== undefined : query.data === undefined) setKept(query.data);
  const list = useRef<HTMLUListElement>(null);
  // The first of the new rows takes the focus once it is drawn: the button stands behind them, or is gone
  const next = useRef<number | null>(null);
  useEffect(() => {
    if (next.current === null) return;
    list.current?.querySelectorAll("button")[next.current]?.focus();
    next.current = null;
  });
  const words = plain(text);
  const found = words ? search(kept ?? [], words) : (kept ?? []);
  const shown = found.slice(0, limit);
  const rest = found.length - shown.length;
  const label = kept?.length ? texts.searchAll(kept.length) : texts.label;
  const missing = query.error instanceof ApiError && query.error.status === 404;
  useEffect(() => {
    if (missing) gone();
  }, [missing, gone]);
  const note = (
    <a className={`${link} gap-x-1`} href={noteUrl([start.lon, start.lat], 16)} target="_blank" rel="noopener noreferrer">
      {t("osm.note")} <span className="sr-only">{t("osm.newTab")}</span>
    </a>
  );
  return (
    <div>
      <search className="sticky top-0 z-[1] -mx-3 block bg-bg-subtle px-3 py-1">
        <input
          type="search"
          enterKeyHint="search"
          autoComplete="off"
          maxLength={100}
          aria-label={label}
          placeholder={label}
          ref={focus ? (node) => node?.focus({ preventScroll: true }) : undefined}
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            setLimit(PAGE);
          }}
          // Enter would save the form
          onKeyDown={(event) => {
            if (event.key === "Enter") event.preventDefault();
          }}
          className={field}
        />
      </search>
      <output data-found className="sr-only">
        {words && kept ? (found.length ? texts.found(found.length) : texts.noMatch) : ""}
      </output>
      {!kept && !query.error && <Frame />}
      {!kept && query.error && !missing && <Failed error={query.error} texts={{}} retry={() => void query.refetch()} />}
      {shown.length > 0 && (
        <ul ref={list} data-choices className="mt-1 divide-y divide-border rounded-lg border border-border bg-bg-card">
          {shown.map((item) => (
            <li key={keyOf(item)}>
              <button type="button" className={`${quiet} w-full scroll-mt-20 scroll-mb-28 px-3 py-2`} onClick={() => choose(item)}>
                {renderRow(item)}
              </button>
            </li>
          ))}
        </ul>
      )}
      {rest > 0 && (
        <button
          type="button"
          className={`${secondary} mt-2 w-full scroll-mb-28`}
          onClick={() => {
            next.current = shown.length;
            setLimit(limit + PAGE);
          }}
        >
          {t("fix.showMore", { count: formatNumber(Math.min(PAGE, rest)) })}
        </button>
      )}
      {kept && !found.length && (
        <div className="pt-2">
          <p>{words ? texts.noMatch : texts.noNearby}</p>
          <p className="flex flex-wrap items-center gap-x-2">
            {t("fix.notListed")} {note}
          </p>
        </div>
      )}
    </div>
  );
}

/** The lifts near the run, nearest first. */
export function LiftPicker({
  dayId,
  runId,
  ...rest
}: {
  dayId: number;
  runId: number;
  start: { lat: number; lon: number };
  choose: (lift: NearbyLift) => void;
  focus: boolean;
  gone: () => void;
}) {
  return (
    <Picker
      key={runId}
      query={useQuery(nearbyQuery(dayId, runId))}
      keyOf={(lift) => lift.id}
      search={(lifts, words) => lifts.filter((lift) => matches(lift, words))}
      renderRow={(lift) => <LiftText lift={lift} />}
      texts={{
        label: t("fix.search"),
        searchAll: (count) => tn("fix.searchAll", count, { count: formatNumber(count) }),
        found: (count) => tn("fix.found", count),
        noMatch: t("fix.noMatch"),
        noNearby: t("fix.noNearby"),
      }}
      {...rest}
    />
  );
}
