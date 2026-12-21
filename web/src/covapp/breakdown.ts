// The breakdowns a report recorded, read off `index.breakdown`. Imports only
// types, so both the focus pins (`focus.tsx`) and the scope resolver
// (`contexts.ts`) read it without importing each other.
import type { IndexPayload } from "./types";

const BOTH_RECORDED: IndexPayload["breakdown"] = { contexts: true, products: true };

/** Which breakdowns a report recorded, and so which numerator pins it can
 * honour: the ONE reading of `index.breakdown`. `CTX_PIN`/`PRODUCT_PIN`
 * resolve through it, so a bookmarked or stored pin for a breakdown that is
 * off resolves to no pin, and `FocusProvider` hands the same answer to every
 * picker (`useFocus().breakdown`), so no page offers a pin that would not
 * resolve. No report loaded reads as the payload's default, both on: there
 * is nothing to pin either way. */
export function recordedBreakdown(index: IndexPayload | null): IndexPayload["breakdown"] {
  return index?.breakdown ?? BOTH_RECORDED;
}

/** The products a pin can name: the report's products when it recorded the
 * product breakdown, else none. `PRODUCT_PIN` resolves against it, every
 * product picker lists it (`useFocus().pinnableProducts`), and `resolveScope`
 * builds a product scope only for a product in it. */
export function pinnableProducts(index: IndexPayload | null): string[] {
  return index !== null && recordedBreakdown(index).products ? index.products : [];
}
