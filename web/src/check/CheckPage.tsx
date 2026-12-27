import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";

import { type Day, dayMapQuery, dayQuery, type PisteCheck, pisteCheckQuery } from "../api/days";
import { meQuery } from "../api/me";
import { NotFoundPage } from "../app/NotFoundPage";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { Up } from "../app/up";
import { distance, plain } from "../fix/LiftPicker";
import { search } from "../fix/PistePicker";
import { field } from "../fix/styles";
import { formatDate, formatTime } from "../format";
import { gradeOf, pisteName, PisteSign, schemeOf } from "../lines/signs";
import { textPane } from "../map/panes";
import { t, tn } from "../messages/whyNot";
import { Card } from "./Card";
import { CheckMap } from "./CheckMap";
import { firstOf, inOrder, type Limits, listsOf, percent, reasonText, type Whole } from "./parts";
import { Rows, RowText } from "./Rows";

/** For staff, on days of their own: why a piste near the track is on the day or not. */
export function CheckPage({ id }: { id: number }) {
  const staff = useQuery(meQuery).data?.flags.staff;
  const query = useQuery({ ...dayQuery(id), enabled: staff === true });
  const up = { to: `/days/${id}`, label: t("fix.back") };
  // As for an address that isn't there. The server refuses the answer as well
  if (staff === false) return <NotFoundPage />;
  if (query.data) return <Check day={query.data} />;
  return <Page up={up}>{query.isError ? <Failed page error={query.error} retry={() => void query.refetch()} /> : <Loading />}</Page>;
}

function Check({ day }: { day: Day }) {
  const check = useQuery({ ...pisteCheckQuery(day.id), enabled: day.processed });
  const lines = useQuery({ ...dayMapQuery(day.id), enabled: day.processed });
  const [noMap, setNoMap] = useState(false);
  // The map waits some seconds only, and the answer can take longer: then it gets another try with it
  const [gaveUp, setGaveUp] = useState(false);
  if (noMap && !check.data && !gaveUp) setGaveUp(true);
  // Chosen by hand: the card takes the focus
  const [choice, setChoice] = useState<{ way: number; from: "map" | "list" }>();
  const card = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (!choice) return;
    // The map and the card together; the focus scrolls only as far as the card still lies outside
    if (choice.from === "list") window.scrollTo(0, 0);
    card.current?.focus();
  }, [choice]);

  const lists = useMemo(() => check.data && listsOf(check.data.pistes), [check.data]);
  const { time_zone: timeZone } = day;
  const data = useMemo(
    () => check.data && lines.data && { title: t("why.mapTitle"), track: lines.data.track, pistes: check.data.pistes, timeZone },
    [check.data, lines.data, timeZone],
  );
  const wholes = lists && inOrder(lists);
  // A way that is gone after a refetch: the first piste again
  const whole = wholes?.find(({ parts }) => parts.some(({ way }) => way.id === choice?.way)) ?? (lists && firstOf(lists));
  const part = whole?.parts.find(({ way }) => way.id === choice?.way) ?? whole?.best;
  const fromList = (way: number) => setChoice({ way, from: "list" });
  const title = t("why.title");
  const shows = check.data && whole && part && lists;
  return (
    <main className="relative mx-auto max-w-2xl wrap-anywhere">
      <Up to={`/days/${day.id}`} label={t("fix.back")} map />
      {day.processed && (
        <CheckMap
          key={String(gaveUp && Boolean(check.data))}
          queries={[check, lines]} data={data} chosen={part?.way.id} onTap={(way) => setChoice({ way, from: "map" })} onFail={setNoMap} />
      )}
      <div className={`${textPane} pt-3`}>
        <p className="text-sm text-text-muted">{[day.area?.name, formatDate(day.date, "UTC")].filter(Boolean).join(" · ")}</p>
        <Heading title={title} className="pt-1 text-2xl leading-tight font-extrabold tracking-tight">
          {title}
        </Heading>
        {shows ? (
          <>
            {noMap ? <p className="pt-2 text-sm text-text-muted">{t("map.failed")}</p> : <Legend limits={check.data.limits} />}
            <Card focus={card} part={part} whole={whole} lists={lists} limits={check.data.limits} timeZone={timeZone} choose={fromList} />
            <Lists lists={lists} limits={check.data.limits} chosen={whole} timeZone={timeZone} choose={fromList} />
            <p className="mt-8 border-t border-border pt-4 text-sm text-text-muted">{t("day.osm")}</p>
          </>
        ) : check.data ? (
          <p className="pt-4">{lines.isPending ? t("app.loading") : t(lines.data && !lines.data.track.length ? "why.noTrack" : "why.nothing")}</p>
        ) : check.isError ? (
          <Failed error={check.error} retry={() => void check.refetch()} />
        ) : (
          <output className="block pt-4">{t(day.processed ? "why.wait" : "why.processing")}</output>
        )}
      </div>
    </main>
  );
}

