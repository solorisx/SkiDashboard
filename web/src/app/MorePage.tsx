import { useQuery } from "@tanstack/react-query";
import { type MouseEvent, type ReactNode, useEffect, useState } from "react";
import { Link } from "react-router";

import { navigation } from "../api/client";
import { meQuery } from "../api/me";
import { deviceZone, formatDateTime } from "../format";
import { InstallEntry } from "../install/prompt";
import { t } from "../messages";
import { signedOut } from "../offline/wipe";
import { Lead } from "./look";
import { Mark } from "./Mark";
import { PLACES, Sign } from "./Nav";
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
  // Two sliders
  ["/settings", t("more.settings"), "M4 7h8M18 7h2M4 17h2M12 17h8M12 7a3 3 0 1 0 6 0a3 3 0 1 0-6 0M6 17a3 3 0 1 0 6 0a3 3 0 1 0-6 0"],
  // A speech bubble
  ["/feedback", t("feedback.title"), "M4 4h16v12H10l-5 4v-4H4Z"],
] as const;

const row =
  "flex min-h-14 items-center gap-3 px-4 font-semibold focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link";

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
        <Sign>
          <path d="M10 4H4v16h6M9 12h12M17 8l4 4-4 4" />
        </Sign>
        {t("more.signOut")}
      </a>
    )
  );
}

export function MorePage() {
  // Written into the page by the server, so it is the loaded version's, also from the worker's copy
  const commit = document.querySelector<HTMLMetaElement>('meta[name="app-commit"]')?.content;
  const width = lastWidth();
  // Asked for by the app itself
  const staff = useQuery({ ...meQuery, enabled: false }).data?.flags.staff;
  return (
    <Page>
      <Lead>
        <Heading title={t("nav.more")} className="text-2xl font-bold max-sm:py-1.5 sm:pb-3">
          {t("nav.more")}
        </Heading>
      </Lead>
      <ul className="@container rounded-xl border border-border bg-bg-card">
        {/* From 992 px these are in the rail */}
        {PLACES.filter((place) => place.of).map(({ to, label, stroke, icon }) => (
          <li key={to} className="border-b border-border min-[992px]:hidden">
            <Link className={row} to={to}>
              <Sign stroke={stroke}>{icon}</Sign>
              {label}
            </Link>
          </li>
        ))}
        <li>
          <Link className={row} to="/import">
            <Sign>
              <path d="M12 3v12M7 10l5 5 5-5M4 17v4h16v-4" />
            </Sign>
            {t("more.import")}
          </Link>
        </li>
      </ul>
      <ul className="@container mt-6 rounded-xl border border-border bg-bg-card">
        {HERE.map(([to, label, d]) => (
          <li key={to} className="border-b border-border">
            <Link className={row} to={to}>
              <Sign>
                <path d={d} />
              </Sign>
              {label}
            </Link>
          </li>
        ))}
        <InstallEntry />
        {staff && (
          <li className="border-b border-border">
            {/* A page of the site */}
            <a className={row} href="/admin/">
              <Sign>
                <path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6Z" />
              </Sign>
              {t("more.admin")}
            </a>
          </li>
        )}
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
