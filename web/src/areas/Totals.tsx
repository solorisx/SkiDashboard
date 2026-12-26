import type { ReactNode } from "react";
import { Link } from "react-router";

import type { Area, Totals as TotalsData } from "../api/areas";
import { action, link } from "../app/ui";
import { t, tn } from "../messages";
import { type Period, searchOf, short as shortSeason, when } from "./period";

/** What an area, a pass or all areas together count. */
type Figures = Pick<Area, "lifts" | "pistes">;
type Pass = TotalsData["passes"][number];

export const ridden = ({ lifts, pistes }: Figures) => lifts.ridden + pistes.ridden;
export const total = ({ lifts, pistes }: Figures) => lifts.total + pistes.total;
/** A line ridden from a day next door counts as a visit: the area is not one that is still to visit. */
export const isVisited = (area: Figures & Pick<Area, "last_visit">) => area.last_visit !== null || ridden(area) > 0;
/** Areas with nothing mapped come after those with nothing ridden. */
export const share = (of: Figures) => (total(of) ? ridden(of) / total(of) : -1);

/** Says that a row opens a page. */
export const Chevron = () => (
  <svg aria-hidden="true" viewBox="0 0 24 24" className="size-4 shrink-0 fill-none stroke-current stroke-2 text-text-muted" strokeLinecap="round" strokeLinejoin="round">
    <path d="m9 5 7 7-7 7" />
  </svg>
);

/** In the room of a figure that isn't there yet: as large as `children`, which are neither seen nor read. */
function Placeholder({ children }: { children: ReactNode }) {
  return (
    <span data-placeholder className="box-decoration-clone rounded-md bg-border">
      <span className="invisible">{children}</span>
    </span>
  );
}

/** The same for a bar. Without an outline: an empty bar would say that nothing is ridden. */
const barRoom = <span className="mt-2 block h-2.5 rounded-full bg-border" />;

const track = "mt-2 block h-2.5 overflow-hidden rounded-full border border-text-faint";
const filled = (percent: number) =>
  percent > 0 && <span className="block h-full min-w-1.5 bg-ridden" style={{ width: `${percent}%` }} />;

/** Filled is ridden, empty is left. The sentence above says the same. */
export function Bar({ of }: { of: Figures }) {
  return (
    <span aria-hidden="true" data-bar className={track}>
      {filled(ridden(of) && share(of) * 100)}
    </span>
  );
}

export function AllRidden({ of }: { of: Figures }) {
  if (!total(of) || ridden(of) !== total(of)) return null;
  return (
    <span className="shrink-0 rounded-sm bg-ridden px-1.5 py-1 text-xs leading-none font-bold text-on-ridden">{t("areas.allRidden")}</span>
  );
}

const listed = ([first = "", second]: string[]) => (second ? t("list.and", { first, second }) : first);

/** "148 lifts and 312 pistes ridden": what isn't mapped is left out. A kind alone has a sentence of its own. */
function riddenSentence({ lifts, pistes }: Figures) {
  if (!pistes.total) return tn("totals.ridden.lifts", lifts.ridden);
  if (!lifts.total) return tn("totals.ridden.pistes", pistes.ridden);
  return t("totals.ridden.both", { what: listed([tn("count.lifts", lifts.ridden), tn("count.pistes", pistes.ridden)]) });
}

/** "of 148 lifts and 312 pistes", of the period where it isn't all time. */
function totalSentence({ lifts, pistes }: Figures, period: Period) {
  const what = listed(
    [lifts.total ? tn("inTotal.lifts", lifts.total) : "", pistes.total ? tn("inTotal.pistes", pistes.total) : ""].filter(Boolean),
  );
  if (!period) return t("totals.of", { what });
  return period === "this" ? t("totals.of.this", { what }) : t("totals.of.season", { what, season: shortSeason(period) });
}

/** The words of the season inside `sentence` don't break. */
function Season({ sentence, words }: { sentence: string; words: string }) {
  const at = sentence.indexOf(words);
  if (at < 0) return sentence;
  return (
    <>
      {sentence.slice(0, at)}
      <span className="whitespace-nowrap">{words}</span>
      {sentence.slice(at + words.length)}
    </>
  );
}

/**
 * All areas of the list together, each line once. When a refresh fails, the note takes the place of the second line,
 * which keeps its room: nothing below moves. `pending`: the figures of the period aren't there; `totals` are those of
 * the other one and only give the size.
 */
