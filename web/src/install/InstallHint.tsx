import { useEffect, useState } from "react";

import { action } from "../app/ui";
import { t } from "../messages/install";
import { close, countShown, install, useInstallState, way } from "./prompt";
import { Steps } from "./Steps";

/** Says once, quietly, that the app can be put on the home screen. In the flow of the page, not over it. */
export function InstallHint() {
  useInstallState();
  const [gone, setGone] = useState(false);
  const [steps, setSteps] = useState(false);
  const possible = way();
  useEffect(countShown, []);
  if (gone || (possible !== "offer" && possible !== "iphone")) return null;

  const done = () => {
    close();
    setGone(true);
    // The button that had the focus is gone
    document.querySelector<HTMLElement>("main h1")?.focus({ preventScroll: true });
  };
  return (
    <div className="mb-3 rounded-xl border border-border bg-bg-card p-3">
      <div className="flex items-start gap-3">
        <img src="/static/pwa/icon-192.png" alt="" width="40" height="40" className="size-10 rounded-lg" />
        <div className="min-w-0 flex-1">
          <h2 className="font-semibold">{t("install.title")}</h2>
          <p className="text-sm text-text-muted">{t("install.text")}</p>
        </div>
        <button
          type="button"
          aria-label={t("install.close")}
          onClick={done}
          className="-mt-2 -mr-2 flex size-11 shrink-0 items-center justify-center rounded-lg text-text-muted focus-visible:outline-2 focus-visible:outline-link"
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
