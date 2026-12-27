import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useEffect, useId, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { Link } from "react-router";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { changeSettings, deletedCountQuery, type Settings, type SettingsChange, settingsQuery } from "../api/settings";
import { canFollow, chooseTheme, notSaved, onSent, themeSent } from "../app/sendTheme";
import { followedTheme, type Theme, useTheme } from "../app/theme";
import { action, columns, Failed, Heading, link, Loading, Page } from "../app/ui";
import { navigation } from "../app/worker";
import { LIFT_GROUPS } from "../areas/pistes";
import { formatDateTime, formatMonthName } from "../format";
import { LiftSign } from "../lines/signs";
import { t } from "../messages/settings";
import { PolarRow } from "./PolarPage";
import { StravaRow } from "./StravaPage";

// Its own address, in the same part
export { PolarPage } from "./PolarPage";
export { StravaPage } from "./StravaPage";

const card = "mt-3 rounded-xl border border-border bg-bg-card px-[min(1rem,4vw)] py-4";
const field =
  "min-h-11 w-full min-w-0 rounded-lg border border-border-strong bg-bg-card px-3 text-base text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
const check = "flex min-h-11 items-center gap-3 py-1";
const box = "size-5 shrink-0 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
// Styles, not classes, for what only this screen needs: classes load with the app
const tick = { accentColor: "var(--sl-btn-primary-bg)" };
const DANGER = "var(--sl-danger-text)";

/** No answer or a server error, and the stored state can't be read either. */
class Unknown extends Error {}

/** Whether the server has what was sent. Of the lift types only the offered ones count: the others always stay. */
function holds(stored: Settings, { season_start: season, excluded_lift_types: excluded, ...plain }: SettingsChange) {
  return (
    Object.entries(plain).every(([name, value]) => stored[name as keyof Settings] === value) &&
    (!season || (season.month === stored.season_start.month && season.day === stored.season_start.day)) &&
    (!excluded || stored.lift_types.every((type) => excluded.includes(type) === stored.excluded_lift_types.includes(type)))
  );
}

/** A read that is under way must not overwrite what comes next. */
const stop = (client: QueryClient) => client.cancelQueries({ queryKey: settingsQuery.queryKey, exact: true });

/** The settings with the change. After a lost answer or a server error the stored state says whether it arrived. */
async function store(client: QueryClient, change: SettingsChange) {
  await stop(client);
  try {
    return await changeSettings(change);
  } catch (error) {
    if (error instanceof ApiError && error.status < 500) throw error;
    await stop(client);
    const stored = await client.fetchQuery({ ...settingsQuery, staleTime: 0, retry: false }).catch(() => {
      throw new Unknown();
    });
    if (holds(stored, change)) return stored;
    throw error;
  }
}

/** The settings are sent one after the other, also from two cards or visits, so that no answer overtakes a later one. */
const SCOPE = "settings";

/** The clients with a reload that waits: one is enough. */
const reloading = new WeakSet<QueryClient>();

/** A reload would lose a setting that is still on its way: it comes after the last of them. */
async function reloadOnceSaved(client: QueryClient) {
  if (reloading.has(client)) return;
  reloading.add(client);
  let theme;
  do {
    theme = themeSent();
    await theme;
    while (client.isMutating({ predicate: ({ options }) => options.scope?.id === SCOPE })) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  } while (theme !== themeSent());
  // Before it: the browser may ask and the user stay
  reloading.delete(client);
  navigation.reload();
}

