import { useMutation, useMutationState, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";

import { ApiError } from "../api/client";
import { type Feedback, sendFeedback } from "../api/feedback";
import { meQuery } from "../api/me";
import { action, Heading, link, Page } from "../app/ui";
import { formatNumber } from "../format";
import { t } from "../messages/feedback";

const KEY = ["feedback"];
const MOST = 4000;
const ADDRESS = "contact@slopelog.com";
/** The pattern of the API; another path is left out. */
const PAGE = /^\/[a-z0-9/-]{0,100}$/;

// Unsent text stays when the screen changes, with the page it was begun on. In memory only
let draft: Feedback = { text: "", page: null };

/** As the server counts: without the space around it, and an emoji as one. */
const length = (text: string) => [...text.trim()].length;

/** "Not sent" only where that is known: after no answer, or another server error, the mail may have gone. */
function reason(error: unknown) {
  if (!(error instanceof ApiError)) return t("feedback.unclear");
  if (error.status === 429) return t("feedback.tooMany");
  if (error.code === "mail_failed") return t("feedback.mailFailed");
  return t(error.status >= 500 ? "feedback.unclear" : "feedback.failed");
}

const field =
  "w-full rounded-lg border border-border-strong bg-bg-card px-3 py-2 text-base text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
// Styles, not classes, for what only this screen needs: classes load with the app
const DANGER = "var(--sl-danger-text)";

export function FeedbackPage() {
  const client = useQueryClient();
  const me = useQuery(meQuery);
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: unknown } | null)?.from;
  const here = typeof from === "string" && PAGE.test(from) ? from : null;
  const [text, setText] = useState(() => draft.text);
  const page = text && draft.text ? draft.page : here;
  const [problem, setProblem] = useState<"empty" | "long" | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const id = useId();
  // The send is read from the cache, so it is still known after a change of screen
  const last = useMutationState({ filters: { mutationKey: KEY }, select: (found) => found.state }).at(-1);
  const { mutate } = useMutation({
    mutationKey: KEY,
    mutationFn: async (body: Feedback) => {
      await sendFeedback(body);
      draft = { text: "", page: null };
    },
    // Offline it fails at once instead of waiting for a connection
    networkMode: "always",
    retry: false,
  });
  const sending = last?.status === "pending";
  const sent = last?.status === "success";

  // Drops what the last send said; one that is under way stays
  const forget = () => {
    const cache = client.getMutationCache();
    for (const found of cache.findAll({ mutationKey: KEY })) if (found.state.status !== "pending") cache.remove(found);
  };
  // Once "Sent" was seen, the next visit starts with an empty box
  useEffect(
    () => () => {
      const cache = client.getMutationCache();
      for (const found of cache.findAll({ mutationKey: KEY, status: "success" })) cache.remove(found);
    },
    [client],
  );

  // "Write another" leaves no button to hold the focus
  const another = useRef(false);
  useEffect(() => {
    if (!sent && another.current) {
      another.current = false;
      box.current?.focus();
    }
  }, [sent]);

  const change = (value: string) => {
    draft = { text: value, page };
    setText(value);
    setProblem(null);
    forget();
  };

  const send = (event: FormEvent) => {
    event.preventDefault();
    // Asked of the cache: a second tap comes before the screen is drawn again
    if (client.isMutating({ mutationKey: KEY })) return;
    forget();
    const count = length(text);
    if (!count || count > MOST) {
      setProblem(count ? "long" : "empty");
      box.current?.focus();
      return;
    }
    setProblem(null);
    mutate({ text, page });
  };

  const back = () => void (location.key === "default" ? navigate("/") : navigate(-1));
  const count = length(text);
  const failed = last?.status === "error" ? reason(last.error) : null;
  const wrong = problem ?? (count > MOST ? "long" : null);

  return (
    <Page>
      <Heading title={t("feedback.title")} className="text-2xl font-bold">
        {t("feedback.title")}
      </Heading>
      <p className="pt-1 pb-4 text-text-secondary">{t("feedback.intro")}</p>
      {sent ? (
        <Sent
          back={back}
          again={() => {
            another.current = true;
            setText("");
            forget();
          }}
        />
      ) : (
        <form noValidate onSubmit={send} aria-label={t("feedback.title")}>
          <div className="rounded-xl border border-border bg-bg-card p-4">
            <label htmlFor={id} className="block font-semibold">
              {t("feedback.label")}
            </label>
            <p id={`${id}-hint`} className="pt-1 pb-2 text-sm text-text-muted">
              {t("feedback.hint")}
            </p>
            {/* No maxLength: it would cut a pasted text without a word */}
            <textarea
              ref={box}
              id={id}
              rows={6}
              value={text}
              readOnly={sending}
              onChange={(event) => change(event.target.value)}
              aria-invalid={wrong ? true : undefined}
              aria-describedby={`${id}-hint ${id}-count ${id}-wrong`}
              className={field}
              // Grows with the text where the browser can
              style={{ fieldSizing: "content", minHeight: "10rem", ...(wrong && { borderColor: DANGER, borderWidth: 2 }) }}
            />
            <p id={`${id}-count`} className="text-right text-sm text-text-muted tabular-nums">
              {count >= 3500 && t("feedback.count", { count: formatNumber(count) })}
            </p>
            <p role="alert" id={`${id}-wrong`} className="text-sm font-semibold" style={{ color: DANGER }}>
              {wrong && t(wrong === "long" ? "feedback.long" : "feedback.empty")}
            </p>
            <details>
              <summary className="min-h-11 cursor-pointer py-1 text-sm text-text-secondary focus-visible:outline-2 focus-visible:outline-link">
                {t("feedback.with")}
              </summary>
              <dl>
                <Fact label={t("feedback.account")}>{me.data?.id}</Fact>
                <Fact label={t("feedback.page")}>{page ?? t("feedback.noPage")}</Fact>
                <Fact label={t("feedback.browser")}>
                  <span className="break-all">{navigator.userAgent}</span>
                </Fact>
              </dl>
            </details>
          </div>
          <div role="alert" className="font-semibold">
            {failed && (
              <p className="pt-3">
                {[failed, t("feedback.other"), ""].join(" ")}
                <a className="text-link underline" href={`mailto:${ADDRESS}`}>
                  {ADDRESS}
                </a>
              </p>
            )}
          </div>
          <button
            type="submit"
            aria-disabled={sending || undefined}
            className={`${action} mt-4 w-full justify-center sm:w-auto ${sending ? "opacity-60" : ""}`}
          >
            {t(sending ? "feedback.sending" : "feedback.send")}
          </button>
        </form>
      )}
    </Page>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="pt-2">
      <dt className="text-sm text-text-muted">{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** In the place of the form, and with the focus. */
function Sent({ back, again }: { back: () => void; again: () => void }) {
  const message = useRef<HTMLParagraphElement>(null);
  useEffect(() => message.current?.focus(), []);
  return (
    <div className="rounded-xl border border-border bg-bg-card px-4 py-6 text-center">
      <svg aria-hidden="true" viewBox="0 0 24 24" className="mx-auto size-10 fill-none stroke-current stroke-2 text-link">
        <path d="M4 12.5 9.5 18 20 6.5" />
      </svg>
      <p ref={message} tabIndex={-1} className="pt-2 pb-4 text-lg font-semibold outline-hidden">
        {t("feedback.sent")}
      </p>
      <div className="flex flex-wrap justify-center gap-x-4 gap-y-2">
        <button type="button" className={action} onClick={back}>
          {t("feedback.back")}
        </button>
        <button type="button" className={link} onClick={again}>
          {t("feedback.again")}
        </button>
      </div>
    </div>
  );
}
