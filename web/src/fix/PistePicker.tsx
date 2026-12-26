import { useQuery } from "@tanstack/react-query";

import { type NearbyPiste, nearbyPistesQuery } from "../api/rides";
import { formatNumber } from "../format";
import { beside, gradeOf, PisteSign, pisteName, type schemeOf } from "../lines/signs";
import { t, tn } from "../messages/fix";
import { distance, Picker, plain } from "./LiftPicker";

type Scheme = ReturnType<typeof schemeOf>;
export type ShownPiste = { name: string | null; ref: string | null; difficulty: string | null; metres?: number };

const texts = (piste: NearbyPiste) => [pisteName(piste), piste.ref ?? ""].map(plain);

/** By name or number. A number finds that piste first, then those that only contain it: "5" finds 5, then 15. */
function search(pistes: NearbyPiste[], words: string) {
  const rank = (piste: NearbyPiste) => {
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
      texts={{
        label: t("fix.searchPiste"),
        searchAll: (count) => tn("fix.pisteSearchAll", count, { count: formatNumber(count) }),
        found: (count) => tn("fix.pisteFound", count),
        noMatch: t("fix.pisteNoMatch"),
        noNearby: t("fix.pisteNoNearby"),
      }}
      {...rest}
    />
  );
}
