import { t } from "../messages";

const CHOICES = [
  { thisSeason: false, label: t("areas.allTime") },
  { thisSeason: true, label: t("areas.thisSeason") },
];

/** All time or the current season: two buttons, the chosen one filled. */
export function SeasonSwitch({ thisSeason, onChange }: { thisSeason: boolean; onChange: (thisSeason: boolean) => void }) {
  return (
    // A fieldset would need a legend that says what the two buttons already say
    <div className="flex rounded-xl border border-border bg-bg-card p-1">
      {CHOICES.map((choice) => (
        <button
          key={choice.label}
          type="button"
          aria-pressed={choice.thisSeason === thisSeason}
          onClick={() => onChange(choice.thisSeason)}
          className="min-h-11 flex-1 rounded-lg px-3 text-sm font-semibold whitespace-nowrap text-text-secondary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link aria-pressed:bg-btn-primary-bg aria-pressed:text-on-primary"
        >
          {choice.label}
        </button>
      ))}
    </div>
  );
}
