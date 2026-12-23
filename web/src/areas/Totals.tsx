import type { Area, Totals as TotalsData } from "../api/areas";
import { action, link } from "../app/ui";
import { t, tn } from "../messages";

/** What an area, a pass or all areas together count. */
type Figures = Pick<Area, "lifts" | "pistes">;
type Pass = TotalsData["passes"][number];

export const ridden = ({ lifts, pistes }: Figures) => lifts.ridden + pistes.ridden;
export const total = ({ lifts, pistes }: Figures) => lifts.total + pistes.total;
/** Areas with nothing mapped come after those with nothing ridden. */
export const share = (of: Figures) => (total(of) ? ridden(of) / total(of) : -1);

/** Filled is ridden, empty is left. The sentence above says the same. */
export function Bar({ of }: { of: Figures }) {
  return (
    <span aria-hidden="true" data-bar className="mt-2 block h-2.5 overflow-hidden rounded-full border border-text-faint">
      {ridden(of) > 0 && <span className="block h-full min-w-1.5 bg-text-primary" style={{ width: `${share(of) * 100}%` }} />}
    </span>
  );
}

export function AllRidden({ of }: { of: Figures }) {
  if (!total(of) || ridden(of) !== total(of)) return null;
  return (
    <span className="shrink-0 rounded-sm bg-text-primary px-1.5 py-1 text-xs leading-none font-bold text-bg-card">{t("areas.allRidden")}</span>
  );
}

/** "148 lifts and 312 pistes": what isn't mapped is left out. `key` picks the figure and the form of the word. */
function counted({ lifts, pistes }: Figures, key: "ridden" | "total") {
  const parts = [
    lifts.total ? tn("count.lifts", lifts[key]) : "",
    pistes.total ? tn("count.pistes", pistes[key]) : "",
  ].filter(Boolean);
  return parts.length === 2 ? t("list.and", { first: parts[0]!, second: parts[1]! }) : (parts[0] ?? "");
}

/**
 * All areas of the list together, each line once. When a refresh fails, the note takes the place of the second line,
 * which keeps its room: nothing below moves.
 */
function Headline({ totals, thisSeason, failed, retry }: { totals: TotalsData; thisSeason: boolean; failed: boolean; retry: () => void }) {
  return (
    <>
      <h2 className="text-lg leading-snug font-bold text-balance tabular-nums">{t("totals.ridden", { what: counted(totals, "ridden") })}</h2>
      <div className="grid pt-0.5 text-sm text-text-muted *:[grid-area:1/1]">
        <p className={failed ? "invisible" : ""}>
          {t("totals.of", { what: counted(totals, "total") })}
          {thisSeason && <span className="whitespace-nowrap"> {t("totals.season")}</span>}
        </p>
        {failed && (
          <p className="flex items-start gap-x-3">
            {t("totals.stale")}
            {/* As large a target as any, in the room of one line */}
            <button type="button" className={`${link} -my-3`} onClick={retry}>
              {t("app.retry")}
            </button>
          </p>
        )}
      </div>
      <Bar of={totals} />
    </>
  );
}

/**
 * A pass: its figures, and a toggle that shows only its areas. Small, so that on a phone the list it changes stays in
 * view.
 */
function PassCard({ pass, pressed, toggle }: { pass: Pass; pressed: boolean; toggle: () => void }) {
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
      className="group flex h-full w-full flex-col justify-start rounded-xl border border-border bg-bg-card px-4 py-2 text-left focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-link aria-pressed:border-link aria-pressed:ring-2 aria-pressed:ring-link"
    >
      <span className="flex w-full items-center gap-2">
        {/* The mark of the chosen one; the button's state says it to a screen reader */}
        <span
          aria-hidden="true"
          className="hidden size-5 shrink-0 place-content-center rounded-full bg-btn-primary-bg text-on-primary group-aria-pressed:grid"
        >
          <svg viewBox="0 0 12 12" className="size-3 fill-none stroke-current stroke-2">
            <path d="M2 6.5 4.8 9 10 3.5" />
          </svg>
        </span>
        <span data-name className="line-clamp-1 min-w-0 flex-1 leading-tight font-bold sm:line-clamp-2">
          {pass.name}
        </span>
        <AllRidden of={pass} />
      </span>
      {lines.length ? (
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
  passes,
  chosen,
  thisSeason,
  failed,
  fetching,
  retry,
  choose,
}: {
  totals: TotalsData | null | undefined;
  passes: Pass[];
  chosen: string | null;
  thisSeason: boolean;
  failed: boolean;
  fetching: boolean;
  retry: () => void;
  choose: (pass: string | null) => void;
}) {
  if (!totals) {
    if (!fetching && !failed) return null;
    return (
      <div className="mt-4 rounded-xl border border-border bg-bg-card px-4 py-3">
        {fetching ? (
          <output className="block min-h-11 content-center text-text-muted">{t("app.loading")}</output>
        ) : (
          failed && (
            <div role="alert" className="flex flex-wrap items-center justify-between gap-3">
              <p>{t("totals.failed")}</p>
              <button type="button" className={action} onClick={retry}>
                {t("app.retry")}
              </button>
            </div>
          )
        )}
      </div>
    );
  }
  return (
    <>
      {total(totals) > 0 && (
        <section data-totals className="mt-4 rounded-xl border border-border bg-bg-card px-4 py-3">
          <Headline totals={totals} thisSeason={thisSeason} failed={failed} retry={retry} />
        </section>
      )}
      {passes.length > 0 && (
        <>
          {/* The cards name themselves: on a phone the room goes to the list */}
          <h2 className="pt-5 pb-2 font-semibold text-text-secondary max-sm:sr-only">{t("passes.title")}</h2>
          <ul className={`grid gap-2 max-sm:pt-3 ${passes.length > 1 ? "sm:grid-cols-2" : ""}`}>
            {passes.map((pass, i) => (
              // Names can repeat: a network and a single area may be called the same
              <li key={`${i}-${pass.name}`}>
                <PassCard pass={pass} pressed={pass.name === chosen} toggle={() => choose(pass.name === chosen ? null : pass.name)} />
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}
