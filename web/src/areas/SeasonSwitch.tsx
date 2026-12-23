import { t } from "../messages";

const CHOICES = [
  { thisSeason: false, label: t("areas.allTime") },
  { thisSeason: true, label: t("areas.thisSeason") },
];

/** All time or the current season: two buttons, the chosen one filled. */
export function SeasonSwitch({ thisSeason, onChange }: { thisSeason: boolean; onChange: (thisSeason: boolean) => void }) {
  return (
    // A fieldset would need a legend that says what the two buttons already say.
    // A ring takes no room: the switch is as high as its buttons, and as the select beside it.
    // With large text the two don't fit side by side on a small phone: they wrap
    <div className="flex flex-wrap rounded-lg bg-bg-card ring-1 ring-border-strong">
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
