import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { errorMessage, get, post } from "../../api/client";
import type { BudgetUtilization, Category, FinanceRequest, Page } from "../../api/types";
import { useOrgFormat, useSession } from "../../app/session";
import { todayIn } from "../../app/time";
import { useI18n } from "../../i18n";
import { DateOnly, DateTime, Money } from "../../ui/format";
import {
  Badge, Button, Card, ConfirmButton, Dialog, PageHeader, Pagination, Query, SelectInput, Tabs, TextArea, TextInput, useToast,
} from "../../ui/ui";

type Tab = "mine" | "inbox" | "all" | "budgets";
const LIMIT = 20;

/** Parses a user-typed amount ("1 250,50" or "1250.5") into minor units; null when invalid. */
export function parseAmount(text: string): number | null {
  const norm = text.replace(/\s/g, "").replace(",", ".");
  if (!/^\d+(\.\d{1,2})?$/.test(norm)) return null;
  const minor = Math.round(Number(norm) * 100);
  return minor > 0 ? minor : null;
}

export function Finance() {
  const { t } = useI18n();
  const s = useSession();
  const [tab, setTab] = useState<Tab>(s.can("finance.approve") ? "inbox" : "mine");
  const [creating, setCreating] = useState(false);
  const tabs: { id: Tab; label: string }[] = [
    { id: "mine", label: "My requests" },
    ...(s.can("finance.approve") ? [{ id: "inbox" as Tab, label: t("finance.inbox") }] : []),
    ...(s.can("finance.view_reports") ? [{ id: "all" as Tab, label: "All requests" }, { id: "budgets" as Tab, label: t("finance.budgets") }] : []),
  ];
  return (
    <>
      <PageHeader title={t("finance.title")}
        actions={s.can("finance.create_request") ? <Button variant="primary" onClick={() => setCreating(true)}>{t("finance.new")}</Button> : null} />
      <Tabs label="Finance" tabs={tabs} value={tab} onChange={setTab} />
      {tab === "budgets" ? <Budgets /> : <RequestList key={tab} mode={tab} />}
      {creating ? <NewRequest onClose={() => setCreating(false)} /> : null}
    </>
  );
}