/** Stores a change. `after` runs whenever it may have been stored. */
function useChange(after?: (client: QueryClient) => void) {
  const client = useQueryClient();
  const { dataUpdatedAt } = useQuery(settingsQuery);
  // Set at once, so that a second click doesn't send again before the page has shown the first
  const sending = useRef(false);
  const mutation = useMutation({
    mutationFn: (change: SettingsChange) => store(client, change),
    scope: { id: SCOPE },
    // Offline it fails at once instead of waiting for a connection
    networkMode: "always",
    onSuccess: async (answer, sent) => {
      await stop(client);
      // Only what was sent: the rest is as old as it was
      const stored = Object.fromEntries(Object.keys(sent).map((name) => [name, answer[name as keyof Settings]]));
      const updatedAt = client.getQueryState(settingsQuery.queryKey)?.dataUpdatedAt ?? 0;
      client.setQueryData(settingsQuery.queryKey, (before) => before && { ...before, ...stored }, { updatedAt });
      after?.(client);
      // Here, not where it was sent from: also after another save, and with the screen left. Not awaited, as it waits for this one
      if ("language" in sent) void reloadOnceSaved(client);
    },
    onError: (error) => {
      if (error instanceof Unknown) after?.(client);
    },
    onSettled: () => {
      sending.current = false;
    },
  });
  const unknown = mutation.error instanceof Unknown;
  const { reset, submittedAt } = mutation;
  // Read again since: what is stored is on the page now
  useEffect(() => {
    if (unknown && dataUpdatedAt > submittedAt) reset();
  }, [unknown, dataUpdatedAt, submittedAt, reset]);
  const send = (change: SettingsChange, onSuccess?: () => void, onError?: () => void) => {
    if (sending.current) return;
    sending.current = true;
    mutation.mutate(change, { ...(onSuccess && { onSuccess }), ...(onError && { onError }) });
  };
  return { ...mutation, unknown, send };
}

/** Everything that shows what a season, a zone or a lift type changes. */
function countAgain(client: QueryClient) {
  void client.invalidateQueries({ queryKey: meQuery.queryKey });
  // None of them is on this screen: each is fetched anew when next shown, without the old figures first
  for (const key of ["days", "rides", "areas", "passes"]) client.removeQueries({ queryKey: [key] });
}

/** Why a change was refused: at the field the server names, else as a whole. */
function reasons(error: unknown): { season?: string; zone?: string; lifts?: string; form?: string } {
  if (!error) return {};
  if (error instanceof Unknown) return { form: t("settings.unknown") };
  if (!(error instanceof ApiError)) return { form: t("settings.offline") };
  const named = (name: string) => error.status === 422 && error.fields.some(({ path }) => path.includes(name));
  if (named("season_start")) return { season: t("settings.noSuchDay") };
  if (named("time_zone")) return { zone: t("settings.unknownZone") };
  if (named("excluded_lift_types")) return { lifts: t("settings.unknownLift") };
  return { form: t(error.status >= 500 ? "settings.failed" : "settings.refused") };
}

function Wrong({ id, text }: { id?: string; text: string | undefined }) {
  // There while empty, so that it is announced
  return (
    <p id={id} role="alert" className={text ? "pt-1 text-sm font-semibold" : "sr-only"} style={{ color: DANGER }}>
      {text}
    </p>
  );
}

function Card({ title, text, children }: { title: string; text?: string; children: ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className={card}>
      <h2 id={id} className="font-bold">
        {title}
      </h2>
      {text && <p className="pt-1 text-sm text-text-muted">{text}</p>}
      {children}
    </section>
  );
}

/** A card's Save button with what came of it. It is active only after a change. */
type Saving = { dirty: boolean; saving: boolean; saved: boolean; unknown: boolean; wrong: string | undefined };

function Save({ dirty, saving, saved, unknown, wrong }: Saving) {
  const idle = !dirty || saving;
  return (
    <>
      <Wrong text={wrong} />
      {unknown && (
        <button type="submit" className={link}>
          {t("app.retry")}
        </button>
      )}
      <div className="pt-3">
        <button type="submit" aria-disabled={idle || undefined} className={`${action} [&:not(:lang(en))]:hyphens-auto ${idle ? "opacity-60" : ""}`}>
          {t(saving ? "settings.saving" : "settings.save")}
        </button>
      </div>
      <output className={saved ? "block pt-2 text-sm font-semibold" : "sr-only"}>{saved ? t("settings.saved") : ""}</output>
    </>
  );
}

/** The time there, once a quarter minute; nothing for a zone that this browser doesn't know. */
function Now({ zone }: { zone: string }) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 15_000);
    return () => clearInterval(timer);
  }, []);
  let time: string;
  try {
    time = formatDateTime(now, zone);
  } catch {
    return null;
  }
  return <p className="pt-1 text-sm text-text-muted tabular-nums">{t("settings.now", { time })}</p>;
}

/** The zones under their regions, as "Europe"; a name without a region stands alone. */
function ZoneOptions({ zones }: { zones: string[] }) {
  return useMemo(() => {
    const regions = new Map<string, string[]>();
    for (const zone of zones) {
      const region = zone.includes("/") ? zone.slice(0, zone.indexOf("/")) : "";
      regions.set(region, [...(regions.get(region) ?? []), zone]);
    }
    return [...regions].map(([region, names]) => {
      const options = names.map((zone) => (
        <option key={zone} value={zone}>
          {zone.slice(region ? region.length + 1 : 0).replaceAll("_", " ")}
        </option>
      ));
      return region ? (
        <optgroup key={region} label={region}>
          {options}
        </optgroup>
      ) : (
        options
      );
    });
  }, [zones]);
}

