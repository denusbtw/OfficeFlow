import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage, get, post } from "../../api/client";
import { isWhole } from "../../app/numbers";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { NumberInput } from "../../ui/NumberInput";
import { Button, Card, DataTable, Dialog, Forbidden, PageHeader, Query, TextInput, useToast } from "../../ui/ui";

interface FloorPlan { id: string; name: string; floor: string; width: number; height: number }

export function FloorPlans() {
  const { t } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const [adding, setAdding] = useState(false);
  const [f, setF] = useState({ name: "", floor: "", width: "1000", height: "600" });
  const q = useQuery({ queryKey: ["floor-plans"], queryFn: () => get<FloorPlan[]>("floor-plans") });
  const create = useMutation({
    mutationFn: () => post("floor-plans", { name: f.name.trim(), floor: f.floor, width: Number(f.width), height: Number(f.height) }),
    onSuccess: () => {
      toast(t("resources.planCreated"));
      setAdding(false);
      setF({ name: "", floor: "", width: "1000", height: "600" });
      void qc.invalidateQueries({ queryKey: ["floor-plans"] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  if (!s.can("bookings.manage_resources")) return <Forbidden />;
  const valid = !!f.name.trim() && isWhole(f.width, 100, 20000) && isWhole(f.height, 100, 20000);
  return (
    <>
      <PageHeader title={t("resources.floorPlans")} actions={<Button variant="primary" onClick={() => setAdding(true)}>{t("resources.newPlan")}</Button>} />
      <Card>
        <Query q={q}>
          {(rows) => (
            <DataTable caption={t("resources.floorPlans")} rows={rows} rowKey={(x) => x.id} columns={[
              { header: t("resources.planName"), cell: (x) => x.name },
              { header: t("resources.floor"), cell: (x) => x.floor || "—" },
              { header: t("resources.colSize"), cell: (x) => `${x.width} × ${x.height}` },
            ]} />
          )}
        </Query>
      </Card>
      <Dialog open={adding} title={t("resources.newPlan")} onClose={() => setAdding(false)} footer={
        <>
          <Button onClick={() => setAdding(false)}>{t("common.cancel")}</Button>
          <Button variant="primary" disabled={!valid} busy={create.isPending} onClick={() => create.mutate()}>{t("common.create")}</Button>
        </>
      }>
        <TextInput label={t("resources.planName")} required maxLength={200} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        <TextInput label={t("resources.floor")} maxLength={50} value={f.floor} onChange={(e) => setF({ ...f, floor: e.target.value })} />
        <div className="form-row">
          <NumberInput label={t("resources.planWidth")} min={100} max={20000} value={f.width} onChange={(width) => setF({ ...f, width })} />
          <NumberInput label={t("resources.planHeight")} min={100} max={20000} value={f.height} onChange={(height) => setF({ ...f, height })} />
        </div>
      </Dialog>
    </>
  );
}
