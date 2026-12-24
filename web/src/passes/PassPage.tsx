import { useQuery } from "@tanstack/react-query";
import { Fragment } from "react";
import { Link, useParams } from "react-router";

import { meQuery } from "../api/me";
import { type PassDetail, passQuery, type TicketDay } from "../api/passes";
import { NotFoundPage } from "../app/NotFoundPage";
import { Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatNumber } from "../format";
import { t, tn } from "../messages/passes";
import { card, Chevron, datesOf, dayIn, money, name, Note, today, Verdict } from "./PassesPage";

const focus = "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link";
export const list = "rounded-xl border border-border bg-bg-card";

/** The one ticket of the day, or why there is none to count. */
function Ticket({ day }: { day: TicketDay }) {
  const { ticket, other_ticket, source } = day;
  const other = other_ticket && money(other_ticket);
  return (
    <span className="ml-auto max-w-36 text-right">
      <span className={`block tabular-nums ${ticket ? "font-bold" : "text-sm text-text-muted"}`}>
        {ticket ? money(ticket) : (other ?? t("pass.noPrice"))}
      </span>
      {!ticket && other && <span className="block text-xs text-text-muted">{t("pass.notCompared")}</span>}
      {ticket && other && <span className="ml-auto block max-w-24 text-xs text-text-muted">{t("pass.alsoNotCounted", { amount: other })}</span>}
      {source === "own" && <span className="block text-xs text-text-muted">{t("pass.yourPrice")}</span>}
    </span>
  );
}

function What({ day, date }: { day: TicketDay; date: string }) {
  return (
    // The ticket goes below where large text leaves no room beside
    <span className="flex flex-wrap items-start justify-between gap-x-3">
      <span className="min-w-0 flex-1 basis-32">
        <span className="block font-bold">{date}</span>
        <span className="block text-sm leading-tight text-text-muted">
          {day.areas.map((area) => area.name).join(t("list.separator"))}
        </span>
      </span>
      <Ticket day={day} />
    </span>
  );
}

/** A day opens with a tap on its row; with several recordings each has its link. */
export function TicketRow({ day, date }: { day: TicketDay; date: string }) {
  const [first, ...more] = day.day_ids;
  return (
    <li data-day className="border-b border-border last:border-0">
      {more.length === 0 ? (
        <Link to={`/days/${first}`} className={`flex min-h-11 items-center gap-[min(0.75rem,2vw)] px-[min(1rem,4vw)] py-2 ${focus}`}>
          <span className="min-w-0 flex-1">
            <What day={day} date={date} />
          </span>
          <Chevron />
        </Link>
      ) : (
        <div className="px-[min(1rem,4vw)] pt-2">
          <What day={day} date={date} />
          <p className="flex flex-wrap gap-x-4">
            {day.day_ids.map((id, index) => (
              <Link
                key={id}
                to={`/days/${id}`}
                aria-label={t("pass.recordingOf", { number: index + 1, date })}
                className={link}
              >
                {t("pass.recording", { number: index + 1 })}
              </Link>
            ))}
          </p>
        </div>
      )}
    </li>
  );
}

function Days({ pass }: { pass: PassDetail }) {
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
            <TicketRow day={day} date={dayIn(pass, day.date)} />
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
  return (
    <>
      <Heading title={name(pass)} className="text-2xl leading-tight font-bold">
        {name(pass)}
      </Heading>
      <p className="text-sm text-text-muted">{[datesOf(pass), t("passes.price", { amount: money(pass.price) })].join(" · ")}</p>
      <section data-card className={card}>
        <Verdict pass={pass} ended={ended} />
      </section>
      {!ended && pass.name && (
        <Link to={`/areas?${new URLSearchParams({ pass: pass.name })}`} className={`${link} mt-2`}>
          {t("areas.onThisPass")}
        </Link>
      )}
      {pass.days.length > 0 && <Days pass={pass} />}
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
  return (
    <Page>
      {query.data && timeZone ? (
        <Detail pass={query.data} now={today(timeZone)} />
      ) : query.isError ? (
        <>
          <Failed page error={query.error} retry={() => void query.refetch()} texts={{ gone: t("pass.notFound") }} />
          <Link to="/passes" className={link}>
            {t("pass.all")}
          </Link>
        </>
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
