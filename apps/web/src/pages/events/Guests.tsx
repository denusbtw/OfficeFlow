import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post } from "../../api/client";
import type { EventGuest, EventT } from "../../api/types";
import { useI18n } from "../../i18n";
import { Badge, Button, Card, DataTable, Dialog, Query, TextInput, useToast } from "../../ui/ui";

export function Guests({ ev, canAdd, canCheckIn }: { ev: EventT; canAdd: boolean; canCheckIn: boolean }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [adding, setAdding] = useState(false);
  const [f, setF] = useState({ full_name: "", email: "", company: "" });
  const key = ["event", ev.id, "guests"];
  const q = useQuery({ queryKey: key, queryFn: () => get<EventGuest[]>(`events/${ev.id}/guests`) });
  const add = useMutation({
    mutationFn: () => post(`events/${ev.id}/guests`, { full_name: f.full_name.trim(), email: f.email || null, company: f.company || null }),
    onSuccess: () => {
      setAdding(false);
      setF({ full_name: "", email: "", company: "" });
      void qc.invalidateQueries({ queryKey: key });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const checkIn = useMutation({
    mutationFn: (id: string) => post(`events/${ev.id}/guests/${id}/check-in`),
    onSuccess: () => void qc.invalidateQueries({ queryKey: key }),
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card title={t("events.guests")} actions={canAdd ? <Button onClick={() => setAdding(true)}>{t("events.addGuest")}</Button> : null}>
      <Query q={q}>
        {(rows) => (
          <DataTable caption={t("events.guests")} rows={rows} rowKey={(g) => g.id} empty={t("events.noGuests")} columns={[
            { header: t("events.colName"), cell: (g) => g.full_name },
            { header: t("events.colCompany"), cell: (g) => g.company ?? "—" },
            { header: t("events.colEmail"), cell: (g) => g.email ?? "—" },
            { header: t("common.status"), cell: (g) => <Badge value={g.status} /> },
            ...(canCheckIn ? [{
              header: t("common.actions"),
              cell: (g: EventGuest) => g.status === "INVITED" ? (
                <Button busy={checkIn.isPending && checkIn.variables === g.id} onClick={() => checkIn.mutate(g.id)}>{t("events.guestCheckIn")}</Button>
              ) : null,
            }] : []),
          ]} />
        )}
      </Query>
      <Dialog open={adding} title={t("events.addGuest")} onClose={() => setAdding(false)} footer={
        <>
          <Button onClick={() => setAdding(false)}>{t("common.cancel")}</Button>
          <Button variant="primary" disabled={!f.full_name.trim()} busy={add.isPending} onClick={() => add.mutate()}>{t("common.add")}</Button>
        </>
      }>
        <TextInput label={t("events.guestName")} required value={f.full_name} onChange={(e) => setF({ ...f, full_name: e.target.value })} />
        <TextInput label={t("events.guestEmail")} type="email" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} />
        <TextInput label={t("events.guestCompany")} value={f.company} onChange={(e) => setF({ ...f, company: e.target.value })} />
      </Dialog>
    </Card>
  );
}
