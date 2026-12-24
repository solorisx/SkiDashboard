import { useState } from "react";

import { t } from "../messages/install";
import { install } from "./InstallHint";
import { way } from "./prompt";
import { Steps } from "./Steps";

// The one part of installing that is fetched: the card comes with the row
export { due, InstallHint } from "./InstallHint";

/** A row under More: the browser's question, or what to do where it has none to ask. */
export function InstallRow() {
  const [open, setOpen] = useState(false);
  const possible = way();
  const asks = possible === "offer";
  return (
    <li className="border-b border-border">
      <button
        type="button"
        aria-expanded={asks ? undefined : open}
        aria-controls={asks ? undefined : "install-row-how"}
        onClick={() => (asks ? void install() : setOpen(!open))}
        className="flex min-h-14 w-full items-center px-4 text-left font-semibold focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link"
      >
        {t("install.row")}
      </button>
      {!asks && open && (
        <div className="px-4 pb-3" id="install-row-how">
          {possible === "iphone" ? <Steps id="install-row-steps" /> : <p>{t("install.menu")}</p>}
        </div>
      )}
    </li>
  );
}
