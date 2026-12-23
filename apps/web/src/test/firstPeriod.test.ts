import { describe, expect, it } from "vitest";
import { firstPeriod } from "../pages/resources/FindAndBook";

describe("the period a booking form starts with", () => {
  it.each([
    ["2026-12-21T05:00:00Z", "2026-12-21", "10:00", "11:00"],
    ["2026-12-21T12:30:00Z", "2026-12-21", "15:00", "16:00"],
    ["2026-12-21T17:05:00Z", "2026-12-22", "10:00", "11:00"],
    ["2026-12-31T21:59:00Z", "2027-01-01", "10:00", "11:00"],
  ])("at %s in Kyiv is never in the past", (now, date, from, to) => {
    expect(firstPeriod("Europe/Kyiv", new Date(now))).toEqual({ date, from, to });
  });
});
