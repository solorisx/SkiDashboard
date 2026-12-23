import type { Day } from "../api/days";
import { t } from "../messages";

export type Run = Day["runs"][number];
export type Lift = Run["lifts"][number];
export type Piste = Run["pistes"][number];

export const liftName = (lift: Lift) => lift.name ?? t("day.unnamedLift");
export const pisteName = ({ name, ref }: Piste) => name ?? (ref ? t("day.pisteNumber", { ref }) : t("day.unnamedPiste"));

/** The colours on the slope. The classes are written out: Tailwind reads them from this file. */
const COLOURS = {
  green: { sign: "bg-sign-green", token: "sign-green", text: t("difficulty.green") },
  blue: { sign: "bg-sign-blue", token: "sign-blue", text: t("difficulty.blue") },
  red: { sign: "bg-sign-red", token: "sign-red", text: t("difficulty.red") },
  black: { sign: "bg-sign-black", token: "sign-black", text: t("difficulty.black") },
  freeride: { sign: "bg-neutral-bg", token: "neutral-bg", text: t("difficulty.freeride") },
  unknown: { sign: "bg-neutral-bg", token: "neutral-bg", text: "" },
};
type Colour = keyof typeof COLOURS;

const EUROPE: Record<string, Colour> = {
  novice: "green",
  easy: "blue",
  intermediate: "red",
  advanced: "black",
  expert: "black",
  extreme: "black",
  freeride: "freeride",
};
const NORTH_AMERICA = { ...EUROPE, easy: "green", intermediate: "blue" } as const;
// Japan, Korea and China: only "easy" differs
const EAST_ASIA = { ...EUROPE, easy: "green" } as const;
const EAST_ASIAN_ZONE = /^Asia\/(Tokyo|Seoul|Shanghai|Urumqi|Chongqing|Chungking|Harbin|Kashgar)$/;

// "America/" without the zones of Argentina and Chile, plus the older names a profile can still hold
const NORTH_AMERICAN_ZONE =
  /^(America\/(?!Argentina|Buenos_Aires|Catamarca|Cordoba|Jujuy|Mendoza|Santiago|Punta_Arenas|Coyhaique)|US\/|Canada\/|Australia\/|Pacific\/Auckland)/;

/** Grades and types are free text from OSM: "constructor" must not find the object's own. */
const own = <T,>(table: Record<string, T>, key: string | null) => (key !== null && Object.hasOwn(table, key) ? table[key] : undefined);

/** OSM stores a grade, not a colour. The day's time zone tells where it was: areas have no country yet. */
export function gradeOf(difficulty: string | null, timeZone: string) {
  const scheme = EAST_ASIAN_ZONE.test(timeZone) ? EAST_ASIA : NORTH_AMERICAN_ZONE.test(timeZone) ? NORTH_AMERICA : EUROPE;
  return COLOURS[own<Colour>(scheme, difficulty) ?? "unknown"];
}

// `long`: three characters need smaller text to stay inside the disc
const SIZES = {
  sm: { box: "size-6", text: "text-xs", long: "text-[0.625rem]" },
  md: { box: "size-8", text: "text-sm", long: "text-xs" },
};
type Look = { size?: keyof typeof SIZES; fresh?: boolean };

/** Most pistes in OSM have no number: a ski track stands in for it. */
const TRACK = "M15.5 2.5C6 6 17.5 9.5 11.5 13S7 18 10 21.5";
const numberOf = ({ ref }: Piste) => (ref && ref.length <= 3 ? ref : "");
/** The number of a named piste that is too long for its sign. An unnamed piste has it as its name. */
const numberBeside = (piste: Piste) => (piste.name && piste.ref && !numberOf(piste) ? t("day.pisteNumber", { ref: piste.ref }) : "");
const beside = (colour: string, piste: Piste) => [colour, numberBeside(piste)].filter(Boolean).join(" · ");

function Drawing({ path, className }: { path: string; className: string }) {
  return (
    <svg viewBox="0 0 24 24" className={`${className} fill-none stroke-current stroke-2`} strokeLinecap="round" strokeLinejoin="round">
      <path d={path} />
    </svg>
  );
}

/** A disc in the colour of the piste with its number, as on the slope. The text beside it says the colour. */
export function PisteSign({ piste, timeZone, size = "sm", fresh = false }: { piste: Piste; timeZone: string } & Look) {
  const ring = fresh ? "ring-new" : "ring-on-primary dark:ring-text-muted";
  const number = numberOf(piste);
  const { box, text, long } = SIZES[size];
  return (
    <span
      aria-hidden="true"
      className={`inline-grid shrink-0 place-items-center rounded-full leading-none font-bold whitespace-nowrap text-on-primary tabular-nums ring-2 ${ring} ${gradeOf(piste.difficulty, timeZone).sign} ${box} ${number.length > 2 ? long : text}`}
    >
      {number || <Drawing path={TRACK} className={size === "sm" ? "size-4" : "size-6"} />}
    </span>
  );
}

