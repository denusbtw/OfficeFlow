import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { get } from "../../api/client";
import type { Availability, Category, Department, Member, Page, Template, Vendor } from "../../api/types";
import { toggled } from "../../app/lists";
import { useOrgFormat, useSession } from "../../app/session";
import { isoToZoned } from "../../app/time";
import { enumLabel, useI18n } from "../../i18n";
import { DateTime, Money, TimeRange } from "../../ui/format";
import { Badge, Query, SelectInput, TextArea, TextInput } from "../../ui/ui";
import { parseAmount } from "../finance/amount";
import { defaultDeadline, periodOf, type Draft, type Freq, type StepId } from "./draft";
import { CAP_LABEL, type Cap, WEEKDAYS, weekdayName } from "./labels";

interface StepProps { draft: Draft; up: (patch: Partial<Draft>) => void }

const useDepartments = () => useQuery({ queryKey: ["departments"], queryFn: () => get<Department[]>("departments") });

/** Rooms for the period and size of the draft. */
function useRooms(draft: Draft, enabled = true) {
  const { tz } = useOrgFormat();
  const { startIso, endIso } = periodOf(draft, tz);
  const capacity = draft.capacity ? Number(draft.capacity) : null;
  return useQuery({
    queryKey: ["availability", startIso, endIso, capacity],
    queryFn: () => get<Availability[]>("resources/availability", { from: startIso, to: endIso, resource_type: "ROOM", min_capacity: capacity }),
    enabled: enabled && !!startIso && !!endIso,
  });
}

export function TemplateStep({ draft, templates, onChoose }: { draft: Draft; templates: UseQueryResult<Template[]>; onChoose: (tpl: Template | null) => void }) {
  const { t } = useI18n();
  return (
    <Query q={templates}>
      {(rows) => (
        <fieldset className="event-choice-list">
          <legend className="sr-only">{t("builder.template")}</legend>
          {rows.filter((x) => !x.archived).map((tpl) => (
            <label key={tpl.id} className="check">
              <input type="radio" name="template" checked={draft.templateId === tpl.id} onChange={() => onChoose(tpl)} />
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
            <input type="radio" name="template" checked={draft.templateId === null} onChange={() => onChoose(null)} />
            <span><strong>{t("builder.custom")}</strong> <span className="muted small">{t("builder.customHint")}</span></span>
          </label>
        </fieldset>
      )}
    </Query>
  );
}

export function DetailsStep({ draft, up, template, policyApproval, requiresApproval }: StepProps & {
  template: Template | null; policyApproval: boolean; requiresApproval: boolean;
}) {
  const { t } = useI18n();
  const s = useSession();
  const departments = useDepartments();
  return (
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
                onChange={() => up({ caps: toggled(draft.caps, c) })} />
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
  );
}

export function WhenStep({ draft, up }: StepProps) {
  const { t, locale } = useI18n();
  const { tz } = useOrgFormat();
  const { startIso, endIso } = periodOf(draft, tz);
  return (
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
                      onChange={() => up({ repeat: { ...draft.repeat!, weekdays: toggled(draft.repeat!.weekdays, d) } })} />
                    {weekdayName(d, locale)}
                  </label>
                ))}
              </div>
            </fieldset>
          ) : null}
        </>
      ) : null}
    </>
  );
}

export function RoomStep({ draft, up }: StepProps) {
  const { t } = useI18n();
  const availability = useRooms(draft);
  return (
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
  );
}

export function FoodStep({ draft, up }: StepProps) {
  const { t } = useI18n();
  const { tz, currency } = useOrgFormat();
  const { startIso } = periodOf(draft, tz);
  const vendors = useQuery({ queryKey: ["food", "vendors"], queryFn: () => get<Vendor[]>("food/vendors") });
  return (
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
                      onChange={() => up({ food: { ...draft.food!, vendorIds: toggled(draft.food!.vendorIds, v.id) } })} />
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
  );
}

export function BudgetStep({ draft, up }: StepProps) {
  const { t } = useI18n();
  const { currency } = useOrgFormat();
  const categories = useQuery({ queryKey: ["finance", "categories"], queryFn: () => get<Category[]>("finance/categories") });
  return (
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
  );
}

export function ParticipantsStep({ draft, up }: StepProps) {
  const { t } = useI18n();
  const s = useSession();
  const departments = useDepartments();
  const members = useQuery({ queryKey: ["members", "all"], queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }) });
  return (
    <fieldset>
      <legend>{t("builder.participants")} <span className="muted small">({t("common.optional")})</span></legend>
      <h3>{t("events.departments")}</h3>
      {(departments.data ?? []).map((d) => (
        <label key={d.id} className="check"><input type="checkbox" checked={draft.inviteDepartments.includes(d.id)}
          onChange={() => up({ inviteDepartments: toggled(draft.inviteDepartments, d.id) })} />{d.name}</label>
      ))}
      <h3>{t("events.people")}</h3>
      <Query q={members}>
        {(m) => (
          <div className="scroll">
            {m.items.filter((x) => x.user_id !== s.me.user.id && x.status === "ACTIVE").map((x) => (
              <label key={x.user_id} className="check"><input type="checkbox" checked={draft.inviteUsers.includes(x.user_id)}
                onChange={() => up({ inviteUsers: toggled(draft.inviteUsers, x.user_id) })} />{x.full_name} <span className="muted small">{x.email}</span></label>
            ))}
          </div>
        )}
      </Query>
    </fieldset>
  );
}

export function ReviewStep({ draft, steps, template, requiresApproval }: {
  draft: Draft; steps: StepId[]; template: Template | null; requiresApproval: boolean;
}) {
  const { t, locale } = useI18n();
  const { tz, currency } = useOrgFormat();
  const { startIso, endIso } = periodOf(draft, tz);
  const availability = useRooms(draft, steps.includes("room"));
  return (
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
  );
}
