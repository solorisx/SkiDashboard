import type { Ref } from "react";

import { link } from "../app/ui";
import { distance } from "../fix/LiftPicker";
import { formatTime } from "../format";
import { beside, gradeOf, pisteName, PisteSign, schemeOf } from "../lines/signs";
import { editUrl, wayUrl } from "../map/osm";
import { t, tn } from "../messages/whyNot";
import { closed, figures, hint, type Limits, type Lists, ownName, type Part, percent, reasonText, sentence, type Way, type Whole } from "./parts";
import { Rows, RowText } from "./Rows";

/** The way from its top to its bottom, filled where a run of the day was near it. */
function Bar({ way }: { way: Way }) {
  const spans = way.spans.map(([from = 0, to = 0]) => ({ from, to }));
  const parts = spans.map(({ from, to }) => t("why.span", { from: percent(from), to: percent(to, true) })).join(", ");
  return (
    <div className="pt-3">
      <p className="sr-only">{parts ? t("why.bar", { parts }) : t("why.barNone")}</p>
      <div aria-hidden="true" data-bar className="relative h-4 overflow-hidden rounded-full border-2 border-ridden">
        {spans.map(({ from, to }) => (
          <span key={from} className="absolute inset-y-0 bg-ridden" style={{ left: `${from * 100}%`, width: `${(to - from) * 100}%` }} />
        ))}
      </div>
      <p aria-hidden="true" className="flex flex-wrap justify-between gap-x-2 pt-1 text-sm text-text-muted">
        <span>{t("why.top")}</span>
        {/* The sentence is about one run */}
        {way.runs.length > 1 && <span>{t("why.allRuns")}</span>}
        <span>{t("why.bottom")}</span>
      </p>
    </div>
  );
}

function Out({ href, text }: { href: string; text: string }) {
  return (
    <a className={link} href={href} target="_blank" rel="noreferrer">
      <span>
        {text} <span className="sr-only">{t("osm.newTab")}</span>
      </span>
    </a>
  );
}

type Shown = { part: Part; whole: Whole; lists: Lists; limits: Limits; timeZone: string };

/** The parts of a piste of several ways: those that a run was near, what a rule missed first. */
function Parts({ part, whole, lists, limits, timeZone, choose }: Shown & { choose: (way: number) => void }) {
  const list = (title: string, parts: Part[]) =>
    parts.length > 0 && (
      <>
        <h3 className="pt-5 pb-1 font-bold">
          {title} <span className="font-normal text-text-muted tabular-nums">{parts.length}</span>
        </h3>
        <Rows
          items={parts}
          keyOf={({ way }) => way.id}
          chosen={({ way }) => way.id === part.way.id}
          choose={({ way }) => choose(way.id)}
          render={(one) => {
            const own = ownName(one.way);
            const reason = reasonText(one, whole, lists, limits, true);
            const facts = [closed(one.way) ? "" : distance(one.way.metres), one.run ? formatTime(one.run.started_at, timeZone) : ""].filter(Boolean);
            // Without a name, what tells the rows apart comes first
            const name = own || facts.join(" · ") || t("why.noName");
            const rest = own ? facts : name === t("why.noName") || one.reason === "unnamed" ? [] : [t("why.noName")];
            return <RowText name={name} facts={[...rest, reason]} share={one.share === null ? "" : percent(one.share)} />;
          }}
        />
      </>
    );
  return (
    <>
      {list(t("why.partsNot"), whole.missed)}
      {list(t("why.unlisted"), whole.unlisted)}
      {list(t("why.partsCounted"), whole.counted)}
      {whole.far.length > 0 && <p className="pt-3 text-sm text-text-muted">{tn("why.partsFar", whole.far.length)}</p>}
      {whole.areas.length > 0 && <p className="pt-3 text-sm text-text-muted">{tn("why.areas", whole.areas.length)}</p>}
    </>
  );
}

/** The chosen way: why it isn't counted, by how much, and where to look at it on OpenStreetMap. */
export function Card({ focus, choose, ...shown }: Shown & { focus: Ref<HTMLHeadingElement>; choose: (way: number) => void }) {
  const { part, whole, lists, limits, timeZone } = shown;
  const { piste, parts } = whole;
  const { way, run, reason } = part;
  const scheme = schemeOf(timeZone);
  const facts = [
    // Without its length: that of the way follows
    beside(gradeOf(piste.difficulty, scheme).text, { ...piste, length: null }),
    parts.length > 1 ? t("why.partOf", { part: parts.indexOf(part) + 1, count: parts.length }) : "",
    closed(way) ? "" : distance(way.metres),
    run ? t("why.runAt", { time: formatTime(run.started_at, timeZone) }) : "",
  ];
  const note = hint(part, limits);
  const own = ownName(way);
  return (
    <section aria-labelledby="chosen" data-card className="mt-4 rounded-xl border border-border bg-bg-card p-4">
      <div className="flex items-center gap-3">
        <PisteSign piste={piste} scheme={scheme} size="md" />
        <div className="min-w-0">
          {/* Takes the focus after a choice; no ring, as it is not a control */}
          <h2 id="chosen" ref={focus} tabIndex={-1} className="scroll-mt-4 leading-snug font-bold outline-hidden">
            {pisteName(piste)}
          </h2>
          <p className="text-sm text-text-muted first-letter:uppercase">{facts.filter(Boolean).join(" · ")}</p>
        </div>
      </div>
      <p data-reason className="pt-3 text-xl leading-snug font-bold">
        {sentence(part, whole, lists, limits)}
      </p>
      {reason && piste.counted && <p className="pt-1 text-sm">{t("why.byAnother")}</p>}
      <Bar way={way} />
      <dl className="pt-2">
        {figures(part, whole, lists, limits).map(({ label, value, aside }) => (
          <div key={label} className="flex flex-wrap items-baseline justify-between gap-x-3 border-t border-border py-2">
            <dt className="flex-[1_1_9rem] text-text-muted">{label}</dt>
            <dd className="text-right tabular-nums">
              <strong className="font-bold">{value}</strong> {aside && <span className="text-sm text-text-muted">{aside}</span>}
            </dd>
          </div>
        ))}
      </dl>
      {note && (
        <p data-hint className="rounded-lg bg-bg-subtle px-3 py-2.5">
          {note}
        </p>
      )}
      <p className="pt-3 text-sm text-text-muted">{own ? t("why.name", { name: own }) : t("why.noName")}</p>
      <div className="flex flex-wrap gap-x-5">
        <Out href={wayUrl(way.osm_way)} text={t("why.osm")} />
        <Out href={editUrl(way.osm_way)} text={t("why.edit")} />
      </div>
      {parts.length > 1 && <Parts key={piste.ways[0]!.id} {...shown} choose={choose} />}
    </section>
  );
}
