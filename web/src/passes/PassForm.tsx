import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type MouseEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { Link, Navigate, useLocation, useNavigate, useParams } from "react-router";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { CURRENCIES, deleted, deletePass, type PassIn, passesQuery, savePass, type SeasonPass } from "../api/passes";
import { NotFoundPage } from "../app/NotFoundPage";
import { action, danger, Failed, Heading, link, Loading, message, Page, secondary } from "../app/ui";
import { t } from "../messages/passes";
import { card, datesOf, name, today } from "./PassesPage";
import { border, box, DANGER, field, type Target, TargetSearch } from "./TargetSearch";

/** Where the form was opened from, by the state of its history entry: the pass's page, and the tab before that. */
type From = { fromTab?: boolean; fromPass?: boolean } | null;

/** Everything that shows what a pass changes: the passes, the areas and the days. */
function refresh(client: QueryClient) {
  for (const key of ["passes", "areas", "days"]) void client.invalidateQueries({ queryKey: [key] });
}

/** A year later, or with -1 earlier; 29 February becomes the 28th. */
function moveYear(date: string, years = 1) {
  const day = date.slice(4) === "-02-29" ? "-02-28" : date.slice(4);
  return `${String(Number(date.slice(0, 4)) + years).padStart(4, "0")}${day}`;
}

/** 1 November to 30 April: from May on the coming one, before that the one that began last year. */
function winter(now: string) {
  const year = Number(now.slice(0, 4)) - (Number(now.slice(5, 7)) < 5 ? 1 : 0);
  return { from: `${year}-11-01`, until: `${year + 1}-04-30` };
}

const sameTarget = (a: SeasonPass, b: { area_id: number | null; network_id: number | null }) =>
  a.area_id === b.area_id && a.network_id === b.network_id;

function targetOf({ area_id, network_id, name: found }: SeasonPass): Target {
  const kind = area_id === null ? "network" : "area";
  return { kind, id: (area_id ?? network_id)!, name: found || t("next.aPass") };
}

const ids = (target: Target | null) => ({
  area_id: target?.kind === "area" ? target.id : null,
  network_id: target?.kind === "network" ? target.id : null,
});

/** The passes that ended within the last year and have no later one for the same target. */
function renewable(passes: SeasonPass[], now: string) {
  return passes.filter(
    (pass) =>
      pass.valid_until < now &&
      pass.valid_until >= moveYear(now, -1) &&
      !passes.some(
        (other) =>
          sameTarget(other, pass) &&
          (other.valid_until > pass.valid_until || (other.valid_until === pass.valid_until && other.id > pass.id)),
      ),
  );
}

type Field = "target" | "amount" | "currency" | "from" | "until";
type Wrong = Partial<Record<Field | "form", string>>;

/** What the server refused, at the fields where it names them. */
function reasons(error: unknown, sent?: PassIn): Wrong {
  if (!(error instanceof ApiError)) return { form: t("price.offline") };
  if (error.status === 429) return { form: t("price.tooMany") };
  if (error.status >= 500) return { form: t("price.serverError") };
  if (error.status === 404) return { form: t("form.gone") };
  const wrong: Wrong = {};
  if (error.status === 422 && sent) {
    for (const { path, code } of error.fields) {
      if (code === "one_target") wrong.target = t("form.noTarget");
      else if (code === "end_before_start") wrong.until = t("form.endBeforeStart");
      else if (code === "whole_amount") wrong.amount = t("price.noCents", { currency: sent.price.currency });
      else if (path.includes("currency")) wrong.currency = t("price.badCurrency");
      else if (path.includes("price")) wrong.amount = t("price.badAmount");
      else if (path.includes("valid_from")) wrong.from = t("form.badDate");
      else if (path.includes("valid_until")) wrong.until = t("form.badDate");
    }
    // The server says it only once every field can be read
    if (sent.area_id === null && sent.network_id === null) wrong.target = t("form.noTarget");
  }
  return Object.keys(wrong).length ? wrong : { form: t("price.refused") };
}

type Values = { target: Target | null; amount: string; currency: string; from: string; until: string };

