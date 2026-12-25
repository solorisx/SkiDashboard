/** The picture of a season: made by the server on a tap, shown, and then shared or saved by the user's own hand. */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { navigation, session, signInUrl } from "../api/client";
import { costQuery, type SeasonCost } from "../api/passes";
import { action } from "../app/ui";
import { short } from "../areas/period";
import { newText } from "../days/newText";
import { formatNumber } from "../format";
import type { components } from "../generated/api";
import { t as words } from "../messages/passes";
import { t, tn } from "../messages/season";
import { BUT_NOTES, isAnother, wipe } from "../offline/wipe";
import { money } from "../passes/PassesPage";

type Recap = components["schemas"]["RecapOut"];
/** What the picture shown or being made was asked with */
type Asked = { cost: boolean; attempt: number };
type Made = Asked & ({ file: File; url: string } | { error: string });

const AREAS_SHOWN = 5; // as activities/utils/season_image.py
const second =
  "inline-flex min-h-11 cursor-pointer items-center rounded-lg border border-border-strong px-4 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
const frame = "mx-auto mt-3 w-full max-w-72 rounded-xl border border-border";

/** The file, or what to say instead of it; null when the page is being left. Nothing of it is stored. */
async function fetchPicture(label: string, cost: boolean, signal: AbortSignal): Promise<File | string | null> {
  if (!navigator.onLine) return t("recap.picture.offline");
  const path = `/activities/insights/${label}/share-image/`;
  const response = await fetch(cost ? `${path}?cost=1` : path, { credentials: "same-origin", cache: "no-store", signal });
  // As the API client does (api/client.ts)
  if (isAnother(response.headers.get("X-Slopelog-User"))) {
    await wipe();
    session.other();
    return null;
  }
  if (response.redirected && new URL(response.url).pathname === "/accounts/login/") {
    session.ended();
    await wipe(BUT_NOTES);
    navigation.assign(signInUrl());
    return null;
  }
  if (response.status === 429) {
    const minutes = Math.ceil(Number(response.headers.get("Retry-After")) / 60) || 1;
    return tn("recap.picture.limit", minutes);
  }
  if (!response.ok || response.headers.get("Content-Type") !== "image/png") return t("recap.picture.failed");
  return new File([await response.blob()], `slopelog_season_${label}_summary.png`, { type: "image/png" });
}

/** What the picture says, for who can't see it */
function altText(label: string, season: Recap, soFar: boolean, cost: SeasonCost | undefined) {
  const { areas, days } = season;
  const skied = tn("recap.days", days);
  const more = areas.length - AREAS_SHOWN;
  const amount = cost?.per_day && money(cost.per_day);
  return [
    t("recap.picture.alt", { season: short(label) }) + (soFar ? ` ${t("recap.picture.altSoFar")}` : ""),
    season.new && newText(season.new),
    areas.length ? tn("recap.in", areas.length, { days: skied }) : skied,
    ...areas.slice(0, AREAS_SHOWN).map((area) => {
      const count = area.new ? area.new.lifts + area.new.pistes : 0;
      const parts = [`${area.days} ${tn("recap.areaDays", area.days)}`, count > 0 && t("recap.dayNew", { count })];
      return `${area.name}: ${parts.filter(Boolean).join(", ")}`;
    }),
    more > 0 && t("recap.picture.more", { count: more }),
    amount && words("passes.aDay", { amount: cost.from_lowest ? words("price.atLeast", { amount }) : amount }),
    Math.round(season.descent) > 0 && `${t("recap.metres", { metres: formatNumber(season.descent) })} ${t("recap.down")}`,
  ]
    .filter(Boolean)
    .join(". ");
}

function Sign() {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-current stroke-2">
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <circle cx="9" cy="10" r="1.5" />
      <path d="m4 18 5-5 4 4 3-3 4 4" />
    </svg>
  );
}