/** What filled, hollow and the thin line mean, in words. */
function Legend({ limits }: { limits: PisteCheck["limits"] }) {
  const items = [
    ["h-2 rounded-full bg-text-primary", t("why.near", { metres: distance(limits.metres) })],
    ["h-2 rounded-full border border-text-faint", t("why.far")],
    ["border-t-2 border-text-primary", t("why.track")],
  ] as const;
  return (
    <ul className="flex flex-wrap gap-x-4 pt-2 text-sm text-text-muted">
      {items.map(([look, text]) => (
        <li key={text} className="flex items-center gap-2">
          <span aria-hidden="true" className={`w-6 shrink-0 ${look}`} />
          {text}
        </li>
      ))}
    </ul>
  );
}

type Of = { lists: ReturnType<typeof listsOf>; limits: Limits; chosen: Whole; timeZone: string; choose: (way: number) => void };

/** All pistes near the track, in three lists with one search: they reach what a tap on the map can't. */
function Lists({ lists, limits, chosen, timeZone, choose }: Of) {
  const [text, setText] = useState("");
  const words = plain(text);
  const scheme = schemeOf(timeZone);
  const found = (wholes: Whole[]) => {
    if (!words) return wholes;
    const byPiste = new Map(wholes.map((whole) => [whole.piste, whole]));
    return search([...byPiste.keys()], words).map((piste) => byPiste.get(piste)!);
  };
  const missed = found(lists.missed);
  const unlisted = found(lists.unlisted);
  const counted = found(lists.counted);
  const total = missed.length + unlisted.length + counted.length;
  const facts = (whole: Whole) => {
    const { piste, best, first, metres, missed: left } = whole;
    const time = first ? formatTime(first, timeZone) : "";
    const why = reasonText(best, whole, lists, limits, true);
    // What isn't listed for its name or length can still have parts that a rule missed
    const more = piste.counted || lists.unlisted.includes(whole);
    return [metres ? distance(metres) : "", piste.counted ? time : why, more && left.length ? tn("why.partsLeft", left.length) : ""];
  };
  const list = (title: string, wholes: Whole[]) => (
    <section>
      <h2 className="pt-6 pb-1 text-xl font-bold">
        {title} <span className="text-base font-normal text-text-muted tabular-nums">{wholes.length}</span>
      </h2>
      <Rows
        // Another search starts with the first rows again
        key={words}
        items={wholes}
        keyOf={({ best }) => best.way.id}
        chosen={(whole) => whole === chosen}
        choose={({ best }) => choose(best.way.id)}
        render={(whole) => (
          <RowText name={pisteName(whole.piste)} facts={facts(whole)} share={whole.best.share === null ? "" : percent(whole.best.share)}>
            <PisteSign piste={whole.piste} scheme={scheme} />
            {/* The sign says it to the eye only */}
            <span className="sr-only">{gradeOf(whole.piste.difficulty, scheme).text}</span>
          </RowText>
        )}
      />
    </section>
  );
  return (
    <div className="pt-6">
      <search>
        <input
          type="search"
          enterKeyHint="search"
          autoComplete="off"
          maxLength={100}
          aria-label={t("fix.searchPiste")}
          placeholder={t("fix.searchPiste")}
          value={text}
          onChange={(event) => setText(event.target.value)}
          className={field}
        />
      </search>
      <output data-found className="sr-only">
        {words ? (total ? tn("fix.pisteFound", total) : t("fix.pisteNoMatch")) : ""}
      </output>
      {!lists.missed.length && !lists.unlisted.length && <p className="pt-4">{t("why.allCount")}</p>}
      {missed.length > 0 && list(t("why.notCounted"), missed)}
      {unlisted.length > 0 && list(t("why.unlisted"), unlisted)}
      {counted.length > 0 && list(t("why.counted"), counted)}
      {words && !total && <p className="pt-4">{t("fix.pisteNoMatch")}</p>}
    </div>
  );
}