function Headline({
  totals,
  pending,
  period,
  failed,
  retry,
}: {
  totals: TotalsData;
  pending: boolean;
  period: Period;
  failed: boolean;
  retry: () => void;
}) {
  const room = (children: string) => (pending ? <Placeholder>{children}</Placeholder> : children);
  const retryLink = (
    // As large a target as any, in the room of one line
    <button type="button" className={`${link} -my-3`} onClick={retry}>
      {t("app.retry")}
    </button>
  );
  const sentence = totalSentence(totals, pending ? "" : period);
  // Room for the sentence of this season under every period, so that all take the same lines. Its words don't break.
  const reserved = totalSentence(totals, "this").replace(when("this"), when("this").replaceAll(" ", "\u00a0"));
  return (
    <div className="grid *:[grid-area:1/1]">
      <div className={pending && failed ? "invisible" : ""}>
        {/* At most a share of the width: at twice the text size on the smallest phone, long words stay whole */}
        <h2 className="text-[length:min(1.125rem,10vw)] leading-snug font-bold text-balance tabular-nums">
          {pending && <span className="sr-only">{t("app.loading")}</span>}
          {room(riddenSentence(totals))}
        </h2>
        <div className="grid pt-0.5 text-sm text-text-muted *:[grid-area:1/1]">
          <p className={failed && !pending ? "invisible" : ""}>
            {pending ? <Placeholder>{sentence}</Placeholder> : period ? <Season sentence={sentence} words={when(period)} /> : sentence}
          </p>
          {/* Drawn by the stylesheet, so that it is no text of the page */}
          <p aria-hidden="true" data-room={reserved} className="invisible after:content-[attr(data-room)]" />
          {failed && !pending && (
            <p className="flex items-start gap-x-3">
              {t("totals.stale")}
              {retryLink}
            </p>
          )}
        </div>
        {pending ? barRoom : <Bar of={totals} />}
      </div>
      {pending && failed && (
        <div role="alert" className="flex flex-col items-start justify-center gap-1">
          <p>{t("totals.failed")}</p>
          {retryLink}
        </div>
      )}
    </div>
  );
}

/**
 * The foot of the totals: the share of the piste length, by length where the count goes by whole pistes (a stored answer
 * can be older than the figure), and the ways to "Most ridden" and "Badges". On a phone there is no second bar, so
 * that the list stays in view; `unseen` while the failure to load the figures is said instead.
 */
function Foot({ totals, pending, unseen, period }: { totals: TotalsData; pending: boolean; unseen: boolean; period: Period }) {
  const percent = totals.pistes.share;
  const words = (
    <>
      <span className="max-sm:sr-only">{t("areas.length", { share: percent ?? 0 })}</span>
      <span aria-hidden="true" className="sm:hidden">
        {t("areas.lengthShort", { share: percent ?? 0 })}
      </span>
    </>
  );
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-3 max-sm:pt-1 sm:block">
      {percent != null && (
        <div className={unseen ? "invisible" : undefined}>
          {/* On a phone in fewer words, so that the line also holds both ways on; a screen reader hears all of them */}
          <p className="text-sm font-semibold tabular-nums sm:pt-3">
            {pending ? (
              <Placeholder>{words}</Placeholder>
            ) : (
              words
            )}
          </p>
          <div className="max-sm:hidden">
            {pending ? (
              barRoom
            ) : (
              <span aria-hidden="true" data-length className={track}>
                {filled(percent)}
              </span>
            )}
          </div>
        </div>
      )}
      {/* On a phone as large targets as any, in the room of one line */}
      <div className="flex gap-x-3 [&:not(:lang(en))]:max-sm:flex-wrap [&:not(:lang(en))]:max-sm:gap-y-6 max-sm:ml-auto sm:-mx-4 sm:-mb-3 sm:mt-3 sm:gap-0 sm:divide-x sm:divide-border sm:border-t sm:border-border">
        <Entry to={`/areas/most-ridden${searchOf(period)}`} label={t("most.entry")} short={t("most.entryShort")} />
        <Entry to="/areas/badges" label={t("badges.title")} short={t("badges.title")} />
      </div>
    </div>
  );
}

/** A way from the totals to a page of its own. */
function Entry({ to, label, short }: { to: string; label: string; short: string }) {
  return (
    <Link
      to={to}
      aria-label={label}
      className="flex items-center justify-between gap-1 font-semibold [&:not(:lang(en))]:wrap-normal focus-visible:outline-2 focus-visible:outline-link max-sm:-my-3 max-sm:py-3 max-sm:text-sm sm:min-h-12 sm:flex-auto sm:gap-3 sm:px-4 sm:py-2 sm:first:rounded-bl-xl sm:last:rounded-br-xl sm:focus-visible:-outline-offset-2"
    >
      <span className="sm:hidden">{short}</span>
      <span className="max-sm:hidden">{label}</span>
      <Chevron />
    </Link>
  );
}

