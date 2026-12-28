import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { type NearbyPiste, nearbyPistesQuery, liftPistesQuery } from "../api/rides";
import { formatNumber } from "../format";
import { beside, gradeOf, PisteSign, pisteName, type schemeOf } from "../lines/signs";
import { t, tn } from "../messages/fix";
import { distance, Picker, plain } from "./LiftPicker";

type Scheme = ReturnType<typeof schemeOf>;
export type ShownPiste = Pick<NearbyPiste, "name" | "ref" | "difficulty" | "place" | "length"> & { metres?: number };
type Tickable = ShownPiste & { piste_ids: number[] };

const texts = (piste: ShownPiste) => [pisteName(piste), piste.ref ?? ""].map(plain);

/** By name or number. A number finds that piste first, then those that only contain it: "5" finds 5, then 15. */
export function search<T extends ShownPiste>(pistes: T[], words: string) {
  const rank = (piste: T) => {
    const ref = plain(piste.ref ?? "");
    return ref === words ? 0 : ref.startsWith(words) ? 1 : 2;
  };
  return pistes.filter((piste) => texts(piste).some((text) => text.includes(words))).toSorted((a, b) => rank(a) - rank(b));
}

/** The sign, the name, and what tells equal names apart. */
export function PisteText({ piste, scheme }: { piste: ShownPiste; scheme: Scheme }) {
  const facts = [beside(gradeOf(piste.difficulty, scheme).text, piste), piste.metres === undefined ? "" : distance(piste.metres)].filter(Boolean);
  return (
    <span className="flex min-w-0 items-center gap-2.5 text-left">
      <PisteSign piste={piste} scheme={scheme} />
      <span className="min-w-0">
        <span className="block font-semibold">{pisteName(piste)}</span>
        {facts.length > 0 && <span className="block text-sm text-text-muted">{facts.join(" · ")}</span>}
      </span>
    </span>
  );
}

const pickerTexts = {
  label: t("fix.searchPiste"),
  searchAll: (count: number) => tn("fix.pisteSearchAll", count, { count: formatNumber(count) }),
  found: (count: number) => tn("fix.pisteFound", count),
  noMatch: t("fix.pisteNoMatch"),
  noNearby: t("fix.pisteNoNearby"),
};

/** The pistes near the run, the best match first. */
export function PistePicker({
  dayId,
  runId,
  scheme,
  ...rest
}: {
  dayId: number;
  runId: number;
  scheme: Scheme;
  start: { lat: number; lon: number };
  choose: (piste: NearbyPiste) => void;
  focus: boolean;
  gone: () => void;
}) {
  return (
    <Picker
      key={runId}
      query={useQuery(nearbyPistesQuery(dayId, runId))}
      keyOf={(piste) => piste.piste_ids[0]!}
      search={search}
      renderRow={(piste) => <PisteText piste={piste} scheme={scheme} />}
      texts={pickerTexts}
      {...rest}
    />
  );
}

/** The API takes no more for one lap. */
const MOST = 10;
/** Few rows, as more of the form stands below them; the search covers all. */
const ROWS = 10;
// On the day a piste has only the ways that were ridden
const samePiste = (a: Tickable, b: Tickable) => a.piste_ids.some((id) => b.piste_ids.includes(id));

/** The pistes around the top of a lift, to tick: in the order in which they were ticked. Mount it anew for another lift. */
export function PisteTicks({
  dayId,
  liftId,
  scheme,
  ticked,
  change,
  ...rest
}: {
  dayId: number;
  liftId: number;
  scheme: Scheme;
  start: { lat: number; lon: number };
  ticked: Tickable[];
  change: (ticked: Tickable[]) => void;
  gone: () => void;
}) {
  const [first] = useState(ticked);
  const query = useQuery(liftPistesQuery(dayId, liftId));
  return (
    <>
      <output data-ticked className="block text-sm font-semibold">
        {ticked.length ? (ticked.length < MOST ? tn("fix.lapTicked", ticked.length) : t("fix.lapTickedMost", { count: MOST })) : ""}
      </output>
      <Picker<Tickable>
        query={query}
        keyOf={(piste) => piste.piste_ids[0]!}
        search={search}
        renderRow={(piste) => <PisteText piste={piste} scheme={scheme} />}
        texts={{ ...pickerTexts, noNearby: t("fix.lapNoPistes") }}
        page={ROWS}
        ticks={{ first, same: samePiste, ticked, most: MOST }}
        choose={(piste) => {
          const left = ticked.filter((one) => !samePiste(one, piste));
          change(left.length < ticked.length ? left : [...ticked, piste]);
        }}
        {...rest}
      />
    </>
  );
}
