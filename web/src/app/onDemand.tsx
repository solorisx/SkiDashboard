/** Screens that aren't part of the first load: how they are shown, and when they are asked for. */
import { type QueryClient, queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { isValidElement, type ReactNode, useEffect } from "react";
import { matchRoutes, type RouteObject, useParams } from "react-router";

import { reloadOnceAnswered } from "../api/client";
import { dayQuery } from "../api/days";
import { meQuery } from "../api/me";
import { t } from "../messages";
import { Failed, Heading, Loading, Page } from "./ui";
import type { Parent } from "./up";

// A new screen that isn't part of the first load: its import here, and in routes.tsx an `OnDemand` naming it as the
// route's element itself (or an element with its name as `part`, as `FixRoute` and `CheckRoute`), or a start on its address doesn't load it
// early
export const PARTS = {
  day: () => import("../days/DayPage"),
  areas: () => import("../areas/areaScreens"),
  season: () => import("../season/SeasonPage"),
  next: () => import("../next/NextPage"),
  passes: () => import("../passes/screens"),
  feedback: () => import("../feedback/FeedbackPage"),
  import: () => import("../import/ImportPage"),
  fix: () => import("../fix/FixPage"),
  check: () => import("../check/CheckPage"),
  welcome: () => import("../days/Welcome"),
  settings: () => import("../settings/SettingsPage"),
  trips: () => import("../trips/screens"),
};

type Name = keyof typeof PARTS;
type Loaded<N extends Name> = Awaited<ReturnType<(typeof PARTS)[N]>>;

const partQuery = <N extends Name>(part: N) =>
  queryOptions({
    queryKey: ["screen", part],
    queryFn: PARTS[part] as () => Promise<Loaded<N>>,
    staleTime: Infinity,
    gcTime: Infinity,
    structuralSharing: false,
    retry: false,
  });

/**
 * Without a `title` there is no heading until the screen draws its own. `up`: for a screen that draws its link one level
 * up itself, the same while it isn't there.
 */
type Props<N extends Name> = { part: N; title?: string; up?: Parent | undefined; show: (loaded: Loaded<N>) => ReactNode };

function Part<N extends Name>({ part, title, up, show }: Props<N>) {
  const loaded = useQuery(partQuery(part));
  if (loaded.data) return show(loaded.data);
  // Another import first; if the browser keeps its failure, a reload
  const retry = async () => {
    if (!(await loaded.refetch()).data) await reloadOnceAnswered();
  };
  const failed = loaded.isError && <Failed page={!title} error={loaded.error} retry={() => void retry()} />;
  // As the screen itself shows it while it loads
  if (!title) return failed || up ? <Page up={up}>{failed || <Loading />}</Page> : <Loading />;
  return (
    <Page up={up}>
      <Heading title={title} className="text-2xl font-bold">
        {title}
      </Heading>
      {failed || <Loading />}
    </Page>
  );
}

/** A screen of a part; until the part is there, its title and "Loading…". */
export function OnDemand<N extends Name>(props: Props<N>) {
  // Its own heading for each part, which takes the focus
  return <Part key={props.part} {...props} />;
}

const showDay = (day: Loaded<"day">) => <day.DayPage />;

/** The page of one day: its figures are asked for along with the screen, not after it. */
export function DayRoute({ part }: { part: "day" }) {
  const { id = "" } = useParams();
  const client = useQueryClient();
  useEffect(() => {
    if (/^\d{1,15}$/.test(id)) void client.prefetchQuery(dayQuery(Number(id)));
  }, [client, id]);
  return <OnDemand part={part} up={{ to: "/", label: t("days.title") }} show={showDay} />;
}

// A wait first: a browser can be idle between the answer to `/me` and the screen's own requests
function whenIdle(run: () => void) {
  setTimeout(() => {
    // Not on an iPhone
    if ("requestIdleCallback" in window) window.requestIdleCallback(run, { timeout: 2000 });
    else run();
  }, 200);
}

/**
 * Asks for parts before they are tapped: at once the one of the address the app is started with, those of a day, Areas
 * and Next when the first screen is at rest, and the one of a tab as a finger or the mouse goes down on it.
 * A part that doesn't come is asked for again when its screen is opened.
 */
export function loadEarly(client: QueryClient, routes: RouteObject[]) {
  const load = (part: Name | undefined) => part && void client.prefetchQuery(partQuery(part));
  const partAt = (pathname: string) => {
    const element = matchRoutes(routes, pathname, "/app")?.at(-1)?.route.element;
    return isValidElement<{ part?: Name }>(element) ? element.props.part : undefined;
  };
  load(partAt(window.location.pathname));

  document.addEventListener("pointerdown", ({ target }) => {
    const tab = target instanceof Element ? target.closest<HTMLAnchorElement>("nav a") : null;
    if (tab) load(partAt(tab.pathname));
  });

  // Not asked for by a tap or an address, so not where the user saves data
  if ((navigator as { connection?: { saveData?: boolean } }).connection?.saveData) return;

  // The screen's requests come first: until `/me` is answered there are none to wait for
  const atRest = () => client.getQueryData(meQuery.queryKey) !== undefined && !client.isFetching();
  let waiting = false;
  const stop = client.getQueryCache().subscribe(() => {
    if (waiting || !atRest()) return;
    waiting = true;
    whenIdle(() => {
      waiting = false;
      if (!atRest()) return;
      stop();
      load("day");
      load("areas");
      load("next");
    });
  });
}
