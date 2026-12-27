/**
 * Chrome on Android can lay a page out about 980 px wide, as on a desktop, though its viewport tag says otherwise, so far
 * seen on coming back from another site. Noticed at the start, and put right: by setting the tag again, else by loading
 * the page once more. What helped stays on the device.
 */

/** In `localStorage` the last result; in `sessionStorage` the note that this tab has been reloaded for its width. */
const KEY = "slopelog-width";
/** As in web/index.html. */
const VIEWPORT = "width=device-width, initial-scale=1, viewport-fit=cover";

export type Width = { step: "tag" | "reload" | "both" | "none"; at: string; layout: number; screen: number };

export const page = { reload: () => window.location.reload() };

export function lastWidth(): Width | null {
  try {
    return JSON.parse(localStorage.getItem(KEY)!);
  } catch {
    return null;
  }
}

function keep(step: Width["step"], layout: number) {
  const width: Width = { step, at: new Date().toISOString(), layout, screen: window.screen.width };
  try {
    localStorage.setItem(KEY, JSON.stringify(width));
  } catch {
    // Without storage More says nothing
  }
}

const layoutWidth = () => document.documentElement.clientWidth;
// Not `innerWidth`: that grows with content that is too wide. The fault is about 980 px: less than 900 is a zoom that the
// user has set for all pages (Chrome's Accessibility). A mouse is left alone
const tooWide = () =>
  window.matchMedia("(pointer: coarse)").matches && layoutWidth() >= 900 && layoutWidth() > 1.2 * window.screen.width;
const frame = () => new Promise((done) => requestAnimationFrame(done));

export async function healWidth() {
  // Chrome's "Desktop site" names no Android: that wish stays. Nor does iOS, whose `screen.width` doesn't turn
  if (!/Android/.test(navigator.userAgent)) return;
  const started = performance.now();
  let used = false;
  for (const type of ["pointerdown", "keydown", "input"]) {
    window.addEventListener(type, () => (used = true), { capture: true, once: true });
  }
  // "reload" until the page that came of it has read it, then "done"
  let reloaded = false;
  try {
    reloaded = sessionStorage.getItem(KEY) === "reload";
    if (reloaded) sessionStorage.setItem(KEY, "done");
  } catch {
    // Without storage there is no reload
  }

  /** Not if it was done already or can't be noted, nor if it would take something from the user. */
  function reload() {
    if (used || document.visibilityState !== "visible" || performance.now() - started > 3000) return false;
    try {
      if (sessionStorage.getItem(KEY)) return false;
      sessionStorage.setItem(KEY, "reload");
    } catch {
      return false;
    }
    page.reload();
    return true;
  }

  /** Whether the page was too wide. */
  async function look() {
    if (!tooWide()) return false;
    const layout = layoutWidth();
    const tag = document.querySelector<HTMLMetaElement>('meta[name="viewport"]')!;
    tag.content = `width=${window.screen.width}, initial-scale=1, viewport-fit=cover`;
    await frame();
    tag.content = VIEWPORT;
    await frame();
    await frame();
    if (!tooWide()) keep(reloaded ? "both" : "tag", layout);
    else if (!reload()) keep("none", layoutWidth());
    return true;
  }

  const first = await look();
  if (!first && reloaded) keep("reload", layoutWidth());
  await new Promise((done) => setTimeout(done, 1000));
  if ((await look()) || first) return;
  // Both fine: a later return may reload again
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    // As above
  }
}
