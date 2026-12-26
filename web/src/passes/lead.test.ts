import { expect, test } from "vitest";

import { chf, seasonPass, ticketDay, ticketDays } from "./fixtures";
import { inOrder, passLead } from "./lead";

const NOW = "2026-03-20";
const lead = (...args: Parameters<typeof passLead>) => passLead(...args)?.text.replace(/\u00a0/g, " ") ?? null;
const paid = (name: string, saving = chf("226.00"), verdict = {}) => seasonPass({ name, verdict: { saving, ...verdict } });
const open = (name: string, more_days: number | null) => seasonPass({ name, verdict: { state: "open", more_days } });
const late = (name: string, more_days: number, change = {}) => seasonPass({ name, verdict: { state: "open", more_days, ...change } });
const unused = (name: string) => seasonPass({ name, verdict: { state: "no_days", days: 0 } });
const unpriced = seasonPass({ verdict: { state: "unpriced" } });
const tickets = ticketDays({ days: [ticketDay()], totals: [chf("208.00"), { amount: "60.00", currency: "EUR" }] });

test("no current pass: what the day tickets cost, never added up across currencies", () => {
  expect(lead([], NOW, tickets)).toBe("Day tickets have cost you CHF 208 and EUR 60 this season");
  expect(passLead([], NOW, tickets)?.withoutPass).toBe(true);
  // A pass that has ended is none
  expect(lead([seasonPass({ valid_until: "2026-01-01" })], NOW, tickets)).toContain("Day tickets have cost you");
  expect(lead([], NOW, { ...tickets, unpriced_days: 1 })).toBe("Day tickets have cost you at least CHF 208 and EUR 60 this season");
});

test.each([[undefined], [ticketDays()], [ticketDays({ days: [ticketDay()], unpriced_days: 1 })]])("no pass and no known price: no sentence, %#", (found) => {
  expect(passLead([], NOW, found)).toBeNull();
});

test("no pass in use waits for its first ski day", () => {
  expect(lead([unused("A")], NOW, tickets)).toBe("Your pass is waiting for its first ski day");
  expect(lead([unused("A"), seasonPass({ verdict: { state: "not_started", days: 0 } })], NOW, undefined)).toBe("Your passes are waiting for their first ski day");
});

test("all in use paid off: one by its name", () => {
  expect(lead([paid("Muster Card"), unused("B")], NOW, undefined)).toBe("Muster Card has paid off");
});

test("several paid off and another pass without a ski day: said of the used ones only", () => {
  const both = [paid("A"), paid("B"), unused("C")];
  expect(lead(both, NOW, undefined)).toBe("The passes you have used have paid off and saved you CHF 452");
  expect(lead([paid("A", chf("0.00")), paid("B", chf("0.00")), unused("C")], NOW, undefined)).toBe("The passes you have used have paid off");
});

test("several paid off: the sum in whole cents, a lower bound where a price is missing", () => {
  expect(lead([paid("A"), paid("B", chf("60.00"))], NOW, undefined)).toBe("Your passes have paid off and saved you CHF 286");
  expect(lead([paid("A", chf("0.10")), paid("B", chf("0.20"))], NOW, undefined)).toBe("Your passes have paid off and saved you CHF 0.30");
  expect(lead([paid("A"), paid("B", chf("60.00"), { unpriced_days: 1 })], NOW, undefined)).toBe("Your passes have paid off and saved you at least CHF 286");
  // A price range counts at its lowest
  expect(lead([paid("A"), paid("B", chf("60.00"), { from_lowest: true })], NOW, undefined)).toBe("Your passes have paid off and saved you at least CHF 286");
  // 0.29 is a hair under 29 cents as a float
  expect(lead([paid("A", chf("0.29")), paid("B", chf("0.10"))], NOW, undefined)).toBe("Your passes have paid off and saved you CHF 0.39");
});

test.each([
  ["two currencies", paid("B", { amount: "60.00", currency: "EUR" }), paid("A")],
  ["nothing saved", paid("B", chf("0.00")), paid("A", chf("0.00"))],
  ["only one saved something, which its card says", paid("B", chf("0.00")), paid("A")],
])("several paid off, %s: no sum", (_, a, b) => {
  expect(lead([a, b], NOW, undefined)).toBe("Your passes have all paid off");
});

