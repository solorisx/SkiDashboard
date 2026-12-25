import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useId, useRef, useState } from "react";

import { ApiError } from "../api/client";
import { type PriceChange, saveTicketPrice, type TicketDay } from "../api/passes";
import { action, link } from "../app/ui";
import { formatNumber } from "../format";
import { t, tn } from "../messages/passes";
import { priceText } from "./PassesPage";

/** The six of the server's `CURRENCIES`. */
const CURRENCIES = ["CHF", "EUR", "USD", "GBP", "JPY", "CNY"];

export const buttonId = (date: string) => `ticket-${date}`;
const focusButton = (date: string) => document.getElementById(buttonId(date))?.focus();

type Saved = { date: string; areaId: number; season: string; removed: boolean; fresh: boolean };

/** Which row of a list has its form open, what is being saved and what was last saved. One form at a time. */
export function useTicketEditor() {
  const client = useQueryClient();
  const [open, setOpen] = useState<string | null>(null);
  const [saved, setSaved] = useState<Saved | null>(null);
  // Every query of the passes: the list, the page of each pass and the days without one
  const fetched = () =>
    client.invalidateQueries({ queryKey: ["passes"] }, { throwOnError: true }).then(
      () => true,
      () => false,
    );
  const mutation = useMutation({
    mutationFn: async (change: PriceChange) => {
      await saveTicketPrice(change);
      return fetched();
    },
    // Offline it fails at once instead of waiting for a connection
    networkMode: "always",
  });
  const busy = mutation.isPending;
  return {
    open,
    saved,
    busy,
    error: mutation.error,
    clearError: () => {
      if (mutation.isError) mutation.reset();
    },
    show(date: string) {
      // Its form is there already: what was typed stays
      if (open === date) return document.querySelector<HTMLElement>(`#form-${date} [inputmode=decimal]`)?.focus();
      if (busy) return;
      mutation.reset();
      setSaved(null);
      setOpen(date);
    },
    close() {
      if (busy || open === null) return;
      mutation.reset();
      setOpen(null);
      focusButton(open);
    },
    submit(date: string, change: PriceChange) {
      if (busy) return;
      mutation.mutate(change, {
        onSuccess: (fresh) => {
          setOpen(null);
          setSaved({ date, areaId: change.areaId, season: change.season, removed: !change.price, fresh });
          focusButton(date);
        },
      });
    },
    async retry() {
      const fresh = await fetched();
      setSaved((before) => before && { ...before, fresh });
      if (fresh && saved) focusButton(saved.date);
    },
  };
}

export type Editor = ReturnType<typeof useTicketEditor>;

/** What the rows of one list need for their forms. `summary` says where the figures stand now. */
export type Prices = { editor: Editor; days: TicketDay[]; passCurrency?: string; summary: () => string };

/** What was saved, in the place of the form. It is there, empty, while the form is open, so that it is announced. */
export function Outcome({ date, prices: { editor, days, summary } }: { date: string; prices: Prices }) {
  const saved = editor.saved?.date === date ? editor.saved : null;
  if (!saved && editor.open !== date) return null;
  let text = "";
  if (saved) {
    const count = days.filter((day) => day.season === saved.season && day.areas.some((area) => area.id === saved.areaId)).length;
    const done = saved.removed ? "price.removedFor" : "price.savedFor";
    text = saved.fresh
      ? `${tn(done, count, { count: formatNumber(count) })} ${summary()}`
      : t(saved.removed ? "price.removedStale" : "price.savedStale");
  }
  return (
    <div className={saved ? "flex flex-wrap items-center gap-x-3 border-t border-border bg-bg-subtle px-[min(1rem,4vw)] py-2 text-sm font-semibold" : ""}>
      <output data-saved className="block min-w-0">
        {text}
      </output>
      {saved && !saved.fresh && (
        <button type="button" className={link} onClick={() => void editor.retry()}>
          {t("app.retry")}
        </button>
      )}
    </div>
  );
}

type Field = "amount" | "currency";

