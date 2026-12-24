import type { Money, SeasonPass } from "../api/passes";

export const chf = (amount: string): Money => ({ amount, currency: "CHF" });

type Change = Partial<Omit<SeasonPass, "verdict">> & { verdict?: Partial<SeasonPass["verdict"]> };

/** A pass of the season 2025/26, paid off on its 15th day; the names are invented. */
export function seasonPass({ verdict, ...change }: Change = {}): SeasonPass {
  return {
    id: 1,
    name: "Fictive Alps",
    price: chf("980.00"),
    valid_from: "2025-11-01",
    valid_until: "2026-04-30",
    ...change,
    verdict: {
      state: "paid_off",
      days: 18,
      days_on_other_pass: 0,
      cost_per_day: chf("54.44"),
      tickets: chf("1206.00"),
      saving: chf("226.00"),
      paid_off_on: "2026-02-14",
      paid_off_day: 15,
      at_latest: false,
      more_days: null,
      unpriced_days: 0,
      break_even_ticket: null,
      ...verdict,
    },
  };
}
