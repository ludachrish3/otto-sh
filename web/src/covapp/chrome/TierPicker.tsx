// The app-bar tier picker (tier-pin spec, "The UI"): beside the ticket
// search, listing the report's `tier_order` with each tier's label and
// colour dot. Choosing an unselected tier adds it to the pin, choosing a
// selected (✓) one removes it; the pin's value, its URL, storage and toasts
// are `focus.tsx`'s to decide. No keyboard shortcut (spec, non-goals).
import { LayersThree01 } from "@untitledui/icons";

import { Button } from "@/components/base/buttons/button";
import { Dropdown } from "@/components/base/dropdown/dropdown";

import { tierLabel } from "../tiers";
import type { IndexPayload } from "../types";
import { FocusMenuItem } from "./FocusMenuItem";

export function TierPicker({
  index,
  tiers,
  onAdd,
  onRemove,
}: {
  index: IndexPayload;
  /** The pinned tier names; empty for no pin. */
  tiers: readonly string[];
  onAdd: (name: string) => void;
  onRemove: (name: string) => void;
}) {
  return (
    <Dropdown.Root>
      <Button size="sm" color="secondary" iconLeading={LayersThree01} data-testid="tier-picker">
        Tiers
      </Button>
      <Dropdown.Popover className="w-56">
        <Dropdown.Menu aria-label="Tiers">
          {index.tier_order.map((name) => {
            const selected = tiers.includes(name);
            return (
              <FocusMenuItem
                key={name}
                active={selected}
                dotColor={index.tier_colors[name]}
                label={tierLabel(index, name)}
                testId={`tier-picker-option-${name}`}
                onAction={() => (selected ? onRemove(name) : onAdd(name))}
              />
            );
          })}
        </Dropdown.Menu>
      </Dropdown.Popover>
    </Dropdown.Root>
  );
}
