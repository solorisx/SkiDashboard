/**
 * What Slopelog may do at Strava. Writing and private activities are only asked for here: the server marks the session, Strava asks the user,
 * and what it then grants decides the switch. Connecting is Strava's page. Disconnecting is asked twice (Disconnect.tsx),
 * and not offered to an account that has no other way in.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef } from "react";
import { Link } from "react-router";

import { ApiError, navigation } from "../api/client";
import { disconnectStrava, type Permission, setStravaPermission, type Strava, stravaQuery } from "../api/strava";
import { Failed, Heading, link, Loading, Page } from "../app/ui";
import { t } from "../messages/settings";
import { Disconnected, DisconnectQuestion, type Removal, removalInterval, useDisconnect } from "./Disconnect";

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

const switches = {
  may_write: { lost: "write", label: "strava.write", off: "strava.writeOff", refused: "strava.missingWrite" },
  may_read_private: { lost: "private", label: "strava.private", off: "strava.privateOff", refused: "strava.missingPrivate" },
} as const;

function PermissionSwitch({ data, permission }: { data: Strava; permission: Permission }) {
  const { lost, label, off, refused } = switches[permission];
  const client = useQueryClient();
  const id = useId();
  // Set at once, so that a second tap doesn't send again before the page has shown the first
  const sending = useRef(false);
  const save = useMutation({
    mutationFn: (wanted: boolean) => setStravaPermission(permission, wanted),
    // Offline it fails at once instead of waiting for a connection
    networkMode: "always",
    onSuccess: async (_, wanted) => {
      // On: Strava asks the user, and comes back here
      if (wanted) return navigation.assign(CONNECT);
      await client.cancelQueries({ queryKey: stravaQuery.queryKey });
      client.setQueryData(stravaQuery.queryKey, (before) => before && { ...before, [permission]: false, missing: before.missing.filter((what) => what !== lost) });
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
  const on = save.isPending || leaving ? !!save.variables : data[permission];
  const toggle = () => {
    if (sending.current || leaving) return;
    sending.current = true;
    save.mutate(!on);
  };
  const isPrivate = permission === "may_read_private";
  const wentOff = save.isSuccess && !save.variables;
  return (
    <section className={card}>
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-busy={save.isPending || undefined}
        aria-describedby={isPrivate ? `${id}-hint ${id}` : id}
        onClick={toggle}
        className="flex min-h-11 w-full flex-wrap items-center justify-between gap-3 text-left font-bold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
      >
        <span className="min-w-0 grow basis-48">{t(label)}</span>
        <Track on={on} />
      </button>
      {isPrivate && (
        <p id={`${id}-hint`} className="pt-1 text-sm text-text-muted">
          {t("strava.privateHint")}
        </p>
      )}
      {/* Always there, so that what comes of a tap is announced */}
      <output id={id} className="block">
        {wentOff && <span className="block pt-1 text-sm text-text-muted">{t(off)}</span>}
        {data.missing.includes(lost) && !save.isPending && !leaving && <span className={`block ${warning}`}>{t(refused)}</span>}
      </output>
      {isPrivate && wentOff && data.can_connect && (
        <div className="flex flex-wrap items-center gap-x-3 text-sm text-text-muted">
          <a href={CONNECT} className={link}>
            {t("strava.connectAgain")}
          </a>
          <p>{t("strava.privateGo")}</p>
        </div>
      )}
      {save.isError && !(save.error instanceof ApiError && save.error.status === 409) && (
        <p role="alert" className="pt-1 text-sm font-semibold text-danger-text">
          {t(save.error instanceof ApiError ? "settings.failed" : "settings.offline")}
        </p>
      )}
    </section>
  );
}

/** The last thing on the page for a connected account: without a confirmed address there is no other way in. */
function DisconnectCard({ data, remove }: { data: Strava; remove: Removal }) {
  const password = !data.has_password && (
    <div className="pb-2 text-sm">
      <p>{t("strava.thenEmail")}</p>
      <a href="/accounts/password/set/" className={link}>
        {t("strava.setPassword")}
      </a>
      <p className="text-text-muted">{t("strava.orForgot")}</p>
    </div>
  );
  if (!data.can_sign_in) {
    return (
      <section className={card}>
        {password}
        <a href="/accounts/email/" className={link}>
          {t("strava.confirmFirst")}
        </a>
      </section>
    );
  }
  return <DisconnectQuestion source="Strava" data={data} remove={remove} also={t("strava.written")} before={password} />;
}

/** What Strava itself has to do with how it ended. */
function revokedNote({ data, variables }: { data: boolean | null | undefined; variables: boolean | undefined }) {
  if (data === false) return t("strava.notRevoked");
  // Deleting kept days finds no link, and that is as expected
  return data === null && !variables ? t("strava.alreadyGone") : undefined;
}

function Permissions({ data }: { data: Strava }) {
  const remove = useDisconnect<Strava, boolean | null>(stravaQuery.queryKey, disconnectStrava, (before) => ({
    ...before,
    may_write: false,
    may_read_private: false,
    missing: [],
    history: null,
  }));
  if (!data.connected) {
    return (
      <>
        <Disconnected
          source="Strava"
          data={data}
          remove={remove}
          note={remove.isSuccess ? revokedNote(remove) : undefined}
          reconnect={
            data.can_connect && (
              <Link to="/import" className={link}>
                {t("strava.connectThere")}
              </Link>
            )
          }
        />
        {!data.removing && (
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
        )}
      </>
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
      <PermissionSwitch data={data} permission="may_write" />
      <PermissionSwitch data={data} permission="may_read_private" />
      <DisconnectCard data={data} remove={remove} />
    </>
  );
}

export function StravaPage() {
  // Days being deleted are followed until they are gone
  const strava = useQuery({ ...stravaQuery, refetchInterval: (query) => removalInterval(query.state.data) });
  return (
    <Page>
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
