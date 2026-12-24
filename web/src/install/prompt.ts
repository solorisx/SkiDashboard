/**
 * Installing the client: what this browser offers and when the Days page says so. In the first load; what is seen comes
 * in a part of its own (InstallHint, InstallRow, Steps).
 */
import { createElement, useEffect, useState, useSyncExternalStore } from "react";

/** Chrome's offer, kept for the tap. */
type Offer = Event & { prompt: () => Promise<unknown>; userChoice: Promise<{ outcome: "accepted" | "dismissed" }> };
/** `first`: the day of the first use. `shown`: the days the card was on the screen. */
type Kept = { first: string; shown: string[]; closed?: boolean };

const KEY = "slopelog-install";
const DAYS_SHOWN = 3;

let offer: Offer | null = null;
let asked = false;
let installed = false;
let part: typeof import("./InstallRow") | null = null;
let version = 0;
const listeners = new Set<() => void>();

function changed() {
  version += 1;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

/** Draws the caller again when an offer comes or goes, or the part arrives. */
export const useInstallState = () => useSyncExternalStore(subscribe, () => version);

const matches = (query: string) => typeof window.matchMedia === "function" && window.matchMedia(query).matches;

/**
 * "offer": the browser asks on a tap. "iphone": by the steps. "menu": the browser's question was refused, and only its
 * menu is left. Null: installed, or not possible.
 */
export function way(): "offer" | "iphone" | "menu" | null {
  const standalone = matches("(display-mode: standalone)") || (navigator as { standalone?: boolean }).standalone === true;
  if (installed || standalone) return null;
  if (offer) return asked ? "menu" : "offer";
  return /iPhone|iPod/.test(navigator.userAgent) ? "iphone" : null;
}

/** Only from a tap: the browser refuses otherwise. */
export async function install(): Promise<void> {
  if (!offer || asked) return;
  const shown = offer;
  asked = true;
  await shown.prompt();
  if ((await shown.userChoice).outcome === "accepted") installed = true;
  changed();
}

/** Null without storage: then nothing is ever shown, as it couldn't be remembered. */
function read(): Kept | null {
  try {
    const kept = JSON.parse(localStorage.getItem(KEY) ?? "null") as Kept | null;
    if (kept) return kept;
    const first = { first: new Date().toDateString(), shown: [] };
    localStorage.setItem(KEY, JSON.stringify(first));
    return first;
  } catch {
    return null;
  }
}

function write(change: (kept: Kept) => Partial<Kept>) {
  const kept = read();
  if (!kept) return;
  try {
    localStorage.setItem(KEY, JSON.stringify({ ...kept, ...change(kept) }));
  } catch {
    // As above
  }
}

export const close = () => write(() => ({ closed: true }));

export const countShown = () => write(({ shown }) => ({ shown: [...new Set([...shown, new Date().toDateString()])] }));

/** A phone, not closed, from the second day of use, on three days at most. */
function due(): boolean {
  const kept = read();
  if (!kept || kept.closed || !matches("(pointer: coarse) and (max-width: 599px), (pointer: coarse) and (max-height: 599px)")) return false;
  const today = new Date().toDateString();
  return kept.first !== today && (kept.shown.includes(today) || kept.shown.length < DAYS_SHOWN);
}

function load() {
  if (part) return;
  import("./InstallRow").then(
    (loaded) => {
      part = loaded;
      changed();
    },
    // Offline or after a new version: the next start
    () => {},
  );
}

/** The browser's bar takes the colour of the page, whatever changes the theme. */
function paintBar() {
  const root = document.documentElement;
  const paint = () => {
    const page = getComputedStyle(root).getPropertyValue("--sl-bg-page").trim();
    if (page) document.querySelector('meta[name="theme-color"]')?.setAttribute("content", page);
  };
  paint();
  new MutationObserver(paint).observe(root, { attributeFilter: ["class"] });
}

/** Before the first render: the browser makes its offer once, and early. */
export function startInstall(): void {
  paintBar();
  read();
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    offer = event as Offer;
    asked = false;
    load();
    changed();
  });
  window.addEventListener("appinstalled", () => {
    installed = true;
    changed();
  });
  if (way()) load();
}

/** The card of the Days page. Decided when the list is first drawn: a card that came later would move it. */
export function InstallCard() {
  const [Card] = useState(() => {
    const possible = way();
    // Asked first, so that the day counts as used also when there is no card
    const now = due();
    return part && now && (possible === "offer" || possible === "iphone") ? part.InstallHint : null;
  });
  return Card && createElement(Card);
}

/** The row under More, for as long as installing is possible. */
export function InstallEntry() {
  useInstallState();
  const possible = way() !== null;
  useEffect(() => {
    if (possible) load();
  }, [possible]);
  return possible && part ? createElement(part.InstallRow) : null;
}
