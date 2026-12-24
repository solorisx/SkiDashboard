import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { ApiError } from "../api/client";
import { type NearbyLift, nearbyQuery } from "../api/rides";
import { Failed, link, Loading } from "../app/ui";
import { formatNumber } from "../format";
import { LiftSign, liftType } from "../lines/signs";
import { noteUrl } from "../map/osm";
import { t, tn } from "../messages/fix";
import { field, quiet } from "./styles";

const NEAREST = 8;
const MOST = 25;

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
const plain = (text: string) =>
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
  return (
    <span className="flex min-w-0 items-center gap-2.5 text-left">
      <LiftSign lift={lift} />
      <span className="min-w-0">
        <span className="block font-semibold">{liftLabel(lift)}</span>
        <span className="block text-sm text-text-muted first-letter:uppercase">{facts.join(" · ")}</span>
        {lift.counts === false && <span className="block text-sm text-text-muted">{t("fix.notCounted")}</span>}
      </span>
    </span>
  );
}

/** A search field over the lifts near the run, nearest first. */
export function LiftPicker({
  dayId,
  runId,
  start,
  choose,
  focus,
  gone,
}: {
  dayId: number;
  runId: number;
  start: { lat: number; lon: number };
  choose: (lift: NearbyLift) => void;
  /** Whether the field takes the focus when it appears: not on opening the form, which would open a keyboard. */
  focus: boolean;
  /** The run is not there any more. */
  gone: () => void;
}) {
  const lifts = useQuery(nearbyQuery(dayId, runId));
  const [text, setText] = useState("");
  const words = plain(text);
  const found = words ? (lifts.data ?? []).filter((lift) => matches(lift, words)) : (lifts.data ?? []);
  const shown = found.slice(0, words ? MOST : NEAREST);
  const missing = lifts.error instanceof ApiError && lifts.error.status === 404;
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
      <search>
        <input
          type="search"
          enterKeyHint="search"
          autoComplete="off"
          maxLength={100}
          aria-label={t("fix.search")}
          placeholder={t("fix.search")}
          ref={focus ? (node) => node?.focus({ preventScroll: true }) : undefined}
          value={text}
          onChange={(event) => setText(event.target.value)}
          // Enter would save the form
          onKeyDown={(event) => {
            if (event.key === "Enter") event.preventDefault();
          }}
          className={field}
        />
      </search>
      <output data-found className="sr-only">
        {words && lifts.data ? (found.length ? tn("fix.found", found.length) : t("fix.noMatch")) : ""}
      </output>
      {lifts.isPending && <Loading />}
      {!lifts.data && lifts.error && !missing && <Failed error={lifts.error} texts={{}} retry={() => void lifts.refetch()} />}
      {shown.length > 0 && (
        <ul data-lifts className="mt-2 divide-y divide-border rounded-lg border border-border bg-bg-card">
          {shown.map((lift) => (
            <li key={lift.id}>
              <button type="button" className={`${quiet} w-full scroll-mb-28 px-3 py-2`} onClick={() => choose(lift)}>
                <LiftText lift={lift} />
              </button>
            </li>
          ))}
        </ul>
      )}
      {lifts.data && found.length > shown.length && (
        <p className="pt-2 text-sm text-text-muted">
          {words
            ? tn("fix.more", found.length - shown.length, { count: formatNumber(found.length - shown.length) })
            : tn("fix.typeAll", found.length, { count: formatNumber(found.length) })}
        </p>
      )}
      {lifts.data && !found.length && (
        <div className="pt-2">
          <p>{t(words ? "fix.noMatch" : "fix.noNearby")}</p>
          <p className="flex flex-wrap items-center gap-x-2">
            {t("fix.notListed")} {note}
          </p>
        </div>
      )}
    </div>
  );
}
