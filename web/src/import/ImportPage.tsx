import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type DragEvent, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router";

import { ApiError } from "../api/client";
import { cancelWaiting, type ImportRow, importsQuery, type Imports } from "../api/imports";
import { meQuery } from "../api/me";
import { offersPolar, polarQuery } from "../api/polar";
import { stravaQuery } from "../api/strava";
import { action, Failed, Heading, link, Loading, Page } from "../app/ui";
import { deviceZone, formatDate, formatNumber, formatTime } from "../format";
import { PROBLEMS, t, tn } from "../messages/import";
import { dropKept, pick, reset as dropBulk, useBulk } from "./bulk";
import { ExportCard, ExportHelp, FolderButton } from "./ExportCard";
import { FileRows, type Row, Sign } from "./FileRows";
import { chosen, end, useFirstDay } from "./firstRun";
import { add, forget, type Item, MAX_FILES, recall, remove, sendAgain, sendRest, useSending, watch } from "./send";
import { SharedFiles, useShared } from "./SharedFiles";
import { PolarCard } from "./PolarCard";
import { StravaCard } from "./StravaCard";
import { WatchHelp } from "./WatchHelp";

/** The heading of the list. */
const FILES = "import-files";
const LATE_MS = 10 * 60_000;
/** The server lists no more; a file missing from a full list may only be further down. */
const LISTED = 50;

const dayText = (day: NonNullable<ImportRow["day"]>) =>
  t("import.done", { area: day.area ?? t("import.outside"), date: formatDate(day.date, "UTC") });

function limitText(until: number | null) {
  if (!until) return t("import.limitLater");
  const timeZone = deviceZone();
  const today = formatDate(new Date(), timeZone) === formatDate(new Date(until), timeZone);
  return t(today ? "import.limit" : "import.limitTomorrow", { time: formatTime(new Date(until), timeZone) });
}

/** What the server's list says about a file. */
function listed(file: ImportRow, sentAt: number): Pick<Row, "state" | "text" | "dayId"> {
  const dayId = file.day?.id;
  if (file.state === "done" && file.day) return { state: "done", text: dayText(file.day), dayId };
  if (file.state === "done" || file.state === "attached") return { state: "known", text: t("import.known"), dayId };
  if (file.state === "failed") return { state: "problem", text: t(PROBLEMS[file.reason ?? "failed"]) };
  return { state: "pending", text: t(Date.now() - sentAt > LATE_MS ? "import.late" : "import.pending") };
}

/** The focus must not be lost with a button that goes away. */
const toFiles = () =>
  (document.getElementById(FILES) ?? document.querySelector<HTMLElement>("main h1"))?.focus({ preventScroll: true });

const removal = (run: () => void) => ({ label: t("import.remove"), run });
/** Removing a file that still waits keeps its day from being added, and the button says that. */
const cancel = (run: () => void) => ({ label: t("import.cancel"), run });
const again = (item: Item) => ({
  label: t("app.retry"),
  run: (row: HTMLElement) => {
    row.focus({ preventScroll: true });
    sendAgain(item.key);
  },
});

/** The picker, and on a computer the place to drop files on. A drop beside it does nothing. */
function Choose({
  compact,
  bulk,
  off,
  choose,
}: {
  compact: boolean;
  /** The bulk import is on: an export and a folder can be chosen too. */
  bulk: boolean;
  /** While files of an export are being sent. */
  off: boolean;
  choose: (files: File[], folder?: boolean) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  useEffect(() => {
    // Or the browser would open the file in place of the app
    const refuse = (event: globalThis.DragEvent) => {
      if (!event.dataTransfer?.types.includes("Files")) return;
      if (!event.defaultPrevented) event.dataTransfer.dropEffect = "none";
      event.preventDefault();
    };
    window.addEventListener("dragover", refuse);
    window.addEventListener("drop", refuse);
    return () => {
      window.removeEventListener("dragover", refuse);
      window.removeEventListener("drop", refuse);
    };
  }, []);

  const drag = (event: DragEvent) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    if (off) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    setOver(true);
  };
  return (
    <div
      data-drop
      onDragEnter={drag}
      onDragOver={drag}
      onDragLeave={(event) => !event.currentTarget.contains(event.relatedTarget as Node | null) && setOver(false)}
      onDrop={(event) => {
        event.preventDefault();
        setOver(false);
        if (!off && event.dataTransfer.files.length) choose([...event.dataTransfer.files]);
      }}
      className={`mt-4 flex flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed text-center ${over ? "border-link bg-bg-subtle" : "border-border-strong bg-bg-card"} ${compact ? "px-2 py-2" : "p-4"}`}
      // Not a class: the style sheet is part of the first load
      style={compact ? undefined : { minHeight: "11rem" }}
    >
      {!compact && (
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-8 fill-none stroke-current stroke-2 text-link" strokeLinecap="round" strokeLinejoin="round">
          <path d="M12 16V5m0 0L7.5 9.5M12 5l4.5 4.5M5 15v3a2 2 0 002 2h10a2 2 0 002-2v-3" />
        </svg>
      )}
      <button
        type="button"
        disabled={off}
        onClick={() => {
          end();
          input.current?.click();
        }}
        className={
          compact
            ? "min-h-11 w-full rounded-lg px-4 font-semibold text-link focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
            : `${action} py-2 disabled:opacity-50`
        }
      >
        {t(compact ? "import.more" : "import.choose")}
      </button>
      {!compact && (
        <p className="text-sm text-text-muted">
          {t(bulk ? "bulk.types" : "import.types")}
          <span className="hidden pointer-fine:block">{t("import.drop")}</span>
        </p>
      )}
      {bulk && <FolderButton off={off} choose={(files) => choose(files, true)} />}
      {/* No `accept`: a phone may grey out FIT files with it, so the name is checked instead */}
      <input
        ref={input}
        type="file"
        multiple
        hidden
        onChange={(event) => {
          const files = [...(event.target.files ?? [])];
          // So that the same file can be chosen again
          event.target.value = "";
          if (files.length) choose(files);
        }}
      />
    </div>
  );
}

