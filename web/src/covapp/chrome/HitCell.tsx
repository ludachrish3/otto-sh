// One hit-count cell: the file page's per-tier and total gutter cells and the
// tickets table's per-tier columns are the same visual, so they are the same
// component rather than two copies that drift apart (as their tier-pin
// dimming once did).
import { EXCLUDED_TIER_CLASS, EXCLUDED_TIER_TITLE } from "../stats";

/** A count: a muted "·" for no data (`null`) or zero, a plain tabular-nums
 * number otherwise, ringed when `asserted` (the tier's hits on the line are
 * override-sourced). `excluded`: the tier pin leaves this tier out — its real
 * count stays on screen, dimmed under the same title as its column on the
 * card and the tree (`EXCLUDED_TIER_TITLE`). */
export function HitCell({
  value,
  asserted = false,
  excluded = false,
}: {
  value: number | null;
  asserted?: boolean;
  excluded?: boolean;
}) {
  const cell =
    value === null || value === 0 ? (
      <span aria-hidden className="text-quaternary opacity-45 tabular-nums">
        ·
      </span>
    ) : (
      <HitCount value={value} asserted={asserted} />
    );
  if (!excluded) return cell;
  return (
    <span title={EXCLUDED_TIER_TITLE} className={EXCLUDED_TIER_CLASS}>
      {cell}
    </span>
  );
}

function HitCount({ value, asserted }: { value: number; asserted: boolean }) {
  if (asserted) {
    return (
      <span
        data-testid="hit-asserted"
        title="asserted by a manual-testing override — not proven by a recorded run"
        className="inline-flex items-center justify-center rounded-full border border-dashed
          border-current px-1 text-tertiary tabular-nums opacity-80"
      >
        {value}
      </span>
    );
  }
  return <span className="text-tertiary tabular-nums">{value}</span>;
}
