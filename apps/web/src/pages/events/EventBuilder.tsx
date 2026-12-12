import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import { errorMessage, get, post } from "../../api/client";
import type {
  Availability, Category, Department, EventCreate, EventT, FinanceRequest, FoodSession, Member, Page,
  Template, Vendor,
} from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { addMinutes, isoToZoned, zonedToIso } from "../../app/time";
import { useI18n } from "../../i18n";
import { DateTime, Money, TimeRange } from "../../ui/format";
import { Badge, Button, Card, Loading, PageHeader, SelectInput, TextArea, TextInput } from "../../ui/ui";

type Cap = "rsvp" | "booking" | "food" | "finance";
type StepId = "template" | "details" | "when" | "room" | "food" | "budget" | "participants" | "review";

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
}

interface StepResult { step: string; ok: boolean; detail: string }

function initialDraft(): Draft {
  const d = new Date(Date.now() + 7 * 86400000);
  d.setUTCMinutes(0, 0, 0);
  return {
    templateId: null, category: "meeting", title: "", description: "", visibility: "ORGANIZATION",
    departmentId: "", locationMode: "ONSITE", locationText: "", onlineUrl: "", capacity: "", caps: ["rsvp"],
    start: "", durationMinutes: 60, roomId: "", food: null, budget: null, inviteDepartments: [], inviteUsers: [],
  };
}

/** Which steps the builder shows: only what the template and enabled modules support. */
export function stepsFor(d: Draft, moduleOn: (m: string) => boolean): StepId[] {
  const steps: StepId[] = ["template", "details", "when"];
  if (d.caps.includes("booking") && moduleOn("booking")) steps.push("room");
  if (d.caps.includes("food") && moduleOn("food")) steps.push("food");
  if (d.caps.includes("finance") && moduleOn("finance")) steps.push("budget");
  steps.push("participants", "review");
  return steps;
}

