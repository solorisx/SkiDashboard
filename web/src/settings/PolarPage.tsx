/** What Slopelog reads at Polar: connect it or disconnect it. Polar is no way to sign in, so no account is kept here. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { disconnectPolar, isOff, offersPolar, type Polar, polarQuery } from "../api/polar";
import { NotFoundPage } from "../app/NotFoundPage";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { ConnectPolar } from "../import/PolarCard";
import { t } from "../messages/polar";
import { t as settingsText } from "../messages/settings";
import { DisconnectQuestion, Disconnected, removalInterval, useDisconnect } from "./Disconnect";

const card = "mt-3 rounded-xl border border-border bg-bg-card px-[min(1rem,4vw)] py-4";
const ACCOUNT = "https://account.polar.com";
const RETURNS = { connected: "polar.connected", cancelled: "polar.cancelled", failed: "polar.failed" } as const;

/** The row in the settings that leads here. */
export function PolarRow() {
  const offered = offersPolar(useQuery(meQuery).data);
  const { data, error } = useQuery({ ...polarQuery, enabled: offered });
  if (!offered || isOff(error)) return null;
  return (
    <section data-polar className="mt-3 rounded-xl border border-border bg-bg-card">
      <Link
        to="/settings/polar"
        className="flex min-h-14 flex-wrap items-center justify-between gap-x-3 px-[min(1rem,4vw)] py-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
      >
        <span className="font-bold text-link underline">{t("polar.title")}</span>
        {data && <span className="text-sm text-text-muted">{settingsText(data.connected ? "strava.on" : "strava.off")}</span>}
      </Link>
    </section>
  );
}

/** How connecting ended, said once: read at mount, then taken out of the address. */
function useReturned() {
  const [params, setParams] = useSearchParams();
  const [result] = useState(() => params.get("polar"));
  useEffect(() => {
    if (!params.has("polar")) return;
    const rest = new URLSearchParams(params);
    rest.delete("polar");
    // In place of this entry: not again on Back or a reload
    setParams(rest, { replace: true });
  }, [params, setParams]);
  return result && Object.hasOwn(RETURNS, result) ? (result as keyof typeof RETURNS) : undefined;
}

/** Deleting our tokens withdraws nothing at Polar (ADR-0019): the user can do that there. */
function Withdraw() {
  const [before, after] = t("polar.withdraw").split("{account}");
  return (
    <span className="block pt-2 font-normal">
      {before}
      {/* Inside the sentence: the padding makes the target tall enough without opening up the lines */}
      <a
        href={ACCOUNT}
        target="_blank"
        rel="noopener noreferrer"
        className="py-3.5 text-link underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
      >
        {t("polar.account")}
      </a>
      {after}
    </span>
  );
}

/** The answer once the connection is gone, until the server says it itself. */
const gone = (before: Polar): Polar => ({
  ...before,
  connected_on: null,
  last_looked_on: null,
  reconnect: false,
  history_running: false,
  history_from: null,
});

function Connection({ data }: { data: Polar }) {
  const client = useQueryClient();
  const remove = useDisconnect<Polar, void>(
    polarQuery.queryKey,
    async (days) => {
      try {
        await disconnectPolar(days);
      } finally {
        // Also after a failure: the connection may be gone all the same
        void client.invalidateQueries({ queryKey: meQuery.queryKey });
      }
    },
    gone,
  );
  if (data.connected) {
    return (
      <>
        <section className={card}>
          <p>{t("polar.reads")}</p>
          {data.reconnect && (
            <>
              <p className="pt-2 text-sm font-semibold text-warning-text">{t("polar.ended")}</p>
              <ConnectPolar again />
            </>
          )}
        </section>
        <DisconnectQuestion source="Polar" data={data} remove={remove} />
      </>
    );
  }
  return (
    <>
      <Disconnected source="Polar" data={data} remove={remove} more={<Withdraw />} />
      {data.removing ? (
        // Not only at the end of the removal, which the user need not wait for
        remove.isSuccess && (
          <p className={`${card} text-sm`}>
            <Withdraw />
          </p>
        )
      ) : (
        <section className={card}>
          <p className="font-bold">{settingsText("strava.off")}</p>
          <p className="pt-1">{t("polar.reads")}</p>
          <ConnectPolar />
        </section>
      )}
    </>
  );
}

function Shown() {
  const returned = useReturned();
  const polar = useQuery({
    ...polarQuery,
    refetchInterval: ({ state }) => {
      const status = state.error instanceof ApiError ? state.error.status : 0;
      return status !== 401 && status !== 404 && removalInterval(state.data);
    },
  });
  // Polar was switched off after `/me` said it was there
  if (isOff(polar.error)) return <NotFoundPage />;
  return (
    <Page>
      <Heading title={t("polar.title")} className="text-2xl font-bold">
        {t("polar.title")}
      </Heading>
      {returned && (returned !== "connected" || polar.data?.connected) && (
        <p role="alert" className="mt-3 rounded-lg border border-border-strong px-3 py-2 text-sm">
          {t(RETURNS[returned])}
        </p>
      )}
      {polar.data ? (
        <Connection data={polar.data} />
      ) : polar.isError ? (
        <Failed error={polar.error} retry={() => void polar.refetch()} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}

export function PolarPage() {
  return offersPolar(useQuery(meQuery).data) ? <Shown /> : <NotFoundPage />;
}
