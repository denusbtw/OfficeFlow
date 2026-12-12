import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { ApiError, api, errorMessage, get, post } from "../../api/client";
import type { AiRun, Answer, ChatMessage, Conversation, ConversationDetail, KnowledgeDocument, Proposal } from "../../api/types";
import { useSession } from "../../app/session";
import { useI18n } from "../../i18n";
import { DateTime, Money } from "../../ui/format";
import {
  Badge, Button, Card, ErrorState, Loading, PageHeader, Query, SelectInput, Tabs, TextInput, useToast,
} from "../../ui/ui";

interface AiStatus {
  model: { provider: string; model: string; test_implementation?: boolean };
  embedding: { provider: string; model: string; dimension: number };
  can_use_tools: boolean;
}

/** User-facing text for AI service error codes; unknown codes fall back to the server message. */
export const AI_ERRORS: Record<string, string> = {
  proposal_expired: "This proposal expired. Ask again for a fresh plan.",
  proposal_mismatch: "The proposal changed. Review the current version before confirming.",
  action_not_pending: "This proposal was already decided.",
  platform_unavailable: "OfficeFlow could not be reached to carry out the plan. Nothing was changed; try again.",
  permission_denied: "You do not have permission for this operation.",
  room_occupied: "The room is already booked for that time.",
  insufficient_budget: "The budget does not cover this expense.",
  date_in_past: "The date is in the past.",
  llm_error: "The language model is not reachable right now. Nothing was changed; try again later.",
  tokens_not_accepted: "The assistant only works with a signed-in user session.",
};

export function aiError(e: unknown): string {
  if (e instanceof ApiError && AI_ERRORS[e.code]) return AI_ERRORS[e.code];
  if (e instanceof ApiError && (e.status === 502 || e.status === 503 || e.code === "network_error")) {
    return "The AI service is not available right now.";
  }
  return errorMessage(e);
}

export function Assistant() {
  const { t } = useI18n();
  const s = useSession();
  const [tab, setTab] = useState<"chat" | "knowledge">("chat");
  const status = useQuery({ queryKey: ["ai", "status"], queryFn: () => get<AiStatus>("ai/status"), retry: false });
  const canKnowledge = s.can("knowledge.upload") || s.can("knowledge.manage_acl");
  if (status.error) {
    return (
      <>
        <PageHeader title={t("ai.title")} />
        <div className="notice bad" role="alert">{t("ai.unavailable")}</div>
        <ErrorState error={status.error} onRetry={() => status.refetch()} />
      </>
    );
  }
  return (
    <>
      <PageHeader title={t("ai.title")}>
        {status.data ? (
          <p className="muted small">Model: {status.data.model.provider}/{status.data.model.model}
            {status.data.can_use_tools ? "" : " · planning tools are not available for your role"}</p>
        ) : null}
      </PageHeader>
      {status.data && (status.data.model.test_implementation || status.data.model.provider === "fake")
        ? <div className="notice warn" role="note">{t("ai.testModel")}</div> : null}
      {canKnowledge ? <Tabs label="Assistant" value={tab} onChange={setTab}
        tabs={[{ id: "chat", label: "Chat" }, { id: "knowledge", label: "Knowledge base" }]} /> : null}
      {tab === "chat" ? <Chat /> : <Knowledge />}
    </>
  );
}

