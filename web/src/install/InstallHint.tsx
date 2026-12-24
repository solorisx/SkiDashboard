import { useEffect, useState, useSyncExternalStore } from "react";

import { action } from "../app/ui";
import { t } from "../messages/install";
import { browser, changed, KEY, type Kept, OVER, subscribe, way } from "./prompt";
import { Steps } from "./Steps";

// This part is there whenever there is an offer, so it hears of an install from the browser's menu
window.addEventListener("appinstalled", () => {
  browser.installed = true;
  changed();
});

/** Only from a tap: the browser refuses otherwise. */
export async function install(): Promise<void> {
  const { offer, asked } = browser;
  if (!offer || asked) return;
  browser.asked = true;
  try {
    await offer.prompt();
    if ((await offer.userChoice).outcome === "accepted") browser.installed = true;
  } catch {
    // The browser won't ask: the row then names its menu
  }
  changed();
}

const PHONE = "(pointer: coarse) and (max-width: 599px), (pointer: coarse) and (max-height: 599px)";

function read(): Kept | null {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? "null") as Kept | null;
  } catch {
    return null;
  }
}

/** A phone, not over (closed, or shown on three days), from the second day of use; and there is a way to install. */
export function due(): boolean {
  const kept = read();
  const possible = way();
  if (!kept?.shown || !window.matchMedia?.(PHONE).matches || (possible !== "offer" && possible !== "iphone")) return false;
  const today = new Date().toDateString();
  return kept.first !== today;
}

function write(value: string) {
  try {
    localStorage.setItem(KEY, value);
  } catch {
    // Without storage nothing is kept
  }
}

const close = () => write(OVER);

/** The third day is the last: from then on only the choice is kept. */
function countShown() {
  const kept = read();
  if (!kept?.shown) return;
  const shown = [...new Set([...kept.shown, new Date().toDateString()])];
  write(shown.length < 3 ? JSON.stringify({ ...kept, shown }) : OVER);
}

/** Says once, quietly, that the app can be put on the home screen. In the flow of the page, not over it. */
export function InstallHint() {
  const possible = useSyncExternalStore(subscribe, way);
  const [gone, setGone] = useState(false);
  const [steps, setSteps] = useState(false);
  useEffect(countShown, []);
  if (gone || (possible !== "offer" && possible !== "iphone")) return null;

  const done = () => {
    close();
    setGone(true);
    // The button that had the focus is gone
    document.querySelector<HTMLElement>("main h1")?.focus({ preventScroll: true });
  };
  return (
    <div className="@container mb-3 rounded-xl border border-border bg-bg-card p-3">
      <div className="flex flex-wrap items-start gap-3">
        <img src="/static/pwa/icon-192.png" alt="" width="40" height="40" className="size-10 rounded-lg @max-[18rem]:hidden" />
        <div className="min-w-0 flex-1 @max-[18rem]:order-last @max-[18rem]:basis-full">
          <h2 className="font-semibold">{t("install.title")}</h2>
          <p className="text-sm text-text-muted">{t("install.text")}</p>
        </div>
        <button
          type="button"
          aria-label={t("install.close")}
          onClick={done}
          className="-mt-2 -mr-2 ml-auto flex size-11 shrink-0 items-center justify-center rounded-lg text-text-muted focus-visible:outline-2 focus-visible:outline-link"
        >
          <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 stroke-current stroke-2" strokeLinecap="round">
            <path d="M6 6l12 12M18 6 6 18" />
          </svg>
        </button>
      </div>
      {possible === "offer" ? (
        <button
          type="button"
          className={`${action} mt-2`}
          onClick={() => {
            // The browser asks now; whatever the answer, the card has said its piece
            void install();
            done();
          }}
        >
          {t("install.button")}
        </button>
      ) : (
        <>
          <button type="button" className={`${action} mt-2`} aria-expanded={steps} aria-controls="install-hint-steps" onClick={() => setSteps(!steps)}>
            {t("install.how")}
          </button>
          {steps && (
            <div className="pt-3">
              <Steps id="install-hint-steps" />
            </div>
          )}
        </>
      )}
    </div>
  );
}
