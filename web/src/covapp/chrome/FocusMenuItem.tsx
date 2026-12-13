// One actionable row of an app-bar menu: the ⋮ menu's "Focus context" and
// "Pin product" sections and its hide-asserted toggle, and the tier picker's
// options. One anatomy (dot, label, ✓ when active), so every pin control
// reads alike.
import { Check } from "@untitledui/icons";

import { Dropdown } from "@/components/base/dropdown/dropdown";
import { cx } from "@/utils/cx";

/** A row with no `dotColor` gets the neutral `bg-fg-quaternary` dot (per
 * `contexts-page.html`'s `buildMenuFocus`: even "All contexts" has one). A
 * real `onAction` (Dropdown.Item's activation handler), not a raw `onClick`.
 * A `disabled` row cannot be chosen and states its `reason` on a second,
 * visible line — part of the row's own content, so a sighted keyboard user
 * and a screen reader get it too, not only a pointer hovering a title — so a
 * control the tier selection empties is never silently dead. */
export function FocusMenuItem({
  active,
  dotColor,
  label,
  testId,
  onAction,
  disabled = false,
  reason,
}: {
  active: boolean;
  /** `| undefined` explicitly — see TierStatRow.dotColor. A tier with no
   * wire colour renders the neutral `bg-fg-quaternary` dot below, which is
   * this component already treating `undefined` as a value it understands. */
  dotColor?: string | undefined;
  label: string;
  testId: string;
  onAction: () => void;
  disabled?: boolean;
  /** Why the row is disabled; shown only while it is. */
  reason?: string | undefined;
}) {
  return (
    <Dropdown.Item
      id={testId}
      textValue={label}
      onAction={onAction}
      isDisabled={disabled}
      // The base item dims the whole row when disabled; dim only the dot and label
      // below, so the reason line stays at readable contrast.
      className="opacity-100"
      data-testid={testId}
    >
      <span className="flex w-full min-w-0 items-center gap-2">
        <span
          aria-hidden
          className={cx(
            "size-2 shrink-0 rounded-sm",
            !dotColor && "bg-fg-quaternary",
            disabled && "opacity-50",
          )}
          style={dotColor ? { backgroundColor: dotColor } : undefined}
        />
        <span className="flex min-w-0 flex-col">
          <span
            className={cx("truncate text-sm font-medium text-secondary", disabled && "opacity-50")}
          >
            {label}
          </span>
          {disabled && reason && (
            <span data-testid="menu-row-reason" className="text-xs text-tertiary">
              {reason}
            </span>
          )}
        </span>
        {active && <Check aria-hidden className="ml-auto size-4 shrink-0 text-fg-brand-primary" />}
      </span>
    </Dropdown.Item>
  );
}
