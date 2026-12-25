import { useEffect, useState } from "react";
import { Link } from "react-router";

import { link } from "../app/ui";
import { t } from "../messages/moved";

/** Deleted at sign-out, as every key with this prefix (offline/wipe.ts). */
const CLOSED = "slopelog-statistics-note";

function closedBefore() {
  try {
    return localStorage.getItem(CLOSED) === "closed";
  } catch {
    return false;
  }
}

/** For somebody who opened an old statistics address: the page is gone, and where its content is now. */
export function MovedNote() {
  const [closed, setClosed] = useState(closedBefore);
  const [said, setSaid] = useState(false);
  useEffect(() => {
    // Filled after the region is there, so that it is announced
    const timer = setTimeout(() => setSaid(true));
    return () => clearTimeout(timer);
  }, []);
  if (closed) return null;
  const close = () => {
    try {
      localStorage.setItem(CLOSED, "closed");
    } catch {
      // Without storage it shows again next time
    }
    document.querySelector<HTMLElement>("main h1")?.focus({ preventScroll: true });
    setClosed(true);
  };
  return (
    <div data-moved className={said ? "mb-3 flex items-start gap-1 rounded-xl border border-border-strong bg-bg-card pl-4" : "sr-only"}>
      <output className="block min-w-0 flex-1 pt-3 pb-1 text-sm">
        {said && (
          <>
            {t("moved.statistics")}
            <span className="flex flex-wrap gap-x-4">
              <Link to="/season" className={link}>
                {t("moved.season")}
              </Link>
              <Link to="/areas/most-ridden" className={link}>
                {t("moved.most")}
              </Link>
            </span>
          </>
        )}
      </output>
      {said && (
        <button
          type="button"
          aria-label={t("moved.close")}
          onClick={close}
          className="flex size-11 shrink-0 items-center justify-center rounded-lg text-text-muted focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link"
        >
          <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 fill-none stroke-current stroke-2" strokeLinecap="round">
            <path d="M6 6l12 12M18 6 6 18" />
          </svg>
        </button>
      )}
    </div>
  );
}
