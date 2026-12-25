/** The link one level up, to the parent of a page. */
import type { MouseEvent } from "react";
import { Link, useNavigate } from "react-router";

/** The path of every history entry this page has shown, by React Router's index. Empty after a reload. */
const paths: (string | undefined)[] = [];
/** On the way back: a second tap would skip the parent. */
let going = false;

const index = (): number | undefined => window.history.state?.idx;
/** Without query, hash and a slash at the end. */
const bare = (to: string) => to.replace(/[?#].*/, "").replace(/(.)\/$/, "$1");

/** For App, on every change of the address. */
export function remember(pathname: string) {
  going = false;
  const at = index();
  if (at !== undefined) paths[at] = bare(pathname);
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
export function Up({ to, label, map = false }: { to: string; label: string; map?: boolean }) {
  const navigate = useNavigate();
  const click = (event: MouseEvent) => {
    // A modified click is the browser's: a new tab or window
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const at = index();
    if (at === undefined || paths[at - 1] !== bare(to)) return;
    event.preventDefault();
    if (!going) void navigate(-1);
    going = true;
  };
  return (
    <Link to={to} onClick={click} className={`${base} ${map ? onMap : "-ml-2"}`}>
      <svg aria-hidden="true" viewBox="0 0 24 24" className="size-4 shrink-0 fill-none stroke-current stroke-2" strokeLinecap="round" strokeLinejoin="round">
        <path d="m15 5-7 7 7 7" />
      </svg>
      <span className="min-w-0">{label}</span>
    </Link>
  );
}
