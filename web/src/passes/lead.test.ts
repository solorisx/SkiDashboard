import { expect, test } from "vitest";

import { chf, seasonPass, ticketDay, ticketDays } from "./fixtures";
import { inOrder, passLead } from "./lead";

const NOW = "2026-03-20";
const lead = (...args: Parameters<typeof passLead>) => passLead(...args)?.text.replace(/\u00a0/g, " ") ?? null;
const paid = (name: string, saving = chf("226.00"), verdict = {}) => seasonPass({ name, verdict: { saving, ...verdict } });
const open = (name: string, more_days: number | null) => seasonPass({ name, verdict: { state: "open", more_days } });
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

test("several paid off: the sum in whole cents, a lower bound where a price is missing", () => {
  expect(lead([paid("A"), paid("B", chf("60.00"))], NOW, undefined)).toBe("Your passes have paid off and saved you CHF 286");
  expect(lead([paid("A", chf("0.10")), paid("B", chf("0.20"))], NOW, undefined)).toBe("Your passes have paid off and saved you CHF 0.30");
  expect(lead([paid("A"), paid("B", chf("60.00"), { unpriced_days: 1 })], NOW, undefined)).toBe("Your passes have paid off and saved you at least CHF 286");
});

test.each([
  ["two currencies", paid("B", { amount: "60.00", currency: "EUR" }), paid("A")],
  ["nothing saved", paid("B", chf("0.00")), paid("A", chf("0.00"))],
])("several paid off, %s: no sum", (_, a, b) => {
  expect(lead([a, b], NOW, undefined)).toBe("Your passes have all paid off");
});

test("an open pass: the only one is on its way, of several the next is named, an unknown number of days last", () => {
  expect(lead([open("Muster Card", 3)], NOW, undefined)).toBe("Muster Card is on its way to paying off");
  expect(lead([open("A", null), open("Sampletal season pass", 3), open("C", 5), paid("D")], NOW, undefined)).toBe("Sampletal season pass is the next to pay off");
});

test("prices missing", () => {
  expect(lead([unpriced], NOW, undefined)).toBe("Ticket prices are missing to say if your pass pays off");
  expect(lead([unpriced, paid("B")], NOW, undefined)).toBe("Ticket prices are missing to say if your passes pay off");
});

test("cards: in use first, open by days to go, then unpriced and paid off; the others as they came", () => {
  const passes = [unused("e"), paid("d"), open("b", 7), unused("f"), { ...unpriced, name: "c" }, open("a", 2)];
  expect(inOrder(passes).map((pass) => pass.name)).toEqual(["a", "b", "c", "d", "e", "f"]);
});
