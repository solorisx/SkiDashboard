import { link } from "../app/ui";
import { t } from "../messages/import";

// `page`: the maker's own help, where its menus may have changed or our steps were not tried
const SOURCES = [
  {
    name: "help.garmin",
    steps: ["help.garmin.1", "help.garmin.2", "help.garmin.3"],
    page: "https://support.garmin.com/en-US/?faq=W1TvTPW8JZ6LfJSfK512Q8",
  },
  {
    name: "help.apple",
    steps: ["help.apple.1", "help.apple.2", "help.apple.3", "help.apple.4"],
    page: "https://support.apple.com/guide/iphone/share-your-health-data-iph5ede58c3d/ios",
  },
  { name: "help.polar", steps: ["help.polar.1", "help.polar.2", "help.polar.3"], page: undefined },
  { name: "help.suunto", steps: ["help.suunto.1", "help.suunto.2", "help.suunto.3"], page: undefined },
  {
    name: "help.coros",
    steps: ["help.coros.1", "help.coros.2", "help.coros.3"],
    page: "https://support.coros.com/hc/en-us/articles/360043975752-Exporting-Workout-Data-and-Uploading-to-3rd-Party-Apps",
  },
  { name: "help.strava", steps: ["help.strava.1", "help.strava.2"], page: undefined },
] as const;

/** Where other apps offer Slopelog when they share a file: the installed app on Android. */
const canBeSharedTo = () =>
  /Android/.test(navigator.userAgent) && window.matchMedia?.("(display-mode: standalone)").matches;

/** How to get a GPX or FIT file out of each watch or app, all closed until asked for. */
export function WatchHelp() {
  return (
    <section id="help" className="pt-7">
      <h2 className="font-semibold text-text-secondary">{t("help.title")}</h2>
      <p className="pb-2 text-sm text-text-muted">{t("help.intro")}</p>
      {canBeSharedTo() && <p className="pb-2 text-sm text-text-muted">{t("shared.help")}</p>}
      <div className="rounded-xl border border-border bg-bg-card">
        {SOURCES.map(({ name, steps, page }) => (
          <details key={name} className="group border-b border-border last:border-0">
            <summary className="flex min-h-11 cursor-pointer items-center justify-between gap-3 px-4 py-1 font-semibold focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link [&::-webkit-details-marker]:hidden">
              <span className="min-w-0">{t(name)}</span>
              <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-current stroke-2 text-link group-open:rotate-90" strokeLinecap="round" strokeLinejoin="round">
                <path d="m9 5 7 7-7 7" />
              </svg>
            </summary>
            <ol className="list-decimal space-y-2 pr-5 pb-3 pl-9 text-sm text-text-secondary">
              {steps.map((step) => (
                <li key={step}>{t(step)}</li>
              ))}
            </ol>
            {page && (
              <p className="pb-2 pl-9 text-sm">
                <a className={link} href={page} target="_blank" rel="noreferrer">
                  {t("help.page", { name: t(name) })}
                </a>
              </p>
            )}
          </details>
        ))}
      </div>
    </section>
  );
}
