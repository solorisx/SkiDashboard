/**
 * The second way in, below the files: connect Strava, or see the sync and start one. Connecting and disconnecting are
 * the current app's pages, so they are plain links that leave this app. If connecting didn't work, the way back says
 * why in the address (`?strava=`).
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, type Ref, useEffect, useRef, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { GIVE_UP_MS, POLL_MS, startSync, type Strava, stravaQuery, type Sync } from "../api/strava";
import { action, link } from "../app/ui";
import { formatDate, formatNumber, formatTime } from "../format";
import { t } from "../messages/import";
import { t as settingsText } from "../messages/settings";

const CONNECT = "/accounts/strava/login/?process=connect&next=/app/import";
const RUNNING = ["queued", "listing", "importing", "waiting"];
/** A sync that waited is given this long past its time to report again. */
const RESUME_GRACE_MS = 60_000;
/** A result that this visit didn't watch is only news for this long. */
const OLD_DONE_MS = 10 * 60_000;
const REASONS = {
  reconnect: "strava.reason.reconnect",
  not_connected: "strava.reason.notConnected",
  strava_error: "strava.reason.stravaError",
} as const;
const SKIPPED = { not_ski: "strava.skipped.notSki", deleted: "strava.skipped.deleted", already_imported: "strava.skipped.known" } as const;

/** Whether a sync was at work `at` that time. A wait whose time had passed is left over from a lost run. */
const running = (sync: Sync, watched: boolean, at: number) =>
  RUNNING.includes(sync.state) &&
  !(sync.state === "waiting" && !(Date.parse(sync.resume_at ?? "") + (watched ? RESUME_GRACE_MS : 0) > at));

/** "14:05", with the day if it isn't today. */
function when(at: string | number, timeZone: string) {
  const day = formatDate(new Date(at), timeZone);
  const time = formatTime(new Date(at), timeZone);
  // Not `formatDateTime`: nothing else uses it, so it would join the first load
  return day === formatDate(new Date(), timeZone) ? time : `${day}, ${time}`;
}

function progress(sync: Sync, timeZone: string) {
  if (sync.state === "listing") return t("strava.listing");
  if (sync.state === "waiting") return t("strava.waiting", { time: when(sync.resume_at!, timeZone) });
  if (sync.state === "importing") {
    return t("strava.importing", { done: formatNumber(sync.ok + sync.failed), total: formatNumber(sync.total) });
  }
  return t("strava.queued");
}

function counts(sync: Sync) {
  const parts = [t("strava.imported", { count: formatNumber(sync.ok) })];
  const reasons = (Object.keys(SKIPPED) as (keyof typeof SKIPPED)[]).filter((key) => sync.skipped[key] > 0);
  if (reasons.length) {
    const total = reasons.reduce((sum, key) => sum + sync.skipped[key], 0);
    const detail = reasons.map((key) => t(SKIPPED[key], { count: formatNumber(sync.skipped[key]) })).join(", ");
    parts.push(t("strava.skipped", { count: formatNumber(total), detail }));
  }
  if (sync.failed > 0) parts.push(t("strava.failedCount", { count: formatNumber(sync.failed) }));
  return parts.join(", ");
}

/** Strava's own button, unchanged: their brand rules. */
const ConnectButton = () => (
  <a href={CONNECT} className="inline-flex min-h-11 max-w-full items-center rounded-md focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link">
    <img src="/static/img/btn_strava_connect_with_orange.svg" alt={t("strava.button")} width={237} height={48} className="min-w-0" />
  </a>
);

const Card = ({ title, heading, children }: { title: string; heading?: Ref<HTMLHeadingElement>; children: ReactNode }) => (
  <section data-strava className="mt-6 rounded-xl border border-border bg-bg-card p-4">
    <h2 ref={heading} tabIndex={-1} className="font-semibold outline-hidden">
      {title}
    </h2>
    {children}
  </section>
);

const note = "pt-1 text-sm text-text-muted";

