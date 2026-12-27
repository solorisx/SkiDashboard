/** The link one level up, to the parent of a page. */
import type { MouseEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router";

import { t } from "../messages";
import { Group } from "./Nav";

export type Parent = {
  to: string;
  label: string;
  /** The page knows that the entry before is the parent, also after a reload. */
  behind?: boolean | undefined;
  /** Where it isn't: the parent takes this page's place, as with "Cancel". */
  replace?: boolean;
};

/**
 * The parent of each page below the places, where `Page` shows the link by itself (the pages of a day draw their
 * own). A page with a place of its own has none: `Group` (app/Nav.tsx) is there. `$1` is the first group of the path.
 * A page that knows better passes `up` to `Page`.
 */
const PARENTS: [RegExp, string, string][] = [
  [/^\/areas\/\d{1,15}$/, "/areas", t("areas.title")],
  [/^(\/areas\/\d{1,15})\/days$/, "$1", t("area.title")],
  [/^(\/areas\/\d{1,15})\/(lifts|pistes)\/\d{1,15}$/, "$1", t("area.title")],
  [/^\/passes\/(new|without|compare|next|\d{1,15})$/, "/passes", t("passes.title")],
  [/^(\/passes\/\d{1,15})\/edit$/, "$1", t("pass.yours")],
  [/^\/trips\/\d{1,15}$/, "/trips", t("trips.title")],
  [/^\/(import|settings|feedback)$/, "/more", t("nav.more")],
  [/^\/settings\/[^/]+$/, "/settings", t("more.settings")],
];

export function parentOf(pathname: string): Parent | undefined {
  const path = bare(pathname);
  const found = PARENTS.find(([at]) => at.test(path));
  if (!found) return undefined;
  const [at, to, label] = found;
  return { to: to === "$1" ? path.replace(at, to) : to, label };
}

/** The link of the address that is shown, where it has a parent; else the row of places, where it has one of its own. */
export function PageUp() {
  const parent = parentOf(useLocation().pathname);
  return parent ? <Up {...parent} /> : <Group linked />;
}

/** The path of every history entry this page has shown, by React Router's index. Empty after a reload. */
const paths: (string | undefined)[] = [];
/** The query of each. */
const queries: (string | undefined)[] = [];
/** On the way back: a second tap would skip the parent. */
let going = false;

const index = (): number | undefined => window.history.state?.idx;
/** Without query, hash and a slash at the end. */
const bare = (to: string) => to.replace(/[?#].*/, "").replace(/(.)\/$/, "$1");

/** For App, on every change of the address. */
export function remember(pathname: string) {
  going = false;
  const at = index();
  if (at === undefined) return;
  paths[at] = bare(pathname);
  queries[at] = window.location.search;
}

/** The query of the entry before, where that is `to`. */
export function previous(to: string): string | undefined {
  const at = index();
  return at !== undefined && paths[at - 1] === bare(to) ? queries[at - 1] : undefined;
}

/** A plain tap goes back where the entry before is `to`, or `behind` says so. Any other tap is left to the link. */
export function useBack() {
  const navigate = useNavigate();
  return (event: MouseEvent, to: string, behind = false) => {
    // A modified click is the browser's: a new tab or window
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const at = index();
    if (at === undefined || !(behind || paths[at - 1] === bare(to))) return;
    event.preventDefault();
    if (!going) void navigate(-1);
    going = true;
  };
}

const base =
  "inline-flex min-h-11 max-w-full items-center gap-1 rounded-lg pr-3 pl-2 font-semibold text-link focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
// Over the top left corner of the map, clear of the zoom buttons; without a map it is the first line of the page
const onMap =
  "mt-2 ml-2 [main:has(.hero)_&]:absolute [main:has(.hero)_&]:top-[8px] [main:has(.hero)_&]:left-[8px] [main:has(.hero)_&]:z-[1] [main:has(.hero)_&]:m-0 [main:has(.hero)_&]:max-w-[calc(100%-72px)] [main:has(.hero)_&]:bg-bg-card [main:has(.hero)_&]:shadow-lg";

/**
 * A plain tap goes back where the entry before is the parent, so that place, filters and season stay. Else it opens
 * `to`. `map`: on a page with a map at the top, whose `main` is `relative`.
 */
export function Up({ to, label, behind = false, replace = false, map = false }: Parent & { map?: boolean }) {
  const back = useBack();
  const click = (event: MouseEvent) => back(event, to, behind);
  return (
    <Link to={to} replace={replace} onClick={click} className={`${base} ${map ? onMap : "-ml-2"}`}>
      <svg aria-hidden="true" viewBox="0 0 24 24" className="size-4 shrink-0 fill-none stroke-current stroke-2" strokeLinecap="round" strokeLinejoin="round">
        <path d="m15 5-7 7 7 7" />
      </svg>
      <span className="min-w-0">{label}</span>
    </Link>
  );
}
