/** A Strava export or many files: the preview, the sending and its result. Every text from a file is shown as text. */
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { action, link } from "../app/ui";
import { deviceZone, formatNumber, formatTime } from "../format";
import { PROBLEMS, t, tn } from "../messages/import";
import { chooseType, NEEDS_FOLDER, type Preview, start, stop, tryAgain, typesDecide, useBulk } from "./bulk";
import { end } from "./firstRun";
import type { Failure, Snapshot } from "./queue.js";

type Choose = (files: File[], folder?: boolean) => void;

const card = "mt-4 rounded-xl border border-border bg-bg-card p-4";
const outlined =
  "min-h-11 rounded-lg border border-border-strong px-4 font-semibold text-link focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link disabled:opacity-50";

/** A button and its picker, of a folder or of files. */
function Picker({ label, folder, off, className, choose }: { label: string; folder: boolean; off: boolean; className: string; choose: Choose }) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <button
        type="button"
        disabled={off}
        className={className}
        onClick={() => {
          end();
          input.current?.click();
        }}
      >
        {label}
      </button>
      <input
        ref={input}
        type="file"
        multiple
        hidden
        {...(folder ? { webkitdirectory: "" } : {})}
        onChange={(event) => {
          const files = [...(event.target.files ?? [])];
          // So that the same files can be chosen again
          event.target.value = "";
          if (files.length) choose(files, folder);
        }}
      />
    </>
  );
}

/** For a computer: a phone's picker cannot take a folder. */
export function FolderButton({ off, choose }: { off: boolean; choose: (files: File[]) => void }) {
  return (
    <span className="hidden pointer-fine:block">
      <Picker label={t("bulk.folder")} folder off={off} className={`${link} disabled:opacity-50`} choose={choose} />
    </span>
  );
}

const typeName = (label: string) => label || t("bulk.noType");

function leftOut({ plan, hasCsv, notListed }: Preview) {
  const parts = [];
  const others = Object.entries(plan.otherTypes).toSorted((a, b) => b[1] - a[1]);
  if (others.length) {
    const list = others.map(([label, count]) => `${typeName(label)} ${formatNumber(count)}`).join(", ");
    parts.push(t("bulk.others", { list }));
  }
  let unsupported = 0;
  for (const [type, count] of Object.entries(plan.unsupported)) {
    if (type === "tcx") parts.push(t("bulk.tcx", { count: formatNumber(count) }));
    else unsupported += count;
  }
  if (unsupported) parts.push(t("bulk.unsupported", { count: formatNumber(unsupported) }));
  if (plan.noFile) parts.push(t("bulk.noFile", { count: formatNumber(plan.noFile) }));
  if (notListed) parts.push(t("bulk.notListed", { count: formatNumber(notListed) }));
  if (hasCsv && plan.ski.length) parts.push(t("bulk.private"));
  return parts.join(" ");
}

function found(preview: Preview) {
  const count = preview.plan.ski.length;
  if (!count) return t(typesDecide(preview) ? "bulk.noneChoose" : "bulk.none");
  return tn(preview.hasCsv ? "bulk.found" : "bulk.files", count, { count: formatNumber(count) });
}

function PreviewCard({ preview, busy }: { preview: Preview; busy: boolean }) {
  const queryClient = useQueryClient();
  const count = preview.plan.ski.length;
  // Open when there is nothing to import; after that it stays as the user left it
  const [open, setOpen] = useState(!count);
  const skipped = leftOut(preview);
  return (
    <section data-bulk="preview" className={card}>
      <output className="block">
        <h2 className="text-xl font-extrabold tracking-tight">{found(preview)}</h2>
      </output>
      {skipped && <p className="pt-1 text-sm text-text-secondary">{skipped}</p>}
      {!preview.hasCsv && count > 0 && <p className="pt-2 text-sm font-semibold text-warning-text">{t("bulk.warning")}</p>}
      {preview.types.length > 0 && (
        <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)} className="pt-2">
          <summary className="flex min-h-11 cursor-pointer items-center text-sm font-semibold text-link focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link">
            {t("bulk.countOthers")}
          </summary>
          {preview.types.map(([label, total]) => (
            <label key={label} className="flex flex-wrap items-center justify-between gap-2 py-1 text-sm">
              <span className="min-w-0">{t("bulk.type", { label: typeName(label), count: formatNumber(total) })}</span>
              <select
                value={preview.labels[label] ?? ""}
                onChange={(event) => void chooseType(label, event.target.value)}
                className="min-h-11 max-w-full rounded-lg border border-border-strong bg-bg-card px-2"
              >
                <option value="">{t("bulk.notImported")}</option>
                <option value="AlpineSki">{t("bulk.ski")}</option>
                <option value="Snowboard">{t("bulk.snowboard")}</option>
              </select>
            </label>
          ))}
        </details>
      )}
      {count > 0 && (
        <>
          <button
            type="button"
            disabled={busy || preview.replanning}
            className={`${action} mt-3 w-full justify-center py-2 disabled:opacity-50`}
            onClick={() => void start(queryClient)}
          >
            {t("bulk.start")}
          </button>
          {busy && <p className="pt-2 text-sm text-text-muted">{t("bulk.wait")}</p>}
        </>
      )}
    </section>
  );
}

