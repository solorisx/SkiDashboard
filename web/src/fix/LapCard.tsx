import type { MouseEvent, ReactNode } from "react";

import type { AddedLap } from "../api/rides";
import { dangerLink, secondary } from "../app/ui";
import { formatTime } from "../format";
import { schemeOf } from "../lines/signs";
import { t } from "../messages/fix";
import { LiftText } from "./LiftPicker";
import { PisteText } from "./PistePicker";
import { instantOf } from "./useFix";

export const lapId = (at: number) => `fix-lap-${at}`;

const control = "scroll-mb-28 wrap-normal cursor-pointer aria-disabled:opacity-60";

/** A lap that the user added: changed and removed as a whole. The form takes the place of what it changes. */
export function LapCard({
  lap,
  zone,
  busy,
  form,
  change,
  remove,
  stray,
}: {
  lap: AddedLap;
  zone: string;
  busy: boolean;
  form: ReactNode;
  change: () => void;
  remove: () => void;
  stray: (event: MouseEvent) => boolean;
}) {
  const time = formatTime(instantOf(lap), zone);
  const scheme = schemeOf(zone);
  return (
    <li data-lap className="overflow-clip rounded-xl border border-border bg-bg-card">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 px-3 pt-2 pb-1 text-sm text-text-muted">
        <h2 className="font-semibold tabular-nums">
          <span className="sr-only">{t("fix.lapAt", { time })}</span>
          <span aria-hidden="true">{time}</span>
        </h2>
        <p>{t("fix.lapYours")}</p>
      </div>
      {form ?? (
        <>
          <ul>
            {lap.lifts.map((ride) => (
              <li key={ride.ride_id} className="flex px-3 py-1">
                <LiftText lift={ride} />
              </li>
            ))}
            {lap.pistes.map((piste) => (
              <li key={piste.piste_ids[0]} className="px-3 py-1">
                <PisteText piste={piste} scheme={scheme} />
              </li>
            ))}
          </ul>
          <div className="mt-1 flex flex-wrap justify-between gap-x-5 gap-y-2 border-t border-border px-3 py-2 sm:justify-start">
            <button id={lapId(lap.at)} type="button" className={`${secondary} ${control} py-1`} aria-label={t("fix.lapEditWhat", { time })} aria-disabled={busy || undefined} onClick={(event) => !stray(event) && change()}>
              {t("fix.lapEdit")}
            </button>
            <button type="button" className={`${dangerLink} ${control}`} aria-label={t("fix.lapRemoveWhat", { time })} aria-disabled={busy || undefined} onClick={(event) => !stray(event) && remove()}>
              {t("fix.lapRemove")}
            </button>
          </div>
        </>
      )}
    </li>
  );
}