/** Reads out what has changed, once. The first list is not news. */
function Announcer({ ready, rows, result, quiet }: { ready: boolean; rows: Row[]; result: string; quiet: boolean }) {
  const known = useRef<Map<string, string> | null>(null);
  const [news, setNews] = useState("");
  useEffect(() => {
    if (!ready) return;
    const now = new Map(
      rows.filter(({ state }) => state !== "waiting" && state !== "sending").map((row) => [row.key, `${row.name}: ${row.text}`]),
    );
    if (result) now.set("result", result);
    const before = known.current;
    known.current = now;
    // Hundreds of files of an export would be read out one after the other
    if (!before || quiet) return;
    const changed = [...now].filter(([key, text]) => before.get(key) !== text);
    if (changed.length) setNews(changed.map(([, text]) => text).join(". "));
    // Emptied while a file is tried again, so that the same answer is read a second time
    else if ([...before.keys()].some((key) => !now.has(key))) setNews("");
  }, [ready, rows, result, quiet]);
  return (
    <output data-news className="sr-only">
      {news}
    </output>
  );
}

/** Opened at "Where is my file?": there once what stands above it has loaded. */
function useHelpLink(ready: boolean) {
  const { hash } = useLocation();
  useEffect(() => {
    const help = hash === "#help" && ready ? document.getElementById("help") : null;
    if (!help) return;
    help.tabIndex = -1;
    help.focus({ preventScroll: true });
    help.scrollIntoView();
  }, [hash, ready]);
}

