import type { Day } from "../api/days";
import { formatNumber } from "../format";
import { t } from "../messages";

export type Run = Day["runs"][number];
export type Lift = Run["lifts"][number];
export type Piste = Run["pistes"][number];

export const liftName = (lift: Lift) => lift.name ?? t("day.unnamedLift");
type Named = Pick<Piste, "name" | "ref" | "place">;
// Whole sentences, one for each way in which a lift names a piste
const PLACES = { from: "day.pisteFrom", to: "day.pisteTo", near: "day.pisteNear" } as const;
/** A piste without name and number is called after a lift, if the server knows one near it. */
export const pisteName = ({ name, ref, place }: Named) =>
  name ?? (ref ? t("day.pisteNumber", { ref }) : place ? t(PLACES[place.kind], { lift: place.lift }) : t("day.unnamedPiste"));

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

type Scheme = "europe" | "northAmerica" | "eastAsia";
const SCHEMES: Record<Scheme, Record<string, Colour>> = { europe: EUROPE, northAmerica: NORTH_AMERICA, eastAsia: EAST_ASIA };

/** By a time zone, which a day has. */
export const schemeOf = (timeZone: string): Scheme =>
  EAST_ASIAN_ZONE.test(timeZone) ? "eastAsia" : NORTH_AMERICAN_ZONE.test(timeZone) ? "northAmerica" : "europe";

/** By a place, which is all an area has. Boxes that agree with `schemeOf` where ski areas are. */
export function schemeAt(lon: number, lat: number): Scheme {
  if ((lon < -50 && lat > 14) || (lon > 110 && lat < -10)) return "northAmerica";
  // The box without the Himalaya
  if (lon >= 80 && lon <= 146 && lat >= 18 && lat <= 46 && !(lon < 88 && lat < 36)) return "eastAsia";
  return "europe";
}

/** OSM stores a grade, not a colour. Where it is tells which: areas have no country yet. */
export function gradeOf(difficulty: string | null, scheme: Scheme) {
  const key = own<Colour>(SCHEMES[scheme], difficulty) ?? "unknown";
  return { key, ...COLOURS[key] };
}

// `long`: three characters need smaller text to stay inside the disc
const SIZES = {
  sm: { box: "size-6", text: "text-xs", long: "text-[0.625rem]" },
  md: { box: "size-8", text: "text-sm", long: "text-xs" },
};
type Look = { size?: keyof typeof SIZES; fresh?: boolean };

/** Most pistes in OSM have no number: a ski track stands in for it. */
export const TRACK = "M15.5 2.5C6 6 17.5 9.5 11.5 13S7 18 10 21.5";
const numberOf = ({ ref }: Pick<Piste, "ref">) => (ref && ref.length <= 3 ? ref : "");
/** The number of a named piste that is too long for its sign. An unnamed piste has it as its name. */
const numberBeside = (piste: Pick<Piste, "name" | "ref">) => (piste.name && piste.ref && !numberOf(piste) ? t("day.pisteNumber", { ref: piste.ref }) : "");
/** The length of a piste without name and number, which tells two apart; "" under 50 m, which would read as zero. */
const lengthOf = ({ name, ref, length }: Pick<Piste, "name" | "ref" | "length">) =>
  !name && !ref && length && length >= 50 ? t("stat.kilometres", { kilometres: formatNumber(length / 1000, 1) }) : "";
/** The line beside or below a piste's name: its colour, then what else tells it from others. */
export const beside = (colour: string, piste: Pick<Piste, "name" | "ref" | "length">) =>
  [colour, numberBeside(piste), lengthOf(piste)].filter(Boolean).join(" · ");

function Drawing({ path, className }: { path: string; className: string }) {
  return (
    <svg viewBox="0 0 24 24" className={`${className} fill-none stroke-current stroke-2`} strokeLinecap="round" strokeLinejoin="round">
      <path d={path} />
    </svg>
  );
}

/** A disc in the colour of the piste with its number, as on the slope. The text beside it says the colour. */
export function PisteSign({ piste, scheme, size = "sm", fresh = false }: { piste: Pick<Piste, "ref" | "difficulty">; scheme: Scheme } & Look) {
  const ring = fresh ? "ring-new" : "ring-on-primary dark:ring-text-muted";
  const number = numberOf(piste);
  const { box, text, long } = SIZES[size];
  return (
    <span
      aria-hidden="true"
      className={`inline-grid shrink-0 place-items-center rounded-full leading-none font-bold whitespace-nowrap text-on-primary tabular-nums ring-2 ${ring} ${gradeOf(piste.difficulty, scheme).sign} ${box} ${number.length > 2 ? long : text}`}
    >
      {number || <Drawing path={TRACK} className={size === "sm" ? "size-4" : "size-6"} />}
    </span>
  );
}

// Drawn for Slopelog on a 24 px grid
export const LIFTS = {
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
/** The type as a list groups it: every type without its own sign is one. */
export const liftKind = ({ type }: Pick<Lift, "type">) => (own(LIFT_TYPES, type) ? (type as string) : "other");
export const liftType = (lift: Pick<Lift, "type">) => own(LIFT_TYPES, lift.type) ?? ({ icon: "other", text: "" } as const);

export function LiftSign({ lift, size = "sm", fresh = false }: { lift: Pick<Lift, "type"> } & Look) {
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
export function signElement(ride: Lift | Pick<Piste, "ref" | "difficulty">, timeZone: string, ring = "ring-new"): HTMLElement {
  const element = document.createElement("span");
  const isLift = "lift_id" in ride;
  const shape = isLift ? "rounded-md bg-bg-card text-text-primary" : `rounded-full text-on-primary ${gradeOf(ride.difficulty, schemeOf(timeZone)).sign}`;
  element.className = `pointer-events-none grid size-7 place-items-center text-xs font-bold ring-2 ${ring} ${shape}`;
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
