import { errorMessage, post } from "../../api/client";
import type { EventCreate, EventT, FinanceRequest, FoodSession } from "../../api/types";
import { zonedToIso } from "../../app/time";
import type { MessageKey } from "../../i18n";
import { parseAmount } from "../finance/amount";
import { periodOf, type Draft, type StepId } from "./draft";

export type SaveMode = "draft" | "submit" | "publish";
export interface StepResult { step: MessageKey; ok: boolean; status?: string; detail?: string }
export interface Created { id: string; series: boolean }

interface SaveContext {
  mode: SaveMode;
  steps: StepId[];
  requiresApproval: boolean;
  tz: string;
  currency: string;
  /** Stays the same for one builder session, so that a retry does not create a second event. */
  idemKey: string;
  t: (key: MessageKey, params?: Record<string, string | number>) => string;
  /** Called as soon as the event exists: later steps may fail, and the person must still reach it. */
  onCreated: (created: Created) => void;
}

/** A new body gets a new key, so a corrected retry is not rejected as a reused key. */
function hash(value: unknown): string {
  let h = 0;
  for (const c of JSON.stringify(value)) h = (Math.imul(h, 31) + c.charCodeAt(0)) | 0;
  return (h >>> 0).toString(36);
}

const capacityOf = (d: Draft) => (d.capacity ? Number(d.capacity) : null);
const invitees = (d: Draft) => ({ department_ids: d.inviteDepartments, user_ids: d.inviteUsers });
const hasInvitees = (d: Draft) => d.inviteDepartments.length > 0 || d.inviteUsers.length > 0;

const commonFields = (draft: Draft, requiresApproval: boolean) => ({
  title: draft.title.trim(), description: draft.description || null,
  visibility: draft.visibility, department_id: draft.visibility === "DEPARTMENT" ? draft.departmentId || null : null,
  location_mode: draft.locationMode, location_text: draft.locationMode === "ONLINE" ? null : draft.locationText || null,
  online_url: draft.locationMode === "ONSITE" ? null : draft.onlineUrl || null,
  capacity: capacityOf(draft), template_id: draft.templateId, capabilities: draft.caps,
  category: draft.templateId ? null : draft.category,
  ...(requiresApproval ? { requires_approval: true } : {}),
});

/** Runs the steps after the event exists: one that fails is reported and does not stop the others. */
function recorder() {
  const out: StepResult[] = [];
  const attempt = async (name: MessageKey, fn: () => Promise<{ status?: string; detail?: string }>) => {
    try {
      out.push({ step: name, ok: true, ...(await fn()) });
    } catch (e) {
      out.push({ step: name, ok: false, detail: errorMessage(e) });
    }
  };
  return { out, attempt };
}

/** Creates the event or series with everything prepared in the builder, in the order the server needs. */
export const saveDraft = (draft: Draft, ctx: SaveContext) => (draft.repeat ? saveSeries(draft, draft.repeat, ctx) : saveEvent(draft, ctx));

async function saveSeries(draft: Draft, r: NonNullable<Draft["repeat"]>, { mode, requiresApproval, tz, t, onCreated }: SaveContext) {
  const { out, attempt } = recorder();
  const series = await post<{ id: string; status: string }>("event-series", {
    ...commonFields(draft, requiresApproval), start_local: `${draft.start}:00`, timezone: tz, duration_minutes: draft.durationMinutes,
    recurrence: {
      freq: r.freq, interval: Number(r.interval), count: Number(r.count),
      by_weekday: r.freq === "WEEKLY" ? r.weekdays : [],
    },
  });
  onCreated({ id: series.id, series: true });
  out.push({ step: "builder.stepSeries", ok: true, status: series.status });
  if (hasInvitees(draft)) {
    await attempt("builder.stepInvites", async () => {
      const res = await post<{ invited: number }>(`event-series/${series.id}/invitations`, invitees(draft));
      return { detail: t("builder.invitedCount", { count: res.invited }) };
    });
  }
  if (mode !== "draft") {
    await attempt(mode === "submit" ? "builder.stepSubmit" : "builder.stepPublish", async () => {
      await post(`event-series/${series.id}/${mode}`, {});
      return { status: mode === "submit" ? "PENDING_APPROVAL" : "SCHEDULED" };
    });
  }
  return out;
}

async function saveEvent(draft: Draft, { mode, steps, requiresApproval, tz, currency, idemKey, t, onCreated }: SaveContext) {
  const { out, attempt } = recorder();
  const { startIso, endIso } = periodOf(draft, tz);
  const capacity = capacityOf(draft);
  const body: EventCreate = { ...commonFields(draft, requiresApproval), starts_at: startIso!, ends_at: endIso, timezone: tz };
  const ev = await post<EventT>("events", body, { headers: { "Idempotency-Key": `builder-${idemKey}-${hash(body)}` } });
  onCreated({ id: ev.id, series: false });
  out.push({ step: "builder.stepEvent", ok: true, status: ev.status });
  if (draft.roomId && steps.includes("room")) {
    await attempt("builder.stepRoom", async () => ({
      status: (await post<{ status: string }>("bookings", {
        resource_id: draft.roomId, starts_at: startIso, ends_at: endIso, event_id: ev.id,
        purpose: draft.title, attendee_count: capacity, timezone: tz,
      }, { headers: { "Idempotency-Key": `builder-${idemKey}-booking` } })).status,
    }));
  }
  if (draft.food && steps.includes("food")) {
    const f = draft.food;
    await attempt("builder.stepFood", async () => ({
      status: (await post<FoodSession>("food/sessions", {
        title: `${t("builder.food")}: ${draft.title}`.slice(0, 200), vendor_ids: f.vendorIds,
        vendor_policy: f.vendorIds.length === 1 ? "SINGLE" : "MULTIPLE", funding: f.funding,
        company_allowance_minor: f.funding === "MIXED" ? parseAmount(f.allowance, currency) : null,
        deadline_at: zonedToIso(f.deadline, tz), delivery_at: startIso, event_id: ev.id,
        audience: draft.visibility === "DEPARTMENT" ? "DEPARTMENT" : "ORGANIZATION",
        department_id: draft.visibility === "DEPARTMENT" ? draft.departmentId : null,
      }, { headers: { "Idempotency-Key": `builder-${idemKey}-food` } })).status,
    }));
  }
  if (draft.budget && steps.includes("budget")) {
    const b = draft.budget;
    await attempt("builder.stepExpense", async () => {
      const r = await post<FinanceRequest>("finance/requests", {
        title: `${draft.title}`.slice(0, 200), category_id: b.categoryId, event_id: ev.id,
        estimated_amount_minor: parseAmount(b.amount, currency), expected_on: draft.start.slice(0, 10),
      }, { headers: { "Idempotency-Key": `builder-${idemKey}-expense` } });
      if (mode !== "draft") return { status: (await post<FinanceRequest>(`finance/requests/${r.id}/submit`)).status };
      return { status: r.status };
    });
  }
  if (hasInvitees(draft)) {
    await attempt("builder.stepInvites", async () => {
      const r = await post<{ invited: number }>(`events/${ev.id}/invitations`, invitees(draft));
      return { detail: t("builder.invitedCount", { count: r.invited }) };
    });
  }
  if (mode !== "draft") {
    await attempt(mode === "submit" ? "builder.stepSubmit" : "builder.stepPublish",
      async () => ({ status: (await post<EventT>(`events/${ev.id}/${mode}`, {})).status }));
  }
  return out;
}
