import { t } from "../messages/import";

const SOURCES = [
  { name: "help.garmin", steps: ["help.garmin.1", "help.garmin.2", "help.garmin.3"] },
  { name: "help.apple", steps: ["help.apple.1", "help.apple.2", "help.apple.3", "help.apple.4"] },
  { name: "help.polar", steps: ["help.polar.1", "help.polar.2", "help.polar.3"] },
  { name: "help.suunto", steps: ["help.suunto.1", "help.suunto.2", "help.suunto.3"] },
  { name: "help.coros", steps: ["help.coros.1", "help.coros.2", "help.coros.3"] },
  { name: "help.strava", steps: ["help.strava.1", "help.strava.2"] },
] as const;

/** How to get a GPX or FIT file out of each watch or app, all closed until asked for. */
export function WatchHelp() {
  return (
    <section id="help" className="pt-7">
      <h2 className="font-semibold text-text-secondary">{t("help.title")}</h2>
      <p className="pb-2 text-sm text-text-muted">{t("help.intro")}</p>
      <div className="rounded-xl border border-border bg-bg-card">
        {SOURCES.map(({ name, steps }) => (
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
          </details>
        ))}
      </div>
    </section>
  );
}