/** Why connecting didn't work, said once: read at mount, then taken out of the address. */
function useReturned() {
  const [params, setParams] = useSearchParams();
  const { pathname } = useLocation();
  const [why] = useState(() => params.get("strava"));
  useEffect(() => {
    if (!params.has("strava")) return;
    const rest = new URLSearchParams(params);
    rest.delete("strava");
    // In place of this entry: not again on Back or a reload
    setParams(rest, { replace: true });
  }, [params, setParams]);

  if (why !== "other" && why !== "cancelled" && why !== "second") return null;
  const [before, after] = t("strava.elsewhere").split("{write}");
  return (
    <p role="alert" className="mt-2 rounded-lg border border-border-strong px-3 py-2 text-sm">
      {why !== "other" ? (
        t(why === "cancelled" ? "strava.cancelled" : "strava.second")
      ) : (
        <>
          {before}
          {/* Inside the sentence: the padding makes the target tall enough without opening up the lines */}
          <Link to="/feedback" state={{ from: pathname }} className="py-3.5 whitespace-nowrap text-link underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link">
            {t("strava.writeUs")}
          </Link>
          {after}
        </>
      )}
    </p>
  );
}

export function StravaCard() {
  const returned = useReturned();
  const queryClient = useQueryClient();
  const timeZone = useQuery(meQuery).data?.time_zone;
  const [watched, setWatched] = useState(false);
  const [gaveUp, setGaveUp] = useState(false);
  const query = useQuery({
    ...stravaQuery,
    // Not while the page is hidden, and the observer is gone with the screen
    refetchInterval: ({ state }) => {
      const signedOut = state.error instanceof ApiError && state.error.status === 401;
      if (signedOut || gaveUp || !state.data) return false;
      return running(state.data.sync, watched, state.dataUpdatedAt) && POLL_MS;
    },
  });
  const data: Strava | undefined = query.data;
  const active = !!data && running(data.sync, watched, query.dataUpdatedAt);
  if (active && !watched) setWatched(true);
  if (!active && gaveUp) setGaveUp(false);

  useEffect(() => {
    if (!active) return;
    const timer = window.setTimeout(() => setGaveUp(true), GIVE_UP_MS);
    return () => window.clearTimeout(timer);
  }, [active]);

  // A day more has arrived: what shows days is asked for again. What an earlier sync had brought isn't news
  const ok = useRef<number>(undefined);
  const arrived = data?.sync.ok;
  useEffect(() => {
    if (arrived === undefined) return;
    if (arrived > (ok.current ?? (active ? 0 : arrived))) {
      for (const queryKey of [["days"], ["areas"], ["passes"]]) void queryClient.invalidateQueries({ queryKey });
    }
    ok.current = arrived;
  }, [arrived, active, queryClient]);

  const heading = useRef<HTMLHeadingElement>(null);
  const [again, setAgain] = useState<number>();
  const [problem, setProblem] = useState(false);
  const starting = useRef(false);

  // Gone once its time has come
  useEffect(() => {
    if (!again) return;
    const timer = window.setTimeout(() => setAgain(undefined), again - Date.now());
    return () => window.clearTimeout(timer);
  }, [again]);

  if (!timeZone) return null;
  if (!data) {
    if (!query.isError) return null;
    return (
      <Card title={t("help.strava")}>
        {returned}
        <p className="py-2 text-sm">{t("strava.unknown")}</p>
        <button type="button" className={`${action} py-2`} onClick={() => void query.refetch()}>
          {t("app.retry")}
        </button>
      </Card>
    );
  }

  const { sync, connected, can_connect: canConnect } = data;
  // Without a link and an app to make one, there is nothing to say or to do
  if (!connected && !canConnect) return null;
  const failed = sync.state === "failed";
  // Only Strava's button helps against these
  const reconnect = failed && (sync.reason === "reconnect" || sync.reason === "not_connected");
  // Not linked: what an earlier link left behind doesn't matter
  const offer = !connected && !reconnect;
  const busy = active && !offer;
  // Strava granted no reading at the last connect: only connecting again helps
  const unread = connected && data.missing.includes("read");
  const days = data.first_import_days;
  // Reading comes first: without it, writing is not the thing to mend
  const unwritten = connected && !unread && data.missing.includes("write");
  const [beforeSettings, afterSettings] = t("strava.writeLost").split("{settings}");

  const syncNow = async () => {
    if (starting.current) return;
    starting.current = true;
    setAgain(undefined);
    setProblem(false);
    try {
      const next = await startSync();
      setAgain(next);
      // The button goes away: the focus stays in the card
      if (next === undefined) heading.current?.focus({ preventScroll: true });
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 409)) setProblem(true);
    }
    await queryClient.invalidateQueries({ queryKey: stravaQuery.queryKey });
    starting.current = false;
  };

  const old = !watched && query.dataUpdatedAt - Date.parse(data.last_synced ?? "") > OLD_DONE_MS;
  const history = data.history;
  const title = offer ? "strava.connect" : reconnect ? "strava.connectAgain" : "strava.connected";
  return (
    <Card title={t(title)} heading={heading}>
      {returned}
      {offer && (
        <p className={note}>
          {days === null
            ? t("strava.connectAll")
            : t("strava.connectLimit", { period: days === 365 ? t("strava.year") : t("strava.days", { count: formatNumber(days) }) })}
        </p>
      )}
      {!offer && !busy && !reconnect && (
        <p className={note}>
          {data.last_synced ? t("strava.lastSync", { time: when(data.last_synced, timeZone) }) : t("strava.never")}
        </p>
      )}
      {/* Always there, so that a screen reader hears how a sync goes on and how it ended */}
      <output className="block">
        {busy ? (
          <span className="block py-1">{gaveUp ? t("strava.still") : progress(sync, timeZone)}</span>
        ) : (
          !offer && (
            <>
              {failed && (
                <span className="block pt-1 text-sm font-semibold text-danger-text">
                  {sync.reason ? t("strava.failedReason", { reason: t(REASONS[sync.reason]) }) : t("strava.failed")}
                </span>
              )}
              {sync.state === "done" && !old && <span className="block pt-1 text-sm">{counts(sync)}</span>}
            </>
          )
        )}
      </output>
      {busy && !gaveUp && sync.state === "importing" && (
        // The base style sheet takes the native look, and with it the accent colour. Inline: see the first load
        <progress
          aria-label={t("strava.progress")}
          style={{ all: "revert", width: "100%", accentColor: "var(--sl-link)" }}
          value={sync.ok + sync.failed}
          max={sync.total}
        />
      )}
      {!offer && !busy && !failed && history && (
        <p className={note}>
          {history.state === "waiting" && history.resume_at
            ? t("strava.historyWaiting", { time: when(history.resume_at, timeZone) })
            : t("strava.history")}
        </p>
      )}
      {again !== undefined && !busy && !offer && (
        <p role="alert" className="pt-2 text-sm font-semibold text-warning-text">
          {again ? t("strava.again", { time: when(again, timeZone) }) : t("strava.againLater")}
        </p>
      )}
      {problem && !busy && !offer && (
        <p role="alert" className="pt-2 text-sm font-semibold text-danger-text">
          {t("strava.notStarted")}
        </p>
      )}
      {reconnect && !canConnect && <p className={note}>{t("strava.noApp")}</p>}
      {unread && <p className="pt-2 text-sm font-semibold text-warning-text">{settingsText("strava.missingRead")}</p>}
      {unwritten && (
        <p className="pt-2 pb-1 text-sm font-semibold text-warning-text">
          {beforeSettings}
          {/* Inside the sentence, as the link to feedback above */}
          <Link to="/settings/strava" className="py-3.5 whitespace-nowrap text-link underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link">
            {t("strava.inSettings")}
          </Link>
          {afterSettings}
        </p>
      )}
      {(offer || reconnect || unread) && canConnect && (
        <div className="pt-3">
          <ConnectButton />
        </div>
      )}
      {connected && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 pt-3">
          {!busy && !reconnect && (
            <button
              type="button"
              onClick={() => void syncNow()}
              className="min-h-11 rounded-lg border border-border-strong px-4 py-2 font-semibold text-link focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
            >
              {t("strava.sync")}
            </button>
          )}
          <Link to="/settings/strava" className={`${link} text-sm`}>
            {t("strava.disconnect")}
          </Link>
        </div>
      )}
    </Card>
  );
}
