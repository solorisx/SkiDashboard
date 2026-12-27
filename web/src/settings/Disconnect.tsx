/**
 * Disconnecting a source, for Strava and Polar (ADR-0020): the question, with a box that deletes its days too, and what
 * the page says afterwards: the days being deleted, or days that are still here. The page brings what is its own.
 *
 * `useDisconnect` sends; `DisconnectQuestion` is for a connected source, `Disconnected` for one that isn't. The query of
 * the page is followed with `refetchInterval: (query) => removalInterval(query.state.data)`.
 */
import { type QueryClient, type QueryKey, useMutation, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import { ApiError } from "../api/client";
import { POLL_MS } from "../api/strava";
import { danger, secondary } from "../app/ui";
import { formatNumber } from "../format";
import { t, tn } from "../messages/settings";
import { dropAnswers } from "../offline/wipe";

/** The name as it is written, the same in every language. */
export type Source = "Strava" | "Polar";

/** What the server says about a source's days. An answer of an earlier server has none of it: then the days stay. */
export type SourceDays = {
  connected: boolean;
  days?: number;
  removing?: boolean;
  first_import_days?: number | null;
};

const card = "mt-3 rounded-xl border border-border bg-bg-card px-[min(1rem,4vw)] py-4";
const failure = "pt-2 text-sm font-semibold text-danger-text";
const ring = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
// A style, not a class: of two border colours either may win
const dangerBorder = { borderColor: "var(--sl-danger-text)" };

export const removalInterval = (data: SourceDays | undefined) => (data?.removing ? POLL_MS : false);

/** Days went, or are going: what was read about them is asked again, also what is stored for reading without a signal. */
function forgetDays(client: QueryClient) {
  for (const key of ["days", "areas", "passes"]) client.removeQueries({ queryKey: [key] });
  void dropAnswers().catch(() => {});
}

const notRemoved = (error: Error | null) => error instanceof ApiError && error.code === "not_removed";

/** Days were to be deleted, but the source turned out to be connected: nothing was sent. */
const CONNECTED = Symbol("connected");

/**
 * `send(days)` disconnects, and with `days` also deletes them; on a source that isn't connected it only deletes them.
 * `off` is the page's answer as it then is, shown until the server says it itself.
 */
export function useDisconnect<Data extends SourceDays, Answer>(
  queryKey: QueryKey,
  send: (days: boolean) => Promise<Answer>,
  off: (before: Data) => Data = (before) => before,
) {
  const client = useQueryClient();
  // Set at once, so that a second tap doesn't send again before the page has shown the first
  const sending = useRef(false);
  const gone = (removing: boolean) =>
    client.setQueryData<Data>(queryKey, (before) => before && { ...off(before), connected: false, removing });
  /**
   * On a source that isn't connected the answer is read again first: it may have been connected meanwhile, on another
   * device, and sending would end that connection too.
   */
  const sendUnlessConnected = async (days: boolean): Promise<Answer | typeof CONNECTED> => {
    if (client.getQueryData<Data>(queryKey)?.connected !== false) return send(days);
    try {
      await client.cancelQueries({ queryKey });
      await client.refetchQueries({ queryKey, exact: true }, { throwOnError: true });
    } catch (error) {
      // Unlike an answer of `send` that got lost, this says that nothing was done
      throw error instanceof ApiError ? error : new ApiError(0, { code: "not_sent", message: "", fields: [] });
    }
    return client.getQueryData<Data>(queryKey)?.connected ? CONNECTED : send(days);
  };
  const mutation = useMutation({
    mutationFn: sendUnlessConnected,
    // Offline it fails at once instead of waiting for a connection
    networkMode: "always",
    onSuccess: async (answer, days) => {
      if (answer === CONNECTED) return;
      await client.cancelQueries({ queryKey });
      // Gone from the page at once, whether or not it can be asked again
      gone(days);
      if (days) forgetDays(client);
      void client.invalidateQueries({ queryKey });
    },
    onError: (error) => {
      // The connection is gone all the same
      if (notRemoved(error)) gone(false);
      // What the answer didn't say: the way in, or what was done before it got lost
      void client.invalidateQueries({ queryKey });
    },
    onSettled: () => {
      sending.current = false;
    },
  });
  const { data, isSuccess } = mutation;
  return {
    ...mutation,
    data: data === CONNECTED ? undefined : data,
    isSuccess: isSuccess && data !== CONNECTED,
    send: (days: boolean) => {
      if (sending.current) return;
      sending.current = true;
      mutation.mutate(days);
    },
  };
}

export type Removal = {
  send: (days: boolean) => void;
  reset: () => void;
  isPending: boolean;
  isSuccess: boolean;
  error: Error | null;
  /** Whether days were to be deleted. */
  variables: boolean | undefined;
};

const reason = (error: Error) => {
  // No answer: it may have been done
  if (!(error instanceof ApiError)) return t("settings.unknown");
  if (error.code === "not_sent") return t("settings.offline");
  if (error.code === "busy") return t("source.busy");
  // The hint that the page now shows says why
  return error.code === "no_way_in" ? "" : t("settings.failed");
};

/** What is lost with the days. */
function Lost({ id, data }: { id: string; data: SourceDays }) {
  return (
    <div id={id} className="text-sm">
      <p>{t("source.lost")}</p>
      {data.first_import_days != null && <p className="pt-1">{t("source.onlyRecent", { days: formatNumber(data.first_import_days) })}</p>}
    </div>
  );
}

/**
 * A button, then the question with its safe answer focused. Escape and that answer close it again.
 * `open` and `onOpen` are the caller's, so that it can close the question too.
 */
function Ask(props: {
  open: boolean;
  onOpen: (open: boolean) => void;
  opener: string;
  openerDanger?: boolean;
  title: string;
  describedBy: string;
  yes: string;
  yesBusy: string;
  no: string;
  onYes: () => void;
  remove: Removal;
  /** Above the button and the question. */
  before?: ReactNode;
  children: ReactNode;
}) {
  const { open, onOpen, remove, describedBy } = props;
  const opener = useRef<HTMLButtonElement>(null);
  const keep = useRef<HTMLButtonElement>(null);
  const opened = useRef(false);
  const question = useRef<HTMLElement>(null);
  const id = useId();
  const busy = remove.isPending || remove.isSuccess;
  useEffect(() => {
    if (open) {
      opened.current = true;
      // The safe answer has the focus
      keep.current?.focus();
    } else if (opened.current) opener.current?.focus();
  }, [open]);
  const close = () => {
    if (busy) return;
    remove.reset();
    onOpen(false);
  };
  useEffect(() => {
    const node = question.current;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    node?.addEventListener("keydown", escape);
    return () => node?.removeEventListener("keydown", escape);
  });
  const failed = remove.error ? reason(remove.error) : "";

  if (!open) {
    return (
      <>
        {props.before}
        <button
          ref={opener}
          type="button"
          className={`${secondary} ${props.openerDanger ? danger : ""}`}
          style={props.openerDanger ? dangerBorder : undefined}
          onClick={() => onOpen(true)}
        >
          {props.opener}
        </button>
      </>
    );
  }
  return (
    <section ref={question} aria-labelledby={`${id}-title`} aria-describedby={describedBy} className="text-text-primary">
      {props.before}
      <p id={`${id}-title`} className="font-bold">
        {props.title}
      </p>
      {props.children}
      <p role="alert" className={failed ? failure : "sr-only"}>
        {failed}
      </p>
      <div className="flex flex-wrap items-center gap-2 pt-3">
        <button
          type="button"
          aria-describedby={describedBy}
          aria-disabled={busy || undefined}
          className={`${secondary} ${danger} ${busy ? "opacity-60" : ""}`}
          style={dangerBorder}
          onClick={() => {
            if (!busy) props.onYes();
          }}
        >
          {busy ? props.yesBusy : props.yes}
        </button>
        <button ref={keep} type="button" aria-disabled={busy || undefined} className={`${secondary} ${busy ? "opacity-60" : ""}`} onClick={close}>
          {props.no}
        </button>
      </div>
    </section>
  );
}

/**
 * For a connected source: the button, then the question. With days of it there is a box that deletes them too, ticked
 * each time the question opens with them. `also`: a sentence of this source. `before`: what the page says above.
 */
export function DisconnectQuestion({
  source,
  data,
  remove,
  also,
  before,
}: {
  source: Source;
  data: SourceDays;
  remove: Removal;
  also?: string;
  before?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  // Days that arrive while the question is open leave the box unticked: nobody has seen it ticked
  const [ticked, setTicked] = useState(false);
  const id = useId();
  const days = data.days ?? 0;
  const deleting = days > 0 && ticked;
  const busy = remove.isPending || remove.isSuccess;
  return (
    <div className={card} style={open ? dangerBorder : undefined}>
      <Ask
        open={open}
        onOpen={(next) => {
          if (next) setTicked(days > 0);
          setOpen(next);
        }}
        opener={t("source.disconnect", { source })}
        openerDanger
        title={t("source.disconnectTitle", { source })}
        // What goes is read with the question and with its answer
        describedBy={deleting ? `${id}-text ${id}-box ${id}-lost` : `${id}-text`}
        yes={t("source.disconnectYes")}
        yesBusy={t("source.disconnecting")}
        no={t("source.keep")}
        onYes={() => remove.send(deleting)}
        remove={remove}
        before={before}
      >
        <p id={`${id}-text`} className="pt-2 text-sm">
          {[t("source.stops"), !deleting && t("source.stay"), also].filter(Boolean).join(" ")}
        </p>
        {days > 0 && (
          <div className="pt-2">
            <label className="flex min-h-11 items-center gap-3 py-1 font-semibold">
              <input
                type="checkbox"
                className={`size-5 shrink-0 ${ring}`}
                style={{ accentColor: "var(--sl-btn-primary-bg)" }}
                checked={ticked}
                aria-describedby={ticked ? `${id}-lost` : undefined}
                onChange={(event) => {
                  if (!busy) setTicked(event.target.checked);
                }}
              />
              <span id={`${id}-box`} className="min-w-0">{tn("source.box", days, { count: formatNumber(days), source })}</span>
            </label>
            {ticked && <Lost id={`${id}-lost`} data={data} />}
          </div>
        )}
      </Ask>
    </div>
  );
}

/**
 * For a source that isn't connected: what came of disconnecting, the days being deleted, and days that are still here,
 * also after access was ended at the source itself. Renders nothing for a source without any of these.
 *
 * `note`: what the page has to say about disconnecting, instead of that the days stay. `more`: follows it. While the
 * days are being deleted no connection is offered (ADR-0020).
 */
export function Disconnected({
  source,
  data,
  remove,
  note,
  more,
}: {
  source: Source;
  data: SourceDays;
  remove: Removal;
  note?: string | undefined;
  more?: ReactNode;
}) {
  const client = useQueryClient();
  const removing = !!data.removing;
  const days = data.days ?? 0;
  // Stays once said, so that its end is heard too
  const [seen, setSeen] = useState(removing);
  if (removing && !seen) setSeen(true);
  const was = useRef(removing);
  useEffect(() => {
    if (was.current && !removing) forgetDays(client);
    was.current = removing;
  }, [client, removing]);
  // What had the focus is gone
  const status = useRef<HTMLOutputElement>(null);
  useEffect(() => {
    if (remove.isSuccess) status.current?.focus();
  }, [remove.isSuccess]);

  const after = remove.variables === false ? t("source.gone", { source }) : t("source.disconnected", { source });
  return (
    <>
      {(seen || remove.isSuccess) && (
        <output ref={status} tabIndex={-1} className={`${card} block font-semibold outline-hidden`}>
          {note && <span className="block">{note}</span>}
          {removing ? <span className="block">{t("source.removing", { source })}</span> : !note && after}
          {!removing && more}
        </output>
      )}
      {!removing && days > 0 && <Kept source={source} data={data} remove={remove} />}
    </>
  );
}

/** Days that stayed: their number, and a question without a box before they go. */
function Kept({ source, data, remove }: { source: Source; data: SourceDays; remove: Removal }) {
  const days = data.days ?? 0;
  const [asked, setAsked] = useState(false);
  const failed = notRemoved(remove.error);
  const id = useId();
  const alert = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (failed) alert.current?.focus();
  }, [failed]);
  return (
    <div className={card}>
      <Ask
        open={asked && !failed}
        onOpen={(next) => {
          if (next) remove.reset();
          setAsked(next);
        }}
        opener={tn("source.delete", days)}
        openerDanger
        title={tn("source.deleteTitle", days, { count: formatNumber(days) })}
        describedBy={`${id}-lost`}
        yes={tn("source.delete", days)}
        yesBusy={t("source.deleting")}
        no={tn("source.keepDays", days)}
        onYes={() => remove.send(true)}
        remove={remove}
        before={
          !asked || failed ? (
            <>
              <p className="pb-2">{tn("source.kept", days, { count: formatNumber(days), source })}</p>
              <p ref={alert} tabIndex={-1} role="alert" className={failed ? `${failure} pt-0 pb-2 outline-hidden` : "sr-only"}>
                {failed && t("settings.failed")}
              </p>
            </>
          ) : null
        }
      >
        <div className="pt-2">
          <Lost id={`${id}-lost`} data={data} />
        </div>
      </Ask>
    </div>
  );
}