export function ImportPage() {
  const queryClient = useQueryClient();
  const list = useQuery(importsQuery);
  // Loaded before any screen shows
  // Gone for a moment when somebody else has signed in
  const me = useQuery(meQuery).data;
  const sending = useSending();
  const [notice, setNotice] = useState("");
  /** Goes up with every choice. */
  const choices = useRef(0);
  const strava = useQuery(stravaQuery);
  // Only with Polar set up: else nothing is asked about it
  const hasPolar = offersPolar(me);
  const polar = useQuery({ ...polarQuery, enabled: hasPolar });
  const bulk = useBulk();
  const data: (Imports & { asked: number }) | undefined = list.data;
  const items = me && sending.owner === me.id ? sending.items : [];
  const bulkOn = data?.bulk ?? false;
  // While an export is sent, no file is sent on its own: the two never send at once
  const running = bulk.phase === "running";
  const user = me?.id;
  const shared = useShared(user);

  useEffect(() => {
    if (user !== undefined) recall(user);
  }, [user]);
  // What somebody else chose is not shown
  useEffect(() => {
    if (user !== undefined && bulk.owner !== null && bulk.owner !== user) dropBulk();
  }, [user, bulk.owner]);

  // Files may still be in work from before a reload, or from another device
  useEffect(() => {
    if (data?.pending) watch(queryClient);
  }, [data, queryClient]);

  const drop = (id: number) => async () => {
    setNotice("");
    try {
      await remove(id, queryClient);
      toFiles();
    } catch (error) {
      const code = error instanceof ApiError ? error.code : "";
      setNotice(t(code === "busy" ? "import.removeBusy" : code === "is_day" ? "import.removeIsDay" : "import.removeFailed"));
      void queryClient.invalidateQueries({ queryKey: importsQuery.queryKey });
    }
  };
  /** A file of this visit; none if the server's list shows that it has been removed. */
  const sentNow = (item: Item): Row | undefined => {
    const row = { key: `l${item.key}`, name: item.name };
    const forgetIt = removal(() => {
      forget(item.key);
      toFiles();
    });
    if (item.step === "waiting") return { ...row, state: "waiting", text: t("import.waiting") };
    if (item.step === "sending") return { ...row, state: "sending", text: t("import.sending") };
    if (item.step === "held") return { ...row, state: "held", text: limitText(sending.until) };
    if (item.step === "problem") {
      const found: Row = { ...row, state: "problem", text: t(PROBLEMS[item.problem!]) };
      if (!item.file) return { ...found, action: forgetIt };
      return running ? found : { ...found, action: again(item) };
    }
    const { id, day_id: dayId, result } = item.sent!;
    // The server had the day before
    if (result === "duplicate" && dayId !== null) return { ...row, state: "known", text: t("import.known"), dayId };
    const file = data?.files.find((entry) => entry.id === id);
    if (!file) {
      if (id !== null && data && data.asked > item.askedBefore! && data.files.length < LISTED) return undefined;
      return { ...row, state: "pending", text: t("import.pending") };
    }
    const found = { ...row, ...listed(file, item.sentAt!) };
    if (file.state === "failed" && (file.reason === "failed" || file.reason === "busy")) {
      return running ? found : { ...found, action: again(item) };
    }
    if (file.state === "failed") return { ...found, action: removal(drop(file.id)) };
    return file.state === "pending" ? { ...found, action: cancel(drop(file.id)) } : found;
  };

  const mine = items.map((item) => ({ item, row: sentNow(item) }));
  const ids = new Set(items.map((item) => item.sent?.id));
  // In the order they were sent, so that no row moves while it is followed
  const others = (data?.files ?? [])
    .filter((file) => !ids.has(file.id))
    .toSorted((a, b) => b.sent_at.localeCompare(a.sent_at) || b.id - a.id)
    .map((file): Row => {
      const found = { key: `s${file.id}`, name: file.name, ...listed(file, Date.parse(file.sent_at)) };
      // The file itself is gone with the page that chose it
      if (file.state === "failed" && (file.reason === "failed" || file.reason === "busy")) found.text = t("import.failedAgain");
      if (file.state === "failed") return { ...found, action: removal(drop(file.id)) };
      return file.state === "pending" ? { ...found, action: cancel(drop(file.id)) } : found;
    });
  const rows = [...mine.flatMap(({ row }) => row ?? []), ...others];

  const inWork = mine.some(({ row }) => row && ["waiting", "sending", "pending", "held"].includes(row.state));
  // Two recordings of one day are one day
  const added = new Map(
    mine.flatMap(({ item, row }) => {
      const day = row?.state === "done" ? data?.files.find((file) => file.id === item.sent?.id)?.day : undefined;
      return day ? [[day.id, day] as const] : [];
    }),
  );
  const newest = [...added.values()].toSorted((a, b) => b.date.localeCompare(a.date) || b.id - a.id)[0];
  const result = !inWork && newest ? tn("import.added", added.size, { count: formatNumber(added.size) }) : "";

  const unsent = items.filter((item) => item.step === "held" || (item.problem === "offline" && item.file)).length;
  const rest = !running && (unsent > 1 || items.some((item) => item.step === "held"));

  // A day this file has made: neither one the server had before nor another file's
  const made = new Map(mine.flatMap(({ item, row }) => (row?.state === "done" ? [[item.key, row.dayId!] as const] : [])));
  useFirstDay(user, made);
  useHelpLink(!!me && !list.isPending && !strava.isPending && !(hasPolar && polar.isPending));

  const singles = items.some((item) => item.step === "waiting" || item.step === "sending");
  // What waits on the server beyond the files sent one by one here
  const queued = bulkOn ? data!.pending - mine.filter(({ row }) => row?.state === "pending").length : 0;
  /** `settled`: the files were shared by another app, and this tells that one is done with (shared.ts). */
  const choose = (files: File[], folder = false, settled?: (file: File) => void) => {
    setNotice("");
    dropKept();
    const choice = ++choices.current;
    // Shared together with other files, a ZIP is refused like any file and the others are sent
    const zip = files.some((file) => /\.zip$/i.test(file.name)) && (!settled || files.length === 1);
    const many = folder || files.length > MAX_FILES || zip;
    const oneByOne = () => chosen(me!.id, add(files, me!.id, queryClient, settled));
    const whole = () => {
      // Once the import is there, the export is read from here on, not from what waits on the device
      void pick(files, folder, me!.id, settled && (() => files.forEach(settled)));
    };
    // While an export is sent, a choice can only be its files anew
    if (bulkOn && (running || many)) return whole();
    // Whether an export can be taken is said with the list, which may still be on its way
    if (!data && many) {
      return void queryClient.ensureQueryData(importsQuery).then(
        ({ bulk: on }) => (on ? whole() : oneByOne()),
        // One by one, an export would only be told to be unpacked
        () => {
          if (!zip && !folder) return oneByOne();
          // Not over a newer choice
          if (choice === choices.current) setNotice(t("bulk.trouble.not-loaded"));
        },
      );
    }
    if (!running) oneByOne();
  };
  const dropWaiting = async () => {
    if (!window.confirm(t("bulk.cancelAsk"))) return;
    setNotice("");
    try {
      const count = await cancelWaiting();
      setNotice(tn("bulk.cancelled", count));
      toFiles();
    } catch {
      setNotice(t("bulk.cancelFailed"));
    }
    void queryClient.invalidateQueries({ queryKey: importsQuery.queryKey });
  };

  if (!me) return null;
  return (
    <Page>
      <Heading title={t("more.import")} className="text-2xl font-bold">
        {t("more.import")}
      </Heading>
      <p className="text-sm text-text-muted">{t("import.intro")}</p>
      {/* What was just shared is asked about first; the chooser and an export under way follow */}
      <SharedFiles
        files={shared.files}
        name={me.display_name}
        off={running}
        take={() => {
          end();
          choose(shared.files.map(({ file }) => file), false, shared.take());
          toFiles();
        }}
        refuse={() => {
          shared.refuse();
          toFiles();
        }}
      />
      <Choose compact={rows.length > 0 || bulk.phase !== "idle" || shared.files.length > 0} bulk={bulkOn} off={running} choose={choose} />
      {(bulkOn || bulk.phase !== "idle") && bulk.owner === me.id && (
        <ExportCard busy={singles} choose={choose} />
      )}
      {sending.leftOut > 0 && items.length > 0 && (
        <output className="block pt-2 text-sm font-semibold text-warning-text">{tn("import.leftOut", sending.leftOut)}</output>
      )}
      {result && (
        <section data-result className="mt-4 rounded-xl border border-border bg-bg-card p-4 shadow-lg">
          <div className="flex flex-wrap items-center gap-3">
            <Sign state="done" />
            <div className="min-w-0 flex-1 basis-40">
              <h2 className="text-2xl leading-tight font-extrabold tracking-tight">{result}</h2>
              <p className="text-sm text-text-secondary">{dayText(newest!)}</p>
            </div>
          </div>
          <Link to={`/days/${newest!.id}`} className={`${action} mt-3 w-full justify-center py-2 text-center`}>
            {t("import.open")}
          </Link>
        </section>
      )}
      {sending.switched && (
        <p role="alert" className="pt-3 font-semibold text-warning-text">
          {t("import.switched")}
        </p>
      )}
      {sending.lost > 0 && (
        <p role="alert" className="pt-3 font-semibold text-warning-text">
          {tn("import.lost", sending.lost)}
        </p>
      )}
      {notice && (
        <p role="alert" className="pt-3 text-sm font-semibold text-danger-text">
          {notice}
        </p>
      )}
      {rows.length > 0 && (
        <>
          <h2 id={FILES} tabIndex={-1} className="pt-5 pb-2 font-semibold text-text-secondary outline-hidden">
            {t("import.files")}
          </h2>
          {bulkOn && (queued > 0 || bulk.phase === "result") && (
            <div className="pb-3">
              <p className="text-sm text-text-secondary">
                {t("bulk.counted", {
                  pending: formatNumber(data!.pending),
                  done: formatNumber(data!.done),
                  attached: formatNumber(data!.attached),
                  failed: formatNumber(data!.failed),
                })}
              </p>
              {queued > 0 && !running && (
                <button type="button" className={link} onClick={() => void dropWaiting()}>
                  {t("bulk.cancel")}
                </button>
              )}
            </div>
          )}
          {rest && (
            <div className="pb-3">
            <div data-rest className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border-strong bg-bg-card px-4 py-3">
              <p className="min-w-0 font-semibold">{tn("import.unsent", unsent)}</p>
              <button
                type="button"
                className={`${action} py-2`}
                onClick={() => {
                  toFiles();
                  sendRest();
                }}
              >
                {t("import.rest")}
              </button>
            </div>
            </div>
          )}
          <FileRows rows={rows} />
        </>
      )}
      {!data &&
        (list.isError ? (
          <Failed
            error={list.error}
            retry={() => {
              setNotice("");
              void list.refetch();
            }}
          />
        ) : (
          <Loading />
        ))}
      <Announcer
        ready={list.data !== undefined || list.isError}
        rows={rows}
        result={result}
        quiet={running || queued > 0}
      />
      <StravaCard />
      {hasPolar && <PolarCard />}
      <WatchHelp />
      {bulkOn && <ExportHelp />}
    </Page>
  );
}
