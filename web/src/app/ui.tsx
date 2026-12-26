import { type ReactNode, useEffect, useRef } from "react";
import { useInRouterContext } from "react-router";

import { ApiError } from "../api/client";
import { t } from "../messages";
import { PageUp, type Parent, Up } from "./up";

export const action =
  "inline-flex min-h-11 items-center rounded-lg bg-btn-primary-bg px-4 font-semibold text-on-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
const underlined =
  "inline-flex min-h-11 items-center underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
export const link = `${underlined} text-link`;
/** A link or quiet button that deletes or removes. Not beside `link`: of two colour classes either may win. */
export const dangerLink = `${underlined} text-danger-text`;
/** Outlined, beside or below an `action`. */
export const secondary =
  "inline-flex min-h-11 items-center rounded-lg border border-border-strong bg-bg-card px-4 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
/** Added to `secondary` where it deletes. */
export const danger = "text-danger-text";

/*
 * Two columns from 1100 px, on a `wide` page. Told by the room in rem, not by the window alone, so that large text gets
 * one column. The order in the code is that of the phone.
 */
const beside = "@min-[56rem]:grid @min-[56rem]:items-start @min-[56rem]:gap-x-8";
export const columns = {
  /** A narrow first column: figures beside days. */
  narrow: `${beside} @min-[56rem]:grid-cols-[22rem_minmax(0,1fr)]`,
  /** Totals and cards beside rows with bars. */
  areas: `${beside} @min-[56rem]:grid-cols-[24rem_minmax(0,1fr)]`,
  /** Two lists of a kind. */
  equal: `${beside} @min-[56rem]:grid-cols-2`,
};

/**
 * A screen's `main`, with the link one level up first where the page has a parent (app/up.tsx), or `up` of its own.
 * `wide`: the page has two columns (`columns`), and from 1100 px the room for them.
 */
export function Page({ children, up, wide }: { children: ReactNode; up?: Parent | undefined; wide?: boolean }) {
  // Signing out without a signal shows its screen without the router
  const routed = useInRouterContext();
  return (
    <main className={`mx-auto max-w-2xl px-4 pt-4 pb-12 wrap-anywhere ${wide ? "side:@container side:w-full side:max-w-6xl" : ""}`}>
      {up ? <Up {...up} /> : routed && <PageUp />}
      {children}
    </main>
  );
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
    <h1 ref={ref} tabIndex={-1} className={`${className} outline-hidden [&:not(:lang(en))]:hyphens-auto`}>
      {children}
    </h1>
  );
}

export const message = "pb-2 text-lg font-semibold";

const DAY_TEXTS = { gone: t("day.notFound"), plan: t("day.planLimit") };

/**
 * A failed request. With `page` it is all the page has to say, and the message is its heading.
 * `texts`: what a 404 and a plan limit say, by default about a day. Without a text there is the general one.
 */
export function Failed({
  error,
  retry,
  page = false,
  texts = DAY_TEXTS,
}: {
  error: unknown;
  retry: () => void;
  page?: boolean;
  texts?: { gone?: string; plan?: string };
}) {
  const gone = error instanceof ApiError && error.status === 404 ? texts.gone : undefined;
  const plan = error instanceof ApiError && error.code === "plan_limit" ? texts.plan : undefined;
  // From offline/store.ts: neither the server nor the device has an answer
  const code = error instanceof ApiError && error.status === 0 ? error.code : "";
  const none = code === "offline" ? t("app.offline") : code && t("app.unreachable");
  const text = gone ?? plan ?? (none || t("app.error"));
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
