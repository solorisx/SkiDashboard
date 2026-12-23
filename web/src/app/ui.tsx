import { type ReactNode, useEffect, useRef } from "react";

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

/** The page's `h1`. It takes the focus and names the document, so that a screen reader hears the new page. */
export function Heading({ title, className, children }: { title: string; className: string; children: ReactNode }) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => ref.current?.focus({ preventScroll: true }), []);
  useEffect(() => {
    document.title = t("app.title", { page: title });
  }, [title]);
  return (
    // No ring: the heading is not a control
    <h1 ref={ref} tabIndex={-1} className={`${className} outline-hidden`}>
      {children}
    </h1>
  );
}

export const message = "pb-2 text-lg font-semibold";

/** A failed request. With `page` it is all the page has to say, and the message is its heading. */
export function Failed({ error, retry, page = false }: { error: unknown; retry: () => void; page?: boolean }) {
  const gone = error instanceof ApiError && error.status === 404;
  const plan = error instanceof ApiError && error.code === "plan_limit";
  const text = gone ? t("day.notFound") : plan ? t("day.planLimit") : t("app.error");
  return (
    <div role="alert" className="py-4">
      {page ? (
        <Heading title={text} className={message}>
          {text}
        </Heading>
      ) : (
        <p className="pb-2">{text}</p>
      )}
      {!gone && !plan && (
        <button type="button" className={action} onClick={retry}>
          {t("app.retry")}
        </button>
      )}
    </div>
  );
}
