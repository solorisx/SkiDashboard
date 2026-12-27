// Made-up pistes for the tests of this page
import type { DayMapData, PisteCheck } from "../api/days";
import type { Limits, Piste, Reason, Run, Way } from "./parts";

export const limits: Limits = {
  metres: 50,
  share: 0.8,
  along: 0.5,
  redrawn_overlap: 0.6,
  beside_overlap: 0.8,
  fitting_metres: 25,
  fitting: 0.5,
  nearer_metres: 10,
  run_descent: 50,
  gap_seconds: 300,
  short_metres: 250,
  short_connection_metres: 100,
  counted_metres: 100,
};

/** A line down from the lift's top to its foot that swings out to the side by `out` degrees; `share` cuts it there. */
export function course(out: number, share = 1, from = 0): number[][] {
  const steps = Array.from({ length: 41 }, (_, i) => i / 40).filter((step) => step <= share && step >= from);
  return steps.map((step) => [8.01 + out * Math.sin(step * Math.PI) + 0.0006 * Math.sin(step * 14), 47.03 - 0.02 * step]);
}

export const run = (reason: Reason | null, change: Partial<Run> = {}): Run => ({
  started_at: "2026-01-10T09:42:00Z",
  share: 1,
  along: null,
  reason,
  beside: null,
  ...change,
});

export const way = (id: number, change: Partial<Way> = {}): Way => ({
  id,
  osm_way: 900_000 + id,
  name: null,
  ref: null,
  metres: 1900,
  coordinates: course(id * 0.002),
  covered: [],
  spans: [],
  runs: [],
  together: 0,
  within_75: 0,
  within_100: 0,
  farthest: 420,
  ...change,
});

export const piste = (name: string | null, ways: Way[], change: Partial<Piste> = {}): Piste => ({
  piste_ids: ways.map(({ id }) => id),
  name,
  ref: null,
  difficulty: "intermediate",
  counted: false,
  reason: "share",
  ways,
  ...change,
});

/** A way ridden from its top down to `share`, on one run. */
export const ridden = (id: number, out: number, share: number, reason: Reason | null, change: Partial<Way> = {}, more: Partial<Run> = {}): Way =>
  way(id, {
    coordinates: course(out),
    covered: share ? [course(out, share)] : [],
    spans: share ? [[0, share]] : [],
    together: share,
    within_75: Math.min(1, share + 0.012),
    within_100: Math.min(1, share + 0.031),
    farthest: share < 1 ? 160 : 44,
    runs: [run(reason, { share, ...more })],
    ...change,
  });

const LATER = "2026-01-10T10:20:00Z";
const PLAIN: Reason[] = ["type", "not_then", "area", "no_run", "crossed", "removed", "short", "unnamed", "would_count"];

/** One piste per reason, ids from 1 in this order: `share`, `beside` (next to the counted 3), counted, `redrawn`, the rest. */
export function eachReason(): PisteCheck {
  const beside = { way: 3, overlap: 0.97, fitting: 0.14, its_fitting: 0.96, metres: 38.2, its_metres: 5.1 };
  const redrawn = { way: 3, overlap: 0.9, fitting: null, its_fitting: null, metres: null, its_metres: null };
  return {
    limits,
    pistes: [
      piste("Chamois Run", [ridden(1, 0.003, 0.715, "share", { name: "Chamois Run", ref: "12" })], { ref: "12" }),
      piste("Lower Meadow", [ridden(2, -0.0085, 1, "beside", { metres: 1600 }, { along: 0.99, beside, started_at: LATER })], { ref: "7", difficulty: "easy", reason: "beside" }),
      piste("Glade", [ridden(3, -0.0065, 1, null, { name: "Glade", ref: "5", metres: 1700 }, { along: 0.992, started_at: LATER })], { ref: "5", difficulty: "easy", counted: true, reason: null }),
      piste("Old Glade", [ridden(4, -0.0062, 0.93, "redrawn", {}, { along: 0.94, beside: redrawn })], { reason: "redrawn" }),
      ...PLAIN.map((reason, i) => {
        const share = { crossed: 0.85, area: 0 }[reason as string] ?? 1;
        const off = reason === "no_run";
        const one = ridden(5 + i, 0.01 + i * 0.0012, off ? 0 : share, reason, off ? { runs: [], farthest: 48 } : {}, reason === "crossed" ? { along: 0.31 } : {});
        if (reason === "area") one.coordinates = [...one.coordinates, one.coordinates[0]!];
        return piste(reason === "unnamed" ? null : `Fictive ${reason}`, [one], { reason, difficulty: ["advanced", "novice", null][i % 3]! });
      }),
    ],
  };
}

