import { type ReactNode, useEffect, useRef, useSyncExternalStore } from "react";
import { Link, useLocation } from "react-router";

import { t } from "../messages";
import { Mark } from "./Mark";

export const SIGNPOST = "M12 3v2M12 11v2M12 19v2M9 21h6M6 5h11l3 3-3 3H6ZM18 13H7l-3 3 3 3h11Z";
export const TICKET = "M3 6h18v4a2 2 0 000 4v4H3v-4a2 2 0 000-4zM15 7v1m0 3.5v1m0 3.5v1";

// A screen gets its place here in the change that builds it. `at`: the paths that belong to it. `of`: the place is only
// in the rail, and in the bar its paths belong to the place named here
const PLACES = [
  { to: "/", at: /^\/(days\/\d{1,15}(\/(fix|pistes))?\/?|season\/?)?$/, label: t("nav.days"), stroke: "stroke-2", icon: <path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01" /> },
  // A calendar sheet
  { to: "/season", at: /^\/season\/?$/, label: t("nav.season"), stroke: "stroke-2", of: "/", icon: <path d="M4 5h16v16H4ZM4 10h16M8 3v4M16 3v4" /> },
  // A suitcase
  { to: "/trips", at: /^\/trips(\/\d{1,15})?\/?$/, label: t("more.trips"), stroke: "stroke-2", of: "/more", icon: <path d="M3 8h18v12H3ZM9 8V4h6v4M8 8v12M16 8v12" /> },
  { to: "/areas", at: /^\/areas(\/.*)?$/, label: t("nav.areas"), stroke: "stroke-2", icon: <path d="M3 19 9.5 7l4.5 8 2.5-4L21 19Z" /> },
  // A medal on its ribbon
  { to: "/areas/badges", at: /^\/areas\/badges\/?$/, label: t("badges.title"), stroke: "stroke-2", of: "/areas", icon: <path d="m8 3 4 6 4-6M6 15a6 6 0 1 0 12 0a6 6 0 1 0-12 0" /> },
  // A podium
  { to: "/areas/most-ridden", at: /^\/areas\/most-ridden\/?$/, label: t("nav.most"), stroke: "stroke-2", of: "/areas", icon: <path d="M3 20h18M3 20v-6h6M9 20V8h6v12M15 20v-9h6v9" /> },
  // A signpost
  { to: "/next", at: /^\/next\/?$/, label: t("nav.next"), stroke: "stroke-2", icon: <path d={SIGNPOST} /> },
  { to: "/passes", at: /^\/passes(\/(without|new|compare|next|\d{1,15}(\/edit)?))?\/?$/, label: t("nav.passes"), stroke: "stroke-2", icon: <path d={TICKET} /> },
  // Three dots, as thick as they are wide
  { to: "/more", at: /^\/(more|feedback|import|trips(\/\d{1,15})?|settings(\/(deleted-days|strava))?)\/?$/, label: t("nav.more"), stroke: "stroke-[3.5]", icon: <path d="M5 12h.01M12 12h.01M19 12h.01" /> },
];

// As the style sheet's `min-[992px]`
const RAIL = "(min-width: 992px)";
const query = () => window.matchMedia?.(RAIL);
function subscribe(change: () => void) {
  const rail = query();
  rail?.addEventListener?.("change", change);
  return () => rail?.removeEventListener?.("change", change);
}

function Icon({ stroke, children }: { stroke: string; children: ReactNode }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className={`size-6 fill-none stroke-current ${stroke}`} strokeLinecap="round" strokeLinejoin="round">
      {children}
    </svg>
  );
}

/** The link stays where it is when its own screen is tapped, so the focus is moved as on any other tap. */
export const focusHeading = () => document.querySelector<HTMLElement>("main h1")?.focus({ preventScroll: true });

/** "/more/" shows the same screen as "/more". */
const isShown = (pathname: string, to: string) => (pathname.replace(/\/$/, "") || "/") === to;

/** A bar at the bottom of the window; a rail at its left from 992 px, which has four places more. */
export function Nav() {
  const { pathname } = useLocation();
  const rail = useSyncExternalStore(subscribe, () => query()?.matches);
  const places = PLACES.filter((place) => rail || !place.of);
  // A path that has a place of its own in the rail is marked there, not at the one that holds it in the bar
  const moved = places.find((place) => place.of && place.at.test(pathname))?.of;
  const list = useRef<HTMLUListElement>(null);
  // With large text in a low window the rail scrolls: the marked place is brought into it, the page stays
  const marked = places.findIndex((place) => place.at.test(pathname) && place.to !== moved);
  useEffect(() => {
    if (rail) list.current?.children[marked]?.scrollIntoView?.({ block: "nearest" });
  }, [marked, rail]);
  return (
    <nav
      aria-label={t("nav.title")}
      className="fixed inset-x-0 bottom-0 z-10 h-[calc(4rem+env(safe-area-inset-bottom))] border-t border-border bg-bg-card pb-[env(safe-area-inset-bottom)] min-[992px]:top-0 min-[992px]:right-auto min-[992px]:h-auto min-[992px]:w-24 min-[992px]:border-t-0 min-[992px]:border-r min-[992px]:overflow-y-auto min-[992px]:pt-4"
    >
      <div className="hidden justify-center pb-3 min-[992px]:flex">
        <Mark alt={t("app.name")} />
      </div>
      <ul ref={list} className="flex h-full min-[992px]:h-auto min-[992px]:flex-col">
        {places.map(({ to, at, label, stroke, icon }) => (
          <li key={to} className="flex-1">
            <Link
              to={to}
              aria-current={at.test(pathname) && to !== moved ? "page" : undefined}
              onClick={() => isShown(pathname, to) && focusHeading()}
              className="flex h-full flex-col items-center justify-center gap-1 text-[length:min(0.75rem,5vw)] leading-tight whitespace-nowrap text-text-secondary [&:not(:lang(en))]:px-0.5 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link aria-[current=page]:font-bold aria-[current=page]:text-link min-[992px]:h-14"
            >
              <Icon stroke={stroke}>{icon}</Icon>
              {label}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}
