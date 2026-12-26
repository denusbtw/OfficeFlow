/** Adds the value to the list, or takes it out. */
export const toggled = <T>(list: readonly T[], value: T): T[] =>
  (list.includes(value) ? list.filter((x) => x !== value) : [...list, value]);
