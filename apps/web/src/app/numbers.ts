/** Whole number in the range the server accepts. An empty optional field is fine. */
export function isWhole(value: string | number, min: number, max: number, optional = false): boolean {
  if (value === "") return optional;
  const n = Number(value);
  return Number.isInteger(n) && n >= min && n <= max;
}
