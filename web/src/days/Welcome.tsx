/** What someone without a ski day sees first: what Slopelog shows, and how the first day gets in. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect } from "react";
import { Link } from "react-router";

import { daysQuery, POLL_MS } from "../api/days";
import { importsQuery } from "../api/imports";
import { stravaQuery } from "../api/strava";
import { action, Heading, link } from "../app/ui";
import { gradeOf, LiftSign, liftType, PisteSign } from "../lines/signs";
import { t, tn } from "../messages/import";

const SYNCING = ["queued", "listing", "importing", "waiting"];

/**
 * An import brings the first day: while a file is analysed or a sync runs, their state is followed, and each arrival
 * asks for the days again. With a day there, the list takes this screen's place.
 */
function useArrivals() {
  const queryClient = useQueryClient();
  const files = useQuery({ ...importsQuery, refetchInterval: ({ state }) => (state.data?.pending ? POLL_MS : false) });
  const strava = useQuery({
    ...stravaQuery,
    refetchInterval: ({ state }) => (state.data && SYNCING.includes(state.data.sync.state) ? POLL_MS : false),
  });
  const arrived = (files.data ? files.data.done + files.data.attached : 0) + (strava.data?.sync.ok ?? 0);
  useEffect(() => {
    if (arrived) void queryClient.invalidateQueries({ queryKey: daysQuery.queryKey });
  }, [arrived, queryClient]);
  return { files: files.data, syncing: !!strava.data && SYNCING.includes(strava.data.sync.state) };
}

/** Files on their way or in trouble stand where the button is. */
function FilesNote({ text }: { text: string }) {
  return (
    <Link
      to="/import"
      className="flex min-h-14 flex-wrap items-center justify-between gap-x-3 rounded-xl border border-border-strong bg-bg-card px-4 py-3 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
    >
      <span className="min-w-0 font-semibold">{text}</span>
      <span className="text-sm text-link underline">{t("welcome.files")}</span>
    </Link>
  );
}

/** A mountain with a lift up and a piste down. Inline colours: see the first load. */
const Ridge = () => (
  <svg
    aria-hidden="true"
    viewBox="0 0 320 72"
    className="w-full"
    style={{ background: "var(--sl-bg-subtle)" }}
  >
    <path d="M0 72V52l52-28 34 18 62-36 58 40 36-20 78 38v8Z" style={{ fill: "var(--sl-border-strong)" }} />
    <path d="M36 66 148 8" fill="none" strokeWidth="2" style={{ stroke: "var(--sl-text-secondary)" }} />
    <path
      d="M148 8c-6 18 30 18 22 34s30 12 24 24"
      fill="none"
      strokeWidth="4"
      strokeLinecap="round"
      style={{ stroke: "var(--sl-sign-red)" }}
    />
    <g style={{ fill: "var(--sl-text-secondary)" }}>
      <rect x="66" y="49" width="10" height="8" rx="2" />
      <rect x="107" y="28" width="10" height="8" rx="2" />
    </g>
  </svg>
);

function ExampleRow({ sign, name, kind }: { sign: ReactNode; name: string; kind: string }) {
  return (
    <li className="flex min-w-0 flex-wrap items-center gap-3">
      {sign}
      <span className="min-w-0 leading-tight">
        <span className="block font-semibold">{name}</span>
        <span className="block text-xs text-text-muted">{kind}</span>
      </span>
    </li>
  );
}

/** A day as it looks once it is in. Invented, and nothing in it is a control. */
function Example() {
  const piste = { ref: "7", difficulty: "intermediate" };
  const fresh = `${tn("new.lifts", 2)} · ${tn("new.pistes", 1)}`;
  return (
    <figure
      aria-labelledby="example"
      className="overflow-hidden rounded-xl border border-border bg-bg-card shadow-lg min-[992px]:col-start-2 min-[992px]:row-span-2 min-[992px]:row-start-1"
    >
      <Ridge />
      <figcaption id="example" className="px-4 pt-3 text-xs font-semibold text-text-muted">{t("welcome.example")}</figcaption>
      <div className="px-4 pb-4">
        <p className="pt-1 text-2xl leading-snug font-extrabold tracking-tight">
          <mark className="box-decoration-clone bg-new px-1.5 py-0.5 text-on-new">
            {fresh}
          </mark>
        </p>
        <ul className="space-y-3 pt-4">
          <ExampleRow
            sign={<LiftSign lift={{ type: "gondola" }} size="md" fresh />}
            name={t("welcome.gondola")}
            kind={liftType({ type: "gondola" }).text}
          />
          <ExampleRow
            sign={<LiftSign lift={{ type: "chair_lift" }} size="md" fresh />}
            name={t("welcome.chair")}
            kind={liftType({ type: "chair_lift" }).text}
          />
          <ExampleRow
            sign={<PisteSign piste={piste} scheme="europe" size="md" fresh />}
            name={t("welcome.piste")}
            kind={gradeOf(piste.difficulty, "europe").text}
          />
        </ul>
      </div>
    </figure>
  );
}

export function Welcome() {
  const { files, syncing } = useArrivals();
  const pending = files?.pending ?? 0;
  const failed = files && !pending && !files.done && !files.attached ? files.failed : 0;
  return (
    <main className="mx-auto grid max-w-md gap-5 px-4 pt-6 pb-8 wrap-anywhere min-[992px]:max-w-4xl min-[992px]:grid-cols-2 min-[992px]:items-center min-[992px]:gap-x-10 min-[992px]:pt-16">
      <div className="min-[992px]:self-end">
        <Heading title={t("welcome.title")} className="text-3xl leading-tight font-extrabold tracking-tight">
          {t("welcome.title")}
        </Heading>
        <p className="pt-2 text-lg text-text-secondary">{t("welcome.text")}</p>
      </div>
      <Example />
      <div className="min-[992px]:self-start">
        <output className="block">
          {pending ? (
            <FilesNote text={tn("welcome.analysing", pending)} />
          ) : syncing ? (
            <FilesNote text={t("welcome.syncing")} />
          ) : failed ? (
            <FilesNote text={tn("welcome.attention", failed)} />
          ) : (
            <Link to="/import" className={`${action} w-full justify-center py-3 text-center text-lg`}>
              {t("welcome.add")}
            </Link>
          )}
        </output>
        <Link to="/import#help" className={`${link} w-full justify-center pt-1 text-center text-sm`}>
          {t("welcome.works")}
        </Link>
        <a className={`${link} w-full justify-center text-center text-sm`} href="/coverage/">
          {t("welcome.coverage")}
        </a>
      </div>
    </main>
  );
}
