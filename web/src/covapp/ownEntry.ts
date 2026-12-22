/** `record[key]` when `key` is the record's own key, else `undefined`: tier, product
 * and label names are unrestricted, so a name like `toString` must not find an
 * `Object.prototype` member. The ONE own-key read of a value in a JSON map keyed
 * by such a name; a bare presence test (`Object.hasOwn`, as `lineAssertedIn` asks
 * of `asserted`) reads no value. */
export function ownEntry<T>(record: Record<string, T> | undefined, key: string): T | undefined {
  return record !== undefined && Object.hasOwn(record, key) ? record[key] : undefined;
}
