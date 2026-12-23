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

/** All areas of the list together, each line once. */
function Headline({ totals, thisSeason }: { totals: TotalsData; thisSeason: boolean }) {
  return (
    <>
      <h2 className="text-xl leading-snug font-bold tabular-nums">{t("totals.ridden", { what: counted(totals, "ridden") })}</h2>
      <p className="pt-0.5 text-sm text-text-muted">
        {t(thisSeason ? "totals.season" : "totals.all", { what: counted(totals, "total") })}
      </p>
      <Bar of={totals} />
    </>
  );
}

/** A pass: its figures, and a toggle that shows only its areas. */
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
      className="group flex h-full w-full flex-col rounded-xl border border-border bg-bg-card px-4 py-3 text-left focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link aria-pressed:border-text-primary aria-pressed:ring-1 aria-pressed:ring-text-primary"
    >
      <span className="flex w-full items-start justify-between gap-3">
        <span className="min-w-0 text-lg leading-tight font-bold">{pass.name}</span>
        <AllRidden of={pass} />
      </span>
      {/* At the bottom, so that the bars of cards side by side are level */}
      <span className="mt-auto block w-full">
        {lines.length ? (
          <>
            <span className="block pt-2 text-sm font-semibold tabular-nums">{lines.join(" · ")}</span>
            <Bar of={pass} />
          </>
        ) : (
          <span className="block pt-2 text-sm text-text-muted">{t("areas.nothingMapped")}</span>
        )}
      </span>
      {/* For the eye: a screen reader hears the button's state */}
      <span aria-hidden="true" className="block pt-2 text-xs font-semibold text-link underline">
        {t(pressed ? "passes.showAll" : "passes.show")}
      </span>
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
          <Headline totals={totals} thisSeason={thisSeason} />
        </section>
      )}
      {failed && (
        <p className="flex flex-wrap items-center gap-x-3 pt-1 text-sm text-text-muted">
          {t("totals.stale")}
          <button type="button" className={link} onClick={retry}>
            {t("app.retry")}
          </button>
        </p>
      )}
      {passes.length > 0 && (
        <>
          <h2 className="pt-5 pb-2 font-semibold text-text-secondary">{t("passes.title")}</h2>
          <ul className={`grid gap-3 ${passes.length > 1 ? "sm:grid-cols-2" : ""}`}>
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
