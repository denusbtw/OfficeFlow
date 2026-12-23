import "./events.css";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { errorMessage, get, post } from "../../api/client";
import type {
  Availability, Category, Department, EventCreate, EventT, FinanceRequest, FoodSession, Member, Page,
  Template, Vendor,
} from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { parseAmount } from "../finance/amount";
import { addMinutes, isoToZoned, zonedToIso } from "../../app/time";
import { enumLabel, getLocale, translate, useI18n, type MessageKey } from "../../i18n";
import { DateTime, Money, TimeRange } from "../../ui/format";
import { Badge, Button, Card, Loading, PageHeader, Query, SelectInput, TextArea, TextInput } from "../../ui/ui";
import { isWhole } from "../../app/numbers";
import { approvalForAll, CAP_LABEL, type Cap, isWebLink, MAX_DURATION, WEEKDAYS, weekdayName } from "./labels";
import { useEventsChanged } from "./refresh";

type StepId = "template" | "details" | "when" | "room" | "food" | "budget" | "participants" | "review";
type Freq = "DAILY" | "WEEKLY" | "MONTHLY";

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

interface StepResult { step: MessageKey; ok: boolean; status?: string; detail?: string }

function initialDraft(tz: string): Draft {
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

/** A new body gets a new key, so a corrected retry is not rejected as a reused key. */
function hash(value: unknown): string {
  let h = 0;
  for (const c of JSON.stringify(value)) h = (Math.imul(h, 31) + c.charCodeAt(0)) | 0;
  return (h >>> 0).toString(36);
}

export function EventBuilder() {
  const { t, locale } = useI18n();
  const s = useSession();
  const { tz, currency } = useOrgFormat();
  const nav = useNavigate();
  const changed = useEventsChanged();
  const [draft, setDraft] = useState<Draft>(() => initialDraft(tz));
  const [step, setStep] = useState<StepId>("template");
  const [results, setResults] = useState<StepResult[] | null>(null);
  const [created, setCreated] = useState<{ id: string; series: boolean } | null>(null);
  const [idemKey] = useState(() => crypto.randomUUID());
  const up = (patch: Partial<Draft>) => setDraft((d) => ({ ...d, ...patch }));

  const templates = useQuery({ queryKey: ["templates"], queryFn: () => get<Template[]>("event-templates") });
  const departments = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });
  const template = templates.data?.find((x) => x.id === draft.templateId) ?? null;
  const steps = stepsFor(draft, s.moduleOn);
  const idx = steps.indexOf(step);

  const startIso = draft.start ? zonedToIso(draft.start, tz) || null : null;
  const endIso = startIso ? addMinutes(startIso, draft.durationMinutes) || null : null;
  const capacity = draft.capacity ? Number(draft.capacity) : null;

  const availability = useQuery({
    queryKey: ["availability", startIso, endIso, capacity],
    queryFn: () => get<Availability[]>("resources/availability", { from: startIso, to: endIso, resource_type: "ROOM", min_capacity: capacity }),
    enabled: step === "room" && !!startIso && !!endIso,
  });
  const vendors = useQuery({ queryKey: ["food", "vendors"], queryFn: () => get<Vendor[]>("food/vendors"), enabled: step === "food" });
  const categories = useQuery({ queryKey: ["finance", "categories"], queryFn: () => get<Category[]>("finance/categories"), enabled: step === "budget" });
  const members = useQuery({ queryKey: ["members", "all"], queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }), enabled: step === "participants" });

  function chooseTemplate(tpl: Template | null) {
    // A title that came from the previous template goes with it; a typed one stays.
    const title = draft.title === template?.name ? "" : draft.title;
    if (!tpl) {
      up({ templateId: null, caps: ["rsvp"], durationMinutes: 60, category: "meeting", visibility: "ORGANIZATION", title });
      return;
    }
    up({
      templateId: tpl.id, caps: tpl.capabilities as Cap[], durationMinutes: tpl.default_duration_minutes,
      visibility: tpl.default_visibility as Draft["visibility"], category: tpl.category,
      title: title || tpl.name,
    });
  }

  const errors = validate(draft, step, startIso, currency, tz);
  const policyApproval = approvalForAll(s.modules);
  const requiresApproval = policyApproval || (template?.requires_approval ?? false) || !!draft.requiresApproval;

  const common = () => ({
    title: draft.title.trim(), description: draft.description || null,
    visibility: draft.visibility, department_id: draft.visibility === "DEPARTMENT" ? draft.departmentId || null : null,
    location_mode: draft.locationMode, location_text: draft.locationMode === "ONLINE" ? null : draft.locationText || null,
    online_url: draft.locationMode === "ONSITE" ? null : draft.onlineUrl || null,
    capacity, template_id: draft.templateId, capabilities: draft.caps,
    category: draft.templateId ? null : draft.category,
    ...(requiresApproval ? { requires_approval: true } : {}),
  });
  const invitees = () => ({ department_ids: draft.inviteDepartments, user_ids: draft.inviteUsers });
  const hasInvitees = draft.inviteDepartments.length > 0 || draft.inviteUsers.length > 0;

  const save = useMutation({
    mutationFn: async (mode: "draft" | "submit" | "publish") => {
      const out: StepResult[] = [];
      const attempt = async (name: MessageKey, fn: () => Promise<{ status?: string; detail?: string }>) => {
        try {
          out.push({ step: name, ok: true, ...(await fn()) });
        } catch (e) {
          out.push({ step: name, ok: false, detail: errorMessage(e) });
        }
      };

      if (draft.repeat) {
        const r = draft.repeat;
        const series = await post<{ id: string; status: string }>("event-series", {
          ...common(), start_local: `${draft.start}:00`, timezone: tz, duration_minutes: draft.durationMinutes,
          recurrence: {
            freq: r.freq, interval: Number(r.interval), count: Number(r.count),
            by_weekday: r.freq === "WEEKLY" ? r.weekdays : [],
          },
        });
        setCreated({ id: series.id, series: true });
        out.push({ step: "builder.stepSeries", ok: true, status: series.status });
        if (hasInvitees) {
          await attempt("builder.stepInvites", async () => {
            const res = await post<{ invited: number }>(`event-series/${series.id}/invitations`, invitees());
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

      const body: EventCreate = { ...common(), starts_at: startIso!, ends_at: endIso, timezone: tz };
      const ev = await post<EventT>("events", body, { headers: { "Idempotency-Key": `builder-${idemKey}-${hash(body)}` } });
      setCreated({ id: ev.id, series: false });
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
      if (hasInvitees) {
        await attempt("builder.stepInvites", async () => {
          const r = await post<{ invited: number }>(`events/${ev.id}/invitations`, invitees());
          return { detail: t("builder.invitedCount", { count: r.invited }) };
        });
      }
      if (mode !== "draft") {
        await attempt(mode === "submit" ? "builder.stepSubmit" : "builder.stepPublish",
          async () => ({ status: (await post<EventT>(`events/${ev.id}/${mode}`, {})).status }));
      }
      return out;
    },
    onSuccess: (out) => {
      setResults(out);
      changed();
    },
    onError: (e) => setResults([{ step: draft.repeat ? "builder.stepSeries" : "builder.stepEvent", ok: false, detail: errorMessage(e) }]),
  });

  if (templates.isPending) return <Loading />;

  if (results) {
    return (
      <>
        <PageHeader title={t("builder.title")} />
        <Card title={t("builder.result")}>
          <ul className="list" aria-live="polite">
            {results.map((r) => (
              <li key={r.step} className="row between"><span>{t(r.step)}</span>
                {!r.ok ? <span className="error-text">{r.detail}</span> : r.status ? <Badge value={r.status} /> : <span>{r.detail}</span>}</li>
            ))}
          </ul>
          {created && results.some((r) => !r.ok) ? <p className="notice warn">{t("builder.partialFailure")}</p> : null}
          <div className="row">
            {created ? (
              <Button variant="primary" onClick={() => nav(created.series ? `/events/series/${created.id}` : `/events/${created.id}`)}>
                {created.series ? t("builder.openSeries") : t("builder.openEvent")}
              </Button>
            ) : <Button onClick={() => setResults(null)}>{t("common.back")}</Button>}
          </div>
        </Card>
      </>
    );
  }

  const toggle = <T,>(xs: T[], x: T) => (xs.includes(x) ? xs.filter((y) => y !== x) : [...xs, x]);

  return (
    <>
      <div className="event-breadcrumb"><Link to="/events">{t("events.title")}</Link><span aria-hidden="true">/</span><span>{t("builder.title")}</span></div>
      <PageHeader title={t("builder.title")} actions={<Link className="btn btn-secondary" to="/events">{t("common.cancel")}</Link>} />
      <ol className="steps event-builder-steps" aria-label={t("builder.steps")}>
        {steps.map((x, i) => (
          <li key={x} aria-current={x === step ? "step" : undefined} className={i < idx ? "done" : ""}><span className="event-step-index">{i < idx ? "✓" : i + 1}</span><span>{t(`builder.${x}`)}</span></li>
        ))}
      </ol>
      <Card className="event-builder-card" title={t(`builder.${step}`)}>
        {step === "template" ? (
          <Query q={templates}>
            {(rows) => (
              <fieldset className="event-choice-list">
                <legend className="sr-only">{t("builder.template")}</legend>
                {rows.filter((x) => !x.archived).map((tpl) => (
                  <label key={tpl.id} className="check">
                    <input type="radio" name="template" checked={draft.templateId === tpl.id} onChange={() => chooseTemplate(tpl)} />
                    <span><strong>{tpl.name}</strong> <span className="muted small">
                      {[
                        tpl.capabilities.map((c) => t(CAP_LABEL[c as Cap])).join(", "),
                        tpl.requires_approval ? t("builder.needsApproval") : "",
                        t("resources.minutes", { count: tpl.default_duration_minutes }),
                      ].filter(Boolean).join(" · ")}
                    </span></span>
                  </label>
                ))}
                <label className="check">
                  <input type="radio" name="template" checked={draft.templateId === null} onChange={() => chooseTemplate(null)} />
                  <span><strong>{t("builder.custom")}</strong> <span className="muted small">{t("builder.customHint")}</span></span>
                </label>
              </fieldset>
            )}
          </Query>
        ) : null}

        {step === "details" ? (
          <>
            <TextInput label={t("events.fieldTitle")} required value={draft.title} maxLength={200} onChange={(e) => up({ title: e.target.value })}
              error={!draft.title.trim() ? t("builder.errTitle") : null} />
            <TextArea label={t("events.fieldDescription")} value={draft.description} onChange={(e) => up({ description: e.target.value })} />
            {!draft.templateId ? (
              <TextInput label={t("events.colCategory")} hint={t("events.catHint")} value={draft.category} pattern="[a-z0-9_]{2,64}"
                onChange={(e) => up({ category: e.target.value })}
                error={/^[a-z0-9_]{2,64}$/.test(draft.category) ? null : t("builder.errCategory")} />
            ) : null}
            <fieldset>
              <legend>{t("builder.capabilities")}</legend>
              {(["rsvp", "booking", "food", "finance"] as Cap[]).map((c) => {
                const locked = !!template?.capabilities.includes(c);
                return (
                  <label key={c} className="check">
                    <input type="checkbox" checked={draft.caps.includes(c)} disabled={locked}
                      onChange={() => up({ caps: toggle(draft.caps, c) })} />
                    {t(CAP_LABEL[c])}{locked ? <span className="muted small"> {t("builder.fromTemplate")}</span> : null}
                  </label>
                );
              })}
            </fieldset>
            <label className="check">
              <input type="checkbox" checked={requiresApproval} disabled={policyApproval || template?.requires_approval}
                onChange={(e) => up({ requiresApproval: e.target.checked })} />
              {t("builder.requiresApproval")}
            </label>
            <div className="row">
              <SelectInput label={t("events.fieldVisibility")} value={draft.visibility} onChange={(e) => up({ visibility: e.target.value as Draft["visibility"] })}>
                <option value="ORGANIZATION">{t("events.visOrganization")}</option>
                <option value="DEPARTMENT">{t("events.visDepartment")}</option>
                <option value="INVITE_ONLY">{t("events.visInvite")}</option>
              </SelectInput>
              {draft.visibility === "DEPARTMENT" ? (
                <SelectInput label={t("events.fieldDepartment")} value={draft.departmentId} onChange={(e) => up({ departmentId: e.target.value })}
                  error={!draft.departmentId ? t("builder.errDepartment") : null}>
                  <option value="">—</option>
                  {(departments.data ?? []).filter((d) => s.canInDepartment("events.update", d.id)).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                </SelectInput>
              ) : null}
              <TextInput label={t("events.fieldCapacity")} type="number" min={1} value={draft.capacity} onChange={(e) => up({ capacity: e.target.value, roomId: "" })} />
            </div>
            <div className="row">
              <SelectInput label={t("events.fieldLocationMode")} value={draft.locationMode} onChange={(e) => up({ locationMode: e.target.value as Draft["locationMode"] })}>
                <option value="ONSITE">{t("events.locOnsite")}</option>
                <option value="ONLINE">{t("events.locOnline")}</option>
                <option value="HYBRID">{t("events.locHybrid")}</option>
              </SelectInput>
              {draft.locationMode !== "ONLINE" ? <TextInput label={t("events.fieldPlace")} value={draft.locationText} onChange={(e) => up({ locationText: e.target.value })} /> : null}
              {draft.locationMode !== "ONSITE" ? <TextInput label={t("events.fieldLink")} type="url" value={draft.onlineUrl} onChange={(e) => up({ onlineUrl: e.target.value })} /> : null}
            </div>
          </>
        ) : null}

        {step === "when" ? (
          <>
            <div className="row">
              <TextInput label={t("events.fieldStarts", { tz })} type="datetime-local" value={draft.start} onChange={(e) => up({ start: e.target.value, roomId: "" })}
                error={startIso && new Date(startIso) <= new Date() ? t("builder.errFuture") : null} />
              <TextInput label={t("builder.duration")} type="number" min={5} step={5} value={draft.durationMinutes}
                onChange={(e) => up({ durationMinutes: Number(e.target.value), roomId: "" })} />
              {endIso ? <p className="muted">{t("builder.ends")} <DateTime iso={endIso} /></p> : null}
            </div>
            <label className="check">
              <input type="checkbox" checked={!!draft.repeat}
                onChange={(e) => up({ repeat: e.target.checked ? { freq: "WEEKLY", interval: "1", count: "4", weekdays: [] } : null })} />
              {t("builder.repeat")}
            </label>
            {draft.repeat ? (
              <>
                <p className="muted small">{t("builder.repeatHint")}</p>
                <div className="row">
                  <SelectInput label={t("builder.freq")} value={draft.repeat.freq}
                    onChange={(e) => up({ repeat: { ...draft.repeat!, freq: e.target.value as Freq, weekdays: [] } })}>
                    <option value="DAILY">{t("builder.daily")}</option>
                    <option value="WEEKLY">{t("builder.weekly")}</option>
                    <option value="MONTHLY">{t("builder.monthly")}</option>
                  </SelectInput>
                  <TextInput label={t("builder.interval")} type="number" min={1} max={52} value={draft.repeat.interval}
                    onChange={(e) => up({ repeat: { ...draft.repeat!, interval: e.target.value } })} />
                  <TextInput label={t("builder.count")} type="number" min={1} max={500} value={draft.repeat.count}
                    onChange={(e) => up({ repeat: { ...draft.repeat!, count: e.target.value } })} />
                </div>
                {draft.repeat.freq === "WEEKLY" ? (
                  <fieldset>
                    <legend>{t("builder.weekdays")}</legend>
                    <div className="row">
                      {WEEKDAYS.map((d) => (
                        <label key={d} className="check">
                          <input type="checkbox" checked={draft.repeat!.weekdays.includes(d)}
                            onChange={() => up({ repeat: { ...draft.repeat!, weekdays: toggle(draft.repeat!.weekdays, d) } })} />
                          {weekdayName(d, locale)}
                        </label>
                      ))}
                    </div>
                  </fieldset>
                ) : null}
              </>
            ) : null}
          </>
        ) : null}

        {step === "room" ? (
          <fieldset>
            <legend>{t("builder.room")} <span className="muted small">({t("common.optional")})</span></legend>
            <Query q={availability}>
              {(rows) => (
                <>
                  {rows.length === 0 ? <p className="muted">{t("builder.noRooms")}</p> : null}
                  {rows.map((a) => (
                    <label key={a.resource.id} className="check">
                      <input type="radio" name="room" disabled={!a.available || a.resource.status !== "ACTIVE"} checked={draft.roomId === a.resource.id}
                        onChange={() => up({ roomId: a.resource.id })} />
                      {a.resource.name}
                      {a.resource.capacity ? <span className="muted small"> {t("builder.seats", { count: a.resource.capacity })}</span> : null}
                      <span className={`badge badge-${a.available ? "ok" : "bad"}`}>{a.available ? t("resources.free") : t("resources.busy")}</span>
                    </label>
                  ))}
                </>
              )}
            </Query>
            <label className="check"><input type="radio" name="room" checked={!draft.roomId} onChange={() => up({ roomId: "" })} /> {t("builder.noRoom")}</label>
          </fieldset>
        ) : null}

        {step === "food" ? (
          <fieldset>
            <legend>{t("builder.food")} <span className="muted small">({t("common.optional")})</span></legend>
            <label className="check"><input type="checkbox" checked={!!draft.food} onChange={(e) => up({
              food: e.target.checked ? { vendorIds: [], funding: "COMPANY", allowance: "", deadline: startIso ? isoToZoned(defaultDeadline(startIso), tz) : "" } : null,
            })} /> {t("builder.prepareFood")}</label>
            {draft.food ? (
              <>
                <Query q={vendors}>
                  {(rows) => (
                    <>
                      {rows.filter((v) => v.status === "ACTIVE").map((v) => (
                        <label key={v.id} className="check">
                          <input type="checkbox" checked={draft.food!.vendorIds.includes(v.id)}
                            onChange={() => up({ food: { ...draft.food!, vendorIds: toggle(draft.food!.vendorIds, v.id) } })} />
                          {v.name} <span className="muted small">{t("builder.deliveryFee")} <Money minor={v.delivery_fee_minor} currency={v.currency} /></span>
                        </label>
                      ))}
                    </>
                  )}
                </Query>
                <div className="row">
                  <SelectInput label={t("builder.funding")} value={draft.food.funding} onChange={(e) => up({ food: { ...draft.food!, funding: e.target.value as "COMPANY" } })}>
                    <option value="COMPANY">{t("builder.fundCompany")}</option>
                    <option value="EMPLOYEE">{t("builder.fundEmployee")}</option>
                    <option value="MIXED">{t("builder.fundMixed")}</option>
                  </SelectInput>
                  {draft.food.funding === "MIXED" ? <TextInput label={t("builder.allowance", { currency })} type="number" min={0} step="any" value={draft.food.allowance} onChange={(e) => up({ food: { ...draft.food!, allowance: e.target.value } })} /> : null}
                  <TextInput label={t("builder.ordersClose", { tz })} type="datetime-local" value={draft.food.deadline} onChange={(e) => up({ food: { ...draft.food!, deadline: e.target.value } })} />
                </div>
              </>
            ) : null}
          </fieldset>
        ) : null}

        {step === "budget" ? (
          <fieldset>
            <legend>{t("builder.budget")} <span className="muted small">({t("common.optional")})</span></legend>
            <label className="check"><input type="checkbox" checked={!!draft.budget} onChange={(e) => up({ budget: e.target.checked ? { categoryId: "", amount: "" } : null })} /> {t("builder.prepareExpense")}</label>
            {draft.budget ? (
              <div className="row">
                <SelectInput label={t("builder.expenseCategory")} value={draft.budget.categoryId} onChange={(e) => up({ budget: { ...draft.budget!, categoryId: e.target.value } })}>
                  <option value="">—</option>
                  {(categories.data ?? []).filter((c) => !c.archived).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                </SelectInput>
                <TextInput label={t("builder.amount", { currency })} type="number" min={0} step="any" value={draft.budget.amount} onChange={(e) => up({ budget: { ...draft.budget!, amount: e.target.value } })} />
              </div>
            ) : null}
          </fieldset>
        ) : null}

        {step === "participants" ? (
          <fieldset>
            <legend>{t("builder.participants")} <span className="muted small">({t("common.optional")})</span></legend>
            <h3>{t("events.departments")}</h3>
            {(departments.data ?? []).map((d) => (
              <label key={d.id} className="check"><input type="checkbox" checked={draft.inviteDepartments.includes(d.id)}
                onChange={() => up({ inviteDepartments: toggle(draft.inviteDepartments, d.id) })} />{d.name}</label>
            ))}
            <h3>{t("events.people")}</h3>
            <Query q={members}>
              {(m) => (
                <div className="scroll">
                  {m.items.filter((x) => x.user_id !== s.me.user.id && x.status === "ACTIVE").map((x) => (
                    <label key={x.user_id} className="check"><input type="checkbox" checked={draft.inviteUsers.includes(x.user_id)}
                      onChange={() => up({ inviteUsers: toggle(draft.inviteUsers, x.user_id) })} />{x.full_name} <span className="muted small">{x.email}</span></label>
                  ))}
                </div>
              )}
            </Query>
          </fieldset>
        ) : null}

        {step === "review" ? (
          <dl className="review">
            <dt>{t("events.fieldTitle")}</dt><dd>{draft.title}</dd>
            <dt>{t("builder.template")}</dt><dd>{template?.name ?? t("builder.custom")} {requiresApproval ? <Badge value="PENDING_APPROVAL" /> : null}</dd>
            <dt>{t("events.when")}</dt><dd>{startIso && endIso ? <TimeRange start={startIso} end={endIso} /> : "—"}
              {draft.repeat ? <span className="muted"> · {t("series.every", { interval: draft.repeat.interval, freq: enumLabel(draft.repeat.freq, locale) })} ({draft.repeat.count})</span> : null}</dd>
            <dt>{t("events.visibility")}</dt><dd>{enumLabel(draft.visibility, locale)}</dd>
            {steps.includes("room") ? <><dt>{t("builder.reviewRoom")}</dt><dd>{availability.data?.find((a) => a.resource.id === draft.roomId)?.resource.name ?? (draft.roomId ? t("builder.reviewSelected") : t("common.none"))}</dd></> : null}
            {steps.includes("food") ? <><dt>{t("builder.food")}</dt><dd>{draft.food ? t("builder.reviewFood", { count: draft.food.vendorIds.length, funding: enumLabel(draft.food.funding, locale) }) : t("common.none")}</dd></> : null}
            {steps.includes("budget") ? <><dt>{t("builder.budget")}</dt><dd>{draft.budget ? <Money minor={parseAmount(draft.budget.amount, currency)} /> : t("common.none")}</dd></> : null}
            <dt>{t("builder.stepInvites")}</dt><dd>{t("builder.reviewInvites", { departments: draft.inviteDepartments.length, people: draft.inviteUsers.length })}</dd>
          </dl>
        ) : null}

        {errors.length ? <ul className="error-text small" aria-live="polite">{errors.map((e) => <li key={e}>{e}</li>)}</ul> : null}
        <div className="row between event-builder-actions">
          <Button disabled={idx <= 0} onClick={() => setStep(steps[idx - 1])}>{t("common.back")}</Button>
          {step !== "review" ? (
            <Button variant="primary" disabled={errors.length > 0} onClick={() => setStep(steps[idx + 1])}>{t("common.next")}</Button>
          ) : (
            <div className="row">
              <Button busy={save.isPending} onClick={() => save.mutate("draft")}>{t("builder.saveDraft")}</Button>
              {requiresApproval ? (
                <Button variant="primary" busy={save.isPending} onClick={() => save.mutate("submit")}>{t("builder.saveSubmit")}</Button>
              ) : (
                // The creator is the organizer, and an organizer may always publish an event that needs no approval.
                <Button variant="primary" busy={save.isPending} onClick={() => save.mutate("publish")}>{t("builder.savePublish")}</Button>
              )}
            </div>
          )}
        </div>
      </Card>
    </>
  );
}

/** A day before the start, or an hour before it when the event is sooner than that. */
function defaultDeadline(startIso: string): string {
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