/** What the server refused: at a field where it names one, else for the form. */
function reason(error: unknown, currency: string): { field?: Field; text: string } {
  if (!(error instanceof ApiError)) return { text: t("price.offline") };
  if (error.status === 429) return { text: t("price.tooMany") };
  if (error.status >= 500) return { text: t("price.serverError") };
  if (error.status === 404) return { text: t("price.gone") };
  const [refused] = error.fields;
  if (error.status === 422 && refused) {
    if (refused.code === "whole_amount") return { field: "amount", text: t("price.noCents", { currency }) };
    if (refused.path.includes("currency")) return { field: "currency", text: t("price.badCurrency") };
    if (refused.path.includes("amount")) return { field: "amount", text: t("price.badAmount") };
  }
  return { text: t("price.refused") };
}

/** Areas without a price first, then those with one in another currency than the pass's. */
function byNeed(areas: TicketDay["areas"], passCurrency?: string) {
  const need = ({ price }: TicketDay["areas"][number]) =>
    !price ? 0 : passCurrency && price.currency !== passCurrency ? 1 : 2;
  return areas.toSorted((a, b) => need(a) - need(b));
}

/**
 * The currency to offer, and the known amount only if it is in that currency: it is never read as another one. A range
 * is no amount that was paid, so it isn't filled in either.
 */
function start(area: TicketDay["areas"][number], passCurrency?: string) {
  const currency = passCurrency ?? area.price?.currency ?? "CHF";
  const amount = area.price?.currency === currency && !area.price_high ? area.price.amount.replace(/\.00$/, "") : "";
  return { currency, amount };
}

const field =
  "min-h-11 w-full rounded-lg border border-border-strong bg-bg-card px-3 text-base text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
// Styles, not classes, for what only this form needs: classes load with the app
const DANGER = "var(--sl-danger-text)";
const border = (wrong: boolean) => (wrong ? { borderColor: DANGER, borderWidth: 2 } : undefined);
const secondary =
  "inline-flex min-h-11 items-center rounded-lg border border-border-strong bg-bg-card px-4 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";

