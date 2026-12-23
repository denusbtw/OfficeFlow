import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, patch, post } from "../../api/client";
import type { Resource, WaitEntry } from "../../api/types";
import { isWhole } from "../../app/numbers";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { TimeRange } from "../../ui/format";
import { NumberInput } from "../../ui/NumberInput";
import { Badge, Button, Card, DataTable, Dialog, Empty, Query, SelectInput, TextInput, useToast } from "../../ui/ui";
import { ResourceTypeOptions, typeName } from "./common";

interface FloorPlan { id: string; name: string }

export function Catalog() {
  const { t } = useI18n();
  const s = useSession();
  const manage = s.can("bookings.manage_resources");
  const [editing, setEditing] = useState<Resource | "new" | null>(null);
  const [queue, setQueue] = useState<Resource | null>(null);
  const [search, setSearch] = useState("");
  const q = useQuery({
    queryKey: ["resources", "catalog", manage],
    queryFn: () => get<Resource[]>("resources", { include_inactive: manage }),
  });
  return (
    <Card title={t("resources.catalog")} className="resource-catalog-card" actions={manage ? <Button variant="primary" onClick={() => setEditing("new")}>{t("resources.add")}</Button> : null}>
      <div className="resource-catalog-search"><TextInput label={t("resources.searchResources")} type="search" value={search} onChange={(e) => setSearch(e.target.value)} /></div>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <DataTable caption={t("resources.catalog")} rows={rows.filter((r) => !search.trim() || [r.name,r.location,r.floor,r.zone,typeName(t,r)].some((v) => v?.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase())))} rowKey={(r) => r.id} columns={[
            { header: t("resources.colName"), cell: (r) => r.name },
            { header: t("resources.colType"), cell: (r) => typeName(t, r) },
            { header: t("resources.colLocation"), cell: (r) => r.location ?? "—" },
            { header: t("resources.colFloorZone"), cell: (r) => [r.floor, r.zone].filter(Boolean).join(" / ") || "—" },
            { header: t("resources.colCapacity"), cell: (r) => r.capacity ?? "—", numeric: true },
            { header: t("resources.colMax"), cell: (r) => t("resources.minutes", { count: r.max_booking_minutes }) },
            { header: t("resources.colCalendar"), cell: (r) => r.calendar_mode === "EXTERNAL" ? t("resources.calExternal") : t("resources.calInternal") },
            { header: t("resources.colStatus"), cell: (r) => <Badge value={r.status} /> },
            {
              header: t("common.actions"),
              cell: (r) => (
                <div className="row">
                  <Button variant="ghost" onClick={() => setQueue(r)}>{t("resources.viewWaitlist")}</Button>
                  {manage ? <Button onClick={() => setEditing(r)}>{t("common.edit")}</Button> : null}
                </div>
              ),
            },
          ]} />
        )}
      </Query>
      {editing ? <ResourceDialog resource={editing === "new" ? null : editing} onClose={() => setEditing(null)} /> : null}
      {queue ? <WaitlistDialog resource={queue} onClose={() => setQueue(null)} /> : null}
    </Card>
  );
}

function WaitlistDialog({ resource, onClose }: { resource: Resource; onClose: () => void }) {
  const { t } = useI18n();
  const q = useQuery({
    queryKey: ["resources", resource.id, "waitlist"],
    queryFn: () => get<WaitEntry[]>(`resources/${resource.id}/waitlist`),
  });
  return (
    <Dialog open title={t("resources.waitlistFor", { name: resource.name })} onClose={onClose}>
      <Query q={q}>
        {(rows) => rows.length === 0 ? <Empty>{t("resources.waitlistEmpty")}</Empty> : (
          <ul className="list">
            {rows.map((w) => <li key={w.id}><TimeRange start={w.starts_at} end={w.ends_at} /> <Badge value={w.status} /> {w.purpose}</li>)}
          </ul>
        )}
      </Query>
    </Dialog>
  );
}

/** Ranges of the server for the numeric fields. */
const LIMITS = { map: [0, 20000], capacity: [1, 10000], max: [5, 10080], priority: [0, 100] } as const;

const num = (v: string) => (v ? Number(v) : null);

