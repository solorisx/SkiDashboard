import type { ReactNode } from "react";

import { ApiError } from "../api/client";
import { t } from "../messages";

export const action =
  "inline-flex min-h-11 items-center rounded-lg bg-btn-primary-bg px-4 font-semibold text-on-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
export const link =
  "inline-flex min-h-11 items-center text-link underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";

export function Page({ children }: { children: ReactNode }) {
  return <main className="mx-auto max-w-2xl px-4 pt-4 pb-12 wrap-anywhere">{children}</main>;
}

export function Loading() {
  return <output className="block p-4 text-text-muted">{t("app.loading")}</output>;
}

/** A failed request, inside a page or a card. */
export function Failed({ error, retry }: { error: unknown; retry: () => void }) {
  const gone = error instanceof ApiError && error.status === 404;
  const plan = error instanceof ApiError && error.code === "plan_limit";
  return (
    <div role="alert" className="py-4">
      <p className="pb-2">{gone ? t("day.notFound") : plan ? t("day.planLimit") : t("app.error")}</p>
      {!gone && !plan && (
        <button type="button" className={action} onClick={retry}>
          {t("app.retry")}
        </button>
      )}
    </div>
  );
}
