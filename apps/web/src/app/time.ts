/** Offset in minutes of `tz` at the given UTC instant. */
function offsetAt(utcMs: number, tz: string): number {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: tz, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).formatToParts(new Date(utcMs));
  const get = (t: string) => Number(parts.find((p) => p.type === t)?.value);
  const asUtc = Date.UTC(get("year"), get("month") - 1, get("day"), get("hour"), get("minute"), get("second"));
  return Math.round((asUtc - utcMs) / 60000);
}

/**
 * "2026-12-21T15:00" read as wall time in `tz` → ISO string with Z. An empty or partial
 * value (a cleared date input) gives "" instead of throwing during render.
 */
export function zonedToIso(local: string, tz: string): string {
  const [d, t = "00:00"] = local.split("T");
  const [y, m, day] = d.split("-").map(Number);
  const [hh, mm] = t.split(":").map(Number);
  const guess = Date.UTC(y, m - 1, day, hh, mm);
  if (Number.isNaN(guess)) return "";
  let utc = guess - offsetAt(guess, tz) * 60000;
  utc = guess - offsetAt(utc, tz) * 60000; // second pass settles DST edges
  return new Date(utc).toISOString();
}

/** ISO instant → "YYYY-MM-DDTHH:mm" wall time in `tz` (for datetime-local inputs). */
export function isoToZoned(iso: string, tz: string): string {
  const ms = new Date(iso).getTime();
  if (Number.isNaN(ms)) return "";
  const local = new Date(ms + offsetAt(ms, tz) * 60000);
  return local.toISOString().slice(0, 16);
}

export function addMinutes(iso: string, minutes: number): string {
  const ms = new Date(iso).getTime() + minutes * 60000;
  return Number.isNaN(ms) ? "" : new Date(ms).toISOString();
}

export function todayIn(tz: string): string {
  return isoToZoned(new Date().toISOString(), tz).slice(0, 10);
}
