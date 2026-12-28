/** Polar on the import screen: connect it, or see how the import goes and look for new days. Disconnecting is its page. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";

import { ApiError } from "../api/client";
import { isOff, lookAtPolar, type Polar, polarQuery, useConnectPolar } from "../api/polar";
import { action, link, secondary } from "../app/ui";
import { deviceZone, formatDate, formatNumber, formatTime } from "../format";
import { t as importText } from "../messages/import";
import { t } from "../messages/polar";
import { t as settingsText } from "../messages/settings";
import { removalInterval } from "../settings/Disconnect";

/** How often the card asks while older days come in. Not while the page is hidden. */
export const HISTORY_POLL_MS = 15_000;
/** How long a look that was asked for is waited for: then the button is free again. */
export const LOOK_WAIT_MS = 3 * 60_000;

const note = "pt-1 text-sm text-text-muted";
const warning = "pt-1 text-sm font-semibold text-warning-text";
const problem = "pt-2 text-sm font-semibold text-danger-text";

/** "14:05", with the day if it isn't today. */
function when(at: string | number) {
  const timeZone = deviceZone();
  const day = formatDate(new Date(at), timeZone);
  const time = formatTime(new Date(at), timeZone);
  return day === formatDate(new Date(), timeZone) ? time : `${day}, ${time}`;
}

/** How far back connecting imports, in the words of Strava's card. */
function beforeConnecting(days: number | null) {
  if (days === null) return importText("strava.connectAll");
  const period = days === 365 ? importText("strava.year") : importText("strava.days", { count: formatNumber(days) });
  return importText("strava.connectLimit", { period });
}

/** The button to Polar, also after it has ended the access. */
export function ConnectPolar({ again = false }: { again?: boolean }) {
  const { press, busy, error } = useConnectPolar();
  return (
    <div className="pt-3">
      <button type="button" aria-disabled={busy || undefined} className={`${action} py-2 ${busy ? "opacity-60" : ""}`} onClick={press}>
        {t(again ? "strava.connectAgain" : "polar.connect")}
      </button>
      {error && (
        <p role="alert" className={problem}>
          {t(error instanceof ApiError ? "polar.failed" : "polar.offline")}
        </p>
      )}
    </div>
  );
}

/** `asked`: a look is waited for. `onAsked`: one has been queued. */
function Look({ asked, onAsked }: { asked: boolean; onAsked: () => void }) {
  const client = useQueryClient();
  const [again, setAgain] = useState<number>();
  const [failed, setFailed] = useState<"polar.offline" | "polar.notLooked">();
  // Set at once, so that a second tap doesn't send again before the page has shown the first
  const sending = useRef(false);
  const [busy, setBusy] = useState(false);

  // Gone once its time has come
  useEffect(() => {
    if (!again) return;
    const timer = window.setTimeout(() => setAgain(undefined), again - Date.now());
    return () => window.clearTimeout(timer);
  }, [again]);

  const look = async () => {
    if (sending.current || asked) return;
    sending.current = true;
    setBusy(true);
    setAgain(undefined);
    setFailed(undefined);
    try {
      const next = await lookAtPolar("button");
      setAgain(next);
      if (next === undefined) onAsked();
    } catch (error) {
      if (!(error instanceof ApiError)) setFailed("polar.offline");
      // 409: the connection is another than shown, which the next answer says
      else if (error.status !== 409) setFailed("polar.notLooked");
    }
    await client.invalidateQueries({ queryKey: polarQuery.queryKey });
    sending.current = false;
    setBusy(false);
  };

  const off = busy || asked;
  return (
    <>
      {/* Always there, so that what comes of a tap is announced */}
      <output className="block">
        {asked && <span className="block pt-2 text-sm">{t("polar.looking")}</span>}
        {again !== undefined && (
          <span className={`block ${warning}`}>{again ? t("polar.again", { time: when(again) }) : t("polar.againLater")}</span>
        )}
      </output>
      {failed && (
        <p role="alert" className={problem}>
          {t(failed)}
        </p>
      )}
      <div className="pt-3">
        <button type="button" aria-disabled={off || undefined} className={`${secondary} py-2 text-link ${off ? "opacity-60" : ""}`} onClick={() => void look()}>
          {t("polar.look")}
        </button>
      </div>
    </>
  );
}

