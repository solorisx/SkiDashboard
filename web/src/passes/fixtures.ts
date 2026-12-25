import type { Money, PassDetail, SeasonPass, TicketDay, TicketDays } from "../api/passes";

export const chf = (amount: string): Money => ({ amount, currency: "CHF" });

type Change = Partial<Omit<SeasonPass, "verdict">> & { verdict?: Partial<SeasonPass["verdict"]> };

/** A pass of the season 2025/26, paid off on its 15th day; the names are invented. */
export function seasonPass({ verdict, ...change }: Change = {}): SeasonPass {
  return {
    id: 1,
    name: "Fictive Alps",
    area_id: 1,
    network_id: null,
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
      from_lowest: false,
      more_days: null,
      unpriced_days: 0,
      break_even_ticket: null,
      ...verdict,
    },
  };
}

export const area = (id: number, name: string, price: Money | null = chf("67.00"), own = false, price_high: Money | null = null) =>
  ({ id, name, price, price_high, own });

export function ticketDay(change: Partial<TicketDay> = {}): TicketDay {
  return {
    date: "2026-02-14",
    season: "2025-2026",
    areas: [area(1, "Fictive Alps")],
    day_ids: [11],
    ticket: chf("67.00"),
    other_ticket: null,
    ticket_high: null,
    other_ticket_high: null,
    source: "listed",
    ...change,
  };
}

export const ticketDays = (change: Partial<TicketDays> = {}): TicketDays => ({
  days: [],
  totals: [],
  unpriced_days: 0,
  days_without_area: 0,
  ...change,
});

export function passDay(change: Partial<PassDetail["days"][number]> = {}): PassDetail["days"][number] {
  return { ...ticketDay(change), pays_off: false, ...change };
}

export function passDetail({ days, other_days, ...change }: Change & Partial<Pick<PassDetail, "days" | "other_days">> = {}): PassDetail {
  return { ...seasonPass(change), days: days ?? [passDay()], other_days: other_days ?? [] };
}
