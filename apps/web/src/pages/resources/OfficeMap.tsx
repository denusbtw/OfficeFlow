import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { get } from "../../api/client";
import type { Availability, Resource } from "../../api/types";
import { useSession } from "../../app/session";
import { useI18n, type MessageKey } from "../../i18n";
import { Button, Card, DataTable, ErrorState, Loading, Query, SelectInput } from "../../ui/ui";
import { ResourceTypeOptions, typeName } from "./common";
import { BookDialog } from "./dialogs";
import { PeriodFields, usePeriod } from "./FindAndBook";

interface FloorPlan { id: string; name: string; floor: string; width: number; height: number }
type NodeState = "free" | "busy" | "inactive" | "unknown";

const STATE_LABEL: Record<NodeState, MessageKey> = {
  free: "resources.free", busy: "resources.busy", inactive: "resources.inactive", unknown: "resources.unknown",
};
const STATE_TONE: Record<NodeState, string> = { free: "ok", busy: "bad", inactive: "neutral", unknown: "neutral" };
const W = 150;
const H = 68;

export function OfficeMap() {
  const { t } = useI18n();
  const s = useSession();
  const manage = s.can("bookings.manage_resources");
  const p = usePeriod();
  const [planId, setPlanId] = useState("");
  const [floorFilter, setFloorFilter] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [booking, setBooking] = useState<Resource | null>(null);
  const [view, setView] = useState<"map" | "list">("map");

  const all = useQuery({
    queryKey: ["resources", "map", manage],
    queryFn: () => get<Resource[]>("resources", { include_inactive: manage }),
  });
  const plans = useQuery({ queryKey: ["floor-plans"], queryFn: () => get<FloorPlan[]>("floor-plans") });
  const avail = useQuery({
    queryKey: ["availability", "map", p.startIso, p.endIso],
    queryFn: () => get<Availability[]>("resources/availability", { from: p.startIso, to: p.endIso }),
    enabled: p.valid,
  });

  const plan = plans.data?.find((x) => x.id === planId) ?? null;
  const floors = [...new Set((all.data ?? []).flatMap((r) => (r.floor ? [r.floor] : [])))].sort();
  const shown = (all.data ?? []).filter((r) =>
    (!plan || r.floor_plan_id === plan.id) && (!floorFilter || r.floor === floorFilter) && (!typeFilter || r.resource_type === typeFilter));

  // Never guess "free": without an answer for this period the state is unknown.
  const known = p.valid && avail.data ? new Map(avail.data.map((a) => [a.resource.id, a.available])) : null;
  const stateOf = (r: Resource): NodeState => {
    if (r.status !== "ACTIVE") return "inactive";
    const free = known?.get(r.id);
    return free === undefined ? "unknown" : free ? "free" : "busy";
  };

  const cols = 4;
  const nodes = shown.map((r, i) => ({
    r,
    state: stateOf(r),
    x: r.map_x ?? 90 + (i % cols) * 185,
    y: r.map_y ?? 70 + Math.floor(i / cols) * 110,
  }));
  const width = plan?.width ?? Math.max(800, ...nodes.map((n) => n.x + W / 2 + 20));
  const height = plan?.height ?? Math.max(360, ...nodes.map((n) => n.y + H / 2 + 20));
  const selected = nodes.find((n) => n.r.id === selectedId) ?? null;

  return (
    <div className="grid-2">
      <Card title={t("resources.map")} actions={
        <div className="row" role="group" aria-label={t("resources.map")}>
          <Button variant={view === "map" ? "primary" : "ghost"} aria-pressed={view === "map"} onClick={() => setView("map")}>{t("resources.viewMap")}</Button>
          <Button variant={view === "list" ? "primary" : "ghost"} aria-pressed={view === "list"} onClick={() => setView("list")}>{t("resources.viewList")}</Button>
        </div>
      }>
        <div className="form-row">
          <PeriodFields p={p} />
          <SelectInput label={t("resources.type")} value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
            <ResourceTypeOptions includeAll />
          </SelectInput>
          {plans.data?.length ? (
            <SelectInput label={t("resources.floorPlan")} value={planId} onChange={(e) => setPlanId(e.target.value)}>
              <option value="">{t("resources.noPlan")}</option>
              {plans.data.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
            </SelectInput>
          ) : null}
          {floors.length ? (
            <SelectInput label={t("resources.floor")} value={floorFilter} onChange={(e) => setFloorFilter(e.target.value)}>
              <option value="">{t("common.all")}</option>
              {floors.map((f) => <option key={f} value={f}>{f}</option>)}
            </SelectInput>
          ) : null}
        </div>
        <div className="map-legend">
          {(Object.keys(STATE_LABEL) as NodeState[]).map((x) => (
            <span key={x}><span className={`map-dot ${x}`} />{t(STATE_LABEL[x])}</span>
          ))}
        </div>
        {p.valid && avail.isPending ? <Loading /> : null}
        {p.valid && avail.error ? <ErrorState error={avail.error} onRetry={() => avail.refetch()} /> : null}
        <Query q={all} empty={() => nodes.length === 0}>
          {() => view === "list" ? (
            <DataTable caption={t("resources.map")} rows={nodes} rowKey={(n) => n.r.id} columns={[
              { header: t("resources.colName"), cell: (n) => n.r.name },
              { header: t("resources.colType"), cell: (n) => typeName(t, n.r) },
              { header: t("resources.colFloorZone"), cell: (n) => [n.r.floor, n.r.zone].filter(Boolean).join(" / ") || "—" },
              { header: t("resources.status"), cell: (n) => <span className={`badge badge-${STATE_TONE[n.state]}`}>{t(STATE_LABEL[n.state])}</span> },
              {
                header: t("common.actions"),
                cell: (n) => (
                  <span className="row">
                    <Button variant="ghost" onClick={() => setSelectedId(n.r.id)}>{t("resources.inspector")}</Button>
                    {n.state === "free" && s.can("bookings.create") ? (
                      <Button variant="primary" onClick={() => setBooking(n.r)}>{t("resources.book")}</Button>
                    ) : null}
                  </span>
                ),
              },
            ]} />
          ) : (
            <div className="map-wrap">
              <svg className="office-map" viewBox={`0 0 ${width} ${height}`} role="group" aria-label={t("resources.map")}>
                <rect className="map-floor" x="8" y="8" width={width - 16} height={height - 16} rx="12" />
                {nodes.map(({ r, state, x, y }) => (
                  <g key={r.id} className={`map-node map-${state}${r.id === selectedId ? " map-selected" : ""}`}
                    role="button" tabIndex={0} aria-pressed={r.id === selectedId}
                    aria-label={t("resources.nodeLabel", { name: r.name, state: t(STATE_LABEL[state]) })}
                    onClick={() => setSelectedId(r.id)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setSelectedId(r.id);
                      }
                    }}>
                    <rect x={x - W / 2} y={y - H / 2} width={W} height={H} rx="10" />
                    <text x={x} y={y - 6} textAnchor="middle" fontSize="13" fontWeight="600">{r.name.slice(0, 18)}</text>
                    <text x={x} y={y + 12} textAnchor="middle" fontSize="11">
                      {typeName(t, r)}{r.capacity ? ` · ${r.capacity}` : ""}
                    </text>
                    {/* State in words, so colour is not the only signal. */}
                    <text x={x} y={y + 26} textAnchor="middle" fontSize="10">{t(STATE_LABEL[state])}</text>
                  </g>
                ))}
              </svg>
            </div>
          )}
        </Query>
      </Card>
      <Card title={selected ? selected.r.name : t("resources.inspector")}>
        {selected ? (
          <div className="stack">
            <dl className="dl">
              <dt>{t("resources.status")}</dt><dd>{t(STATE_LABEL[selected.state])}</dd>
              <dt>{t("resources.type")}</dt><dd>{typeName(t, selected.r)}</dd>
              <dt>{t("resources.location")}</dt><dd>{selected.r.location ?? "—"}</dd>
              <dt>{t("resources.colFloorZone")}</dt><dd>{[selected.r.floor, selected.r.zone].filter(Boolean).join(" / ") || "—"}</dd>
              <dt>{t("resources.capacity")}</dt><dd>{selected.r.capacity ?? "—"}</dd>
              <dt>{t("resources.maxBooking")}</dt><dd>{t("resources.minutes", { count: selected.r.max_booking_minutes })}</dd>
            </dl>
            {selected.r.description ? <p className="small muted">{selected.r.description}</p> : null}
            {selected.state === "free" && s.can("bookings.create") ? (
              <Button variant="primary" onClick={() => setBooking(selected.r)}>{t("resources.book")}</Button>
            ) : null}
          </div>
        ) : (
          <p className="muted">{t("resources.mapHint")}</p>
        )}
      </Card>
      {booking ? <BookDialog resource={booking} startIso={p.startIso} endIso={p.endIso} onClose={() => setBooking(null)} /> : null}
    </div>
  );
}
