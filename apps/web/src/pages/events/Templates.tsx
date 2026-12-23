import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, patch, post } from "../../api/client";
import type { Template } from "../../api/types";
import { useSession } from "../../app/session";
import { enumLabel, useI18n } from "../../i18n";
import { Badge, Button, Card, DataTable, Dialog, Forbidden, PageHeader, Query, SelectInput, TextArea, TextInput, useToast } from "../../ui/ui";
import { CAP_LABEL, type Cap, MAX_DURATION } from "./labels";

export function Templates() {
  const { t, locale } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState<Template | "new" | null>(null);
  const [archived, setArchived] = useState(false);
  const q = useQuery({
    queryKey: ["templates", "manage", archived],
    queryFn: () => get<Template[]>("event-templates", { include_archived: archived }),
    enabled: s.can("events.manage_templates"),
  });
  const toggle = useMutation({
    mutationFn: (x: Template) => patch(`event-templates/${x.id}`, { archived: !x.archived }),
    onSuccess: () => { toast(t("templates.saved")); void qc.invalidateQueries({ queryKey: ["templates"] }); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  if (!s.can("events.manage_templates")) return <Forbidden />;
  return (
    <>
      <PageHeader title={t("templates.title")} actions={<Button variant="primary" onClick={() => setEditing("new")}>{t("templates.new")}</Button>} />
      <Card>
        <label className="check"><input type="checkbox" checked={archived} onChange={(e) => setArchived(e.target.checked)} /> {t("templates.showArchived")}</label>
        <Query q={q}>
          {(rows) => (
            <DataTable caption={t("templates.title")} rows={rows} rowKey={(x) => x.id} columns={[
              { header: t("templates.name"), cell: (x) => <>{x.name} {x.archived ? <span className="muted small">({t("templates.archived")})</span> : null}</> },
              { header: t("events.colCategory"), cell: (x) => enumLabel(x.category, locale) },
              { header: t("builder.capabilities"), cell: (x) => x.capabilities.map((c) => t(CAP_LABEL[c as Cap])).join(", ") },
              { header: t("events.approval"), cell: (x) => x.requires_approval ? <Badge value="PENDING_APPROVAL" /> : "—" },
              { header: t("events.visibility"), cell: (x) => enumLabel(x.default_visibility, locale) },
              {
                // System templates (no organization) are read-only on the server.
                header: t("common.actions"),
                cell: (x) => x.organization_id ? (
                  <div className="row">
                    <Button variant="ghost" onClick={() => setEditing(x)}>{t("common.edit")}</Button>
                    <Button variant="ghost" onClick={() => toggle.mutate(x)}>{x.archived ? t("templates.restore") : t("templates.archive")}</Button>
                  </div>
                ) : <span className="muted">{t("templates.system")}</span>,
              },
            ]} />
          )}
        </Query>
      </Card>
      {editing ? <TemplateDialog template={editing === "new" ? null : editing} onClose={() => setEditing(null)} /> : null}
    </>
  );
}

function TemplateDialog({ template, onClose }: { template: Template | null; onClose: () => void }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [f, setF] = useState({
    key: template?.key ?? "", name: template?.name ?? "", category: template?.category ?? "meeting",
    description: template?.description ?? "", caps: (template?.capabilities ?? ["rsvp"]) as Cap[],
    approval: template?.requires_approval ?? false, duration: String(template?.default_duration_minutes ?? 60),
    visibility: template?.default_visibility ?? "ORGANIZATION",
  });
  const slug = /^[a-z0-9_]{2,64}$/;
  const minutes = Number(f.duration);
  const durationOk = Number.isInteger(minutes) && minutes >= 5 && minutes <= MAX_DURATION;
  const valid = !!f.name.trim() && (!!template || (slug.test(f.key) && slug.test(f.category))) && durationOk;
  const save = useMutation({
    mutationFn: () => {
      const shared = {
        name: f.name.trim(), description: f.description, capabilities: f.caps, requires_approval: f.approval,
        default_duration_minutes: Number(f.duration), default_visibility: f.visibility,
      };
      return template ? patch(`event-templates/${template.id}`, shared)
        : post("event-templates", { ...shared, key: f.key, category: f.category });
    },
    onSuccess: () => { toast(t("templates.saved")); void qc.invalidateQueries({ queryKey: ["templates"] }); onClose(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Dialog open title={template ? t("templates.edit") : t("templates.new")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!valid} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button>
      </>
    }>
      {!template ? (
        <>
          <TextInput label={t("templates.key")} required hint={t("events.catHint")} value={f.key} onChange={(e) => setF({ ...f, key: e.target.value })} />
          <TextInput label={t("events.colCategory")} required hint={t("events.catHint")} value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })} />
        </>
      ) : null}
      <TextInput label={t("templates.name")} required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
      <TextArea label={t("events.fieldDescription")} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
      <fieldset>
        <legend>{t("builder.capabilities")}</legend>
        {(Object.keys(CAP_LABEL) as Cap[]).map((c) => (
          <label key={c} className="check">
            <input type="checkbox" checked={f.caps.includes(c)}
              onChange={() => setF({ ...f, caps: f.caps.includes(c) ? f.caps.filter((x) => x !== c) : [...f.caps, c] })} />
            {t(CAP_LABEL[c])}
          </label>
        ))}
      </fieldset>
      <label className="check"><input type="checkbox" checked={f.approval} onChange={(e) => setF({ ...f, approval: e.target.checked })} /> {t("builder.requiresApproval")}</label>
      <TextInput label={t("templates.duration")} type="number" min={5} value={f.duration} onChange={(e) => setF({ ...f, duration: e.target.value })}
        error={durationOk ? null : t("builder.errDuration")} />
      <SelectInput label={t("templates.visibility")} value={f.visibility} onChange={(e) => setF({ ...f, visibility: e.target.value })}>
        <option value="ORGANIZATION">{t("events.visOrganization")}</option>
        <option value="DEPARTMENT">{t("events.visDepartment")}</option>
        <option value="INVITE_ONLY">{t("events.visInvite")}</option>
      </SelectInput>
    </Dialog>
  );
}