export function SeasonPicture({ label, season, soFar }: { label: string; season: Recap; soFar: boolean }) {
  const [open, setOpen] = useState(false);
  // Off every time the picture is opened: nothing of it is remembered
  const [addCost, setAddCost] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [made, setMade] = useState<Made | null>(null);
  const [notShared, setNotShared] = useState(false);
  const panel = useRef<HTMLElement>(null);
  const sharing = useRef(false);
  const id = useId();
  // The same answer as the cost card below
  const cost = useQuery(costQuery(label)).data;
  const withCost = addCost && !!cost?.per_day;

  useEffect(() => {
    if (open) panel.current?.focus({ preventScroll: true });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const asked = { cost: withCost, attempt };
    let url = "";
    fetchPicture(label, withCost, controller.signal)
      .catch(() => t(navigator.onLine ? "recap.picture.failed" : "recap.picture.offline"))
      .then((found) => {
        // An answer to what is no longer asked for is dropped
        if (controller.signal.aborted || found === null) return;
        if (typeof found === "string") return setMade({ ...asked, error: found });
        url = URL.createObjectURL(found);
        setMade({ ...asked, file: found, url });
      });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
      setMade(null);
      setNotShared(false);
    };
  }, [open, label, withCost, attempt]);

  if (!open) {
    return (
      <div className="pt-4">
        <button type="button" className={`${action} cursor-pointer gap-2`} onClick={() => setOpen(true)}>
          <Sign />
          {t("recap.picture")}
        </button>
      </div>
    );
  }

  // Never the picture of another choice than the switch shows
  const now = made && made.cost === withCost && made.attempt === attempt ? made : null;
  const ready = now && "file" in now ? now : null;
  const canShare = !!ready && !!navigator.canShare?.({ files: [ready.file] });
  // The file is there already: a phone refuses a share that doesn't follow the tap at once
  const share = async (file: File) => {
    if (sharing.current) return;
    sharing.current = true;
    setNotShared(false);
    try {
      await navigator.share({ files: [file] });
    } catch (error) {
      // Closing the sheet is not a failure
      if ((error as Error).name !== "AbortError") setNotShared(true);
    } finally {
      sharing.current = false;
    }
  };

  return (
    <section ref={panel} tabIndex={-1} aria-labelledby={`${id}-title`} className="mt-4 rounded-xl border border-border bg-bg-card p-[min(1rem,4vw)] outline-hidden">
      <h2 id={`${id}-title`} className="text-lg font-bold">
        {t("recap.picture.title")}
      </h2>
      {cost?.per_day && (
        <label className="flex min-h-11 cursor-pointer items-center gap-3 py-1">
          <input type="checkbox" className="size-5 shrink-0" checked={addCost} onChange={(event) => setAddCost(event.target.checked)} />
          {t("recap.picture.cost")}
        </label>
      )}
      <div className="flex min-h-11 flex-wrap items-center gap-2 pt-1">
        {ready && canShare && (
          <button type="button" className={`${action} cursor-pointer`} onClick={() => void share(ready.file)}>
            {t("recap.picture.share")}
          </button>
        )}
        {ready && (!canShare || notShared) && (
          <a className={canShare ? second : action} href={ready.url} download={ready.file.name}>
            {t("recap.picture.save")}
          </a>
        )}
      </div>
      <p role="alert" className={notShared ? "pt-2 font-semibold" : "sr-only"}>
        {notShared ? t("recap.picture.shareFailed") : ""}
      </p>
      <output className="sr-only">{ready ? t("recap.picture.ready") : now ? "" : t("recap.picture.making")}</output>
      {ready ? (
        <img src={ready.url} alt={altText(label, season, soFar, withCost ? cost : undefined)} width={1080} height={1920} className={`${frame} aspect-[9/16] h-auto`} />
      ) : now && "error" in now ? (
        <div className="pt-2">
          <p role="alert" className="pb-2">
            {now.error}
          </p>
          <button type="button" className={second} onClick={() => setAttempt(attempt + 1)}>
            {t("app.retry")}
          </button>
        </div>
      ) : (
        <div aria-hidden="true" className={`${frame} flex aspect-[9/16] items-center justify-center text-text-muted`}>
          {t("recap.picture.making")}
        </div>
      )}
    </section>
  );
}