/**
 * A pass: its figures, and a toggle that shows only its areas. Small, so that on a phone the list it changes stays in
 * view.
 */
function PassCard({ pass, pending, pressed, toggle }: { pass: Pass; pending: boolean; pressed: boolean; toggle: () => void }) {
  const lines = [
    pass.lifts.total ? tn("areas.lifts", pass.lifts.total, { ridden: pass.lifts.ridden }) : "",
    pass.pistes.total ? tn("areas.pistes", pass.pistes.total, { ridden: pass.pistes.ridden }) : "",
  ].filter(Boolean);
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={toggle}
      title={pass.name}
      className="group @container flex h-full w-full flex-col justify-start rounded-xl border border-border bg-bg-card px-4 py-2 text-left focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-link aria-pressed:border-link aria-pressed:ring-2 aria-pressed:ring-link"
    >
      <span className="flex w-full flex-wrap items-center gap-x-2 gap-y-1">
        {/* The mark of the chosen one; the button's state says it to a screen reader */}
        <span
          aria-hidden="true"
          className="hidden size-5 shrink-0 place-content-center rounded-full bg-btn-primary-bg text-on-primary group-aria-pressed:grid"
        >
          <svg viewBox="0 0 12 12" className="size-3 fill-none stroke-current stroke-2">
            <path d="M2 6.5 4.8 9 10 3.5" />
          </svg>
        </span>
        {/* Cut after two lines, but not where large text leaves too little room to read them */}
        <span data-name className="min-w-0 flex-1 basis-24 leading-tight font-bold @min-[15rem]:line-clamp-2">
          {pass.name}
        </span>
        <span className={pending ? "invisible flex" : "contents"}>
          <AllRidden of={pass} />
        </span>
      </span>
      {pending ? (
        <span className="block w-full">
          <span className="block pt-1 text-sm tabular-nums">
            <Placeholder>{lines.join(" · ") || t("areas.nothingMapped")}</Placeholder>
          </span>
          {lines.length > 0 && barRoom}
        </span>
      ) : lines.length ? (
        <span className="block w-full">
          <span className="block pt-1 text-sm tabular-nums">{lines.join(" · ")}</span>
          <Bar of={pass} />
        </span>
      ) : (
        <span className="block pt-1 text-sm text-text-muted">{t("areas.nothingMapped")}</span>
      )}
    </button>
  );
}

/**
 * Above the list: all areas together, then a card per pass. `totals` can be missing or old when its request failed;
 * the list stays then.
 */
export function Totals({
  totals,
  pending,
  passes,
  chosen,
  period,
  failed,
  fetching,
  retry,
  choose,
}: {
  totals: TotalsData | undefined;
  pending: boolean;
  passes: Pass[];
  chosen: string | null;
  period: Period;
  failed: boolean;
  fetching: boolean;
  retry: () => void;
  choose: (pass: string | null) => void;
}) {
  if (!totals) {
    if (!fetching && !failed) return null;
    return (
      // Loading and failure take the same room
      <div className="mt-4 grid rounded-xl border border-border bg-bg-card px-4 py-3 *:[grid-area:1/1]">
        <div role={failed ? "alert" : undefined} className={`flex flex-col items-start gap-2 ${failed ? "" : "invisible"}`}>
          <p>{t("totals.failed")}</p>
          <button type="button" className={action} onClick={retry}>
            {t("app.retry")}
          </button>
        </div>
        {fetching && <output className="block content-center text-text-muted">{t("app.loading")}</output>}
      </div>
    );
  }
  const busy = pending && fetching;
  return (
    <>
      {total(totals) > 0 && (
        <section data-totals aria-busy={busy || undefined} className="mt-4 rounded-xl border border-border bg-bg-card px-4 py-3 max-sm:mt-3 max-sm:py-2">
          <Headline totals={totals} pending={pending} period={period} failed={failed} retry={retry} />
          <Foot totals={totals} pending={pending} unseen={pending && failed} period={period} />
        </section>
      )}
      {passes.length > 0 && (
        <>
          {/* The cards name themselves: on a phone the room goes to the list */}
          <h2 className="pt-5 pb-2 font-semibold text-text-secondary max-sm:sr-only">{t("passes.title")}</h2>
          <ul aria-busy={busy || undefined} className={`grid gap-2 max-sm:pt-3 ${passes.length > 1 ? "sm:grid-cols-2 @min-[56rem]:grid-cols-1" : ""}`}>
            {passes.map((pass, i) => (
              // Names can repeat: a network and a single area may be called the same
              <li key={`${i}-${pass.name}`}>
                <PassCard pass={pass} pending={pending} pressed={pass.name === chosen} toggle={() => choose(pass.name === chosen ? null : pass.name)} />
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}
