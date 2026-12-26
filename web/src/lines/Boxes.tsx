const MOST_BOXES = 200; // two areas in the world have more lifts

const FILL = {
  ridden: "bg-ridden",
  new: "bg-new ring-1 ring-text-primary dark:ring-new",
  before: "bg-ridden-before",
  left: "border border-text-faint",
};

/** Few lifts: one row of large boxes. More: full rows of smaller ones. */
function grid(total: number) {
  const [perRow, box] = total <= 15 ? [15, "h-7 rounded-sm"] : total <= 60 ? [20, "h-4 rounded-xs"] : [30, "h-2 rounded-[1px]"];
  return { columns: Math.ceil(total / Math.ceil(total / perRow)), box, gap: total <= 60 ? "gap-1" : "gap-[3px]" };
}

/**
 * One box per line of the area: ridden, new (yellow), ridden but not today (paler), still to ride (empty). The text
 * beside it says the same. ``today``, the lines ridden on the day shown with the new ones, comes only with a day.
 */
export function Boxes({ ridden, total, fresh = 0, today }: { ridden: number; total: number; fresh?: number; today?: number | undefined }) {
  const { columns, box, gap } = grid(total);
  const width = (count: number) => ({ width: `${(count / total) * 100}%` });
  const known = (today ?? ridden) - fresh; // on the day, or without one at all
  const before = ridden - known - fresh;
  const kind = (i: number) => (i < known ? "ridden" : i < known + fresh ? "new" : i < ridden ? "before" : "left");
  return total <= MOST_BOXES ? (
    <div aria-hidden="true" className={`grid ${gap}`} style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
      {Array.from({ length: total }, (_, i) => (
        <span key={i} data-box={kind(i)} className={`${box} ${FILL[kind(i)]}`} />
      ))}
    </div>
  ) : (
    <div aria-hidden="true" className="flex h-7 overflow-hidden rounded-sm border border-text-faint">
      <span className="bg-ridden" style={width(known)} />
      {fresh > 0 && <span className="min-w-1.5 bg-new" style={width(fresh)} />}
      {before > 0 && <span className="bg-ridden-before" style={width(before)} />}
    </div>
  );
}