function runText(snapshot: Snapshot | null) {
  if (!snapshot || snapshot.state === "idle" || snapshot.state === "checking") return t("bulk.checking");
  const { state, waitUntil } = snapshot;
  const counts = { done: formatNumber(snapshot.done), total: formatNumber(snapshot.total) };
  if (state === "paused") return t("bulk.paused", counts);
  if (state === "needs-file") return t("bulk.needsFile");
  // A short pause is not worth a word
  if (state === "waiting" && waitUntil! - Date.now() > 90_000) {
    return t("bulk.waiting", { ...counts, time: formatTime(new Date(waitUntil!), deviceZone()) });
  }
  return t("bulk.sent", counts);
}

function Running({ choose }: { choose: Choose }) {
  const { snapshot, stopping } = useBulk();
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => button.current?.focus({ preventScroll: true }), []);
  const text = runText(snapshot);
  const done = snapshot?.done ?? 0;
  const total = snapshot?.total ?? 0;
  // Not every file is read out: a change of state, and every tenth of the way
  const step = `${snapshot?.state === "waiting" ? "sending" : snapshot?.state}:${Math.floor((10 * done) / Math.max(1, total))}`;
  const [news, setNews] = useState({ step: "", text: "" });
  if (news.step !== step) setNews({ step, text });
  const needsFile = snapshot?.state === "needs-file";
  return (
    <section data-bulk="running" className={card}>
      <p className="font-semibold">{text}</p>
      <output className="sr-only">{news.text}</output>
      <progress aria-label={t("bulk.progress")} value={done} max={total || 1} className="mt-2 block h-2 w-full appearance-none overflow-hidden rounded-full bg-bg-subtle [&::-moz-progress-bar]:bg-btn-primary-bg [&::-webkit-progress-bar]:bg-bg-subtle [&::-webkit-progress-value]:bg-btn-primary-bg" />
      <p className="pt-2 text-sm text-text-muted">{t(stopping ? "bulk.stopping" : "bulk.keepOpen")}</p>
      <div className="flex flex-wrap items-center gap-3 pt-2">
        {needsFile && (
          <>
            <Picker label={t("bulk.again")} folder={false} off={false} className={`${action} py-2`} choose={choose} />
            <FolderButton off={false} choose={(files) => choose(files, true)} />
          </>
        )}
        <button ref={button} type="button" disabled={stopping} className={outlined} onClick={stop}>
          {t("bulk.stop")}
        </button>
      </div>
    </section>
  );
}

function failureText({ code, message }: Failure) {
  // Rejected by the import: the server's reason
  if (code === null) return t(PROBLEMS[message as keyof typeof PROBLEMS] ?? "import.failed");
  if (code === "busy") return t("bulk.failed.busy");
  if (code === "no-answer") return t("bulk.failed.noAnswer");
  if (code === "file-too-large" || code === "http-413") return t("bulk.failed.tooLarge");
  if (code === "read-failed" || code === "read-error") return t("bulk.failed.read");
  if (code.startsWith("zip-")) return t("bulk.failed.unpack");
  return message || t("bulk.failed.other");
}

function resultNote({ reason, queued }: Snapshot) {
  const processed = queued ? t("bulk.processed") : "";
  if (reason === "sign-in" || reason === "reload") return `${t("bulk.chooseAfter")} ${processed}`;
  return `${processed} ${t("bulk.canLeave")}`;
}