function RequestList({ mode }: { mode: "mine" | "inbox" | "all" }) {
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState("");
  const q = useQuery({
    queryKey: ["finance", "requests", mode, status, offset],
    queryFn: () => get<Page<FinanceRequest>>("finance/requests", {
      mine: mode === "mine" || undefined, awaiting_my_approval: mode === "inbox" || undefined,
      status: status || undefined, limit: LIMIT, offset,
    }),
  });
  return (
    <Card>
      {mode !== "inbox" ? (
        <label>Status{" "}
          <select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            {["", "DRAFT", "PENDING_APPROVAL", "PARTIALLY_APPROVED", "APPROVED", "REJECTED", "COMPLETED", "CANCELLED"].map((x) => (
              <option key={x} value={x}>{x ? x.replaceAll("_", " ").toLowerCase() : "all"}</option>
            ))}
          </select>
        </label>
      ) : null}
      <Query q={q} empty={(d) => d.items.length === 0}>
        {(d) => (
          <>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Title</th><th>Amount</th><th>Expected</th><th>Status</th><th>Submitted</th></tr></thead>
                <tbody>
                  {d.items.map((r) => (
                    <tr key={r.id}>
                      <td><Link to={`/finance/${r.id}`}>{r.title}</Link></td>
                      <td><Money minor={r.estimated_amount_minor} currency={r.currency} /></td>
                      <td><DateOnly iso={r.expected_on} /></td>
                      <td><Badge value={r.status} /></td>
                      <td><DateTime iso={r.submitted_at} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination total={d.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </Query>
    </Card>
  );
}

function NewRequest({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const nav = useNavigate();
  const { tz, currency } = useOrgFormat();
  const cats = useQuery({ queryKey: ["finance", "categories"], queryFn: () => get<Category[]>("finance/categories") });
  const [f, setF] = useState({ title: "", description: "", kind: "PURCHASE", category: "", amount: "", expected: todayIn(tz), submit: true });
  const [key] = useState(() => crypto.randomUUID());
  const amount = parseAmount(f.amount);
  const create = useMutation({
    mutationFn: async () => {
      const r = await post<FinanceRequest>("finance/requests", {
        title: f.title.trim(), description: f.description, kind: f.kind, category_id: f.category,
        estimated_amount_minor: amount, expected_on: f.expected, currency,
      }, { headers: { "Idempotency-Key": `fin-${key}` } });
      return f.submit ? post<FinanceRequest>(`finance/requests/${r.id}/submit`) : r;
    },
    onSuccess: (r) => {
      toast(f.submit ? "Submitted for approval" : "Draft saved");
      void qc.invalidateQueries({ queryKey: ["finance"] });
      onClose();
      void nav(`/finance/${r.id}`);
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const ok = f.title.trim() && f.category && amount !== null && f.expected;
  return (
    <Dialog open title="New expense request" onClose={onClose} footer={
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!ok} busy={create.isPending} onClick={() => create.mutate()}>{f.submit ? "Create and submit" : "Save draft"}</Button>
      </>
    }>
      <TextInput label="Title" value={f.title} maxLength={200} onChange={(e) => setF({ ...f, title: e.target.value })} />
      <TextArea label="Description" value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />
      <SelectInput label="Kind" value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>
        <option value="PURCHASE">Purchase</option><option value="REIMBURSEMENT">Reimbursement</option>
      </SelectInput>
      <SelectInput label="Category" value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })}>
        <option value="">—</option>
        {(cats.data ?? []).filter((c) => !c.archived).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
      </SelectInput>
      <TextInput label={`Amount (${currency})`} inputMode="decimal" value={f.amount} onChange={(e) => setF({ ...f, amount: e.target.value })}
        error={f.amount && amount === null ? "Enter a positive amount with at most two decimals." : null} />
      <TextInput label="Expected on" type="date" value={f.expected} onChange={(e) => setF({ ...f, expected: e.target.value })} />
      <label className="check"><input type="checkbox" checked={f.submit} onChange={(e) => setF({ ...f, submit: e.target.checked })} /> Submit for approval now</label>
    </Dialog>
  );
}

function Budgets() {
  const q = useQuery({ queryKey: ["finance", "budgets"], queryFn: () => get<BudgetUtilization[]>("finance/reports/budgets") });
  return (
    <Card>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Budget</th><th>Period</th><th>Limit</th><th>Committed</th><th>Actual</th><th>Remaining</th><th>Used</th></tr></thead>
              <tbody>
                {rows.map((b) => (
                  <tr key={b.id}>
                    <td>{b.name}</td>
                    <td><DateOnly iso={b.period_start} /> – <DateOnly iso={b.period_end} /></td>
                    <td><Money minor={b.limit_minor} currency={b.currency} /></td>
                    <td><Money minor={b.committed_minor} currency={b.currency} /></td>
                    <td><Money minor={b.actual_minor} currency={b.currency} /></td>
                    <td><Money minor={b.remaining_minor} currency={b.currency} /></td>
                    <td style={{ minWidth: 120 }}>
                      <div className={`bar ${b.utilization_percent > 100 ? "over" : ""}`} role="meter" aria-valuemin={0} aria-valuemax={100}
                        aria-valuenow={Math.round(b.utilization_percent)} aria-label={`${b.name} used`}>
                        <span style={{ width: `${Math.min(100, b.utilization_percent)}%` }} />
                      </div>
                      <span className="small num">{b.utilization_percent.toFixed(0)}%</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Query>
    </Card>
  );
}

interface ExpenseRecord { id: string; amount_minor: number; currency: string; incurred_on: string; note: string; created_at: string }

export function FinanceRequestPage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: ["finance", "request", id], queryFn: () => get<FinanceRequest>(`finance/requests/${id}`) });
  return <Query q={q}>{(r) => <RequestView r={r} />}</Query>;
}

function RequestView({ r }: { r: FinanceRequest }) {
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const { tz } = useOrgFormat();
  const [rejecting, setRejecting] = useState(false);
  const [comment, setComment] = useState("");
  const [recording, setRecording] = useState(false);
  const [exp, setExp] = useState({ amount: "", on: todayIn(tz), note: "" });
  const mine = r.requester_user_id === s.me.user.id;
  const financeAdmin = s.canOrgWide("finance.manage_policies");
  const pendingStep = (r.steps ?? []).find((x) => x.round === r.approval_round && x.status === "PENDING");
  const canDecide = !!pendingStep && !mine && s.can("finance.approve");
  const expenses = useQuery({
    queryKey: ["finance", "request", r.id, "expenses"],
    queryFn: () => get<ExpenseRecord[]>(`finance/requests/${r.id}/expenses`),
    enabled: ["APPROVED", "COMPLETED"].includes(r.status),
  });
  const done = (u: FinanceRequest, msg: string) => {
    qc.setQueryData(["finance", "request", r.id], u);
    void qc.invalidateQueries({ queryKey: ["finance", "requests"] });
    toast(msg);
  };
  const act = useMutation({
    mutationFn: ({ action, body }: { action: string; body?: unknown }) => post<FinanceRequest>(`finance/requests/${r.id}/${action}`, body),
    onSuccess: (u, v) => {
      done(u, `${v.action}: ${u.status.replaceAll("_", " ").toLowerCase()}`);
      setRejecting(false);
      setComment("");
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  const record = useMutation({
    mutationFn: () => post(`finance/requests/${r.id}/expenses`, {
      amount_minor: parseAmount(exp.amount), currency: r.currency, incurred_on: exp.on, note: exp.note,
    }),
    onSuccess: () => {
      toast("Expense recorded");
      setRecording(false);
      void qc.invalidateQueries({ queryKey: ["finance", "request", r.id] });
    },
    onError: (e) => toast(errorMessage(e), "bad"),
  });
  return (
    <>
      <PageHeader title={r.title} actions={
        <>
          {canDecide ? <Button variant="primary" busy={act.isPending} onClick={() => act.mutate({ action: "approve", body: comment ? { comment } : undefined })}>Approve</Button> : null}
          {canDecide ? <Button variant="danger" onClick={() => setRejecting(true)}>Reject</Button> : null}
          {mine && r.status === "DRAFT" ? <Button variant="primary" busy={act.isPending} onClick={() => act.mutate({ action: "submit" })}>Submit</Button> : null}
          {mine && r.status === "REJECTED" ? <Button busy={act.isPending} onClick={() => act.mutate({ action: "revise" })}>Return to draft</Button> : null}
          {(mine || financeAdmin) && r.status === "APPROVED" ? <Button onClick={() => setRecording(true)}>Record expense</Button> : null}
          {(mine || financeAdmin) && r.status === "APPROVED" && r.actual_amount_minor > 0
            ? <Button busy={act.isPending} onClick={() => act.mutate({ action: "complete" })}>Complete</Button> : null}
          {(mine || financeAdmin) && ["DRAFT", "PENDING_APPROVAL", "PARTIALLY_APPROVED", "REJECTED", "APPROVED"].includes(r.status)
            ? <ConfirmButton message="Cancel this request?" onConfirm={() => act.mutate({ action: "cancel" })}>Cancel request</ConfirmButton> : null}
        </>
      }>
        <div className="row"><Badge value={r.status} /><span className="muted">{r.kind.toLowerCase()}</span></div>
      </PageHeader>
      {r.status_reason ? <div className="notice warn">{r.status_reason}</div> : null}
      <div className="grid-2">
        <Card title="Request">
          <dl className="dl">
            <dt>Estimated</dt><dd><Money minor={r.estimated_amount_minor} currency={r.currency} /></dd>
            <dt>Approved</dt><dd>{r.approved_amount_minor != null ? <Money minor={r.approved_amount_minor} currency={r.currency} /> : "—"}</dd>
            <dt>Actual</dt><dd><Money minor={r.actual_amount_minor} currency={r.currency} /></dd>
            <dt>Expected on</dt><dd><DateOnly iso={r.expected_on} /></dd>
            {r.event_id ? <><dt>Event</dt><dd><Link to={`/events/${r.event_id}`}>Open event</Link></dd></> : null}
          </dl>
          {r.description ? <p className="pre">{r.description}</p> : null}
        </Card>
        <Card title="Approval chain">
          {(r.steps ?? []).length === 0 ? <p className="muted">No approval steps yet.</p> : (
            <ol className="list">
              {(r.steps ?? []).map((st) => (
                <li key={st.id}>
                  <div className="row between"><span>Round {st.round} · step {st.position}: {st.role.replaceAll("_", " ")}</span><Badge value={st.status} /></div>
                  {st.comment ? <div className="small">“{st.comment}”</div> : null}
                  {st.decided_at ? <div className="muted small"><DateTime iso={st.decided_at} />{st.on_behalf_of_user_id ? " (delegated)" : ""}</div> : null}
                </li>
              ))}
            </ol>
          )}
          {canDecide ? <TextArea label="Comment (optional for approval)" value={comment} maxLength={1000} onChange={(e) => setComment(e.target.value)} /> : null}
        </Card>
      </div>
      {expenses.data?.length ? (
        <Card title="Recorded expenses">
          <ul className="list">
            {expenses.data.map((x) => <li key={x.id} className="row between"><span><DateOnly iso={x.incurred_on} /> {x.note}</span><Money minor={x.amount_minor} currency={x.currency} /></li>)}
          </ul>
        </Card>
      ) : null}
      <Dialog open={rejecting} title="Reject request" onClose={() => setRejecting(false)} footer={
        <>
          <Button onClick={() => setRejecting(false)}>Cancel</Button>
          <Button variant="danger" disabled={!comment.trim()} busy={act.isPending} onClick={() => act.mutate({ action: "reject", body: { comment: comment.trim() } })}>Reject</Button>
        </>
      }>
        <TextArea label="Reason (required, shown to the requester)" value={comment} maxLength={1000} onChange={(e) => setComment(e.target.value)} />
      </Dialog>
      <Dialog open={recording} title="Record expense" onClose={() => setRecording(false)} footer={
        <>
          <Button onClick={() => setRecording(false)}>Cancel</Button>
          <Button variant="primary" disabled={parseAmount(exp.amount) === null} busy={record.isPending} onClick={() => record.mutate()}>Record</Button>
        </>
      }>
        <TextInput label={`Amount (${r.currency})`} inputMode="decimal" value={exp.amount} onChange={(e) => setExp({ ...exp, amount: e.target.value })} />
        <TextInput label="Incurred on" type="date" value={exp.on} onChange={(e) => setExp({ ...exp, on: e.target.value })} />
        <TextInput label="Note" value={exp.note} onChange={(e) => setExp({ ...exp, note: e.target.value })} />
      </Dialog>
    </>
  );
}
