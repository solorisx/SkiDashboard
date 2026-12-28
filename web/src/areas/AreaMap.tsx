import type { UseQueryResult } from "@tanstack/react-query";
import { type Ref, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Link } from "react-router";

import type { MapConfig } from "../api/days";
import { beside, LiftSign, pisteName, PisteSign } from "../lines/signs";
import { MapBox } from "../map/MapBox";
import { t } from "../messages";
import type { AreaData, drawArea } from "./drawArea";
import { firstRidden, type Period, searchOf, when } from "./period";
import { keyOf, type Line } from "./pistes";

// Loaded on an area page only: with the map's library it is by far the largest part
const load = () => import("./drawArea");

type Handle = ReturnType<typeof drawArea>;
type Query = Pick<UseQueryResult, "data" | "errorUpdateCount">;
/** Lights the line of the row pointed at, none for null. The open card's line is lit again after it. */
export type Point = (key: string | null) => void;

/** What the card says of a line: since when it is ridden, how far it got, or that it is left. */
function status(line: Line, period: Period) {
  if (line.firstRidden) return firstRidden(period, line.firstRidden);
  if (line.share) return t("area.share", { share: line.share });
  return period ? t("line.noneSeason", { when: when(period) }) : t("line.none");
}

/**
 * Keeps the card above the map's credits, which must stay visible: their height depends on the width, the text and
 * whether they are open. Returns the clean-up.
 */
function above(card: HTMLElement | null, container: HTMLElement) {
  const credits = container.querySelector(".maplibregl-ctrl-bottom-right");
  const wrapper = card?.parentElement;
  if (!card || !wrapper || !credits) return undefined;
  const observer = new ResizeObserver(() => {
    card.style.bottom = `${wrapper.getBoundingClientRect().bottom - credits.getBoundingClientRect().top + 4}px`;
  });
  observer.observe(credits);
  // Also when the card opens or its text grows: larger text moves the credits without changing their size
  observer.observe(card);
  return () => observer.disconnect();
}

const focusRing = "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link";

/** The tapped line, at the foot of the map. */
function Card({ line, scheme, period, close }: { line: Line; scheme: AreaData["scheme"]; period: Period; close: () => void }) {
  const isLift = "lift" in line;
  const name = isLift ? line.name || t("day.unnamedLift") : pisteName({ ...line.piste, name: line.name });
  // Only such a piste says its length here
  const unnamed = !isLift && !line.name && !line.piste.ref;
  return (
    // Where large text leaves no room, the sign and the arrow go: the words stay
    <div className="@container pointer-events-auto flex items-stretch rounded-xl border border-border bg-bg-card shadow-lg">
      <Link to={`${isLift ? "lifts" : "pistes"}/${line.id}${searchOf(period)}`} className={`flex min-w-0 flex-1 items-center gap-[12px] rounded-l-xl py-2 pl-[12px] ${focusRing}`}>
        <span className="hidden shrink-0 @[14rem]:flex">
          {isLift ? <LiftSign lift={line.lift} /> : <PisteSign piste={line.piste} scheme={scheme} />}
        </span>
        <span className="min-w-0 flex-1">
          <span className="line-clamp-2 leading-snug font-semibold">{name}</span>
          <span className="block text-xs text-text-muted">{[unnamed ? beside("", line.piste) : "", status(line, period)].filter(Boolean).join(" · ")}</span>
        </span>
        {/* Says that the card opens a page */}
        <svg aria-hidden="true" viewBox="0 0 24 24" className="hidden size-4 shrink-0 fill-none stroke-current stroke-2 text-text-muted @[14rem]:block" strokeLinecap="round" strokeLinejoin="round">
          <path d="m9 5 7 7-7 7" />
        </svg>
      </Link>
      <button type="button" aria-label={t("map.close")} onClick={close} className={`grid min-h-11 w-[44px] shrink-0 place-items-center rounded-r-xl text-text-muted ${focusRing}`}>
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 fill-none stroke-current stroke-2" strokeLinecap="round">
          <path d="M6 6l12 12M18 6 6 18" />
        </svg>
      </button>
    </div>
  );
}

/**
 * The area as a piste map at the top of the page: what is ridden is filled, what is left is empty. The list below
 * holds the same as text. `data` is missing until the rides are known; `onFail` tells the page that there is no map.
 */
export function AreaMap({
  data,
  queries,
  period,
  onFail,
  ref,
}: {
  ref?: Ref<Point>;
  data: AreaData | undefined;
  queries: [Query, ...Query[]];
  period: Period;
  onFail: (failed: boolean) => void;
}) {
  // While the other period loads the map stays as it is: a new one would jump
  const [kept, setKept] = useState(data);
  if (data && data !== kept) setKept(data);
  const [selected, setSelected] = useState<string | null>(null);
  const handle = useRef<Handle>(undefined);
  const latest = useRef(kept);
  const chosenKey = useRef(selected);
  const pointed = useRef<string | null>(null);
  const card = useRef<HTMLOutputElement>(null);
  const title = kept && t("map.areaTitle", { area: kept.geometry.name });

  const relight = useCallback(() => handle.current?.light(pointed.current ?? chosenKey.current), []);
  useImperativeHandle(
    ref,
    () => (key) => {
      pointed.current = key;
      relight();
    },
    [relight],
  );
  useEffect(() => {
    latest.current = kept;
    if (kept) handle.current?.update(kept);
    // Other lines: the row pointed at may be gone
    pointed.current = null;
    relight();
  }, [kept, relight]);
  useEffect(() => {
    chosenKey.current = selected;
    relight();
  }, [selected, relight]);

  const draw = useCallback(
    ({ drawArea }: Awaited<ReturnType<typeof load>>, container: HTMLElement, config: MapConfig, dark: boolean, fail: () => void, drawn: () => void) => {
      const made = drawArea(container, { title: title!, data: latest.current!, config, dark, onTap: setSelected }, fail, drawn);
      made.light(pointed.current ?? chosenKey.current);
      handle.current = made;
      const unstack = above(card.current, container);
      return () => {
        unstack?.();
        handle.current = undefined;
        made.remove();
      };
    },
    [title],
  );

  const line = selected ? kept?.lines.find((one) => keyOf(one) === selected) : undefined;
  /** The focus does not stay on a card that goes. */
  const close = useCallback(() => {
    if (card.current?.contains(document.activeElement)) card.current.parentElement?.querySelector("canvas")?.focus();
    setSelected(null);
  }, []);
  useEffect(() => {
    if (!line) return;
    const escape = (event: KeyboardEvent) => event.key === "Escape" && close();
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [line, close]);

  return (
    <MapBox
      load={load}
      queries={queries}
      ready={Boolean(kept)}
      empty={kept?.lines.length === 0}
      draw={draw}
      onFail={onFail}
    >
      {/* Above the 20 px the sheet covers until the credits are measured, and beside the zoom buttons */}
      <output ref={card} className="pointer-events-none absolute right-[56px] bottom-7 left-[8px] z-[1] max-w-sm">
        {line && kept && <Card line={line} scheme={kept.scheme} period={period} close={close} />}
      </output>
    </MapBox>
  );
}
