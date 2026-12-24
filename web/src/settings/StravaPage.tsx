/**
 * What Slopelog may do at Strava. Writing is only asked for here: the server marks the session, Strava asks the user,
 * and what it then grants decides the switch. Connecting and disconnecting are Strava's and the current app's pages.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef } from "react";
import { Link } from "react-router";

import { ApiError, navigation } from "../api/client";
import { setStravaWrite, type Strava, stravaQuery } from "../api/strava";
import { Failed, Heading, link, Loading, Page } from "../app/ui";
import { t } from "../messages/settings";

const CONNECT = "/accounts/strava/login/?process=connect&next=/app/settings/strava";
const card = "mt-3 rounded-xl border border-border bg-bg-card px-[min(1rem,4vw)] py-4";
const warning = "pt-1 text-sm font-semibold text-warning-text";

/** The row in the settings that leads here. */
export function StravaRow() {
  const { data } = useQuery(stravaQuery);
  return (
    <section className="mt-3 rounded-xl border border-border bg-bg-card">
      <Link
        to="/settings/strava"
        className="flex min-h-14 flex-wrap items-center justify-between gap-x-3 px-[min(1rem,4vw)] py-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
      >
        <span className="font-bold text-link underline">{t("strava.title")}</span>
        {data && <span className="text-sm text-text-muted">{t(data.connected ? "strava.on" : "strava.off")}</span>}
      </Link>
    </section>
  );
}

/** Drawn with styles: classes would load with the app. The border and the knob stay visible in forced colours. */
function Track({ on }: { on: boolean }) {
  return (
    <span
      aria-hidden="true"
      className="flex shrink-0 rounded-full"
      style={{
        width: 48,
        height: 28,
        padding: 2,
        border: "2px solid",
        borderColor: on ? "var(--sl-btn-primary-bg)" : "var(--sl-text-muted)",
        background: on ? "var(--sl-btn-primary-bg)" : "transparent",
        justifyContent: on ? "flex-end" : "flex-start",
      }}
    >
      <span style={{ width: 20, height: 20, borderRadius: 10, border: "10px solid", borderColor: on ? "var(--sl-on-primary)" : "var(--sl-text-muted)" }} />
    </span>
  );
}

function Writing({ data }: { data: Strava }) {
  const client = useQueryClient();
  const id = useId();
  // Set at once, so that a second tap doesn't send again before the page has shown the first
  const sending = useRef(false);
  const save = useMutation({
    mutationFn: setStravaWrite,
    // Offline it fails at once instead of waiting for a connection
    networkMode: "always",
    onSuccess: async (_, wanted) => {
      // On: Strava asks the user, and comes back here
      if (wanted) return navigation.assign(CONNECT);
      await client.cancelQueries({ queryKey: stravaQuery.queryKey });
      client.setQueryData(stravaQuery.queryKey, (before) => before && { ...before, may_write: false, missing: before.missing.filter((what) => what !== "write") });
    },
    // Not connected any more
    onError: () => client.invalidateQueries({ queryKey: stravaQuery.queryKey }),
    onSettled: () => {
      sending.current = false;
    },
  });
  const { reset } = save;
  // "Back" from Strava can bring the page back as it was left
  useEffect(() => {
    const restored = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      reset();
      void client.invalidateQueries({ queryKey: stravaQuery.queryKey });
    };
    window.addEventListener("pageshow", restored);
    return () => window.removeEventListener("pageshow", restored);
  }, [client, reset]);

  // On the way to Strava it stays as tapped
  const leaving = save.isSuccess && save.variables;
  const on = save.isPending || leaving ? !!save.variables : data.may_write;
  const toggle = () => {
    if (sending.current || leaving) return;
    sending.current = true;
    save.mutate(!on);
  };
  return (
    <section className={card}>
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-busy={save.isPending || undefined}
        aria-describedby={id}
        onClick={toggle}
        className="flex min-h-11 w-full flex-wrap items-center justify-between gap-3 text-left font-bold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
      >
        <span className="min-w-0 grow basis-48">{t("strava.write")}</span>
        <Track on={on} />
      </button>
      {/* Always there, so that what comes of a tap is announced */}
      <output id={id} className="block">
        {save.isSuccess && !save.variables && <span className="block pt-1 text-sm text-text-muted">{t("strava.writeOff")}</span>}
        {data.missing.includes("write") && !save.isPending && !leaving && <span className={`block ${warning}`}>{t("strava.missingWrite")}</span>}
      </output>
      {save.isError && !(save.error instanceof ApiError && save.error.status === 409) && (
        <p role="alert" className="pt-1 text-sm font-semibold text-danger-text">
          {t(save.error instanceof ApiError ? "settings.failed" : "settings.offline")}
        </p>
      )}
    </section>
  );
}

function Permissions({ data }: { data: Strava }) {
  if (!data.connected) {
    return (
      <section className={card}>
        <p className="font-bold">{t("strava.off")}</p>
        {data.can_connect ? (
          <Link to="/import" className={link}>
            {t("strava.connectThere")}
          </Link>
        ) : (
          <p className="pt-1 text-sm text-text-muted">{t("strava.noApp")}</p>
        )}
      </section>
    );
  }
  return (
    <>
      <section className={card}>
        <p>{t("strava.reads")}</p>
        {data.missing.includes("read") && (
          <>
            <p className={warning}>{t("strava.missingRead")}</p>
            {data.can_connect && (
              // Strava's own button, unchanged: their brand rules
              <a href={CONNECT} className="mt-2 inline-flex min-h-11 max-w-full items-center rounded-md focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link">
                <img src="/static/img/btn_strava_connect_with_orange.svg" alt={t("strava.button")} width={237} height={48} className="min-w-0" />
              </a>
            )}
          </>
        )}
      </section>
      <Writing data={data} />
      <a href="/accounts/strava/connection/" className={`${link} mt-3 text-sm`}>
        {t("strava.disconnect")}
      </a>
    </>
  );
}

export function StravaPage() {
  const strava = useQuery(stravaQuery);
  return (
    <Page>
      <Link to="/settings" className={link}>
        {t("more.settings")}
      </Link>
      <Heading title={t("strava.title")} className="text-2xl font-bold">
        {t("strava.title")}
      </Heading>
      {strava.data ? (
        <Permissions data={strava.data} />
      ) : strava.isError ? (
        <Failed error={strava.error} retry={() => void strava.refetch()} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}
