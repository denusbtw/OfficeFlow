import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post, put } from "../../api/client";
import type { CalendarConnection, Resource } from "../../api/types";
import { useSession } from "../../app/session";
import { enumLabel, useI18n } from "../../i18n";
import { Badge, Button, Card, ConfirmButton, DataTable, Dialog, Forbidden, PageHeader, Query, SelectInput, TextArea, TextInput, useToast } from "../../ui/ui";

export function Calendars() {
  const { t, locale } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const allowed = s.can("integrations.manage_calendars");
  const [adding, setAdding] = useState(false);
  const [mapping, setMapping] = useState<Resource | null>(null);
  const connections = useQuery({ queryKey: ["calendar-connections"], queryFn: () => get<CalendarConnection[]>("calendar-connections"), enabled: allowed });
  const resources = useQuery({ queryKey: ["resources", "calendars"], queryFn: () => get<Resource[]>("resources"), enabled: allowed });
  const act = useMutation({
    mutationFn: ({ id, verb }: { id: string; verb: "test" | "revoke" }) => post<CalendarConnection>(`calendar-connections/${id}/${verb}`),
    onSuccess: (c) => {
      toast(t("resources.calTested", { status: enumLabel(c.status, locale) }), c.status === "ERROR" ? "bad" : "ok");
      void qc.invalidateQueries({ queryKey: ["calendar-connections"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  if (!allowed) return <Forbidden />;
  return (
    <>
      <PageHeader title={t("resources.calendars")} actions={<Button variant="primary" onClick={() => setAdding(true)}>{t("resources.calNew")}</Button>} />
      <Card title={t("resources.calConnections")}>
        <Query q={connections}>
          {(rows) => (
            <DataTable caption={t("resources.calConnections")} rows={rows} rowKey={(c) => c.id} columns={[
              { header: t("resources.colName"), cell: (c) => <>{c.name}{c.last_error ? <div className="error-text small">{c.last_error}</div> : null}</> },
              { header: t("resources.calProvider"), cell: (c) => enumLabel(c.provider, locale) },
              { header: t("common.status"), cell: (c) => <Badge value={c.status} /> },
              {
                header: t("common.actions"),
                cell: (c) => c.revoked_at ? null : (
                  <div className="row">
                    <Button onClick={() => act.mutate({ id: c.id, verb: "test" })}>{t("resources.calTest")}</Button>
                    <ConfirmButton message={t("resources.calRevokeConfirm", { name: c.name })}
                      onConfirm={() => act.mutate({ id: c.id, verb: "revoke" })}>{t("resources.calRevoke")}</ConfirmButton>
                  </div>
                ),
              },
            ]} />
          )}
        </Query>
      </Card>
      <Card title={t("resources.calMapping")}>
        <Query q={resources}>
          {(rows) => (
            <DataTable caption={t("resources.calMapping")} rows={rows} rowKey={(r) => r.id} columns={[
              { header: t("resources.colResource"), cell: (r) => r.name },
              { header: t("resources.calMode"), cell: (r) => r.calendar_mode === "EXTERNAL" ? t("resources.calExternal") : t("resources.calInternal") },
              { header: t("resources.calId"), cell: (r) => r.external_calendar_id ?? "—" },
              { header: t("common.actions"), cell: (r) => <Button onClick={() => setMapping(r)}>{t("resources.calConfigure")}</Button> },
            ]} />
          )}
        </Query>
      </Card>
      {adding ? <NewConnection onClose={() => setAdding(false)} /> : null}
      {mapping ? <Mapping resource={mapping} connections={connections.data ?? []} onClose={() => setMapping(null)} /> : null}
    </>
  );
}

function NewConnection({ onClose }: { onClose: () => void }) {
  const { t, locale } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  const [provider, setProvider] = useState("GOOGLE");
  const [json, setJson] = useState("");
  let credentials: unknown = null;
  let badJson = false;
  if (provider === "GOOGLE" && json.trim()) {
    try {
      credentials = JSON.parse(json);
    } catch {
      badJson = true;
    }
  }
  const create = useMutation({
    mutationFn: () => post("calendar-connections", { name: name.trim(), provider, credentials }),
    onSuccess: () => { toast(t("resources.calCreated")); void qc.invalidateQueries({ queryKey: ["calendar-connections"] }); onClose(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const valid = !!name.trim() && (provider !== "GOOGLE" || (!!credentials && !badJson));
  return (
    <Dialog open title={t("resources.calNew")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!valid} busy={create.isPending} onClick={() => create.mutate()}>{t("common.create")}</Button>
      </>
    }>
      <TextInput label={t("resources.calName")} required value={name} onChange={(e) => setName(e.target.value)} />
      <SelectInput label={t("resources.calProvider")} value={provider} onChange={(e) => setProvider(e.target.value)}>
        <option value="GOOGLE">Google</option>
        <option value="MOCK">{enumLabel("MOCK", locale)}</option>
      </SelectInput>
      {provider === "GOOGLE" ? (
        <TextArea label={t("resources.calCredentials")} value={json} autoComplete="off" spellCheck={false}
          onChange={(e) => setJson(e.target.value)} error={badJson ? t("resources.calBadJson") : null} />
      ) : null}
    </Dialog>
  );
}

function Mapping({ resource, connections, onClose }: { resource: Resource; connections: CalendarConnection[]; onClose: () => void }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [mode, setMode] = useState(resource.calendar_mode);
  const live = connections.filter((c) => !c.revoked_at);
  const [connection, setConnection] = useState(live.find((c) => c.id === resource.calendar_connection_id)?.id ?? "");
  const [calendarId, setCalendarId] = useState(resource.external_calendar_id ?? "");
  const external = mode === "EXTERNAL";
  const save = useMutation({
    mutationFn: () => put(`resources/${resource.id}/calendar`, external
      ? { mode, connection_id: connection, external_calendar_id: calendarId.trim() } : { mode }),
    onSuccess: () => { toast(t("resources.calSaved")); void qc.invalidateQueries({ queryKey: ["resources"] }); onClose(); },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Dialog open title={`${t("resources.calMapping")}: ${resource.name}`} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={external && (!connection || !calendarId.trim())} busy={save.isPending} onClick={() => save.mutate()}>{t("common.save")}</Button>
      </>
    }>
      <SelectInput label={t("resources.calMode")} value={mode} onChange={(e) => setMode(e.target.value)}>
        <option value="INTERNAL">{t("resources.calInternal")}</option>
        <option value="EXTERNAL">{t("resources.calExternal")}</option>
      </SelectInput>
      {external ? (
        <>
          <SelectInput label={t("resources.calConnection")} value={connection} onChange={(e) => setConnection(e.target.value)}>
            <option value="">—</option>
            {live.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </SelectInput>
          <TextInput label={t("resources.calId")} value={calendarId} onChange={(e) => setCalendarId(e.target.value)} />
        </>
      ) : null}
    </Dialog>
  );
}