/** Days that another try may get through: those never tried, and not a file that is too large or broken. */
const worthAnother = ({ total, done, failures }: Snapshot) =>
  total > done || failures.some(({ result, code }) => result === "notSent" && /^(busy|no-answer|http-5)/.test(code ?? ""));

function ResultCard({ snapshot, busy }: { snapshot: Snapshot; busy: boolean }) {
  const queryClient = useQueryClient();
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => title.current?.focus({ preventScroll: true }), []);
  const { state, reason, total, done, notSent, failures } = snapshot;
  const unsent = total - done + notSent;
  return (
    <section data-bulk="result" className={card}>
      <h2 ref={title} tabIndex={-1} className="text-xl font-extrabold tracking-tight outline-hidden">
        {state === "done" ? t("bulk.finished") : t(`bulk.stopped.${reason!}`)}
      </h2>
      <p className="pt-1 text-sm">
        {t("bulk.counts", {
          queued: formatNumber(snapshot.queued),
          duplicate: formatNumber(snapshot.duplicate),
          deleted: formatNumber(snapshot.deleted),
          rejected: formatNumber(snapshot.rejected),
          unsent: formatNumber(unsent),
        })}
      </p>
      {failures.length > 0 && (
        <ul className="pt-2 text-sm text-text-secondary">
          {failures.map((failure) => (
            <li key={failure.name} className="py-1">
              {/* Without the folder in the export */}
              {t("bulk.failure", { name: failure.name.slice(failure.name.lastIndexOf("/") + 1), reason: failureText(failure) })}
            </li>
          ))}
        </ul>
      )}
      <p className="pt-2 text-sm text-text-muted">{resultNote(snapshot)}</p>
      {(state === "done" || reason === "user") && worthAnother(snapshot) && (
        <button
          type="button"
          disabled={busy}
          className={`${action} mt-3 py-2 disabled:opacity-50`}
          onClick={() => void start(queryClient)}
        >
          {t("import.rest")}
        </button>
      )}
    </section>
  );
}

function chosenText(chosen: NonNullable<ReturnType<typeof useBulk>["chosen"]>) {
  if ("files" in chosen) return t("bulk.chosenFiles", { count: formatNumber(chosen.files) });
  return t(chosen.folder ? "bulk.chosenFolder" : "bulk.chosen", { name: chosen.name });
}

/** `busy`: files are being sent one by one, and the two never send at once. */
export function ExportCard({ busy, choose }: { busy: boolean; choose: Choose }) {
  const { phase, chosen, trouble, preview, snapshot } = useBulk();
  return (
    <>
      {chosen && phase !== "idle" && phase !== "result" && <p className="pt-3 text-sm text-text-muted">{chosenText(chosen)}</p>}
      {phase === "reading" && <output className="block pt-2 font-semibold">{t("bulk.reading")}</output>}
      {trouble && (
        <div role="alert" className="pt-3 font-semibold text-warning-text">
          <p>{t(`bulk.trouble.${trouble}`)}</p>
          {NEEDS_FOLDER.has(trouble) && <FolderButton off={false} choose={(files) => choose(files, true)} />}
          {trouble === "not-loaded" && (
            <button
              type="button"
              className={`${outlined} mt-2`}
              onClick={() => {
                // The button goes away while the files are read
                document.querySelector<HTMLElement>("main h1")?.focus({ preventScroll: true });
                tryAgain();
              }}
            >
              {t("app.retry")}
            </button>
          )}
        </div>
      )}
      {phase === "preview" && preview && <PreviewCard preview={preview} busy={busy} />}
      {phase === "running" && <Running choose={choose} />}
      {phase === "result" && snapshot && <ResultCard snapshot={snapshot} busy={busy} />}
    </>
  );
}

/** Where the export comes from, next to the other sources. */
export function ExportHelp() {
  return (
    <details className="mt-3 rounded-xl border border-border bg-bg-card">
      <summary className="flex min-h-11 cursor-pointer items-center px-4 py-1 font-semibold focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link">
        {t("export.title")}
      </summary>
      <ol className="list-decimal space-y-2 pr-5 pb-3 pl-9 text-sm text-text-secondary">
        {(["export.1", "export.2", "export.3", "export.4"] as const).map((step) => (
          <li key={step}>{t(step)}</li>
        ))}
      </ol>
    </details>
  );
}