const MONTHS = Array.from({ length: 12 }, (_, i) => formatMonthName(i));

function Dates({ settings }: { settings: Settings }) {
  const [draft, setDraft] = useState<{ month?: number; day?: number; zone?: string }>({});
  const save = useChange(countAgain);
  const ids = { wrongDay: useId(), zone: useId(), wrongZone: useId() };
  const month = draft.month ?? settings.season_start.month;
  const day = draft.day ?? settings.season_start.day;
  const zone = draft.zone ?? settings.time_zone;
  const newSeason = month !== settings.season_start.month || day !== settings.season_start.day;
  const newZone = zone !== settings.time_zone;
  const dirty = newSeason || newZone;
  const wrong = reasons(save.error);

  const change = (next: typeof draft) => {
    if (!save.isIdle && !save.isPending) save.reset();
    setDraft((before) => ({ ...before, ...next }));
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!dirty) return;
    const sent = draft;
    save.send(
      { ...(newSeason && { season_start: { month, day } }), ...(newZone && { time_zone: zone }) },
      // What was changed while it was saved stays
      () => setDraft((now) => (now === sent ? {} : now)),
    );
  };
  const atSeason = { "aria-invalid": wrong.season ? true : undefined, "aria-describedby": wrong.season ? ids.wrongDay : undefined };

  return (
    <Card title={t("settings.season")}>
      <form onSubmit={submit}>
        <fieldset className="mt-3">
          <legend className="pb-1 text-sm font-semibold">{t("settings.seasonStart")}</legend>
          <div className="flex flex-wrap gap-3">
            <label className="min-w-0 basis-24">
              <span className="sr-only">{t("settings.day")}</span>
              <select {...atSeason} className={field} value={day} onChange={(event) => change({ day: Number(event.target.value) })}>
                {Array.from({ length: 31 }, (_, i) => (
                  <option key={i} value={i + 1}>
                    {i + 1}
                  </option>
                ))}
              </select>
            </label>
            <label className="min-w-0 flex-1 basis-40">
              <span className="sr-only">{t("settings.month")}</span>
              <select {...atSeason} className={field} value={month} onChange={(event) => change({ month: Number(event.target.value) })}>
                {MONTHS.map((name, i) => (
                  <option key={name} value={i + 1}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <Wrong id={ids.wrongDay} text={wrong.season} />
        </fieldset>
        <label htmlFor={ids.zone} className="block pt-3 pb-1 text-sm font-semibold">
          {t("settings.zone")}
        </label>
        <select
          id={ids.zone}
          aria-invalid={wrong.zone ? true : undefined}
          aria-describedby={wrong.zone ? ids.wrongZone : undefined}
          className={field}
          value={zone}
          onChange={(event) => change({ zone: event.target.value })}
        >
          <ZoneOptions zones={settings.time_zones} />
        </select>
        <Wrong id={ids.wrongZone} text={wrong.zone} />
        <Now zone={zone} />
        <Save dirty={dirty} saving={save.isPending} saved={save.isSuccess && !dirty} unknown={save.unknown} wrong={wrong.form} />
      </form>
    </Card>
  );
}

const isGroup = (type: string): type is (typeof LIFT_GROUPS)[number] => type !== "other" && LIFT_GROUPS.some((group) => group === type);
/** A type without a name of its own is called as the map data calls it. */
const typeName = (type: string) =>
  isGroup(type) ? t(`group.${type}`) : (type.charAt(0).toUpperCase() + type.slice(1)).replaceAll("_", " ");

function Lifts({ settings }: { settings: Settings }) {
  const [draft, setDraft] = useState<string[]>();
  const save = useChange(countAgain);
  const excluded = draft ?? settings.excluded_lift_types;
  const dirty = settings.lift_types.some((type) => excluded.includes(type) !== settings.excluded_lift_types.includes(type));
  const wrong = reasons(save.error);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!dirty) return;
    const sent = draft;
    save.send({ excluded_lift_types: excluded }, () => setDraft((now) => (now === sent ? undefined : now)));
  };

  return (
    <Card title={t("settings.lifts")} text={t("settings.liftsText")}>
      <form onSubmit={submit}>
        <ul className="grid gap-x-4 pt-2" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(min(14rem, 100%), 1fr))" }}>
          {settings.lift_types.map((type) => (
            <li key={type}>
              <label className={`${check} flex-wrap`} style={{ columnGap: "min(0.75rem, 2.5vw)" }}>
                <input
                  type="checkbox"
                  className={box}
                  style={tick}
                  checked={!excluded.includes(type)}
                  onChange={(event) => {
                    if (!save.isIdle && !save.isPending) save.reset();
                    setDraft(event.target.checked ? excluded.filter((other) => other !== type) : [...excluded, type]);
                  }}
                />
                <LiftSign lift={{ type }} />
                <span className="min-w-0">{typeName(type)}</span>
              </label>
            </li>
          ))}
        </ul>
        <Save dirty={dirty} saving={save.isPending} saved={save.isSuccess && !dirty} unknown={save.unknown} wrong={wrong.lifts ?? wrong.form} />
      </form>
    </Card>
  );
}