export function PriceForm({ day, prices: { editor, days, passCurrency } }: { day: TicketDay; prices: Prices }) {
  const areas = byNeed(day.areas, passCurrency);
  const [areaId, setAreaId] = useState(areas[0]!.id);
  const area = areas.find(({ id }) => id === areaId) ?? areas[0]!;
  const [{ currency, amount }, setMoney] = useState(() => start(area, passCurrency));
  const id = useId();
  const form = useRef<HTMLFormElement>(null);
  const amountInput = useRef<HTMLInputElement>(null);
  const currencyInput = useRef<HTMLSelectElement>(null);

  useEffect(() => {
    // Not in jsdom
    form.current?.scrollIntoView?.({ block: "nearest" });
    const first = form.current?.querySelector<HTMLElement>("input[type=radio]:checked") ?? amountInput.current;
    first?.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    const node = form.current;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") editor.close();
    };
    node?.addEventListener("keydown", escape);
    return () => node?.removeEventListener("keydown", escape);
  });

  const failed = editor.error ? reason(editor.error, currency) : null;
  const refused = failed?.field;
  // A new try clears the error first, so the same refusal focuses its field again
  useEffect(() => {
    if (refused) (refused === "amount" ? amountInput : currencyInput).current?.focus();
  }, [refused]);

  const own = new Set(
    days
      .filter((other) => other.season === day.season)
      .flatMap((other) => other.areas.filter((found) => found.id === area.id && found.own))
      .map((found) => `${found.price?.currency} ${found.price?.amount}`),
  );
  const change = (price: PriceChange["price"]) => editor.submit(day.date, { areaId: area.id, season: day.season, price });
  const save = (event: FormEvent) => {
    event.preventDefault();
    change({ amount: amount.trim().replace(",", "."), currency });
  };
  const wrong = (name: Field) => failed?.field === name;
  const dimmed = editor.busy ? "opacity-60" : "";
  const describedBy = (name: Field) => (wrong(name) ? `${id}-wrong` : undefined);
  return (
    <form
      ref={form}
      id={`form-${day.date}`}
      noValidate
      aria-labelledby={`${id}-title`}
      onSubmit={save}
      className="border-t border-border bg-bg-subtle px-[min(1rem,4vw)] py-3"
    >
      <p id={`${id}-title`} className="leading-tight font-bold">
        {t("price.title", { area: area.name, season: `${day.season.slice(0, 4)}/${day.season.slice(7)}` })}
      </p>
      <p className="pt-1 text-sm text-text-secondary">{t("price.scope")}</p>
      {areas.length > 1 && (
        <fieldset className="pt-3">
          <legend className="text-sm font-semibold">{t("price.area")}</legend>
          {areas.map((choice) => (
            <label key={choice.id} className="flex min-h-11 items-center gap-x-2">
              <input
                type="radio"
                name={`${id}-area`}
                checked={choice.id === area.id}
                onChange={() => {
                  editor.clearError();
                  setAreaId(choice.id);
                  setMoney(start(choice, passCurrency));
                }}
                className="size-5 shrink-0"
                style={{ accentColor: "var(--sl-link)" }}
              />
              {/* The price goes below the name where large text leaves no room beside */}
              <span className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-2">
                <span className="min-w-0">{choice.name}</span>
                <span className="ml-auto text-sm text-text-muted tabular-nums">
                  {choice.price ? priceText(choice.price, choice.price_high) : t("price.none")}
                </span>
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <div className="flex flex-wrap items-center gap-3 pt-2">
        <label className="min-w-0 flex-1 basis-32">
          <span className="block pb-1 text-sm font-semibold">{t("price.amount")}</span>
          <input
            ref={amountInput}
            inputMode="decimal"
            autoComplete="off"
            enterKeyHint="done"
            value={amount}
            onChange={(event) => {
              editor.clearError();
              setMoney({ currency, amount: event.target.value });
            }}
            aria-invalid={wrong("amount") || undefined}
            aria-describedby={describedBy("amount")}
            className={`${field} tabular-nums`}
            style={border(wrong("amount"))}
          />
        </label>
        <label className="min-w-0 flex-1 basis-24">
          <span className="block pb-1 text-sm font-semibold">{t("price.currency")}</span>
          <select
            ref={currencyInput}
            value={currency}
            onChange={(event) => {
              editor.clearError();
              setMoney({ currency: event.target.value, amount });
            }}
            aria-invalid={wrong("currency") || undefined}
            aria-describedby={describedBy("currency")}
            className={field}
            style={border(wrong("currency"))}
          >
            {CURRENCIES.map((code) => (
              <option key={code}>{code}</option>
            ))}
          </select>
        </label>
      </div>
      {area.price && (area.price.currency !== currency || area.price_high) && (
        <p className="pt-1 text-sm text-text-muted">{t("price.known", { amount: priceText(area.price, area.price_high) })}</p>
      )}
      {own.size > 1 && <p className="pt-1 text-sm font-semibold">{t("price.replaces")}</p>}
      <p role="alert" id={`${id}-wrong`} className={`text-sm font-semibold ${failed ? "pt-2" : ""}`} style={{ color: DANGER }}>
        {failed?.text}
      </p>
      <div className="flex flex-wrap items-center gap-2 pt-3">
        <button type="submit" aria-disabled={editor.busy || undefined} className={`${action} ${dimmed}`}>
          {t(editor.busy ? "price.saving" : "price.save")}
        </button>
        <button type="button" aria-disabled={editor.busy || undefined} className={`${secondary} ${dimmed}`} onClick={editor.close}>
          {t("price.cancel")}
        </button>
        {area.price && area.own && (
          <button type="button" aria-disabled={editor.busy || undefined} className={`${link} ml-auto ${dimmed}`} onClick={() => change(null)}>
            {t("price.remove")}
          </button>
        )}
      </div>
    </form>
  );
}