function Chat() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [picked, setActive] = useState<string | null>(null);
  const convs = useQuery({ queryKey: ["ai", "conversations"], queryFn: () => get<Conversation[]>("ai/conversations") });
  // Derived, not synced in an effect: the newest conversation until the user picks one.
  const active = picked ?? convs.data?.[0]?.id ?? null;
  const create = useMutation({
    mutationFn: (title: string) => post<Conversation>("ai/conversations", { title }),
    onSuccess: (c) => {
      void qc.invalidateQueries({ queryKey: ["ai", "conversations"] });
      setActive(c.id);
    },
    onError: (e) => toast(aiError(e), "bad"),
  });
  return (
    <div className="chat">
      <Card className="convs">
        <Button variant="primary" busy={create.isPending} onClick={() => create.mutate("New conversation")}>{t("ai.newChat")}</Button>
        {convs.isPending ? <Loading /> : null}
        {convs.error ? <ErrorState error={convs.error} /> : null}
        <ul className="list" aria-label="Conversations">
          {(convs.data ?? []).map((c) => (
            <li key={c.id}>
              <button type="button" className={`btn btn-ghost ${c.id === active ? "active" : ""}`} aria-current={c.id === active || undefined}
                onClick={() => setActive(c.id)}>{c.title}<br /><span className="muted small"><DateTime iso={c.updated_at} /></span></button>
            </li>
          ))}
        </ul>
      </Card>
      {active ? <Conversation id={active} /> : (
        <Card><p className="muted">Start a conversation to ask about company rules or to plan an event.</p></Card>
      )}
    </div>
  );
}

function Conversation({ id }: { id: string }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const q = useQuery({ queryKey: ["ai", "conversation", id], queryFn: () => get<ConversationDetail>(`ai/conversations/${id}`) });
  const send = useMutation({
    mutationFn: (content: string) => post<{ message: ChatMessage | null; run: AiRun }>(`ai/conversations/${id}/messages`, { content }),
    onMutate: () => setErr(null),
    onSuccess: () => {
      setText("");
      void qc.invalidateQueries({ queryKey: ["ai", "conversation", id] });
      void qc.invalidateQueries({ queryKey: ["ai", "conversations"] });
    },
    onError: (e) => setErr(aiError(e)),
  });
  useEffect(() => {
    logRef.current?.scrollTo?.({ top: logRef.current.scrollHeight });
  }, [q.data?.messages.length]);
  const messages = q.data?.messages ?? [];
  const lastRunId = [...messages].reverse().find((m) => m.role === "assistant")?.run_id;
  return (
    <Card>
      {q.isPending ? <Loading /> : null}
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : null}
      <div className="chat-log" ref={logRef} aria-live="polite" aria-label="Messages">
        {messages.map((m) => (
          <div key={m.id} className={`msg msg-${m.role}`}>
            <div className="pre">{m.content}</div>
            {m.role === "assistant" ? <AssistantExtras m={m} latest={m.run_id === lastRunId} /> : null}
          </div>
        ))}
        {send.isPending ? <div className="msg msg-assistant"><span className="spinner" aria-hidden /> {t("ai.thinking")}</div> : null}
      </div>
      {err ? <div className="notice bad" role="alert">{err}</div> : null}
      <form className="composer" onSubmit={(e) => { e.preventDefault(); if (text.trim()) send.mutate(text.trim()); }}>
        <label className="sr-only" htmlFor="ai-input">Message</label>
        <textarea id="ai-input" value={text} maxLength={4000} placeholder={t("ai.placeholder")}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              if (text.trim() && !send.isPending) send.mutate(text.trim());
            }
          }} />
        <Button type="submit" variant="primary" busy={send.isPending} disabled={!text.trim()}>{t("ai.send")}</Button>
      </form>
    </Card>
  );
}

function AssistantExtras({ m, latest }: { m: ChatMessage; latest: boolean }) {
  const data = (m.data ?? {}) as { status?: string; answer?: Answer; run_id?: string };
  return (
    <>
      {data.status && data.status !== "ANSWERED" ? <div className="small"><Badge value={data.status} /></div> : null}
      {data.answer ? <Citations a={data.answer} /> : null}
      {m.run_id && (latest || data.status === "AWAITING_CONFIRMATION" || data.status === "EXECUTED") && data.status !== "ANSWERED"
        ? <RunPanel runId={m.run_id} /> : null}
    </>
  );
}

function Citations({ a }: { a: Answer }) {
  const { t } = useI18n();
  return (
    <div className="citations">
      {a.abstained ? <div className="muted small">No approved source answers this question, so the assistant did not guess.</div> : null}
      {a.conflict ? <div className="notice warn small">{a.conflict_note ?? "Sources disagree; check with the policy owner."}</div> : null}
      {a.citations.length ? (
        <details>
          <summary>{t("ai.sources")} ({a.citations.length})</summary>
          {a.citations.map((c) => (
            <div key={c.ref}>
              <strong>[{c.ref}] {c.title}</strong> <span className="muted small">v{c.version_no} · {c.section}{c.approved ? "" : " · not approved"}</span>
              <blockquote>{c.snippet}</blockquote>
            </div>
          ))}
        </details>
      ) : null}
    </div>
  );
}

