/**
 * The most ridden lifts and pistes and the newest badges of the season's page, each with the way to its own page. The
 * page never waits for them: grey rows of their size stand in their place.
 */
import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router";

import { allMostRiddenQuery, seasonMostRiddenQuery } from "../api/areas";
import { badgesQuery } from "../api/badges";
import { link } from "../app/ui";
import { type Period, searchOf } from "../areas/period";
import { badgeRow, KNOWN, Row as BadgeRow } from "../days/Medals";
import { Row, type Line } from "../lines/RiddenRow";
import { t } from "../messages/badges";

/** So many of each are shown. */
const FIRST = 3;
const card = "@container rounded-xl border border-border bg-bg-card";

type SectionProps = { id: string; title: ReactNode; to: string; entry: string; children: ReactNode };

function Section({ id, title, to, entry, children }: SectionProps) {
  return (
    <section aria-labelledby={id}>
      <h2 id={id} className="pt-7 pb-2 text-lg font-bold">
        {title}
      </h2>
      {children}
      <Link to={to} className={`${link} mt-1`}>
        {entry}
      </Link>
    </section>
  );
}

function Waiting({ children }: { children: ReactNode }) {
  return (
    <>
      <output className="sr-only">{t("app.loading")}</output>
      <div aria-hidden="true" data-waiting>
        {children}
      </div>
    </>
  );
}

/** A grey bar as high as a line of its own size of text. */
const Grey = ({ text }: { text: string }) => (
  <span className="rounded-md bg-border">
    <span className="invisible">{text}</span>
  </span>
);

const rows = <T,>(row: (i: number) => T) => Array.from({ length: FIRST }, (_, i) => row(i));

const Kind = ({ title, children }: { title: string; children: ReactNode }) => (
  <div>
    <h3 className="pb-1.5 text-sm font-semibold text-text-secondary">{title}</h3>
    {children}
  </div>
);

/** The two lists, also while they load. */
const Kinds = ({ children }: { children: ReactNode }) => <div className="space-y-3">{children}</div>;

/** With the classes of a line's row, so that it has its height. */
const waitingLines = (
  <ul className={card}>
    {rows((i) => (
      <li key={i} className="flex min-h-14 items-center gap-x-3 border-t border-border px-4 py-2 first:border-0">
        <span className="min-w-0 flex-1">
          <span className="block leading-tight font-semibold">
            <Grey text="000000000000" />
          </span>
          <span className="block text-xs">
            <Grey text="00000000" />
          </span>
        </span>
        <span className="ml-auto shrink-0 text-right leading-tight">
          <span className="block text-sm">
            <span className="text-lg">
              <Grey text="0000" />
            </span>
          </span>
          <span className="block pt-0.5 text-xs">
            <Grey text="000000" />
          </span>
        </span>
      </li>
    ))}
  </ul>
);

/** The first of a list by their places: equal counts share one. */
function Lines({ lines, period }: { lines: Line[]; period: Period }) {
  return (
    <ol className={card}>
      {lines.slice(0, FIRST).map((line) => (
        <li key={line.id} className="border-t border-border first:rounded-t-xl first:border-0 last:rounded-b-xl">
          <Row line={line} place={lines.findIndex((other) => other.count === line.count) + 1} period={period} />
        </li>
      ))}
    </ol>
  );
}

/** Of all time with the period `""`; no section where nothing is ridden. */
export function MostRidden({ period, label }: { period: Period; label: string }) {
  const season = useQuery({ ...seasonMostRiddenQuery(label), enabled: period !== "", refetchOnWindowFocus: false });
  const all = useQuery({ ...allMostRiddenQuery, enabled: period === "", refetchOnWindowFocus: false });
  const { data, isError } = period ? season : all;
  const lists = data
    ? [
        { title: t("most.lifts"), lines: data.lifts.items as Line[] },
        { title: t("most.pistes"), lines: data.pistes.items as Line[] },
      ].filter((list) => list.lines.length)
    : null;
  if (lists && !lists.length) return null;
  return (
    <Section id="recap-most" title={t("most.title")} to={`/areas/most-ridden${searchOf(period)}`} entry={t("most.entry")}>
      {lists ? (
        <Kinds>
          {lists.map(({ title, lines }) => (
            <Kind key={title} title={title}>
              <Lines lines={lines} period={period} />
            </Kind>
          ))}
        </Kinds>
      ) : data === undefined && !isError ? (
        <Waiting>
          <Kinds>
            {[t("most.lifts"), t("most.pistes")].map((title) => (
              <Kind key={title} title={title}>
                {waitingLines}
              </Kind>
            ))}
          </Kinds>
        </Waiting>
      ) : null}
    </Section>
  );
}

/**
 * The newest badges: of all time with their number, or with `range` those earned in a season. A season's have no number,
 * as the server says only the highest step of an area and its date.
 */
export function Badges({ range }: { range?: { first: string; last: string } }) {
  const { data, isError } = useQuery({ ...badgesQuery, refetchOnWindowFocus: false });
  // Newest first, as the server sends them. A family the app has no words for yet is left out
  const earned = data?.earned.filter(
    ({ family, date }) => KNOWN.has(family) && (!range || (date >= range.first && date <= range.last)),
  );
  if (range && earned && !earned.length) return null;
  const title = (
    <>
      {t("badges.title")}
      {!range && !!earned?.length && <span className="font-normal text-text-muted tabular-nums"> {earned.length}</span>}
    </>
  );
  return (
    <Section id="recap-badges" title={title} to="/areas/badges" entry={t("badges.all")}>
      {earned ? (
        earned.length > 0 && (
          <ul className={card}>
            {earned.slice(0, FIRST).map((badge) => (
              <BadgeRow key={`${badge.family}-${badge.day_id}-${badge.area?.id}-${badge.network?.id}-${badge.place?.code}`} badge={badge} date={badge.date} />
            ))}
          </ul>
        )
      ) : data === undefined && !isError ? (
        <Waiting>
          <ul className={card}>
            {rows((i) => (
              <li key={i} className={badgeRow}>
                <span className="h-14 w-[2.7rem] shrink-0 rounded-full bg-border" />
                <span className="flex min-w-0 flex-col">
                  <span className="leading-tight font-semibold">
                    <Grey text="0000000000000000" />
                  </span>
                  <span className="pt-0.5 text-sm">
                    <Grey text="000000000000" />
                  </span>
                  <span className="pt-0.5 text-xs">
                    <Grey text="0000000000" />
                  </span>
                </span>
              </li>
            ))}
          </ul>
        </Waiting>
      ) : null}
    </Section>
  );
}
