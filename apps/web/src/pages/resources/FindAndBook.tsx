import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post } from "../../api/client";
import type { Availability, Resource } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { addMinutes, isoToZoned, zonedToIso } from "../../app/time";
import { useI18n } from "../../i18n";
import { Button, Card, DataTable, Query, SelectInput, TextInput, useToast } from "../../ui/ui";
import { ResourceTypeOptions, typeName } from "./common";
import { BookDialog } from "./dialogs";

/** An hour that can still be booked: today from 10:00 or the next full hour, else tomorrow. */
export function firstPeriod(tz: string, now = new Date()) {
  const [date, time] = isoToZoned(now.toISOString(), tz).split("T");
  const hour = Math.max(10, Number(time.slice(0, 2)) + 1);
  if (hour < 19) return { date, from: `${hour}:00`, to: `${hour + 1}:00` };
  const tomorrow = isoToZoned(addMinutes(zonedToIso(`${date}T12:00`, tz), 24 * 60), tz).slice(0, 10);
  return { date: tomorrow, from: "10:00", to: "11:00" };
}

export function usePeriod() {
  const { tz } = useOrgFormat();
  const [first] = useState(() => firstPeriod(tz));
  const [date, setDate] = useState(first.date);
  const [from, setFrom] = useState(first.from);
  const [to, setTo] = useState(first.to);
  // A cleared input gives "" from zonedToIso: the period is then simply not valid.
  const startIso = date && from ? zonedToIso(`${date}T${from}`, tz) : "";
  const endIso = date && to ? zonedToIso(`${date}T${to}`, tz) : "";
  const complete = !!startIso && !!endIso;
  return { tz, date, setDate, from, setFrom, to, setTo, startIso, endIso, complete, valid: complete && endIso > startIso };
}

export function PeriodFields({ p }: { p: ReturnType<typeof usePeriod> }) {
  const { t } = useI18n();
  return (
    <>
      <TextInput label={t("resources.date")} type="date" value={p.date} onChange={(e) => p.setDate(e.target.value)} />
      <TextInput label={t("resources.from", { tz: p.tz })} type="time" value={p.from} onChange={(e) => p.setFrom(e.target.value)} />
      <TextInput label={t("resources.to")} type="time" value={p.to} onChange={(e) => p.setTo(e.target.value)}
        error={p.valid ? null : p.complete ? t("resources.endAfterStart") : t("resources.pickTime")} />
    </>
  );
}

export function FindAndBook() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const s = useSession();
  const p = usePeriod();
  const [type, setType] = useState("ROOM");
  const [minCap, setMinCap] = useState("");
  const [picked, setPicked] = useState<Resource | null>(null);
  const q = useQuery({
    queryKey: ["availability", p.startIso, p.endIso, type, minCap],
    queryFn: () => get<Availability[]>("resources/availability", {
      from: p.startIso, to: p.endIso, resource_type: type || undefined, min_capacity: minCap || undefined,
    }),
    enabled: p.valid,
  });
  const wait = useMutation({
    mutationFn: (r: Resource) => post(`resources/${r.id}/waitlist`, { starts_at: p.startIso, ends_at: p.endIso }),
    onSuccess: () => {
      toast(t("resources.waitlistJoined"));
      void qc.invalidateQueries({ queryKey: ["waitlist"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Card>
      <div className="form-row">
        <PeriodFields p={p} />
        <SelectInput label={t("resources.type")} value={type} onChange={(e) => setType(e.target.value)}>
          <ResourceTypeOptions includeAll />
        </SelectInput>
        <TextInput label={t("resources.minCapacity")} type="number" min={1} value={minCap} onChange={(e) => setMinCap(e.target.value)} />
      </div>
      {p.valid ? (
        <Query q={q} empty={(d) => d.length === 0}>
          {(rows) => (
            <DataTable caption={t("resources.findAndBook")} rows={rows} rowKey={(x) => x.resource.id} columns={[
              {
                header: t("resources.colResource"),
                cell: ({ resource: r }) => <>{r.name}{r.calendar_mode === "EXTERNAL" ? <span className="muted small"> · {t("resources.externalCalendar")}</span> : null}</>,
              },
              { header: t("resources.colType"), cell: ({ resource: r }) => typeName(t, r) },
              { header: t("resources.colLocation"), cell: ({ resource: r }) => [r.location, r.floor, r.zone].filter(Boolean).join(" · ") || "—" },
              { header: t("resources.colCapacity"), cell: ({ resource: r }) => r.capacity ?? "—", numeric: true },
              {
                header: t("resources.colAvailability"),
                cell: ({ resource: r, available, remaining_capacity }) => (
                  <>
                    <span className={`badge badge-${available ? "ok" : "bad"}`}>{available ? t("resources.free") : t("resources.busy")}</span>
                    {r.is_shared_capacity && remaining_capacity != null ? <span className="muted small"> {t("resources.placesLeft", { count: remaining_capacity })}</span> : null}
                  </>
                ),
              },
              {
                header: t("common.actions"),
                cell: ({ resource: r, available }) => available
                  ? <Button variant="primary" onClick={() => setPicked(r)}>{t("resources.book")}</Button>
                  : (r.min_priority ?? 0) > 0 && !s.can("bookings.manage_resources") ? null // the list takes no priority
                  : <Button busy={wait.isPending && wait.variables?.id === r.id} onClick={() => wait.mutate(r)}>{t("resources.waitlist")}</Button>,
              },
            ]} />
          )}
        </Query>
      ) : null}
      {picked ? <BookDialog resource={picked} startIso={p.startIso} endIso={p.endIso} onClose={() => setPicked(null)} /> : null}
    </Card>
  );
}