function RunPanel({ runId }: { runId: string }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["ai", "run", runId], queryFn: () => get<AiRun>(`ai/runs/${runId}`) });
  if (q.isPending) return <Loading />;
  if (q.error || !q.data) return null;
  const run = q.data;
  return (
    <div className="run">
      {run.action?.status === "PENDING" && run.status === "AWAITING_CONFIRMATION"
        ? <ProposalReview run={run} onDone={(u) => { qc.setQueryData(["ai", "run", runId], u); void qc.invalidateQueries({ queryKey: ["ai", "conversation", run.conversation_id] }); }} />
        : null}
      {run.action && run.action.status !== "PENDING" ? (
        <div className="small">Proposal <Badge value={run.action.status} /></div>
      ) : null}
      {run.action?.results?.steps?.length ? (
        <ul className="list small" aria-label="Results">
          {run.action.results.steps.map((st, i) => (
            <li key={i}><Badge value={st.status} /> {st.step}{st.platform_status ? ` → ${st.platform_status.toLowerCase()}` : ""}{st.error ? <span className="error-text"> {AI_ERRORS[st.code ?? ""] ?? st.error}</span> : null}</li>
          ))}
        </ul>
      ) : null}
      {run.error ? <div className="error-text small">{AI_ERRORS[run.error_code ?? ""] ?? run.error}</div> : null}
      {run.tool_calls?.length ? (
        <details className="small">
          <summary>Tool activity ({run.tool_calls.length})</summary>
          <ul className="list">
            {run.tool_calls.map((tc, i) => (
              <li key={i}><code>{tc.tool}</code> <Badge value={tc.side_effect === "write" ? "WRITE" : "READ"} /> <Badge value={tc.status} /> {tc.duration_ms} ms {tc.result_summary ? `· ${tc.result_summary}` : ""}{tc.error ? <span className="error-text"> {tc.error}</span> : null}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

export function ProposalReview({ run, onDone }: { run: AiRun; onDone: (r: AiRun) => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const action = run.action!;
  const p: Proposal = action.proposal;
  const [err, setErr] = useState<string | null>(null);
  const confirm = useMutation({
    mutationFn: () => post<AiRun>(`ai/actions/${action.id}/confirm`, { proposal_hash: action.proposal_hash }),
    onSuccess: (r) => { onDone(r); toast(r.status === "EXECUTED" ? "Done" : `Status: ${r.status.toLowerCase()}`, r.status === "EXECUTED" ? "ok" : "bad"); },
    onError: (e) => setErr(aiError(e)),
  });
  const reject = useMutation({
    mutationFn: () => post<AiRun>(`ai/actions/${action.id}/reject`),
    onSuccess: onDone,
    onError: (e) => setErr(aiError(e)),
  });
  const expired = new Date(action.expires_at) <= new Date();
  return (
    <section className="proposal" aria-label={t("ai.review")}>
      <h3>{t("ai.review")}</h3>
      <dl className="dl small">
        <dt>Event</dt><dd>{p.title} · {p.attendees} people · {p.visibility.toLowerCase()}</dd>
        <dt>When</dt><dd><DateTime iso={p.starts_at} /> – <DateTime iso={p.ends_at} /></dd>
        <dt>Room</dt><dd>{p.room.name}{p.room.capacity ? ` (capacity ${p.room.capacity})` : ""}</dd>
        {p.food ? <><dt>Food</dt><dd>{p.food.vendor_name}, ~<Money minor={p.food.estimated_total_minor} currency={p.currency} /> · orders close <DateTime iso={p.food.deadline_at} /></dd></> : null}
        {p.expense ? <><dt>Expense</dt><dd>{p.expense.category_name}: <Money minor={p.expense.estimated_amount_minor} currency={p.expense.currency} /></dd></> : null}
        {p.budget_minor != null ? <><dt>Budget</dt><dd><Money minor={p.budget_minor} currency={p.currency} /></dd></> : null}
        <dt>Approval</dt><dd>{p.template.requires_approval ? "The event will be submitted for approval" : "No approval needed"}</dd>
      </dl>
      <p className="small">Steps after you confirm:</p>
      <ol className="small">{p.steps.map((st) => <li key={st}>{st.replaceAll("_", " ")}</li>)}</ol>
      {p.warnings.length ? <ul className="notice warn small">{p.warnings.map((w) => <li key={w}>{w}</li>)}</ul> : null}
      {p.policy_references.length ? <p className="muted small">Policies: {p.policy_references.map((r) => `${r.title} §${r.section} (v${r.version_no})`).join("; ")}</p> : null}
      <p className="muted small">Nothing has been created yet. The proposal expires <DateTime iso={action.expires_at} />.</p>
      {err ? <div className="notice bad" role="alert">{err}</div> : null}
      <div className="row">
        <Button variant="primary" disabled={expired} busy={confirm.isPending} onClick={() => confirm.mutate()}>{t("common.confirm")}</Button>
        <Button busy={reject.isPending} onClick={() => reject.mutate()}>{t("common.reject")}</Button>
      </div>
    </section>
  );
}

function Knowledge() {
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const docs = useQuery({ queryKey: ["knowledge", "documents"], queryFn: () => get<KnowledgeDocument[]>("knowledge/documents") });
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState("POLICY");
  const [approved, setApproved] = useState(false);
  const upload = useMutation({
    mutationFn: () => {
      const form = new FormData();
      form.set("file", file!);
      form.set("title", title.trim());
      form.set("kind", kind);
      form.set("visibility", "ORGANIZATION");
      form.set("approved", String(approved));
      return api<KnowledgeDocument>("POST", "knowledge/documents", { form });
    },
    onSuccess: () => {
      toast("Uploaded and indexed");
      setFile(null);
      setTitle("");
      void qc.invalidateQueries({ queryKey: ["knowledge"] });
    },
    onError: (e) => toast(aiError(e), "bad"),
  });
  return (
    <div className="stack">
      {s.can("knowledge.upload") ? (
        <Card title="Upload a document">
          <form className="form-row" onSubmit={(e) => { e.preventDefault(); if (file && title.trim()) upload.mutate(); }}>
            <div className="field"><label htmlFor="kfile">File (PDF, DOCX, TXT, Markdown)</label>
              <input id="kfile" type="file" accept=".pdf,.docx,.txt,.md,.markdown" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></div>
            <TextInput label="Title" value={title} onChange={(e) => setTitle(e.target.value)} />
            <SelectInput label="Kind" value={kind} onChange={(e) => setKind(e.target.value)}>
              {["POLICY", "GUIDE", "FAQ", "OTHER"].map((k) => <option key={k} value={k}>{k.toLowerCase()}</option>)}
            </SelectInput>
            {s.can("knowledge.manage_acl") ? <label className="check"><input type="checkbox" checked={approved} onChange={(e) => setApproved(e.target.checked)} /> Approved source</label> : null}
            <Button type="submit" variant="primary" disabled={!file || !title.trim()} busy={upload.isPending}>Upload</Button>
          </form>
        </Card>
      ) : null}
      <Card title="Documents">
        <Query q={docs} empty={(d) => d.length === 0}>
          {(rows) => (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Title</th><th>Kind</th><th>Visibility</th><th>Approved</th><th>Index</th><th>Updated</th></tr></thead>
                <tbody>
                  {rows.map((d) => (
                    <tr key={d.id}>
                      <td>{d.title}</td><td>{d.kind.toLowerCase()}</td><td>{d.visibility.toLowerCase()}</td>
                      <td>{d.approved ? "yes" : "no"}</td>
                      <td>{d.active_version ? <Badge value={String(d.active_version.status)} /> : <Badge value={d.status} />}</td>
                      <td><DateTime iso={d.updated_at} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Query>
      </Card>
    </div>
  );
}
