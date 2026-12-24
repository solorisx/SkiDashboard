import { useEffect, useState } from "react";
import { useLocation } from "react-router";

import { action, link } from "../app/ui";
import { formatNumber } from "../format";
import { t, tn } from "../messages/import";
import { discard, type Shared, waiting } from "./shared";

/** Handed to the import and not yet done with: not offered again until the app starts anew. */
const taken = new Set<string>();

/** Without storage, or with a file that can't be read, there is nothing to offer or to delete. */
const ignore = () => {};

export function useShared(user: number | undefined) {
  const [found, setFound] = useState<{ user: number; at: string; files: Shared[] } | null>(null);
  // A new share is a new address
  const { key } = useLocation();
  useEffect(() => {
    if (user === undefined) return;
    let live = true;
    waiting(user).then((files) => live && setFound({ user, at: key, files: files.filter((file) => !taken.has(file.key)) }), ignore);
    return () => {
      live = false;
    };
  }, [user, key]);
  // Never what was found for somebody else
  const files = found && found.user === user ? found.files : [];

  return {
    files,
    /** The files are on their way: returns what to tell when one is done with. */
    take() {
      const keys = new Map(files.map((entry) => [entry.file, entry.key]));
      files.forEach((entry) => taken.add(entry.key));
      setFound(null);
      return (file: File) => void discard(keys.get(file)!).catch(ignore);
    },
    refuse() {
      files.forEach((entry) => void discard(entry.key).catch(ignore));
      setFound(null);
    },
  };
}

/** `off`: while an export is sent, the files wait: the two never send at once. */
type Props = { files: Shared[]; name: string; off: boolean; take: () => void; refuse: () => void };

/** The question about what another app shared: nothing is sent without the tap. */
export function SharedFiles({ files, name, off, take, refuse }: Props) {
  const query = new URLSearchParams(useLocation().search);
  const left = Number(query.get("left"));
  return (
    <>
      {query.get("shared") === "0" && (
        <p role="alert" className="pt-3 font-semibold text-warning-text">
          {t("shared.failed")}
        </p>
      )}
      {Number.isSafeInteger(left) && left > 0 && (
        <p role="alert" className="pt-3 font-semibold text-warning-text">
          {tn("shared.left", left, { count: formatNumber(left) })}
        </p>
      )}
      {files.length > 0 && (
        <section data-shared className="mt-4 rounded-xl border border-border-strong bg-bg-card p-4 shadow-lg">
          <h2 className="text-lg leading-tight font-bold">
            {tn("shared.title", files.length, { count: formatNumber(files.length) })}
          </h2>
          {name && <p className="text-sm text-text-secondary">{t("shared.for", { name })}</p>}
          {files.some(({ unknown }) => unknown) && (
            <p className="pt-2 text-sm font-semibold text-warning-text">{t("shared.unknown")}</p>
          )}
          <ul className="space-y-1 pt-2 text-sm text-text-muted">
            {files.map(({ key, file, unknown }) => (
              <li key={key} className="wrap-anywhere">
                {file.name}
                {/* Only where it tells the files apart */}
                {unknown && !files.every((other) => other.unknown) && ` · ${t("shared.before")}`}
              </li>
            ))}
          </ul>
          <button type="button" className={`${action} mt-3 w-full justify-center py-2 disabled:opacity-50`} disabled={off} onClick={take}>
            {t("shared.import")}
          </button>
          <p className="text-center">
            <button type="button" className={`${link} min-w-11 justify-center px-4`} onClick={refuse}>
              {t("import.cancel")}
            </button>
          </p>
        </section>
      )}
    </>
  );
}