/** A labelled field with what is wrong with it. */
function Labelled({
  label,
  wrong,
  className,
  children,
}: {
  label: string;
  wrong?: string | undefined;
  className: string;
  children: (props: { id: string; "aria-invalid": true | undefined; "aria-describedby": string | undefined; style: object | undefined }) => ReactNode;
}) {
  const id = useId();
  return (
    <div className={`min-w-0 flex-1 ${className}`}>
      <label htmlFor={id} className="block pb-1 text-sm font-semibold">
        {label}
      </label>
      {children({
        id,
        "aria-invalid": wrong ? true : undefined,
        "aria-describedby": wrong ? `${id}-wrong` : undefined,
        style: border(!!wrong),
      })}
      {wrong && (
        <p id={`${id}-wrong`} className="pt-1 text-sm font-semibold" style={{ color: DANGER }}>
          {wrong}
        </p>
      )}
    </div>
  );
}

// A date must show whole also at 320 px with twice the text size: less room around it, and no larger than that allows
const DATE_FITS = { paddingInline: "min(0.75rem, 2vw)", fontSize: "min(1rem, 7vw)" };

/** The form of a new pass, or of `pass`. It keeps what was typed: the passes only feed what stands beside it. */
function PassForm({ pass, passes, season, now }: { pass?: SeasonPass | undefined; passes: SeasonPass[]; season: string; now: string }) {
  const [values, setValues] = useState<Values>(() =>
    pass
      ? {
          target: targetOf(pass),
          amount: pass.price.amount.replace(/\.00$/, ""),
          currency: pass.price.currency,
          from: pass.valid_from,
          until: pass.valid_until,
        }
      : { target: null, amount: "", currency: passes[0]?.price.currency ?? "CHF", ...winter(now) },
  );
  const client = useQueryClient();
  const navigate = useNavigate();
  const origin = useLocation().state as From;
  const form = useRef<HTMLFormElement>(null);
  const amountInput = useRef<HTMLInputElement>(null);
  const save = useMutation({
    mutationFn: (body: PassIn) => savePass(pass?.id, body),
    // Offline it fails at once instead of waiting for a connection
    networkMode: "always",
    onSuccess: (id) => {
      // Its page loads anew rather than showing the figures from before
      client.removeQueries({ queryKey: ["passes", id], exact: true });
      refresh(client);
    },
  });
  const wrong = save.error ? reasons(save.error, save.variables!) : {};
  useEffect(() => {
    if (save.error) form.current?.querySelector<HTMLElement>("[aria-invalid]")?.focus();
  }, [save.error]);

  const change = (next: Partial<Values>) => {
    if (save.isError) save.reset();
    setValues((before) => ({ ...before, ...next }));
  };
  const { target, amount, currency, from, until } = values;
  const busy = save.isPending || save.isSuccess;
  const overlaps =
    !busy &&
    target !== null &&
    from !== "" &&
    until !== "" &&
    passes.some((other) => other.id !== pass?.id && sameTarget(other, ids(target)) && other.valid_from <= until && from <= other.valid_until);
  const again = pass ? [] : renewable(passes, now);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const price = { amount: amount.trim().replace(",", "."), currency };
    save.mutate(
      { ...ids(target), price, valid_from: from, valid_until: until },
      // Not once the page was left. Back to the pass's page where that is the entry before, so that it isn't there twice
      {
        onSuccess: (id) =>
          void (origin?.fromPass ? navigate(-1) : navigate(`/passes/${id}`, { replace: true, state: origin })),
      },
    );
  };
  const left = useRef(false);
  const cancel = (event: MouseEvent) => {
    // In another tab
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    // A new pass was started on the tab, a change on the pass's page
    if (!(origin?.fromPass || (!pass && origin?.fromTab))) return;
    event.preventDefault();
    // Once, however often it is clicked before the entry before shows
    if (left.current) return;
    left.current = true;
    void navigate(-1);
  };

  return (
    <>
      {again.length > 0 && (
        <section data-again aria-labelledby="again" className={`${card} mb-3`}>
          <h2 id="again" className="font-bold">
            {t("form.lastSeason")}
          </h2>
          <p className="pb-2 text-sm text-text-muted">{t("form.lastSeasonText")}</p>
          <ul className="flex flex-col gap-2">
            {again.map((old) => (
              <li key={old.id}>
                <button
                  type="button"
                  className={`${secondary} w-full flex-wrap justify-between gap-x-3 py-1 text-left`}
                  onClick={() => {
                    change({ target: targetOf(old), from: moveYear(old.valid_from), until: moveYear(old.valid_until) });
                    amountInput.current?.focus();
                  }}
                >
                  <span className="min-w-0">{name(old)}</span>
                  <span className="text-sm font-normal text-text-muted">
                    {datesOf({ ...old, valid_from: moveYear(old.valid_from), valid_until: moveYear(old.valid_until) })}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
      <form ref={form} noValidate onSubmit={submit} className={`${box} flex flex-col gap-4 px-[min(1rem,4vw)] py-4`}>
        <TargetSearch value={target} onChange={(found) => change({ target: found })} season={season} wrong={wrong.target} />
        <div className="flex flex-wrap items-start gap-3">
          <Labelled label={t("form.price")} wrong={wrong.amount} className="basis-32">
            {(props) => (
              <input
                {...props}
                ref={amountInput}
                inputMode="decimal"
                autoComplete="off"
                value={amount}
                onChange={(event) => change({ amount: event.target.value })}
                className={`${field} tabular-nums`}
              />
            )}
          </Labelled>
          <Labelled label={t("form.currency")} wrong={wrong.currency} className="basis-24">
            {(props) => (
              <select {...props} value={currency} onChange={(event) => change({ currency: event.target.value })} className={field}>
                {CURRENCIES.map((code) => (
                  <option key={code}>{code}</option>
                ))}
              </select>
            )}
          </Labelled>
        </div>
        <div className="flex flex-wrap items-start gap-3">
          <Labelled label={t("form.from")} wrong={wrong.from} className="basis-40">
            {(props) => (
              <input
                {...props}
                type="date"
                min="1990-01-01"
                max="2100-12-31"
                value={from}
                onChange={(event) => change({ from: event.target.value })}
                className={field}
                style={{ ...props.style, ...DATE_FITS }}
              />
            )}
          </Labelled>
          <Labelled label={t("form.until")} wrong={wrong.until} className="basis-40">
            {(props) => (
              <input
                {...props}
                type="date"
                min="1990-01-01"
                max="2100-12-31"
                value={until}
                onChange={(event) => change({ until: event.target.value })}
                className={field}
                style={{ ...props.style, ...DATE_FITS }}
              />
            )}
          </Labelled>
        </div>
        {/* There while empty, so that it is announced */}
        <output data-overlap className={overlaps ? "block rounded-lg border border-border-strong bg-bg-subtle px-3 py-2 text-sm font-semibold" : "sr-only"}>
          {overlaps ? t("form.overlap") : ""}
        </output>
        <p role="alert" className={wrong.form ? "text-sm font-semibold" : "sr-only"} style={{ color: DANGER }}>
          {wrong.form}
        </p>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <button type="submit" aria-disabled={busy || undefined} className={`${action} ${busy ? "opacity-60" : ""}`}>
            {t(busy ? "form.saving" : "form.save")}
          </button>
          <Link to={pass ? `/passes/${pass.id}` : "/passes"} replace onClick={cancel} className={link}>
            {t("form.cancel")}
          </Link>
        </div>
      </form>
      {pass && <Delete pass={pass} />}
    </>
  );
}

/** Deletes after asking. */
function Delete({ pass }: { pass: SeasonPass }) {
  const [asking, setAsking] = useState(false);
  const client = useQueryClient();
  const navigate = useNavigate();
  const origin = useLocation().state as From;
  const opener = useRef<HTMLButtonElement>(null);
  const keep = useRef<HTMLButtonElement>(null);
  const opened = useRef(false);
  const id = useId();
  const remove = useMutation({
    mutationFn: () => deletePass(pass.id),
    networkMode: "always",
    onSuccess: () => {
      // Gone from the tab at once, whether or not it can be asked again
      client.setQueryData(passesQuery.queryKey, (before) => before?.filter((other) => other.id !== pass.id));
      client.removeQueries({ queryKey: ["passes", pass.id], exact: true });
      refresh(client);
    },
  });
  const busy = remove.isPending || remove.isSuccess;
  useEffect(() => {
    if (asking) {
      opened.current = true;
      // The safe answer has the focus
      keep.current?.focus();
    } else if (opened.current) opener.current?.focus();
  }, [asking]);
  const close = () => {
    if (busy) return;
    remove.reset();
    setAsking(false);
  };
  const question = useRef<HTMLElement>(null);
  useEffect(() => {
    const node = question.current;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    node?.addEventListener("keydown", escape);
    return () => node?.removeEventListener("keydown", escape);
  });
  const failed = remove.error ? reasons(remove.error).form : "";

  if (!asking) {
    return (
      <div className="flex justify-center pt-4">
        <button ref={opener} type="button" className={`${secondary} ${danger}`} onClick={() => setAsking(true)}>
          {t("form.delete")}
        </button>
      </div>
    );
  }
  return (
    <section
      ref={question}
      data-delete
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-text`}
      className={`${card} mt-4`}
      style={border(true)}
    >
      <p id={`${id}-title`} className="font-bold">
        {t("form.deleteTitle")}
      </p>
      <p className="pt-1 text-sm text-text-muted">{[name(pass), datesOf(pass)].join(" · ")}</p>
      <p id={`${id}-text`} className="pt-2 text-sm">
        {t("form.deleteText")}
      </p>
      <p role="alert" className={failed ? "pt-2 text-sm font-semibold" : "sr-only"} style={{ color: DANGER }}>
        {failed}
      </p>
      <div className="flex flex-wrap items-center gap-2 pt-3">
        <button
          type="button"
          aria-disabled={busy || undefined}
          className={`${secondary} ${danger} ${busy ? "opacity-60" : ""}`}
          style={border(true)}
          onClick={() => {
            if (busy) return;
            remove.mutate(undefined, {
              // Over the pass's page to the tab; where the history doesn't have it so, the tab takes the form's place
              onSuccess: () =>
                void (origin?.fromPass && origin.fromTab ? navigate(-2) : navigate("/passes", { replace: true })),
            });
          }}
        >
          {t(busy ? "form.deleting" : "form.deleteYes")}
        </button>
        <button ref={keep} type="button" aria-disabled={busy || undefined} className={`${secondary} ${busy ? "opacity-60" : ""}`} onClick={close}>
          {t("form.deleteNo")}
        </button>
      </div>
    </section>
  );
}

/** Both pages wait for the passes and the user; `id` is the pass to change. */
function PassFormPage({ id }: { id?: number }) {
  const passes = useQuery(passesQuery);
  // Loaded before any screen shows
  const me = useQuery(meQuery).data;
  // The form starts from the passes as they are now, not from what was cached, and keeps what it started with
  const [start, setStart] = useState<{ pass: SeasonPass | undefined }>();
  if (!start && passes.data && !passes.isFetching) {
    const pass = id === undefined ? undefined : passes.data.find((other) => other.id === id);
    if (id === undefined || pass) setStart({ pass });
  }
  const title = t(id === undefined ? "pass.add" : "pass.edit");
  // Forward after deleting it
  const [gone] = useState(() => id !== undefined && deleted.has(id));
  // Not after a failed request: an older list may lack a pass that is there
  const missing = !start && passes.data && !passes.isFetching && !passes.isError;
  // Opened from the tab or the pass's page and not there now: deleted, also where a reload has forgotten that
  const origin = useLocation().state as From;
  if (gone || (missing && (origin?.fromTab || origin?.fromPass))) return <Navigate to="/passes" replace />;
  // The pass, as "Cancel" leads there; of one that is gone, the tab
  const up =
    id === undefined
      ? undefined
      : missing
        ? { to: "/passes", label: t("passes.title") }
        : { to: `/passes/${id}`, label: t("pass.yours"), behind: origin?.fromPass, replace: true };
  return (
    <Page up={up}>
      {!missing && (
        <Heading title={title} className="pb-3 text-2xl font-bold">
          {title}
        </Heading>
      )}
      {start && passes.data && me ? (
        <PassForm pass={start.pass} passes={passes.data} season={me.current_season} now={today(me.time_zone)} />
      ) : missing ? (
        <div className="py-4">
          <Heading title={t("pass.notFound")} className={message}>
            {t("pass.notFound")}
          </Heading>
        </div>
      ) : passes.isError ? (
        <Failed error={passes.error} retry={() => void passes.refetch()} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}

export const NewPassPage = () => <PassFormPage />;

export function EditPassPage() {
  const { id = "" } = useParams();
  return /^\d{1,15}$/.test(id) ? <PassFormPage key={id} id={Number(id)} /> : <NotFoundPage />;
}
