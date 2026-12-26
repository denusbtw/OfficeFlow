import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post } from "../../api/client";
import type { Availability, Resource } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { addMinutes, isoToZoned, zonedToIso } from "../../app/time";
import { useI18n } from "../../i18n";
import { Button, Card, Empty, Query, SelectInput, TextInput, useToast } from "../../ui/ui";
import "./resources.css";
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
  const [search, setSearch] = useState("");
  const [availableOnly, setAvailableOnly] = useState(false);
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
    <Card className="resource-find-card">
      <div className="resource-period-toolbar">
        <PeriodFields p={p} />
        <SelectInput label={t("resources.type")} value={type} onChange={(e) => setType(e.target.value)}>
          <ResourceTypeOptions includeAll />
        </SelectInput>
        <TextInput label={t("resources.minCapacity")} type="number" min={1} value={minCap} onChange={(e) => setMinCap(e.target.value)} />
        <TextInput label={t("resources.searchResources")} type="search" value={search} onChange={(e) => setSearch(e.target.value)} />
        <label className="check"><input type="checkbox" checked={availableOnly} onChange={(e) => setAvailableOnly(e.target.checked)} /> {t("resources.availableOnly")}</label>
      </div>
      {p.valid ? (
        <Query q={q} empty={(d) => d.length === 0}>
          {(rows) => {
            const term = search.trim().toLocaleLowerCase();
            const shown = rows.filter(({ resource: r, available }) =>
              (!availableOnly || available) && (!term || [r.name, r.location, r.floor, r.zone, typeName(t,r)].some((part) => part?.toLocaleLowerCase().includes(term))));
            const free = rows.filter((x) => x.available).length;
            return <>
              <div className="resource-results" role="status"><span className="resource-result-dot" aria-hidden="true" />{t("resources.availableCount", { available: free, total: rows.length })}</div>
              {shown.length === 0 ? <Empty /> : <ul className="resource-card-grid" aria-label={t("resources.findAndBook")}>
                {shown.map(({ resource: r, available, remaining_capacity }) => (
                  <li className="resource-availability-card" key={r.id}>
                    <div className="resource-card-head">
                      <div className="resource-type-icon"><ResourceIcon type={r.resource_type} /></div>
                      <span className={"badge badge-" + (available ? "ok" : "bad")}>{available ? t("resources.free") : t("resources.busy")}</span>
                    </div>
                    <div className="resource-card-title"><strong>{r.name}</strong><span className="muted small">{typeName(t, r)}{r.calendar_mode === "EXTERNAL" ? " · " + t("resources.externalCalendar") : ""}</span></div>
                    <dl className="resource-card-meta"><div><dt>{t("resources.colLocation")}</dt><dd>{[r.location, r.floor, r.zone].filter(Boolean).join(" · ") || "-"}</dd></div><div><dt>{t("resources.colCapacity")}</dt><dd>{r.capacity ?? "-"}</dd></div></dl>
                    {r.is_shared_capacity && remaining_capacity != null ? <div className="muted small">{t("resources.placesLeft", { count: remaining_capacity })}</div> : null}
                    <div className="resource-card-action">{available
                      ? <Button variant="primary" onClick={() => setPicked(r)}>{t("resources.book")}</Button>
                      : (r.min_priority ?? 0) > 0 && !s.can("bookings.manage_resources") ? null
                      : <Button busy={wait.isPending && wait.variables?.id === r.id} onClick={() => wait.mutate(r)}>{t("resources.waitlist")}</Button>}</div>
                  </li>
                ))}
              </ul>}
            </>;
          }}
        </Query>
      ) : null}
      {picked ? <BookDialog resource={picked} startIso={p.startIso} endIso={p.endIso} onClose={() => setPicked(null)} /> : null}
    </Card>
  );
}

function ResourceIcon({ type }: { type: string }) {
  const paths: Record<string, string> = {
    ROOM: "M4 20V5h16v15M3 20h18M8 20v-5h8v5M8 9h2m4 0h2",
    WORKSTATION: "M4 4h16v11H4zM12 15v5M8 20h8",
    PARKING: "M5 20V4h8a6 6 0 0 1 0 12H9v4M9 8v4h4a2 2 0 0 0 0-4z",
    EQUIPMENT: "M7 4h10v16H7zM9 8h6m-6 4h6m-6 4h6",
  };
  return <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[type] ?? paths.ROOM} /></svg>;
}