export function EventBuilder() {
  const { t } = useI18n();
  const s = useSession();
  const { tz, currency } = useOrgFormat();
  const nav = useNavigate();
  const qc = useQueryClient();
  const [draft, setDraft] = useState<Draft>(() => {
    const d = initialDraft();
    const start = new Date(Date.now() + 7 * 86400000);
    start.setUTCMinutes(0, 0, 0);
    d.start = isoToZoned(start.toISOString(), tz);
    return d;
  });
  const [step, setStep] = useState<StepId>("template");
  const [results, setResults] = useState<StepResult[] | null>(null);
  const [createdId, setCreatedId] = useState<string | null>(null);
  const idemKey = useMemo(() => crypto.randomUUID(), []);
  const up = (patch: Partial<Draft>) => setDraft((d) => ({ ...d, ...patch }));

  const templates = useQuery({ queryKey: ["templates"], queryFn: () => get<Template[]>("event-templates") });
  const departments = useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });
  const template = templates.data?.find((x) => x.id === draft.templateId) ?? null;
  const steps = stepsFor(draft, s.moduleOn);
  const idx = steps.indexOf(step);

  const startIso = draft.start ? zonedToIso(draft.start, tz) : null;
  const endIso = startIso ? addMinutes(startIso, draft.durationMinutes) : null;
  const capacity = draft.capacity ? Number(draft.capacity) : null;

  const availability = useQuery({
    queryKey: ["availability", startIso, endIso, capacity],
    queryFn: () => get<Availability[]>("resources/availability", { from: startIso, to: endIso, resource_type: "ROOM", min_capacity: capacity }),
    enabled: step === "room" && !!startIso,
  });
  const vendors = useQuery({ queryKey: ["vendors"], queryFn: () => get<Vendor[]>("food/vendors"), enabled: step === "food" });
  const categories = useQuery({ queryKey: ["categories"], queryFn: () => get<Category[]>("finance/categories"), enabled: step === "budget" });
  const members = useQuery({ queryKey: ["members", "all"], queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }), enabled: step === "participants" });

  function chooseTemplate(tpl: Template | null) {
    if (!tpl) {
      up({ templateId: null, caps: ["rsvp"], durationMinutes: 60, category: "meeting" });
      return;
    }
    up({
      templateId: tpl.id, caps: tpl.capabilities as Cap[], durationMinutes: tpl.default_duration_minutes,
      visibility: tpl.default_visibility as Draft["visibility"], category: tpl.category,
      title: draft.title || tpl.name,
    });
  }

  const errors = validate(draft, step, startIso);
  const requiresApproval = template?.requires_approval ?? false;

  const save = useMutation({
    mutationFn: async (mode: "draft" | "submit" | "publish") => {
      const out: StepResult[] = [];
      const body: EventCreate = {
        title: draft.title.trim(), description: draft.description || null,
        visibility: draft.visibility, department_id: draft.visibility === "DEPARTMENT" ? draft.departmentId || null : null,
        location_mode: draft.locationMode, location_text: draft.locationText || null,
        online_url: draft.onlineUrl || null, starts_at: startIso!, ends_at: endIso, timezone: tz,
        capacity, template_id: draft.templateId, capabilities: draft.caps,
        category: draft.templateId ? null : draft.category,
      };
      const ev = await post<EventT>("events", body, { headers: { "Idempotency-Key": `builder-${idemKey}` } });
      setCreatedId(ev.id);
      out.push({ step: "Event draft", ok: true, detail: ev.status });
      const attempt = async (name: string, fn: () => Promise<string>) => {
        try {
          out.push({ step: name, ok: true, detail: await fn() });
        } catch (e) {
          out.push({ step: name, ok: false, detail: errorMessage(e) });
        }
      };
      if (draft.roomId && steps.includes("room")) {
        await attempt("Room booking", async () => (await post<{ status: string }>("bookings", {
          resource_id: draft.roomId, starts_at: startIso, ends_at: endIso, event_id: ev.id,
          purpose: draft.title, attendee_count: capacity, timezone: tz,
        }, { headers: { "Idempotency-Key": `builder-${idemKey}-booking` } })).status);
      }
      if (draft.food && steps.includes("food")) {
        const f = draft.food;
        await attempt("Food session", async () => (await post<FoodSession>("food/sessions", {
          title: `Food: ${draft.title}`.slice(0, 200), vendor_ids: f.vendorIds,
          vendor_policy: f.vendorIds.length === 1 ? "SINGLE" : "MULTIPLE", funding: f.funding,
          company_allowance_minor: f.funding === "MIXED" ? Math.round(Number(f.allowance) * 100) : null,
          deadline_at: zonedToIso(f.deadline, tz), delivery_at: startIso, event_id: ev.id,
          audience: draft.visibility === "DEPARTMENT" ? "DEPARTMENT" : "ORGANIZATION",
          department_id: draft.visibility === "DEPARTMENT" ? draft.departmentId : null,
        }, { headers: { "Idempotency-Key": `builder-${idemKey}-food` } })).status);
      }
      if (draft.budget && steps.includes("budget")) {
        const b = draft.budget;
        await attempt("Expense request", async () => {
          const r = await post<FinanceRequest>("finance/requests", {
            title: `Event: ${draft.title}`.slice(0, 200), category_id: b.categoryId, event_id: ev.id,
            estimated_amount_minor: Math.round(Number(b.amount) * 100), expected_on: draft.start.slice(0, 10),
          }, { headers: { "Idempotency-Key": `builder-${idemKey}-expense` } });
          if (mode !== "draft") return (await post<FinanceRequest>(`finance/requests/${r.id}/submit`)).status;
          return r.status;
        });
      }
      if (draft.inviteDepartments.length || draft.inviteUsers.length) {
        await attempt("Invitations", async () => {
          const r = await post<{ invited: number }>(`events/${ev.id}/invitations`, {
            department_ids: draft.inviteDepartments, user_ids: draft.inviteUsers,
          });
          return `${r.invited} invited`;
        });
      }
      if (mode === "submit") await attempt("Submit for approval", async () => (await post<EventT>(`events/${ev.id}/submit`, {})).status);
      if (mode === "publish") await attempt("Publish", async () => (await post<EventT>(`events/${ev.id}/publish`, {})).status);
      return out;
    },
    onSuccess: (out) => {
      setResults(out);
      void qc.invalidateQueries({ queryKey: ["events"] });
    },
    onError: (e) => setResults([{ step: "Event draft", ok: false, detail: errorMessage(e) }]),
  });

  if (templates.isPending) return <Loading />;

  if (results) {
    return (
      <>
        <PageHeader title={t("builder.title")} />
        <Card title="Result">
          <ul className="list" aria-live="polite">
            {results.map((r) => (
              <li key={r.step} className="row between"><span>{r.step}</span>
                {r.ok ? <Badge value={r.detail.toUpperCase().replaceAll(" ", "_")} /> : <span className="error-text">{r.detail}</span>}</li>
            ))}
          </ul>
          {results.some((r) => !r.ok) ? <p className="notice warn">Some steps failed. The event was kept; fix the problem from the event page.</p> : null}
          <div className="row">
            {createdId ? <Button variant="primary" onClick={() => nav(`/events/${createdId}`)}>Open event</Button> : null}
            {!createdId ? <Button onClick={() => setResults(null)}>{t("common.back")}</Button> : null}
          </div>
        </Card>
      </>
    );
  }

  const canNext = errors.length === 0;
  return (
    <>
      <PageHeader title={t("builder.title")} actions={<Link to="/events">{t("common.cancel")}</Link>} />
      <ol className="steps" aria-label="Steps">
        {steps.map((x, i) => (
          <li key={x} aria-current={x === step ? "step" : undefined} className={i < idx ? "done" : ""}>{i + 1}. {t(`builder.${x === "when" ? "when" : x}` as never)}</li>
        ))}
      </ol>
      <Card>
        {step === "template" ? (
          <fieldset>
            <legend>{t("builder.template")}</legend>
            {(templates.data ?? []).filter((x) => !x.archived).map((tpl) => (
              <label key={tpl.id} className="check">
                <input type="radio" name="template" checked={draft.templateId === tpl.id} onChange={() => chooseTemplate(tpl)} />
                <span><strong>{tpl.name}</strong> <span className="muted small">{tpl.capabilities.join(", ")}{tpl.requires_approval ? " · needs approval" : ""} · {tpl.default_duration_minutes} min</span></span>
              </label>
            ))}
            <label className="check">
              <input type="radio" name="template" checked={draft.templateId === null} onChange={() => chooseTemplate(null)} />
              <span><strong>Custom event</strong> <span className="muted small">choose capabilities yourself</span></span>
            </label>
          </fieldset>
        ) : null}

        {step === "details" ? (
          <>
            <TextInput label="Title" required value={draft.title} maxLength={200} onChange={(e) => up({ title: e.target.value })}
              error={!draft.title.trim() ? "Title is required" : null} />
            <TextArea label="Description" value={draft.description} onChange={(e) => up({ description: e.target.value })} />
            {!draft.templateId ? (
              <TextInput label="Category" value={draft.category} pattern="[a-z0-9_]{2,64}" onChange={(e) => up({ category: e.target.value })}
                error={/^[a-z0-9_]{2,64}$/.test(draft.category) ? null : "Lowercase letters, digits, underscores"} />
            ) : null}
            <fieldset>
              <legend>Capabilities</legend>
              {(["rsvp", "booking", "food", "finance"] as Cap[]).map((c) => {
                const locked = !!template?.capabilities.includes(c);
                return (
                  <label key={c} className="check">
                    <input type="checkbox" checked={draft.caps.includes(c)} disabled={locked}
                      onChange={(e) => up({ caps: e.target.checked ? [...draft.caps, c] : draft.caps.filter((x) => x !== c) })} />
                    {c}{locked ? <span className="muted small"> (from template)</span> : null}
                  </label>
                );
              })}
            </fieldset>
            <div className="row">
              <SelectInput label="Visibility" value={draft.visibility} onChange={(e) => up({ visibility: e.target.value as Draft["visibility"] })}>
                <option value="ORGANIZATION">Whole organization</option>
                <option value="DEPARTMENT">One department</option>
                <option value="INVITE_ONLY">Invited people only</option>
              </SelectInput>
              {draft.visibility === "DEPARTMENT" ? (
                <SelectInput label="Department" value={draft.departmentId} onChange={(e) => up({ departmentId: e.target.value })}
                  error={!draft.departmentId ? "Pick a department" : null}>
                  <option value="">—</option>
                  {(departments.data ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                </SelectInput>
              ) : null}
              <TextInput label="Capacity" type="number" min={1} value={draft.capacity} onChange={(e) => up({ capacity: e.target.value })} />
            </div>
            <div className="row">
              <SelectInput label="Location" value={draft.locationMode} onChange={(e) => up({ locationMode: e.target.value as Draft["locationMode"] })}>
                <option value="ONSITE">On site</option><option value="ONLINE">Online</option><option value="HYBRID">Hybrid</option>
              </SelectInput>
              {draft.locationMode !== "ONLINE" ? <TextInput label="Place" value={draft.locationText} onChange={(e) => up({ locationText: e.target.value })} /> : null}
              {draft.locationMode !== "ONSITE" ? <TextInput label="Meeting link" type="url" value={draft.onlineUrl} onChange={(e) => up({ onlineUrl: e.target.value })} /> : null}
            </div>
          </>
        ) : null}

        {step === "when" ? (
          <div className="row">
            <TextInput label={`Starts (${tz})`} type="datetime-local" value={draft.start} onChange={(e) => up({ start: e.target.value, roomId: "" })}
              error={startIso && new Date(startIso) <= new Date() ? "Pick a time in the future" : null} />
            <TextInput label="Duration (minutes)" type="number" min={5} step={5} value={draft.durationMinutes}
              onChange={(e) => up({ durationMinutes: Number(e.target.value), roomId: "" })} />
            {startIso && endIso ? <p className="muted">Ends <DateTime iso={endIso} /></p> : null}
          </div>
        ) : null}

        {step === "room" ? (
          <fieldset>
            <legend>{t("builder.room")} <span className="muted small">({t("common.optional")})</span></legend>
            {availability.isPending ? <Loading /> : null}
            {availability.data?.length === 0 ? <p className="muted">No rooms{capacity ? ` for ${capacity} people` : ""}.</p> : null}
            {(availability.data ?? []).map((a) => (
              <label key={a.resource.id} className="check">
                <input type="radio" name="room" disabled={!a.available || a.resource.status !== "ACTIVE"} checked={draft.roomId === a.resource.id}
                  onChange={() => up({ roomId: a.resource.id })} />
                {a.resource.name} <span className="muted small">{a.resource.capacity ?? "?"} seats</span>
                <Badge value={a.available ? "ACTIVE" : "CANCELLED"} /> <span className="sr-only">{a.available ? t("resources.free") : t("resources.busy")}</span>
              </label>
            ))}
            <label className="check"><input type="radio" name="room" checked={!draft.roomId} onChange={() => up({ roomId: "" })} /> No room</label>
          </fieldset>
        ) : null}

        {step === "food" ? (
          <fieldset>
            <legend>{t("builder.food")} <span className="muted small">({t("common.optional")})</span></legend>
            <label className="check"><input type="checkbox" checked={!!draft.food} onChange={(e) => up({
              food: e.target.checked ? { vendorIds: [], funding: "COMPANY", allowance: "", deadline: startIso ? isoToZoned(addMinutes(startIso, -24 * 60), tz) : "" } : null,
            })} /> Prepare a food-order session</label>
            {draft.food ? (
              <>
                {(vendors.data ?? []).filter((v) => v.status === "ACTIVE").map((v) => (
                  <label key={v.id} className="check">
                    <input type="checkbox" checked={draft.food!.vendorIds.includes(v.id)} onChange={(e) => up({
                      food: { ...draft.food!, vendorIds: e.target.checked ? [...draft.food!.vendorIds, v.id] : draft.food!.vendorIds.filter((x) => x !== v.id) },
                    })} />
                    {v.name} <span className="muted small">delivery <Money minor={v.delivery_fee_minor} currency={v.currency} /></span>
                  </label>
                ))}
                <div className="row">
                  <SelectInput label="Who pays" value={draft.food.funding} onChange={(e) => up({ food: { ...draft.food!, funding: e.target.value as "COMPANY" } })}>
                    <option value="COMPANY">Company</option><option value="EMPLOYEE">Each employee</option><option value="MIXED">Company allowance + employee</option>
                  </SelectInput>
                  {draft.food.funding === "MIXED" ? <TextInput label={`Allowance per person (${currency})`} type="number" min={0} value={draft.food.allowance} onChange={(e) => up({ food: { ...draft.food!, allowance: e.target.value } })} /> : null}
                  <TextInput label={`Orders close (${tz})`} type="datetime-local" value={draft.food.deadline} onChange={(e) => up({ food: { ...draft.food!, deadline: e.target.value } })} />
                </div>
              </>
            ) : null}
          </fieldset>
        ) : null}

        {step === "budget" ? (
          <fieldset>
            <legend>{t("builder.budget")} <span className="muted small">({t("common.optional")})</span></legend>
            <label className="check"><input type="checkbox" checked={!!draft.budget} onChange={(e) => up({ budget: e.target.checked ? { categoryId: "", amount: "" } : null })} /> Prepare an expense request</label>
            {draft.budget ? (
              <div className="row">
                <SelectInput label="Category" value={draft.budget.categoryId} onChange={(e) => up({ budget: { ...draft.budget!, categoryId: e.target.value } })}>
                  <option value="">—</option>
                  {(categories.data ?? []).filter((c) => !c.archived).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                </SelectInput>
                <TextInput label={`Estimated amount (${currency})`} type="number" min={0} step="0.01" value={draft.budget.amount} onChange={(e) => up({ budget: { ...draft.budget!, amount: e.target.value } })} />
              </div>
            ) : null}
          </fieldset>
        ) : null}

        {step === "participants" ? (
          <fieldset>
            <legend>{t("builder.participants")} <span className="muted small">({t("common.optional")})</span></legend>
            <h3>Departments</h3>
            {(departments.data ?? []).map((d) => (
              <label key={d.id} className="check"><input type="checkbox" checked={draft.inviteDepartments.includes(d.id)} onChange={(e) => up({
                inviteDepartments: e.target.checked ? [...draft.inviteDepartments, d.id] : draft.inviteDepartments.filter((x) => x !== d.id),
              })} />{d.name}</label>
            ))}
            <h3>People</h3>
            {members.isPending ? <Loading /> : null}
            {(members.data?.items ?? []).filter((m) => m.user_id !== s.me.user.id && m.status === "ACTIVE").map((m) => (
              <label key={m.user_id} className="check"><input type="checkbox" checked={draft.inviteUsers.includes(m.user_id)} onChange={(e) => up({
                inviteUsers: e.target.checked ? [...draft.inviteUsers, m.user_id] : draft.inviteUsers.filter((x) => x !== m.user_id),
              })} />{m.full_name} <span className="muted small">{m.email}</span></label>
            ))}
          </fieldset>
        ) : null}

        {step === "review" ? (
          <dl className="review">
            <dt>Title</dt><dd>{draft.title}</dd>
            <dt>Template</dt><dd>{template?.name ?? "Custom"} {requiresApproval ? <Badge value="PENDING_APPROVAL" /> : null}</dd>
            <dt>When</dt><dd>{startIso && endIso ? <TimeRange start={startIso} end={endIso} /> : "—"}</dd>
            <dt>Visibility</dt><dd>{draft.visibility.toLowerCase()}</dd>
            <dt>Room</dt><dd>{availability.data?.find((a) => a.resource.id === draft.roomId)?.resource.name ?? (draft.roomId ? "selected" : "none")}</dd>
            <dt>Food</dt><dd>{draft.food ? `${draft.food.vendorIds.length} vendor(s), ${draft.food.funding.toLowerCase()}` : "none"}</dd>
            <dt>Budget</dt><dd>{draft.budget ? <Money minor={Math.round(Number(draft.budget.amount) * 100)} /> : "none"}</dd>
            <dt>Invitations</dt><dd>{draft.inviteDepartments.length} department(s), {draft.inviteUsers.length} person(s)</dd>
          </dl>
        ) : null}

        {errors.length ? <ul className="error-text small" aria-live="polite">{errors.map((e) => <li key={e}>{e}</li>)}</ul> : null}
        <div className="row between">
          <Button disabled={idx === 0} onClick={() => setStep(steps[idx - 1])}>{t("common.back")}</Button>
          {step !== "review" ? (
            <Button variant="primary" disabled={!canNext} onClick={() => setStep(steps[idx + 1])}>{t("common.next")}</Button>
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

export function validate(d: Draft, step: StepId, startIso: string | null): string[] {
  const e: string[] = [];
  if (step === "details") {
    if (!d.title.trim()) e.push("Title is required.");
    if (d.visibility === "DEPARTMENT" && !d.departmentId) e.push("Pick a department.");
    if (!d.templateId && !/^[a-z0-9_]{2,64}$/.test(d.category)) e.push("Category must be 2–64 lowercase letters, digits or underscores.");
    if (d.capacity && !(Number(d.capacity) >= 1)) e.push("Capacity must be at least 1.");
  }
  if (step === "when") {
    if (!startIso) e.push("Pick a start time.");
    else if (new Date(startIso) <= new Date()) e.push("The start must be in the future.");
    if (!(d.durationMinutes >= 5)) e.push("Duration must be at least 5 minutes.");
  }
  if (step === "food" && d.food) {
    if (!d.food.vendorIds.length) e.push("Pick at least one vendor.");
    if (!d.food.deadline) e.push("Set when orders close.");
    if (d.food.funding === "MIXED" && !d.food.allowance) e.push("Set the company allowance.");
  }
  if (step === "budget" && d.budget) {
    if (!d.budget.categoryId) e.push("Pick a category.");
    if (!(Number(d.budget.amount) > 0)) e.push("Enter an amount above zero.");
  }
  return e;
}