/** The outline of an area round a point of the slope. */
const ring = ([lon = 0, lat = 0]: number[]) => [[0, 0], [0.0012, 0.0002], [0.0014, -0.0011], [0.0001, -0.0012], [0, 0]].map(([x = 0, y = 0]) => [lon + x, lat + y]);

/** A small piece of a piste far down the slope. Most were ridden but have no name; a few were missed, and some are areas. */
function piece(i: number): Way {
  const out = ((i * 7) % 23) * 0.001 - 0.011;
  const [from, to] = [(i % 10) / 10, (i % 10) / 10 + 0.1];
  const [coordinates, started_at] = [course(out, to, from), `2026-01-10T${10 + (i % 4)}:${10 + (i % 50)}:00Z`];
  if (i % 9 === 8) return way(100 + i, { metres: 180, coordinates, farthest: 90 });
  // The outline is far longer than any line
  if (i % 5 === 4) return way(100 + i, { metres: 2400, coordinates: ring(coordinates[0]!), runs: [run("area", { share: 0, started_at })] });
  const share = { 3: 0.62, 12: 0.79, 31: 0.41 }[i] ?? 1;
  const reason = share < 1 ? "share" : i === 16 ? "beside" : i % 10 === 0 ? null : i % 7 ? "unnamed" : "short";
  const change = { name: i === 7 ? "Valley Link" : null, metres: reason === "unnamed" ? 38 + (i % 50) : 110 + i, coordinates, covered: [course(out, from + (to - from) * share, from)] };
  const beside = reason === "beside" ? { way: 120, overlap: 0.97, fitting: 0.14, its_fitting: 0.96, metres: 38.2, its_metres: 5.1 } : null;
  return ridden(100 + i, out, share, reason, change, { started_at, beside });
}

/** The usual state of some areas: most ways without a name, and all of one colour are one piste, which counts. */
export function unnamedArea(ways = 59): PisteCheck {
  return { limits, pistes: [piste(null, Array.from({ length: ways }, (_, i) => piece(i)), { counted: true, reason: null, difficulty: "easy" }), ...eachReason().pistes.slice(0, 1)] };
}

/** Many pistes: long names, two of one name, some without. */
export const manyPistes = (count = 150): PisteCheck => ({
  limits,
  pistes: Array.from({ length: count }, (_, i) => {
    const share = 1 - ((i * 0.37) % 1);
    const counted = i % 3 === 0;
    const name = i % 7 === 3 ? null : i % 13 === 0 ? `Panoramaabfahrt Unterer Gletscherweg zur Mittelstation ${i}` : `Fictive Piste ${i < 5 ? 1 : i}`;
    return piste(name, [ridden(i + 1, ((i * 7) % 60) * 0.0006 - 0.018, share, counted ? null : "share", { metres: 300 + i * 11 })], {
      ref: i % 4 === 1 ? String(i) : null,
      difficulty: ["easy", "intermediate", "advanced", "novice", null][i % 5]!,
      counted,
      reason: counted ? null : "share",
    });
  }),
});

/** Up the lift, then one run that leaves the red piste before its end, then one down the blue one. */
export const dayLines = (): DayMapData => {
  const top = [8.01, 47.03];
  const foot = [8.01, 47.01];
  return {
    track: [[foot, top, ...course(0.00275, 0.7), [8.0115, 47.0145], foot, top, ...course(-0.0064), foot]],
    lifts: [],
    pistes: [],
  };
};