function ResourceDialog({ resource, onClose }: { resource: Resource | null; onClose: () => void }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [f, setF] = useState({
    name: resource?.name ?? "", resource_type: resource?.resource_type ?? "ROOM", custom_type: resource?.custom_type ?? "",
    location: resource?.location ?? "", floor: resource?.floor ?? "", zone: resource?.zone ?? "",
    floor_plan_id: resource?.floor_plan_id ?? "", map_x: String(resource?.map_x ?? ""), map_y: String(resource?.map_y ?? ""),
    capacity: String(resource?.capacity ?? ""), shared: resource?.is_shared_capacity ?? false,
    max: String(resource?.max_booking_minutes ?? 480), description: resource?.description ?? "",
    requires_approval: resource?.requires_approval ?? false, min_priority: String(resource?.min_priority ?? 0),
    status: resource?.status ?? "ACTIVE",
  });
  const plans = useQuery({ queryKey: ["floor-plans"], queryFn: () => get<FloorPlan[]>("floor-plans") });
  const custom = f.resource_type === "CUSTOM";
  const sharedOk = !f.shared || !!f.capacity;
  const numbersOk = isWhole(f.map_x, ...LIMITS.map, true) && isWhole(f.map_y, ...LIMITS.map, true)
    && isWhole(f.capacity, ...LIMITS.capacity, true) && isWhole(f.max, ...LIMITS.max) && isWhole(f.min_priority, ...LIMITS.priority);
  const valid = numbersOk && !!f.name.trim() && sharedOk && (resource != null || !custom || !!f.custom_type.trim());
  const save = useMutation({
    mutationFn: () => {
      const body = {
        name: f.name.trim(), location: f.location || null, floor: f.floor || null, zone: f.zone || null,
        floor_plan_id: f.floor_plan_id || null, map_x: num(f.map_x), map_y: num(f.map_y), capacity: num(f.capacity),
        is_shared_capacity: f.shared, max_booking_minutes: Number(f.max), description: f.description,
        requires_approval: f.requires_approval, min_priority: Number(f.min_priority),
        ...(custom && f.custom_type.trim() ? { custom_type: f.custom_type.trim() } : {}),
      };
      return resource ? patch<Resource>(`resources/${resource.id}`, { ...body, status: f.status })
        : post<Resource>("resources", { ...body, resource_type: f.resource_type });
    },
    onSuccess: () => {
      toast(resource ? t("common.saved") : t("resources.added"));
      void qc.invalidateQueries({ queryKey: ["resources"] });
      void qc.invalidateQueries({ queryKey: ["availability"] });
      onClose();
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <Dialog open title={resource ? t("resources.edit", { name: resource.name }) : t("resources.add")} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={!valid} busy={save.isPending} onClick={() => save.mutate()}>{resource ? t("common.save") : t("common.add")}</Button>
      </>
    }>
      <TextInput label={t("resources.name")} required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
      {resource ? (
        <SelectInput label={t("common.status")} value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
          <option value="ACTIVE">{t("resources.active")}</option>
          <option value="INACTIVE">{t("resources.inactive")}</option>
        </SelectInput>
      ) : (
        <SelectInput label={t("resources.type")} value={f.resource_type} onChange={(e) => setF({ ...f, resource_type: e.target.value })}>
          <ResourceTypeOptions />
        </SelectInput>
      )}
      {custom ? <TextInput label={t("resources.customType")} required maxLength={64} value={f.custom_type} onChange={(e) => setF({ ...f, custom_type: e.target.value })} /> : null}
      <TextInput label={t("resources.location")} value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} />
      <div className="form-row">
        <TextInput label={t("resources.floor")} value={f.floor} onChange={(e) => setF({ ...f, floor: e.target.value })} />
        <TextInput label={t("resources.zone")} value={f.zone} onChange={(e) => setF({ ...f, zone: e.target.value })} />
      </div>
      {plans.data?.length ? (
        <SelectInput label={t("resources.floorPlan")} value={f.floor_plan_id} onChange={(e) => setF({ ...f, floor_plan_id: e.target.value })}>
          <option value="">{t("common.none")}</option>
          {plans.data.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
        </SelectInput>
      ) : null}
      <div className="form-row">
        <NumberInput label={t("resources.mapX")} min={LIMITS.map[0]} max={LIMITS.map[1]} optional value={f.map_x} onChange={(map_x) => setF({ ...f, map_x })} />
        <NumberInput label={t("resources.mapY")} min={LIMITS.map[0]} max={LIMITS.map[1]} optional value={f.map_y} onChange={(map_y) => setF({ ...f, map_y })} />
      </div>
      <div className="form-row">
        <NumberInput label={t("resources.capacity")} min={LIMITS.capacity[0]} max={LIMITS.capacity[1]} optional value={f.capacity} onChange={(capacity) => setF({ ...f, capacity })}
          error={sharedOk ? null : t("resources.sharedNeedsCapacity")} />
        <NumberInput label={t("resources.maxMinutes")} min={LIMITS.max[0]} max={LIMITS.max[1]} value={f.max} onChange={(max) => setF({ ...f, max })} />
      </div>
      <label className="check"><input type="checkbox" checked={f.shared} onChange={(e) => setF({ ...f, shared: e.target.checked })} /> {t("resources.shared")}</label>
      <label className="check"><input type="checkbox" checked={f.requires_approval} onChange={(e) => setF({ ...f, requires_approval: e.target.checked })} /> {t("resources.requiresApproval")}</label>
      <NumberInput label={t("resources.minPriority")} min={0} max={100} value={f.min_priority} onChange={(min_priority) => setF({ ...f, min_priority })} />
      <TextInput label={t("resources.description")} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
    </Dialog>
  );
}
