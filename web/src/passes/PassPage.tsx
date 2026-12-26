import { useQuery } from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { Link, Navigate, useLocation, useParams } from "react-router";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { deleted, type PassDetail, passQuery, type TicketDay } from "../api/passes";
import { NotFoundPage } from "../app/NotFoundPage";
import { action, Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatNumber } from "../format";
import { t, tn } from "../messages/passes";
import { card, Chevron, datesOf, dayIn, headline, missing, money, name, Note, priceText, result, today, Verdict } from "./PassesPage";
import { buttonId, Outcome, PriceForm, type Prices, useTicketEditor } from "./PriceForm";

const focus = "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link";
export const list = "rounded-xl border border-border bg-bg-card";

/** What stands on a day's ticket: its amount, or why there is none to count, and what is said of it. */
function ticketTexts({ ticket, ticket_high, other_ticket, other_ticket_high, source }: TicketDay) {
  const other = other_ticket && priceText(other_ticket, other_ticket_high);
  return {
    amount: ticket ? priceText(ticket, ticket_high) : (other ?? t("pass.noPrice")),
    notCompared: !ticket && other ? t("pass.notCompared") : "",
    alsoNotCounted: ticket && other ? t("pass.alsoNotCounted", { amount: other }) : "",
    // Not beside a range: another area of the day can cost more than the user's own price
    own: source === "own" && !(ticket ? ticket_high : other_ticket_high) ? t("pass.yourPrice") : "",
  };
}

/** The one ticket of the day, or why there is none to count. */
function Ticket({ day }: { day: TicketDay }) {
  const { amount, notCompared, alsoNotCounted, own } = ticketTexts(day);
  const look = day.ticket ? "font-bold" : day.other_ticket ? "text-sm text-text-muted" : "text-sm font-semibold text-link";
  return (
    <>
      <span className={`block tabular-nums ${look}`}>{amount}</span>
      {notCompared && <span className="block text-xs text-text-muted">{notCompared}</span>}
      {alsoNotCounted && <span className="ml-auto block max-w-24 text-xs text-text-muted">{alsoNotCounted}</span>}
      {own && <span className="block text-xs text-text-muted">{own}</span>}
    </>
  );
}

/** The ticket is a button that opens the form of its price. */
function TicketButton({ day, date, prices }: { day: TicketDay; date: string; prices: Prices }) {
  const { editor } = prices;
  const open = editor.open === day.date;
  return (
    <button
      type="button"
      id={buttonId(day.date)}
      aria-label={t("price.edit", { price: Object.values(ticketTexts(day)).filter(Boolean).join(" "), date })}
      aria-expanded={open}
      aria-controls={open ? `form-${day.date}` : undefined}
      onClick={() => (open ? editor.close() : editor.show(day.date))}
      // Positioned and after the link that covers the row, so it lies above it. No z-index: it would cover the tab bar
      className={`relative ml-auto min-h-11 max-w-full shrink-0 rounded-lg border border-border-strong px-3 py-1 text-right ${
        day.ticket ? "" : "border-dashed"
      } ${open ? "bg-bg-subtle" : "bg-bg-card"} focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link`}
    >
      <Ticket day={day} />
    </button>
  );
}

const stretched =
  "block min-h-11 after:absolute after:inset-0 focus-visible:outline-hidden focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 focus-visible:after:outline-link";

/** As wide as the sign, and nothing where the row is narrower than 12rem. Not a class: those load with the app. */
const CHEVRON_ROOM = { width: "clamp(0px, (100% - 12rem) * 999, 1.25rem)", overflow: "hidden" };

/** A day opens with a tap on its row, its price with a tap on the ticket; several recordings each have their link. */
export function TicketRow({ day, date, prices }: { day: TicketDay; date: string; prices: Prices }) {
  const [first, ...more] = day.day_ids;
  const what = (
    <>
      <span className="block font-bold">{date}</span>
      <span className="block text-sm leading-tight text-text-muted">{day.areas.map((area) => area.name).join(t("list.separator"))}</span>
    </>
  );
  return (
    <li data-day className="border-b border-border last:border-0">
      <div className={`px-[min(1rem,4vw)] ${more.length ? "pt-2" : "relative py-2"}`}>
        <div className="flex items-center gap-[min(0.75rem,2vw)]">
          {/* The ticket goes below where large text leaves no room beside */}
          <div className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-3 gap-y-1">
            <div className="min-w-0 flex-1 basis-32">
              {more.length === 0 ? (
                <Link to={`/days/${first}`} className={stretched}>
                  {what}
                </Link>
              ) : (
                what
              )}
            </div>
            <TicketButton day={day} date={date} prices={prices} />
          </div>
          {/* Large text takes its room: the ticket's amount needs it to stay whole. Without a chevron the room is
              kept, so that the tickets stand in one line */}
          <span style={CHEVRON_ROOM}>{more.length === 0 && <Chevron />}</span>
        </div>
      </div>
      {more.length > 0 && (
        <p className="flex flex-wrap gap-x-4 px-[min(1rem,4vw)]">
          {day.day_ids.map((id, index) => (
            <Link key={id} to={`/days/${id}`} aria-label={t("pass.recordingOf", { number: index + 1, date })} className={link}>
              {t("pass.recording", { number: index + 1 })}
            </Link>
          ))}
        </p>
      )}
      {prices.editor.open === day.date && <PriceForm day={day} prices={prices} />}
      <Outcome date={day.date} prices={prices} />
    </li>
  );
}

