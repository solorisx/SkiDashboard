import { useSyncExternalStore } from "react";

import { t } from "../messages";
import { action } from "./ui";
import { newVersion } from "./worker";

/**
 * "A new version is ready": it takes no focus and reloads only on a tap. Sticky, not fixed: it has its own room at
 * the end of the page, so that everything can be scrolled clear of it, and `mt-auto` keeps it above the bar on a
 * short page.
 */
export function NewVersion() {
  const shown = useSyncExternalStore(newVersion.subscribe, newVersion.shown);
  if (!shown) return null;
  // `output` has the role `status`; only phrasing content may be in it, so no `div` or `p`
  return (
    <output className="sticky bottom-[calc(4rem+env(safe-area-inset-bottom))] z-10 mt-auto block min-[992px]:bottom-0 min-[992px]:self-end">
      <span className="m-2 flex items-center gap-2 rounded-xl border border-border bg-bg-card py-2 pr-2 pl-4 shadow-lg min-[992px]:m-4 min-[992px]:max-w-96">
        <span className="flex flex-1 flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <span className="font-semibold">{t("version.ready")}</span>
          <button type="button" className={action} onClick={newVersion.reload}>
            {t("version.reload")}
          </button>
        </span>
        <button
          type="button"
          aria-label={t("version.close")}
          onClick={newVersion.close}
          className="flex size-11 shrink-0 items-center justify-center self-start rounded-lg focus-visible:outline-2 focus-visible:outline-link"
        >
          <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 fill-none stroke-current stroke-2">
            <path d="M6 6l12 12M18 6 6 18" />
          </svg>
        </button>
      </span>
    </output>
  );
}
