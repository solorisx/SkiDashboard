import { useSyncExternalStore } from "react";

import { t } from "../messages";
import { focusHeading } from "./Nav";
import { action } from "./ui";
import { newVersion } from "./worker";

function close() {
  // The button goes: without this the focus would fall to the document
  focusHeading();
  newVersion.close();
}

/**
 * "A new version is ready": it takes no focus and reloads only on a tap. Sticky, not fixed: it has its own room at
 * the end of the page, so that everything can be scrolled clear of it, and `mt-auto` keeps it above the bar on a
 * short page.
 */
export function NewVersion() {
  const shown = useSyncExternalStore(newVersion.subscribe, newVersion.shown);
  // The region is there before its text, so that a screen reader announces it. Not `status`: a screen's own
  // "Loading…" has that role
  return (
    <div
      aria-live="polite"
      className="sticky bottom-[calc(4rem+env(safe-area-inset-bottom))] z-10 mt-auto min-[992px]:bottom-0 min-[992px]:self-end"
    >
      {shown && (
        <span className="m-2 flex items-center gap-2 rounded-xl border border-border bg-bg-card py-2 pr-2 pl-4 shadow-lg min-[992px]:max-w-96">
          <span className="flex flex-1 flex-wrap items-center justify-between gap-x-3 gap-y-1">
            <span className="font-semibold">{t("version.ready")}</span>
            <button type="button" className={action} onClick={newVersion.reload}>
              {t("version.reload")}
            </button>
          </span>
          <button
            type="button"
            aria-label={t("map.close")}
            onClick={close}
            className="flex size-11 shrink-0 items-center justify-center rounded-lg focus-visible:outline-2 focus-visible:outline-link"
          >
            <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 fill-none stroke-current stroke-2">
              <path d="M6 6l12 12M18 6 6 18" />
            </svg>
          </button>
        </span>
      )}
    </div>
  );
}