test("an open pass: the only one is on its way, of several the next is named, an unknown number of days last", () => {
  expect(lead([open("Muster Card", 3)], NOW, undefined)).toBe("Muster Card is on its way to paying off");
  expect(lead([open("A", null), open("Sampletal season pass", 3), open("C", 5), paid("D")], NOW, undefined)).toBe("Sampletal season pass is the next to pay off");
});

test("an open pass with too few days left says what it needs, and is not the next", () => {
  // 28, 29 and 30 April are left
  expect(lead([late("Muster Card", 3)], "2026-04-28", undefined)).toBe("Muster Card is on its way to paying off");
  expect(lead([late("Muster Card", 4)], "2026-04-28", undefined)).toBe("Muster Card needs about 4 more days to pay off");
  expect(lead([late("B", 20), late("Muster Card", 12), paid("D")], "2026-04-28", undefined)).toBe("Muster Card needs about 12 more days to pay off");
  expect(lead([late("Muster Card", 12, { from_lowest: true })], "2026-04-28", undefined)).toBe("Muster Card needs at most about 12 more days to pay off");
  // One that can still make it is named, though another needs fewer days
  const longer = seasonPass({ name: "Year Card", valid_until: "2026-10-31", verdict: { state: "open", more_days: 9 } });
  expect(lead([late("Muster Card", 5), longer], "2026-04-28", undefined)).toBe("Year Card is the next to pay off");
});

test("one paid off while another lacks prices: what is known", () => {
  const without = { ...unpriced, name: "C" };
  expect(lead([without, paid("Muster Card")], NOW, undefined)).toBe("Muster Card has paid off");
  expect(lead([without, paid("A"), paid("B")], NOW, undefined)).toBe("2 of your 3 passes have paid off");
  expect(lead([without, paid("A"), paid("B"), unused("D")], NOW, undefined)).toBe("2 of your 4 passes have paid off");
});

test("with an earlier pass on the page, the sentences that count passes mean the current ones", () => {
  const old = seasonPass({ name: "Old", valid_until: "2026-01-01", verdict: { state: "not_paid_off" } });
  const some = { ...unpriced, name: "C" };
  expect(lead([paid("A"), paid("B"), old], NOW, undefined)).toBe("Your current passes have paid off and saved you CHF 452");
  expect(lead([paid("A"), paid("B", chf("0.00")), old], NOW, undefined)).toBe("Your current passes have all paid off");
  expect(lead([paid("A"), paid("B"), unused("C"), old], NOW, undefined)).toBe("The current passes you have used have paid off and saved you CHF 452");
  expect(lead([paid("A"), paid("B", chf("0.00")), unused("C"), old], NOW, undefined)).toBe("The current passes you have used have paid off");
  expect(lead([paid("A"), paid("B"), some, old], NOW, undefined)).toBe("2 of your 3 current passes have paid off");
});

test("a pass with unknown days to go is never the next", () => {
  expect(lead([open("A", null), paid("B")], NOW, undefined)).toBe("B has paid off");
  expect(lead([open("A", null), open("C", null)], NOW, undefined)).toBeNull();
  // Another that is too late is told instead
  expect(lead([open("A", null), seasonPass({ name: "Muster Card", verdict: { state: "open", more_days: 60 } })], NOW, undefined)).toBe("Muster Card needs about 60 more days to pay off");
});

test("prices missing", () => {
  expect(lead([unpriced], NOW, undefined)).toBe("Ticket prices are missing to say if your pass pays off");
  expect(lead([unpriced, unpriced], NOW, undefined)).toBe("Ticket prices are missing to say if your passes pay off");
});

test("cards: in use first, open by days to go, then unpriced and paid off; the others as they came", () => {
  const passes = [unused("e"), paid("d"), open("b", 7), unused("f"), { ...unpriced, name: "c" }, open("a", 2)];
  expect(inOrder(passes).map((pass) => pass.name)).toEqual(["a", "b", "c", "d", "e", "f"]);
});
