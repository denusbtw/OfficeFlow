import "./events.css";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { errorMessage, get } from "../../api/client";
import type { Template } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { Badge, Button, Card, Loading, PageHeader } from "../../ui/ui";
import { BudgetStep, DetailsStep, FoodStep, ParticipantsStep, ReviewStep, RoomStep, TemplateStep, WhenStep } from "./BuilderSteps";
import { initialDraft, periodOf, stepsFor, validate, withTemplate, type Draft, type StepId } from "./draft";
import { approvalForAll } from "./labels";
import { useEventsChanged } from "./refresh";
import { saveDraft, type Created, type SaveMode, type StepResult } from "./saveDraft";

export function EventBuilder() {
  const { t } = useI18n();
  const s = useSession();
  const { tz, currency } = useOrgFormat();
  const nav = useNavigate();
  const changed = useEventsChanged();
  const [draft, setDraft] = useState<Draft>(() => initialDraft(tz));
  const [step, setStep] = useState<StepId>("template");
  const [results, setResults] = useState<StepResult[] | null>(null);
  const [created, setCreated] = useState<Created | null>(null);
  const [idemKey] = useState(() => crypto.randomUUID());
  const up = (patch: Partial<Draft>) => setDraft((d) => ({ ...d, ...patch }));

  const templates = useQuery({ queryKey: ["templates"], queryFn: () => get<Template[]>("event-templates") });
  const template = templates.data?.find((x) => x.id === draft.templateId) ?? null;
  const steps = stepsFor(draft, s.moduleOn);
  const idx = steps.indexOf(step);
  const errors = validate(draft, step, periodOf(draft, tz).startIso, currency, tz);
  const policyApproval = approvalForAll(s.modules);
  const requiresApproval = policyApproval || (template?.requires_approval ?? false) || !!draft.requiresApproval;

  const save = useMutation({
    mutationFn: (mode: SaveMode) => saveDraft(draft, { mode, steps, requiresApproval, tz, currency, idemKey, t, onCreated: setCreated }),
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

  return (
    <>
      <div className="event-breadcrumb"><Link className="page-link" to="/events">{t("events.title")}</Link><span aria-hidden="true">/</span><span>{t("builder.title")}</span></div>
      <PageHeader title={t("builder.title")} actions={<Link className="btn btn-secondary" to="/events">{t("common.cancel")}</Link>} />
      <ol className="steps event-builder-steps" aria-label={t("builder.steps")}>
        {steps.map((x, i) => (
          <li key={x} aria-current={x === step ? "step" : undefined} className={i < idx ? "done" : ""}><span className="event-step-index">{i < idx ? "✓" : i + 1}</span><span>{t(`builder.${x}`)}</span></li>
        ))}
      </ol>
      <Card className="event-builder-card" title={t(`builder.${step}`)}>
        {step === "template" ? <TemplateStep draft={draft} templates={templates} onChoose={(tpl) => setDraft((d) => withTemplate(d, tpl, template))} /> : null}
        {step === "details" ? <DetailsStep draft={draft} up={up} template={template} policyApproval={policyApproval} requiresApproval={requiresApproval} /> : null}
        {step === "when" ? <WhenStep draft={draft} up={up} /> : null}
        {step === "room" ? <RoomStep draft={draft} up={up} /> : null}
        {step === "food" ? <FoodStep draft={draft} up={up} /> : null}
        {step === "budget" ? <BudgetStep draft={draft} up={up} /> : null}
        {step === "participants" ? <ParticipantsStep draft={draft} up={up} /> : null}
        {step === "review" ? <ReviewStep draft={draft} steps={steps} template={template} requiresApproval={requiresApproval} /> : null}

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
