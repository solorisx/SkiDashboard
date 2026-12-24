/**
 * Installing the client: what this browser offers and when the Days page says so. In the first load; what is seen comes
 * in a part of its own (InstallHint, InstallRow, Steps).
 */
import { createElement, useState, useSyncExternalStore } from "react";

import { marked } from "../offline/wipe";

/** Chrome's offer, kept for the tap. */
export type Offer = Event & { prompt: () => Promise<unknown>; userChoice: Promise<{ outcome: "accepted" | "dismissed" }> };
/** `first`: the day of the first use. `shown`: the days the card was on the screen. Once over, only that is kept. */
export type Kept = { first: string; shown: string[] };

export const KEY = "slopelog-install";
/** Closed, or shown often enough. Says nothing about a person, so it stays when a session ends (offline/wipe.ts). */
export const OVER = "over";

/** What the browser has said in this page load. The card and the row change it on a tap. */
export const browser = { offer: null as Offer | null, asked: false, installed: false };
let part: typeof import("./InstallRow") | null = null;
const listeners = new Set<() => void>();

export function changed() {
  listeners.forEach((listener) => listener());
}

export function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

/**
 * "offer": the browser asks on a tap. "iphone": by the steps. "menu": the browser's question was refused, and only its
 * menu is left. Null: installed, or not possible.
 */
export function way(): "offer" | "iphone" | "menu" | null {
  const standalone = window.matchMedia?.("(display-mode: standalone)").matches || (navigator as { standalone?: boolean }).standalone === true;
  if (browser.installed || standalone) return null;
  if (browser.offer) return browser.asked ? "menu" : "offer";
  // Safari and the browsers that can add to the home screen name it; a page shown inside another app doesn't
  return /iPhone.*Safari\//.test(navigator.userAgent) ? "iphone" : null;
}

/**
 * Keeps the day of the first use. Without storage nothing is kept, and then nothing is ever shown. Nothing either while
 * signed out here (offline/signOut.ts): the device has been cleared.
 */
function record() {
  try {
    if (!marked() && !localStorage.getItem(KEY)) localStorage.setItem(KEY, JSON.stringify({ first: new Date().toDateString(), shown: [] }));
  } catch {
    // As above
  }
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
  const bar = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
  if (!bar) return;
  const paint = () => (bar.content = getComputedStyle(root).getPropertyValue("--sl-bg-page"));
  paint();
  new MutationObserver(paint).observe(root, { attributeFilter: ["class"] });
}

/** Before the first render: the browser makes its offer once, and early. */
export function startInstall(): void {
  paintBar();
  record();
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    Object.assign(browser, { offer: event, asked: false });
    load();
    changed();
  });
  if (way()) load();
}

/** The card of the Days page. Decided when the list is first drawn: a card that came later would move it. */
export function InstallCard() {
  const [Card] = useState(() => {
    // Also here: the first start deletes what it finds, before it knows whose it is
    record();
    return part?.due() ? part.InstallHint : null;
  });
  return Card && createElement(Card);
}

/** The row under More, for as long as installing is possible. */
export function InstallEntry() {
  // Drawn again when an offer comes or goes, or the part arrives
  const possible = useSyncExternalStore(subscribe, () => (part ? way() : null));
  return possible && part ? createElement(part.InstallRow) : null;
}
