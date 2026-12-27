import { type MouseEvent, type ReactNode, useEffect, useState } from "react";
import { Link } from "react-router";

import { navigation } from "../api/client";
import { deviceZone, formatDateTime } from "../format";
import { InstallEntry } from "../install/prompt";
import { t } from "../messages";
import { signedOut } from "../offline/wipe";
import { Lead } from "./look";
import { Mark } from "./Mark";
import { Heading, link, Page } from "./ui";
import { lastWidth } from "./width";

// Pages of the site, for everyone
const ABOUT = [
  ["/coverage/", t("more.coverage")],
  ["/coverage/passes/", t("more.passes")],
  ["/privacy/", t("more.privacy")],
  ["/terms/", t("more.terms")],
];
// Screens of this app, above signing out
const HERE = [
  ["/settings", t("more.settings")],
  ["/feedback", t("feedback.title")],
] as const;

const row =
  "flex min-h-14 items-center px-4 font-semibold focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link";

/**
 * With a signal a link to the page that only asks: its answer signs out, and has the device cleared, here and in the
 * other tabs. Without one the question is asked in its place.
 */
function SignOut() {
  const [asked, setAsked] = useState<ReactNode>();
  // Already now: an old page may not get it any more by the time of the tap
  useEffect(() => void signedOut().catch(() => {}), []);
  function ask(event: MouseEvent) {
    // In another tab
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    signedOut().then(
      ({ AskHere }) => setAsked(<AskHere href={href} className={row} />),
      () => navigation.assign(href),
    );
  }
  const href = "/accounts/logout/";
  return (
    asked ?? (
      <a className={row} href={href} onClick={ask}>
        {t("more.signOut")}
      </a>
    )
  );
}

export function MorePage() {
  // Written into the page by the server, so it is the loaded version's, also from the worker's copy
  const commit = document.querySelector<HTMLMetaElement>('meta[name="app-commit"]')?.content;
  const width = lastWidth();
  return (
    <Page>
      <Lead>
        <Heading title={t("nav.more")} className="text-2xl font-bold max-sm:py-1.5 sm:pb-3">
          {t("nav.more")}
        </Heading>
      </Lead>
      <ul className="rounded-xl border border-border bg-bg-card">
        {/* From 992 px these two and the trips are in the rail */}
        <li className="min-[992px]:hidden">
          <Link className={row} to="/areas/badges">
            {t("badges.title")}
          </Link>
        </li>
        <li className="border-t border-border min-[992px]:hidden">
          <Link className={row} to="/areas/most-ridden">
            {t("most.title")}
          </Link>
        </li>
        <li className="border-t border-border min-[992px]:border-t-0">
          <Link className={row} to="/import">
            {t("more.import")}
          </Link>
        </li>
        <li className="border-t border-border min-[992px]:hidden">
          <Link className={row} to="/trips">
            {t("more.trips")}
          </Link>
        </li>
      </ul>
      <ul className="mt-6 rounded-xl border border-border bg-bg-card">
        {HERE.map(([to, label]) => (
          <li key={to} className="border-b border-border">
            <Link className={row} to={to}>
              {label}
            </Link>
          </li>
        ))}
        <InstallEntry />
        <li>
          <SignOut />
        </li>
      </ul>
      <p className="flex flex-wrap justify-center gap-x-6 pt-2">
        {ABOUT.map(([href, label]) => (
          <a key={href} className={`${link} min-w-11 justify-center text-sm`} href={href}>
            {label}
          </a>
        ))}
      </p>
      {commit && <p className="pt-2 text-center text-sm text-text-muted">{t("more.version", { commit })}</p>}
      {width && (
        <p className="text-center text-sm text-text-muted">
          {t(`more.width.${width.step}`, { ...width, time: formatDateTime(width.at, deviceZone()) })}
        </p>
      )}
      {/* From 992 px the mark is in the rail */}
      <div className="flex items-center justify-center gap-2 pt-8 pb-2 max-sm:hidden min-[992px]:hidden">
        <Mark alt="" />
        <span className="text-lg font-bold">{t("app.name")}</span>
      </div>
    </Page>
  );
}
