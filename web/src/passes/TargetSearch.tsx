import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { searched } from "../api/areas";
import { networksQuery } from "../api/passes";
import { searchQuery } from "../areas/AreaSearch";
import { Failed, link, Loading } from "../app/ui";
import { formatNumber } from "../format";
import { t, tn } from "../messages/passes";

// What the form of a pass and its search share. The fields look like those of the ticket price
export const field =
  "min-h-11 w-full min-w-0 rounded-lg border border-border-strong bg-bg-card px-3 text-base text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
export const secondary =
  "inline-flex min-h-11 items-center rounded-lg border border-border-strong bg-bg-card px-4 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
export const box = "rounded-xl border border-border bg-bg-card";
// Styles, not classes, for what only the forms need: classes load with the app
export const DANGER = "var(--sl-danger-text)";
export const border = (wrong: boolean) => (wrong ? { borderColor: DANGER, borderWidth: 2 } : undefined);

/** What a pass is for: one ski area or one network. */
export type Target = { kind: "area" | "network"; id: number; name: string };

/** As the server searches areas: without case, accents and typographic apostrophes. */
const fold = (text: string) =>
  text.normalize("NFD").replace(/\p{M}/gu, "").replace(/[\u2018\u2019\u02bc]/g, "'").toLocaleLowerCase("en");

/** How long a search waits after the last key, as on the Areas tab. */
const WAIT_MS = 300;

function useLater(value: string) {
  const [later, setLater] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setLater(value), value ? WAIT_MS : 0);
    return () => clearTimeout(timer);
  }, [value]);
  return later;
}

function Group({ title, rows, choose }: { title: string; rows: (Target & { note?: string })[]; choose: (found: Target) => void }) {
  const id = useId();
  if (!rows.length) return null;
  return (
    <>
      <p id={id} className="border-b border-border bg-bg-subtle px-3 py-1 text-sm font-semibold text-text-secondary">
        {title}
      </p>
      <ul aria-labelledby={id} data-results className="border-b border-border last:border-0">
        {rows.map(({ note, ...row }) => (
          <li key={row.id} className="border-b border-border last:border-0">
            <button
              type="button"
              onClick={() => choose(row)}
              className="flex min-h-11 w-full flex-wrap items-center justify-between gap-x-3 px-3 py-1 text-left focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link"
            >
              <span className="min-w-0 font-semibold">{row.name}</span>
              {note && <span className="text-sm text-text-muted">{note}</span>}
            </button>
          </li>
        ))}
      </ul>
    </>
  );
}

/** Networks first, then ski areas. `season` is only there because a search of all time needs a plan. */
function Results({ q, season, choose }: { q: string; season: string; choose: (found: Target) => void }) {
  const networks = useQuery(networksQuery);
  // The results for the text before stay until those for this one are there
  const areas = useQuery({ ...searchQuery(q, season), enabled: q !== "", placeholderData: keepPreviousData });
  const wanted = fold(q);
  const nets = q
    ? (networks.data ?? [])
        .filter((network) => fold(network.name).includes(wanted))
        .map((network) => ({
          kind: "network" as const,
          id: network.id,
          name: network.name,
          note: tn("form.areasOf", network.areas, { count: formatNumber(network.areas) }),
        }))
    : [];
  const found = q ? (areas.data ?? []).map((area) => ({ kind: "area" as const, id: area.id, name: area.name })) : [];
  const done = q !== "" && !areas.isPlaceholderData && areas.data !== undefined && !networks.isPending;
  const count = nets.length + found.length;
  const failed = (areas.isError && !areas.data) || (networks.isError && !networks.data);
  return (
    <>
      <output className="sr-only">{done ? (count ? tn("form.found", count) : t("form.none")) : ""}</output>
      {count > 0 && (
        <div className={`${box} mt-2 overflow-hidden`}>
          <Group title={t("form.networks")} rows={nets} choose={choose} />
          <Group title={t("form.areas")} rows={found} choose={choose} />
        </div>
      )}
      {q !== "" && failed && (
        <Failed
          error={areas.error ?? networks.error}
          texts={{}}
          retry={() => void Promise.all([areas.refetch(), networks.refetch()])}
        />
      )}
      {q !== "" && !failed && !done && !count && <Loading />}
      {done && !failed && !count && (
        <p className="pt-2 text-sm">
          {t("form.none")}
          <a className={`${link} ml-2`} href="/coverage/">
            {t("day.coverage")}
          </a>
        </p>
      )}
    </>
  );
}

/** One field for both; once chosen, the name with a way back to the field. */
export function TargetSearch({
  value,
  onChange,
  season,
  wrong,
}: {
  value: Target | null;
  onChange: (value: Target | null) => void;
  season: string;
  wrong?: string | undefined;
}) {
  const [text, setText] = useState("");
  const q = useLater(searched(text));
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const changeButton = useRef<HTMLButtonElement>(null);
  // The one that takes the other's place takes the focus, but not when the form opens
  const move = useRef(false);
  useEffect(() => {
    if (!move.current) return;
    move.current = false;
    (value ? changeButton : input).current?.focus();
  }, [value]);

  const choose = (found: Target | null) => {
    move.current = true;
    setText("");
    onChange(found);
  };
  const error = wrong && (
    <p id={`${id}-wrong`} className="pt-1 text-sm font-semibold" style={{ color: DANGER }}>
      {wrong}
    </p>
  );
  if (value) {
    return (
      <fieldset className="min-w-0">
        <legend className="pb-1 text-sm font-semibold">{t("form.target")}</legend>
        <div data-chosen className={`${box} flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-3 py-2`}>
          <p className="min-w-0 flex-1 basis-32">
            <span className="block leading-tight font-bold">{value.name}</span>
            <span className="block text-sm text-text-muted">{t(value.kind === "area" ? "form.area" : "form.network")}</span>
          </p>
          <button ref={changeButton} type="button" aria-label={t("form.changeTargetWhat")} className={`${secondary} shrink-0 whitespace-nowrap`} onClick={() => choose(null)}>
            {t("form.changeTarget")}
          </button>
        </div>
        {error}
      </fieldset>
    );
  }
  return (
    <search className="block">
      <label htmlFor={id} className="block pb-1 text-sm font-semibold">
        {t("form.target")}
      </label>
      <input
        ref={input}
        id={id}
        type="search"
        enterKeyHint="search"
        autoComplete="off"
        maxLength={100}
        placeholder={t("form.search")}
        value={text}
        onChange={(event) => setText(event.target.value)}
        // Enter closes the phone's keyboard; it doesn't send the form around
        onKeyDown={(event) => {
          if (event.key !== "Enter") return;
          event.preventDefault();
          if (window.matchMedia?.("(pointer: coarse)").matches) event.currentTarget.blur();
        }}
        aria-invalid={wrong ? true : undefined}
        aria-describedby={wrong ? `${id}-wrong` : undefined}
        className={field}
        style={border(!!wrong)}
      />
      {error}
      <Results q={q} season={season} choose={choose} />
    </search>
  );
}
