import type { Day } from "../api/days";
import { beside, gradeOf, type Lift, liftName, LiftSign, liftType, type Piste, pisteName, PisteSign, schemeOf } from "../lines/signs";
import { t } from "../messages";

export type Run = Day["runs"][number];

const SHOWN = 6;

/** What was new, with its signs. A long name is cut after two lines: the run list has it in full. */
export function NewList({ day }: { day: Day }) {
  const ever = day.new.lifts + day.new.pistes > 0;
  const flag = ever ? "is_new_ever" : "is_new_season";
  const items = [
    ...day.runs.flatMap((run) => run.pistes.filter((ride) => ride[flag])).map((ride) => ({
      sign: <PisteSign piste={ride} scheme={schemeOf(day.time_zone)} size="md" fresh={ever} />,
      name: pisteName(ride),
      kind: beside(gradeOf(ride.difficulty, schemeOf(day.time_zone)).text, ride),
    })),
    ...day.runs.flatMap((run) => run.lifts.filter((ride) => ride[flag])).map((ride) => ({
      sign: <LiftSign lift={ride} size="md" fresh={ever} />,
      name: liftName(ride),
      kind: liftType(ride).text,
    })),
  ];
  const shown = items.length > SHOWN ? items.slice(0, SHOWN - 1) : items;
  if (!items.length) return null;
  return (
    <ul className="@container grid grid-cols-2 gap-x-4 gap-y-3 pt-4">
      {shown.map(({ sign, name, kind }, index) => (
        <li key={index} className="flex min-w-0 items-center gap-2.5 leading-tight @max-[14rem]:col-span-2">
          {sign}
          <span className="min-w-0">
            <span className="line-clamp-2 text-[0.9375rem] font-semibold">{name}</span>
            {kind && <span className="block text-xs text-text-muted">{kind}</span>}
          </span>
        </li>
      ))}
      {shown.length < items.length && (
        <li className="self-center text-text-muted @max-[14rem]:col-span-2">{t("day.moreNew", { count: items.length - shown.length })}</li>
      )}
    </ul>
  );
}

function Tag({ ride }: { ride: Lift | Piste }) {
  if (ride.is_new_ever) return <b className="rounded-sm bg-new px-1.5 py-0.5 text-xs leading-none font-bold text-on-new">{t("day.new")}</b>;
  return ride.is_new_season ? <span className="text-xs text-text-muted">{t("day.newSeason")}</span> : null;
}

const row = "flex items-start gap-2.5";
const words = "flex min-w-0 flex-wrap items-center gap-x-2";

export function LiftRow({ lift }: { lift: Lift }) {
  return (
    <li className={row}>
      <LiftSign lift={lift} />
      <span className={words}>
        <span>{liftName(lift)}</span> <Tag ride={lift} />
      </span>
    </li>
  );
}

export function PisteRow({ piste, timeZone }: { piste: Piste; timeZone: string }) {
  const text = beside(gradeOf(piste.difficulty, schemeOf(timeZone)).text, piste);
  return (
    <li className={row}>
      <PisteSign piste={piste} scheme={schemeOf(timeZone)} />
      <span className={words}>
        <span className="font-semibold">{pisteName(piste)}</span> {text && <span className="text-xs text-text-muted">{text}</span>} <Tag ride={piste} />
      </span>
    </li>
  );
}