/** A new last look, a longer history or the end of a removal changes the days: what shows them is asked for again. */
function useNewDays(data: Polar | undefined) {
  const client = useQueryClient();
  const seen = useRef<string>(undefined);
  const mark = data && `${data.last_looked_on} ${data.history_from} ${data.removing}`;
  useEffect(() => {
    if (mark === undefined) return;
    if (seen.current !== undefined && seen.current !== mark) {
      for (const queryKey of [["days"], ["areas"], ["passes"]]) void client.invalidateQueries({ queryKey });
    }
    seen.current = mark;
  }, [mark, client]);
}

function Connected({ data, asked, onAsked }: { data: Polar; asked: boolean; onAsked: () => void }) {
  return (
    <>
      {data.reconnect ? (
        <>
          <p className={warning}>{t("polar.ended")}</p>
          <ConnectPolar again />
        </>
      ) : (
        <>
          <p className={note}>{data.last_looked_on ? t("polar.lastLook", { time: when(data.last_looked_on) }) : t("polar.never")}</p>
          {data.history_running && (
            <p className={note}>
              {data.history_from ? t("polar.historyTo", { date: formatDate(data.history_from, "UTC") }) : t("polar.history")}
            </p>
          )}
          <Look asked={asked} onAsked={onAsked} />
        </>
      )}
      <Link to="/settings/polar" className={`${link} mt-1 text-sm`}>
        {t("polar.disconnect")}
      </Link>
    </>
  );
}

/** Whether no look has come since the one that was the last when another was asked for. */
const waits = (data: Polar | undefined, since: string | undefined) =>
  !!data?.connected && !data.reconnect && since === (data.last_looked_on ?? "");

export function PolarCard() {
  // The last look when one was asked for
  const [since, setSince] = useState<string>();
  useEffect(() => {
    if (since === undefined) return;
    const timer = window.setTimeout(() => setSince(undefined), LOOK_WAIT_MS);
    return () => window.clearTimeout(timer);
  }, [since]);
  const { data, error, isError, refetch } = useQuery({
    ...polarQuery,
    // Not while the page is hidden, and the observer is gone with the screen
    refetchInterval: ({ state }) => {
      const status = state.error instanceof ApiError ? state.error.status : 0;
      if (status === 401 || status === 404) return false;
      return state.data?.history_running || waits(state.data, since) ? HISTORY_POLL_MS : removalInterval(state.data);
    },
  });
  useNewDays(data);
  if (isOff(error) || (!data && !isError)) return null;
  return (
    <section data-polar className="mt-6 rounded-xl border border-border bg-bg-card p-4">
      <h2 className="font-semibold">{t("polar.title")}</h2>
      {!data ? (
        <>
          <p className="py-2 text-sm">{t("polar.unknown")}</p>
          <button type="button" className={`${action} py-2`} onClick={() => void refetch()}>
            {t("app.retry")}
          </button>
        </>
      ) : data.connected ? (
        <Connected data={data} asked={waits(data, since)} onAsked={() => setSince(data.last_looked_on ?? "")} />
      ) : data.removing ? (
        // No new connection is offered until the days are gone
        <>
          <p className={note}>{settingsText("source.removing", { source: "Polar" })}</p>
          <Link to="/settings/polar" className={`${link} mt-1 text-sm`}>
            {t("polar.title")}
          </Link>
        </>
      ) : (
        <>
          <p className={note}>{t("polar.reads")}</p>
          <p className={note}>{beforeConnecting(data.first_import_days)}</p>
          <ConnectPolar />
        </>
      )}
    </section>
  );
}
