import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { del, errorMessage, get, post, put } from "../../api/client";
import type { Booking, Department, DepartmentQuota, Member, Page, Resource } from "../../api/types";
import { isWhole } from "../../app/numbers";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { TimeRange } from "../../ui/format";
import { NumberInput } from "../../ui/NumberInput";
import { Badge, Button, Card, ConfirmButton, DataTable, Pagination, Query, SelectInput, useToast } from "../../ui/ui";
import { usePageInRange } from "../../ui/usePageInRange";
import { typeName } from "./common";

const LIMIT = 50;
const MAX_QUOTA = 1000;

export function ApprovalsAndQuotas() {
  const { t } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const manage = s.can("bookings.manage_resources");

  const [offset, setOffset] = useState(0);
  const pendingQ = useQuery({
    queryKey: ["bookings", "pending-approval", offset],
    queryFn: () => get<Page<Booking>>("bookings", { status: "PENDING_APPROVAL", limit: LIMIT, offset }),
  });
  usePageInRange(pendingQ.data?.total, LIMIT, offset, setOffset);
  const membersQ = useQuery({
    queryKey: ["members", "all"],
    queryFn: () => get<Page<Member>>("organizations/current/members", { limit: 200 }),
  });
  const resourcesQ = useQuery({
    queryKey: ["resources", "names"],
    queryFn: () => get<Resource[]>("resources", { include_inactive: true }),
  });
  const deptsQ = useQuery({
    queryKey: ["departments"],
    queryFn: () => get<Department[]>("departments"),
  });
  const quotasQ = useQuery({
    queryKey: ["booking", "quotas"],
    queryFn: () => get<DepartmentQuota[]>("booking/quotas"),
    enabled: manage,
  });

  const decide = useMutation({
    mutationFn: ({ id, verb }: { id: string; verb: "approve" | "reject" }) =>
      post<Booking>(`bookings/${id}/${verb}`, {}),
    onSuccess: (_, v) => {
      toast(t(v.verb === "approve" ? "resources.approved" : "resources.rejected"));
      void qc.invalidateQueries({ queryKey: ["bookings"] });
      void qc.invalidateQueries({ queryKey: ["availability"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const [deptId, setDeptId] = useState("");
  const [maxHours, setMaxHours] = useState("20");
  const [maxActive, setMaxActive] = useState("5");

  const saveQuota = useMutation({
    mutationFn: () =>
      put<DepartmentQuota>("booking/quotas", {
        department_id: deptId,
        max_hours_per_week: maxHours ? Number(maxHours) : null,
        max_active_bookings: maxActive ? Number(maxActive) : null,
      }),
    onSuccess: () => {
      toast(t("resources.quotaSaved"));
      setDeptId("");
      void qc.invalidateQueries({ queryKey: ["booking", "quotas"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const delQuota = useMutation({
    mutationFn: (id: string) => del(`booking/quotas/${id}`),
    onSuccess: () => {
      toast(t("resources.quotaDeleted"));
      void qc.invalidateQueries({ queryKey: ["booking", "quotas"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });

  const resName = (id: string) => resourcesQ.data?.find((r) => r.id === id)?.name ?? id.slice(0, 8);
  const personName = (id: string) => membersQ.data?.items.find((m) => m.user_id === id)?.full_name ?? id.slice(0, 8);
  const quotaOk = isWhole(maxHours, 1, MAX_QUOTA, true) && isWhole(maxActive, 1, MAX_QUOTA, true);
  const quotaEmpty = !maxHours && !maxActive;
  const deptName = (id: string) => deptsQ.data?.find((d) => d.id === id)?.name ?? id.slice(0, 8);

  return (
    <div className="stack">
      <Card title={t("resources.pendingApprovals")}>
        <Query q={pendingQ}>
          {(d) => (
            <>
              <DataTable
                caption={t("resources.pendingApprovals")}
                rows={d.items}
                rowKey={(b) => b.id}
                empty={t("resources.noPendingApprovals")}
                columns={[
                  { header: t("resources.colResource"), cell: (b) => resName(b.resource_id) },
                  { header: t("resources.requester"), cell: (b) => personName(b.user_id) },
                  { header: t("resources.colWhen"), cell: (b) => <TimeRange start={b.starts_at} end={b.ends_at} /> },
                  { header: t("resources.colPurpose"), cell: (b) => b.purpose || "—" },
                  { header: t("resources.colStatus"), cell: (b) => <Badge value={b.status} /> },
                  {
                    header: t("common.actions"),
                    cell: (b) => (
                      <span className="row">
                        {/* Nobody approves the own request; the server refuses it. */}
                        {b.user_id !== s.me.user.id ? (
                          <Button variant="primary" busy={decide.isPending} onClick={() => decide.mutate({ id: b.id, verb: "approve" })}>
                            {t("common.approve")}
                          </Button>
                        ) : null}
                        <Button variant="danger" busy={decide.isPending} onClick={() => decide.mutate({ id: b.id, verb: "reject" })}>
                          {t("common.reject")}
                        </Button>
                      </span>
                    ),
                  },
                ]}
              />
              <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
            </>
          )}
        </Query>
      </Card>

      {manage ? (
        <Card title={t("resources.quotas")}>
          <div className="stack">
            <Query q={quotasQ} empty={(r) => r.length === 0}>
              {(rows) => (
                <DataTable
                  caption={t("resources.quotas")}
                  rows={rows}
                  rowKey={(x) => x.id}
                  columns={[
                    { header: t("admin.department"), cell: (x) => deptName(x.department_id) },
                    { header: t("resources.type"), cell: (x) => x.resource_type ? typeName(t, { resource_type: x.resource_type }) : t("common.all") },
                    { header: t("resources.maxHoursWeek"), numeric: true, cell: (x) => x.max_hours_per_week ?? "—" },
                    { header: t("resources.maxActive"), numeric: true, cell: (x) => x.max_active_bookings ?? "—" },
                    {
                      header: t("common.actions"),
                      cell: (x) => (
                        <ConfirmButton message={t("common.delete")} onConfirm={() => delQuota.mutate(x.id)}>
                          {t("common.delete")}
                        </ConfirmButton>
                      ),
                    },
                  ]}
                />
              )}
            </Query>
            <div className="form-row">
              <SelectInput label={t("admin.department")} value={deptId} onChange={(e) => setDeptId(e.target.value)}>
                <option value="">—</option>
                {(deptsQ.data ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
              </SelectInput>
              <NumberInput label={t("resources.maxHoursWeek")} min={1} max={MAX_QUOTA} optional value={maxHours} onChange={setMaxHours} />
              <NumberInput label={t("resources.maxActive")} min={1} max={MAX_QUOTA} optional value={maxActive} onChange={setMaxActive}
                error={quotaEmpty ? t("resources.quotaEmpty") : null} />
            </div>
            <div>
              <Button variant="primary" disabled={!deptId || !quotaOk || quotaEmpty} busy={saveQuota.isPending} onClick={() => saveQuota.mutate()}>
                {t("resources.saveQuota")}
              </Button>
            </div>
          </div>
        </Card>
      ) : null}
    </div>
  );
}