function Days({ pass, prices }: { pass: PassDetail; prices: Prices }) {
  const { paid_off_day, at_latest } = pass.verdict;
  return (
    <>
      <h2 className="pt-5 pb-1.5 font-semibold text-text-secondary">
        {tn("pass.skiDays", pass.days.length, { count: formatNumber(pass.days.length) })}
      </h2>
      <ul className={list}>
        {pass.days.map((day) => (
          <Fragment key={day.date}>
            {/* Newest first: the line stands above the day whose ticket reached the price */}
            {day.pays_off && paid_off_day !== null && (
              <li data-paid className="flex items-center gap-[min(0.75rem,2vw)] border-b border-border px-[min(1rem,4vw)] py-2 text-center text-sm font-bold text-link before:h-0.5 before:min-w-2 before:flex-1 before:bg-link after:h-0.5 after:min-w-2 after:flex-1 after:bg-link">
                <span>{t(at_latest ? "pass.paidHereBy" : "pass.paidHere")}</span>
              </li>
            )}
            <TicketRow day={day} date={dayIn(pass, day.date)} prices={prices} />
          </Fragment>
        ))}
      </ul>
    </>
  );
}

function OtherDays({ pass }: { pass: PassDetail }) {
  return (
    <>
      <h2 className="pt-5 pb-1.5 font-semibold text-text-secondary">{t("pass.otherDays")}</h2>
      <ul data-other className={list}>
        {pass.other_days.map((day) => (
          <li key={day.date} className="border-b border-border last:border-0">
            <Link to={`/passes/${day.pass_id}`} className={`flex min-h-11 flex-wrap items-center justify-between gap-x-3 px-[min(1rem,4vw)] py-2 ${focus}`}>
              <span className="font-bold">{dayIn(pass, day.date)}</span>
              <span className="text-sm text-text-secondary">{day.pass_name || t("pass.anotherPass")}</span>
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}

function Detail({ pass, now }: { pass: PassDetail; now: string }) {
  const ended = pass.valid_until < now;
  const from = useLocation().state as object | null;
  const editor = useTicketEditor();
  const prices: Prices = {
    editor,
    days: pass.days,
    passCurrency: pass.price.currency,
    summary: () => (pass.verdict.state === "unpriced" ? missing(pass, ended) : ended ? result(pass) : headline(pass)),
  };
  // The newest day without a price, as listed
  const gap = pass.verdict.state === "unpriced" ? pass.days.find((day) => !day.ticket) : undefined;
  return (
    <>
      <Heading title={name(pass)} className="text-2xl leading-tight font-bold">
        {name(pass)}
      </Heading>
      <div className="flex flex-wrap items-center gap-x-3">
        <p className="text-sm text-text-muted">{[datesOf(pass), t("passes.price", { amount: money(pass.price) })].join(" · ")}</p>
        <Link to={`/passes/${pass.id}/edit`} state={{ ...from, fromPass: true }} aria-label={t("pass.changeThis")} className={link}>
          {t("pass.change")}
        </Link>
      </div>
      <section data-card className={card}>
        <Verdict pass={pass} ended={ended} />
        {gap && (
          <button type="button" className={`${action} mt-3 py-2`} onClick={() => prices.editor.show(gap.date)}>
            {t("price.enterMissing")}
          </button>
        )}
      </section>
      {!ended && pass.name && (
        <Link to={`/areas?${new URLSearchParams({ pass: pass.name })}`} className={`${link} mt-2`}>
          {t("areas.onThisPass")}
        </Link>
      )}
      {pass.days.length > 0 && <Days pass={pass} prices={prices} />}
      {pass.other_days.length > 0 && <OtherDays pass={pass} />}
      {!pass.days.length && !pass.other_days.length && (
        <Note>
          <p>{t(ended ? "pass.nothingListed" : "pass.nothingListedYet")}</p>
        </Note>
      )}
    </>
  );
}

function PassView({ id }: { id: number }) {
  const query = useQuery(passQuery(id));
  // Loaded before any screen shows
  const timeZone = useQuery(meQuery).data?.time_zone;
  // Back after deleting it
  const [gone] = useState(() => deleted.has(id));
  // Opened from the tab and not there now: deleted, also where a reload has forgotten that
  const origin = useLocation().state as { fromTab?: boolean; fromPass?: boolean } | null;
  const lost = !query.data && query.error instanceof ApiError && query.error.status === 404;
  if (gone || (lost && (origin?.fromTab || origin?.fromPass))) return <Navigate to="/passes" replace />;
  return (
    <Page>
      {query.data && timeZone ? (
        <Detail pass={query.data} now={today(timeZone)} />
      ) : query.isError ? (
        <Failed page error={query.error} retry={() => void query.refetch()} texts={{ gone: t("pass.notFound") }} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}

export function PassPage() {
  const { id = "" } = useParams();
  return /^\d{1,15}$/.test(id) ? <PassView key={id} id={Number(id)} /> : <NotFoundPage />;
}
