// The sentences of these screens with a made-up German: each is one key, so its words can stand in another order
import { expect, test, vi } from "vitest";

import { chf, seasonPass, ticketDay, ticketDays } from "./fixtures";
import { passLead } from "./lead";
import { figures, totalsText } from "./PassesPage";

vi.mock("../messages/passes", async () => {
  const { translator } = await import("../messages");
  const { app } = await import("../messages/en/app");
  const { passes } = await import("../messages/en/passes");
  const german: Partial<Record<keyof typeof app | keyof typeof passes, string>> = {
    "list.and": "{first} und {second}",
    "passes.days.one": "{count} Tag",
    "passes.days.other": "{count} Tage",
    "passes.perDay": "{amount} pro Tag",
    "passes.saved": "{amount} gespart",
    "passes.saved.atLeast": "mindestens {amount} gespart",
    "lead.tickets": "Tageskarten haben dich diese Saison {amount} gekostet",
    "lead.tickets.atLeast": "Tageskarten haben dich diese Saison mindestens {amount} gekostet",
    "lead.saved": "Deine Abos haben sich gelohnt und dir {amount} gespart",
    "lead.saved.atLeast": "Deine Abos haben sich gelohnt und dir mindestens {amount} gespart",
    "lead.savedCurrent.atLeast": "Deine jetzigen Abos haben dir mindestens {amount} gespart",
    "lead.usedSaved.atLeast": "Deine genutzten Abos haben dir mindestens {amount} gespart",
    "lead.usedSavedCurrent.atLeast": "Deine jetzt genutzten Abos haben dir mindestens {amount} gespart",
  };
  return translator({ ...app, ...passes, ...german }, "de");
});

/** Spaces that don't break read as spaces. */
const clean = (text: string | undefined) => text?.replace(/[\u00a0\u202f]/g, " ");
const NOW = "2026-03-20";
const eur = { amount: "60.00", currency: "EUR" };

test("totals of one, two and three currencies, never added up", () => {
  expect(clean(totalsText([chf("268.00")]))).toBe("CHF 268");
  expect(clean(totalsText([chf("268.00"), eur]))).toBe("CHF 268 und EUR 60");
  expect(clean(totalsText([chf("268.00"), eur, { amount: "40.00", currency: "USD" }]))).toBe("CHF 268, EUR 60 und USD 40");
});

test("a lower bound has a sentence of its own", () => {
  const tickets = ticketDays({ days: [ticketDay()], totals: [chf("208.00")] });
  const lead = (...args: Parameters<typeof passLead>) => clean(passLead(...args)?.text);
  expect(lead([], NOW, tickets)).toBe("Tageskarten haben dich diese Saison CHF 208 gekostet");
  expect(lead([], NOW, { ...tickets, unpriced_days: 1 })).toBe("Tageskarten haben dich diese Saison mindestens CHF 208 gekostet");

  const paid = seasonPass({ name: "A" });
  const lowest = seasonPass({ name: "B", verdict: { from_lowest: true } });
  const unused = seasonPass({ name: "C", verdict: { state: "no_days", days: 0 } });
  const old = seasonPass({ valid_until: "2026-01-01", verdict: { state: "not_paid_off" } });
  expect(lead([paid, paid], NOW, undefined)).toBe("Deine Abos haben sich gelohnt und dir CHF 452 gespart");
  expect(lead([paid, lowest], NOW, undefined)).toBe("Deine Abos haben sich gelohnt und dir mindestens CHF 452 gespart");
  expect(lead([paid, lowest, old], NOW, undefined)).toBe("Deine jetzigen Abos haben dir mindestens CHF 452 gespart");
  expect(lead([paid, lowest, unused], NOW, undefined)).toBe("Deine genutzten Abos haben dir mindestens CHF 452 gespart");
  expect(lead([paid, lowest, unused, old], NOW, undefined)).toBe("Deine jetzt genutzten Abos haben dir mindestens CHF 452 gespart");

  expect(clean(figures(paid))).toBe("18 Tage · CHF 54.44 pro Tag · CHF 226 gespart");
  expect(clean(figures(lowest))).toBe("18 Tage · CHF 54.44 pro Tag · mindestens CHF 226 gespart");
});
