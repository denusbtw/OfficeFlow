import type { Template } from "../../api/types";
import { isWhole } from "../../app/numbers";
import { addMinutes, isoToZoned, zonedToIso } from "../../app/time";
import { getLocale, translate, type MessageKey } from "../../i18n";
import { parseAmount } from "../finance/amount";
import { type Cap, isWebLink, MAX_DURATION } from "./labels";

export type StepId = "template" | "details" | "when" | "room" | "food" | "budget" | "participants" | "review";
export type Freq = "DAILY" | "WEEKLY" | "MONTHLY";

export interface Draft {
  templateId: string | null;
  category: string;
  title: string;
  description: string;
  visibility: "ORGANIZATION" | "DEPARTMENT" | "INVITE_ONLY";
  departmentId: string;
  locationMode: "ONSITE" | "ONLINE" | "HYBRID";
  locationText: string;
  onlineUrl: string;
  capacity: string;
  caps: Cap[];
  start: string; // wall time in org tz, "YYYY-MM-DDTHH:mm"
  durationMinutes: number;
  roomId: string;
  food: { vendorIds: string[]; funding: "COMPANY" | "EMPLOYEE" | "MIXED"; deadline: string; allowance: string } | null;
  budget: { categoryId: string; amount: string } | null;
  inviteDepartments: string[];
  inviteUsers: string[];
  requiresApproval?: boolean;
  repeat?: { freq: Freq; interval: string; count: string; weekdays: number[] } | null;
}

export function initialDraft(tz: string): Draft {
  const d = new Date(Date.now() + 7 * 86400000);
  d.setUTCMinutes(0, 0, 0);
  return {
    templateId: null, category: "meeting", title: "", description: "", visibility: "ORGANIZATION",
    departmentId: "", locationMode: "ONSITE", locationText: "", onlineUrl: "", capacity: "", caps: ["rsvp"],
    start: isoToZoned(d.toISOString(), tz), durationMinutes: 60, roomId: "", food: null, budget: null,
    inviteDepartments: [], inviteUsers: [], requiresApproval: false, repeat: null,
  };
}

/** Which steps the builder shows: only what the template and enabled modules support. */
export function stepsFor(d: Draft, moduleOn: (m: string) => boolean): StepId[] {
  const steps: StepId[] = ["template", "details", "when"];
  // A series has no per-series room, food or budget on the server.
  if (!d.repeat) {
    if (d.caps.includes("booking") && moduleOn("booking")) steps.push("room");
    if (d.caps.includes("food") && moduleOn("food")) steps.push("food");
    if (d.caps.includes("finance") && moduleOn("finance")) steps.push("budget");
  }
  steps.push("participants", "review");
  return steps;
}

/** The draft after a template was picked; null is the custom event. */
export function withTemplate(draft: Draft, next: Template | null, previous: Template | null): Draft {
  // A title that came from the previous template goes with it; a typed one stays.
  const title = draft.title === previous?.name ? "" : draft.title;
  if (!next) return { ...draft, templateId: null, caps: ["rsvp"], durationMinutes: 60, category: "meeting", visibility: "ORGANIZATION", title };
  return {
    ...draft, templateId: next.id, caps: next.capabilities as Cap[], durationMinutes: next.default_duration_minutes,
    visibility: next.default_visibility as Draft["visibility"], category: next.category, title: title || next.name,
  };
}

/** The period as instants; null while the form holds no valid start or duration. */
export function periodOf(d: Draft, tz: string) {
  const startIso = d.start ? zonedToIso(d.start, tz) || null : null;
  return { startIso, endIso: startIso ? addMinutes(startIso, d.durationMinutes) || null : null };
}

/** A day before the start, or an hour before it when the event is sooner than that. */
export function defaultDeadline(startIso: string): string {
  const dayBefore = addMinutes(startIso, -24 * 60);
  return new Date(dayBefore) > new Date() ? dayBefore : addMinutes(startIso, -60);
}

function detailErrors(d: Draft): MessageKey[] {
  const e: MessageKey[] = [];
  if (!d.title.trim()) e.push("builder.errTitle");
  if (d.visibility === "DEPARTMENT" && !d.departmentId) e.push("builder.errDepartment");
  if (!d.templateId && !/^[a-z0-9_]{2,64}$/.test(d.category)) e.push("builder.errCategory");
  if (d.capacity && !isWhole(d.capacity, 1, 100000)) e.push("builder.errCapacity");
  if (d.locationMode !== "ONSITE" && !isWebLink(d.onlineUrl)) e.push("events.errLink");
  return e;
}

function whenErrors(d: Draft, startIso: string | null): MessageKey[] {
  const e: MessageKey[] = [];
  if (!startIso) e.push("builder.errStart");
  else if (new Date(startIso) <= new Date()) e.push("builder.errFuture");
  if (!isWhole(d.durationMinutes, 5, MAX_DURATION)) e.push("builder.errDuration");
  if (d.repeat && !isWhole(d.repeat.interval, 1, 52)) e.push("builder.errInterval");
  if (d.repeat && !isWhole(d.repeat.count, 1, 500)) e.push("builder.errCount");
  return e;
}

function foodErrors(d: Draft, startIso: string | null, currency: string, tz: string): MessageKey[] {
  if (!d.food) return [];
  const e: MessageKey[] = [];
  const closes = d.food.deadline ? zonedToIso(d.food.deadline, tz) : "";
  if (!d.food.vendorIds.length) e.push("builder.errVendor");
  if (!closes) e.push("builder.errDeadline");
  else if (new Date(closes) <= new Date() || (startIso && closes > startIso)) e.push("builder.errDeadlineRange");
  if (d.food.funding === "MIXED" && parseAmount(d.food.allowance, currency) === null) e.push("builder.errAllowance");
  return e;
}

/** Messages for the current step, in the active language. */
export function validate(d: Draft, step: StepId, startIso: string | null, currency: string, tz = "UTC"): string[] {
  let e: MessageKey[] = [];
  if (step === "details") e = detailErrors(d);
  if (step === "when") e = whenErrors(d, startIso);
  if (step === "food") e = foodErrors(d, startIso, currency, tz);
  if (step === "budget" && d.budget) {
    if (!d.budget.categoryId) e.push("builder.errExpenseCategory");
    if (parseAmount(d.budget.amount, currency) === null) e.push("builder.errAmount");
  }
  return e.map((key) => translate(getLocale(), key));
}