/** Saved on tap: it shows the new state while that is stored or isn't known, and goes back if it isn't stored. */
function Mail({ name, label, value }: { name: "summary_email" | "newsletter"; label: string; value: boolean }) {
  const save = useChange();
  const id = useId();
  // Whatever the server names, a switch has only one place for it
  const wrong = save.error ? (reasons(save.error).form ?? t("settings.refused")) : undefined;
  return (
    <li>
      <label className={check}>
        <input
          type="checkbox"
          className={box}
          style={tick}
          aria-describedby={wrong ? id : undefined}
          aria-busy={save.isPending || undefined}
          checked={save.isPending || save.unknown ? !!save.variables?.[name] : value}
          onChange={(event) => save.send({ [name]: event.target.checked })}
        />
        <span className="min-w-0">{label}</span>
      </label>
      <Wrong id={id} text={wrong} />
      {save.unknown && (
        <button type="button" className={link} onClick={() => save.send(save.variables!)}>
          {t("app.retry")}
        </button>
      )}
    </li>
  );
}

/** Each language by its own name, whatever the page's is. */
const LANGUAGE_NAMES: Record<Settings["language"], string> = { en: "English", de: "Deutsch", fr: "Français" };

/** After the save the page loads again (useChange), as a build has one language only. */
function LanguageCard({ settings }: { settings: Settings }) {
  const [draft, setDraft] = useState<Settings["language"]>();
  const save = useChange();
  const language = draft ?? settings.language;
  const dirty = language !== settings.language;
  const wrong = save.error ? (reasons(save.error).form ?? t("settings.refused")) : undefined;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!dirty) return;
    const sent = draft;
    const drop = () => setDraft((now) => (now === sent ? undefined : now));
    // Refused or no signal: the select goes back
    save.send({ language }, drop, drop);
  };
  return (
    <Card title={t("settings.language")}>
      <form onSubmit={submit}>
        <select
          aria-label={t("settings.language")}
          className={`${field} mt-3`}
          value={language}
          onChange={(event) => {
            if (!save.isIdle && !save.isPending) save.reset();
            setDraft(event.target.value as Settings["language"]);
          }}
        >
          {settings.languages.map((code) => (
            <option key={code} value={code} lang={code}>
              {LANGUAGE_NAMES[code]}
            </option>
          ))}
        </select>
        <Save dirty={dirty} saving={save.isPending} saved={false} unknown={false} wrong={wrong} />
      </form>
    </Card>
  );
}

/** Only when there are some. */
function DeletedDays() {
  const total = useQuery(deletedCountQuery).data?.total;
  return total ? (
    <Link className={`${card} flex min-h-14 items-center font-semibold`} to="/settings/deleted-days">
      {t("settings.deleted", { count: total })}
    </Link>
  ) : null;
}

/** Drawn small, in its theme whatever the page shows: the light scheme's background, and a dark token of both themes. */
const LIGHT = "Canvas";
const NIGHT = "var(--sl-on-new)";
const bar = (width: string, color: string, opacity = 0.6) => ({ width, height: 4, borderRadius: 2, background: color, opacity });