// Drawn for Slopelog on a 24 px grid
const LIFTS = {
  cabin: "M2 4.5 22 2.5M12 3.5V8M6.5 8h11A2.5 2.5 0 0 1 20 10.5V18a3.5 3.5 0 0 1-3.5 3.5h-9A3.5 3.5 0 0 1 4 18v-7.5A2.5 2.5 0 0 1 6.5 8ZM4 15h16M12 8v7",
  chair: "M2 4.5 22 2.5M12 3.5V13M4.5 10v9M19.5 10v9M4.5 13h15M2.5 19h19",
  bar: "M2 4.5 22 2.5M12 3.5V20M5 16.5c.5 2.5 3 3.5 7 3.5s6.5-1 7-3.5",
  platter: "M2 4.5 22 2.5M12 3.5V17M6 19.2a6 2.2 0 1 0 12 0a6 2.2 0 1 0-12 0",
  rope: "M2 18 22 9M9 14.8V7M9 9.5 14 12.5M9 2.8v.4",
  carpet: "M4.5 15.5 18 6.5a2.5 2.5 0 0 1 2.8 4.2L7.3 19.7a2.5 2.5 0 0 1-2.8-4.2ZM8 9.5l5-3.4",
  other: "M2 8 22 4M6 7.2V21M18 4.8V21M3.5 21h5M15.5 21h5",
};
const LIFT_TYPES: Record<string, { icon: keyof typeof LIFTS; text: string }> = {
  gondola: { icon: "cabin", text: t("lift.gondola") },
  cable_car: { icon: "cabin", text: t("lift.cableCar") },
  mixed_lift: { icon: "cabin", text: t("lift.mixed") },
  chair_lift: { icon: "chair", text: t("lift.chair") },
  "t-bar": { icon: "bar", text: t("lift.tBar") },
  "j-bar": { icon: "bar", text: t("lift.jBar") },
  platter: { icon: "platter", text: t("lift.platter") },
  drag_lift: { icon: "bar", text: t("lift.drag") },
  rope_tow: { icon: "rope", text: t("lift.rope") },
  magic_carpet: { icon: "carpet", text: t("lift.carpet") },
};
const liftType = (lift: Lift) => own(LIFT_TYPES, lift.type) ?? ({ icon: "other", text: "" } as const);

export function LiftSign({ lift, size = "sm", fresh = false }: { lift: Lift } & Look) {
  return (
    <span
      aria-hidden="true"
      className={`inline-grid shrink-0 place-items-center bg-bg-card text-text-primary ring-2 ${fresh ? "ring-new" : "ring-border-strong"} ${size === "sm" ? "size-6 rounded-md" : "size-8 rounded-lg"}`}
    >
      <Drawing path={LIFTS[liftType(lift).icon]} className={size === "sm" ? "size-4" : "size-5"} />
    </span>
  );
}

/** The same signs for the map, whose markers are plain elements. Hidden from screen readers: the lists say it. */
export function signElement(ride: Lift | Piste, timeZone: string): HTMLElement {
  const element = document.createElement("span");
  const isLift = "lift_id" in ride;
  const shape = isLift ? "rounded-md bg-bg-card text-text-primary" : `rounded-full text-on-primary ${gradeOf(ride.difficulty, timeZone).sign}`;
  element.className = `pointer-events-none grid size-7 place-items-center text-xs font-bold ring-2 ring-new ${shape}`;
  element.ariaHidden = "true";
  const number = isLift ? "" : numberOf(ride);
  if (number) element.textContent = number;
  else element.append(drawing(isLift ? LIFTS[liftType(ride).icon] : TRACK));
  return element;
}

/** `Drawing` without React. */
function drawing(path: string) {
  const namespace = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(namespace, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "size-5 fill-none stroke-current stroke-2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  const line = document.createElementNS(namespace, "path");
  line.setAttribute("d", path);
  svg.append(line);
  return svg;
}

const SHOWN = 6;

/** What was new, with its signs. A long name is cut after two lines: the run list has it in full. */
export function NewList({ day }: { day: Day }) {
  const ever = day.new.lifts + day.new.pistes > 0;
  const flag = ever ? "is_new_ever" : "is_new_season";
  const items = [
    ...day.runs.flatMap((run) => run.pistes.filter((ride) => ride[flag])).map((ride) => ({
      sign: <PisteSign piste={ride} timeZone={day.time_zone} size="md" fresh={ever} />,
      name: pisteName(ride),
      kind: beside(gradeOf(ride.difficulty, day.time_zone).text, ride),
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
    <ul className="grid grid-cols-2 gap-x-4 gap-y-3 pt-5">
      {shown.map(({ sign, name, kind }, index) => (
        <li key={index} className="flex min-w-0 items-center gap-2.5 leading-tight">
          {sign}
          <span className="min-w-0">
            <span className="line-clamp-2 text-[0.9375rem] font-semibold">{name}</span>
            {kind && <span className="block text-xs text-text-muted">{kind}</span>}
          </span>
        </li>
      ))}
      {shown.length < items.length && (
        <li className="self-center text-text-muted">{t("day.moreNew", { count: items.length - shown.length })}</li>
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
  const text = beside(gradeOf(piste.difficulty, timeZone).text, piste);
  return (
    <li className={row}>
      <PisteSign piste={piste} timeZone={timeZone} />
      <span className={words}>
        <span className="font-semibold">{pisteName(piste)}</span> {text && <span className="text-xs text-text-muted">{text}</span>} <Tag ride={piste} />
      </span>
    </li>
  );
}