function Sample({ themes }: { themes: readonly Theme[] }) {
  return (
    <span aria-hidden="true" className="flex overflow-hidden rounded-lg border border-border-strong" style={{ height: 56 }}>
      {themes.map((theme) => {
        const [page, ink] = theme === "light" ? [LIGHT, NIGHT] : [NIGHT, LIGHT];
        return (
          <span key={theme} className="flex min-w-0 flex-1 flex-col" style={{ colorScheme: "light", background: page, gap: 6, padding: 6 }}>
            <span style={bar("50%", "var(--sl-btn-primary-bg)", 1)} />
            <span className="relative flex flex-1 flex-col justify-center" style={{ gap: 4, padding: "0 6px" }}>
              <span className="absolute inset-0 rounded" style={{ background: ink, opacity: 0.08 }} />
              <span style={bar("75%", ink)} />
              <span style={bar("50%", ink)} />
            </span>
          </span>
        );
      })}
    </span>
  );
}

/** Applied and saved on tap. */
function Appearance({ stored }: { stored: Settings["theme"] }) {
  const client = useQueryClient();
  const theme = useTheme();
  const failed = useSyncExternalStore(onSent, () => notSaved(client));
  // The mark, set or removed: onSent tells it, also where the theme stays the same
  const followed = useSyncExternalStore(onSent, followedTheme);
  const [offersDevice] = useState(canFollow);
  const name = useId();
  const chosen = followed ? "device" : (theme ?? stored);
  const choices = [
    { value: "light", label: t("settings.light"), themes: ["light"] },
    { value: "dark", label: t("settings.dark"), themes: ["dark"] },
    ...(offersDevice ? [{ value: "device", label: t("settings.device"), themes: ["light", "dark"] } as const] : []),
  ] as const;
  return (
    <Card title={t("settings.appearance")}>
      <fieldset>
        <legend className="sr-only">{t("settings.appearance")}</legend>
        <div className="grid gap-3 pt-3" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(min(4.5rem, 100%), 1fr))" }}>
          {choices.map(({ value, label, themes }) => (
            <label key={value} className="flex min-w-0 flex-col">
              <Sample themes={themes} />
              <span className={check} style={{ columnGap: "min(0.5rem, 2vw)" }}>
                <input
                  type="radio"
                  name={name}
                  className={box}
                  style={tick}
                  checked={chosen === value}
                  onChange={() => chooseTheme(client, value)}
                />
                <span className="min-w-0">{label}</span>
              </span>
            </label>
          ))}
        </div>
      </fieldset>
      <Wrong text={failed ? t("settings.themeFailed") : undefined} />
      {failed && (
        <button type="button" className={link} onClick={() => chooseTheme(client, chosen)}>
          {t("app.retry")}
        </button>
      )}
    </Card>
  );
}

// The server's own pages: plain links, so the browser loads them
const PAGES = [
  ["/accounts/email/", "settings.email"],
  ["/accounts/password/change/", "settings.password"],
  ["/accounts/export/", "settings.export"],
  ["/accounts/delete/", "settings.delete"],
] as const;

function Account() {
  return (
    <Card title={t("settings.account")}>
      <ul>
        {PAGES.map(([href, label]) => (
          <li key={href}>
            <a className={link} style={href === "/accounts/delete/" ? { color: DANGER } : undefined} href={href}>
              {t(label)}
            </a>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Cards({ settings }: { settings: Settings }) {
  return (
    <div className={columns.equal}>
      <div>
        {settings.languages.length > 1 && <LanguageCard settings={settings} />}
        <Appearance stored={settings.theme} />
        <Dates settings={settings} />
        {settings.lift_types.length > 0 && <Lifts settings={settings} />}
      </div>
      <div>
        <Card title={t("settings.mails")} text={t("settings.mailsText")}>
          <ul className="pt-2">
            <Mail name="summary_email" label={t("settings.summary")} value={settings.summary_email} />
            <Mail name="newsletter" label={t("settings.newsletter")} value={settings.newsletter} />
          </ul>
        </Card>
        <DeletedDays />
        <StravaRow />
        <PolarRow />
        <Account />
      </div>
    </div>
  );
}

export function SettingsPage() {
  const settings = useQuery(settingsQuery);
  return (
    <Page wide>
      <Heading title={t("more.settings")} className="text-2xl font-bold">
        {t("more.settings")}
      </Heading>
      {settings.data ? (
        <Cards settings={settings.data} />
      ) : settings.isError ? (
        <Failed error={settings.error} retry={() => void settings.refetch()} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}

// In the same part as this screen (app/onDemand.tsx)
export { DeletedDaysPage } from "./DeletedDaysPage";
