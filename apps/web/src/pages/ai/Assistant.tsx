import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useEffect, useRef, useState } from "react";
import { get, post } from "../../api/client";
import type { AiRun, Answer, ChatMessage, Conversation, ConversationDetail, Proposal, ToolProposal } from "../../api/types";
import { useRefreshAreas } from "../../app/cache";
import { useSession } from "../../app/session";
import { enumLabel, hasKey, translate, useI18n, type Locale } from "../../i18n";
import { DateTime, Money } from "../../ui/format";
import {
  Badge, Button, Card, ErrorState, Loading, PageHeader, TabPanel, Tabs, useToast,
} from "../../ui/ui";
import { EVENT_AREAS } from "../events/refresh";
import { aiCodeText, aiError } from "./errors";
import { Knowledge } from "./Knowledge";
import { streamMessage } from "./stream";
import { AnswerText } from "./AnswerText";
import "./assistant.css";

export { aiError } from "./errors";

const stepLabel = (step: string, locale: Locale) => {
  const key = `ai.step.${step}`;
  return hasKey(key) ? translate(locale, key) : step.replaceAll("_", " ");
};

interface AiStatus {
  model: { provider: string; model: string; test_implementation?: boolean };
  embedding: { provider: string; model: string; dimension: number };
  can_use_tools: boolean;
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
        <div className="notice bad" role="alert">{aiError(status.error)}</div>
        <ErrorState error={status.error} onRetry={() => status.refetch()} />
      </>
    );
  }
  return (
    <div className="assistant-workspace">
      <PageHeader title={t("ai.title")}>
        {status.data ? (
          <p className="assistant-model muted small"><span className="assistant-model-dot" aria-hidden="true" />{t("ai.model", { model: `${status.data.model.provider}/${status.data.model.model}` })}
            {status.data.can_use_tools ? "" : ` · ${t("ai.noTools")}`}</p>
        ) : null}
      </PageHeader>
      {status.data && (status.data.model.test_implementation || status.data.model.provider === "fake")
        ? <div className="notice warn" role="note">{t("ai.testModel")}</div> : null}
      {canKnowledge ? (
        <>
          <Tabs idPrefix="assistant" label={t("ai.sections")} value={tab} onChange={setTab}
            tabs={[{ id: "chat", label: t("ai.chat") }, { id: "knowledge", label: t("ai.knowledge") }]} />
          <TabPanel idPrefix="assistant" id={tab} active>{tab === "chat" ? <Chat /> : <Knowledge />}</TabPanel>
        </>
      ) : <Chat />}
    </div>
  );
}

function Chat() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [picked, setActive] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const convs = useQuery({ queryKey: ["ai", "conversations"], queryFn: () => get<Conversation[]>("ai/conversations") });
  // Derived, not synced in an effect: the newest conversation until the user picks one.
  const active = picked ?? convs.data?.[0]?.id ?? null;
  const filtered = (convs.data ?? []).filter((c) => c.title.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  const create = useMutation({
    mutationFn: (title: string) => post<Conversation>("ai/conversations", { title }),
    onSuccess: (c) => {
      void qc.invalidateQueries({ queryKey: ["ai", "conversations"] });
      setActive(c.id);
    },
    onError: (e) => toast(aiError(e), "bad"),
  });
  return (
    <div className="chat assistant-chat">
      <Card className="convs assistant-history">
        <div className="assistant-history-header"><h2>{t("ai.conversations")}</h2><Button variant="primary" busy={create.isPending} onClick={() => create.mutate(t("ai.newChat"))}>{t("ai.newChat")}</Button></div>
        {(convs.data?.length ?? 0) > 3 ? <input type="search" aria-label={t("ai.searchConversations")} placeholder={t("ai.searchConversations")} value={search} onChange={(e) => setSearch(e.target.value)} /> : null}
        {convs.isPending ? <Loading /> : null}
        {convs.error ? <ErrorState error={convs.error} onRetry={() => convs.refetch()} /> : null}
        <ul className="list" aria-label={t("ai.conversations")}>
          {filtered.map((c) => (
            <li key={c.id}>
              <button type="button" className={`btn btn-ghost ${c.id === active ? "active" : ""}`} aria-current={c.id === active || undefined}
                onClick={() => setActive(c.id)}><span className="assistant-conv-title">{c.title}</span><span className="muted small"><DateTime iso={c.updated_at} /></span></button>
            </li>
          ))}
        </ul>
        {search.trim() && filtered.length === 0 ? <p className="muted small">{t("ai.noConversations")}</p> : null}
      </Card>
      {/* While a conversation is being created, the old composer must not take text: it would
          be lost, or sent to the wrong conversation, when the new one becomes active. */}
      {create.isPending ? <Card><Loading /></Card> : active ? <Conversation key={active} id={active} /> : (
        <Card className="assistant-empty"><span className="assistant-spark" aria-hidden="true"><SparkIcon /></span><h2>{t("ai.title")}</h2><p className="muted">{t("ai.start")}</p></Card>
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
  const [partial, setPartial] = useState("");
  const abort = useRef<AbortController | null>(null);
  useEffect(() => () => abort.current?.abort(), []);
  const send = useMutation({
    mutationFn: (content: string) => {
      abort.current = new AbortController();
      return streamMessage(id, content, setPartial, abort.current.signal);
    },
    onMutate: () => { setErr(null); setPartial(""); },
    onSuccess: () => setText(""),
    onError: (e) => setErr((e as Error).name === "AbortError" ? t("ai.stopped") : aiError(e)),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["ai", "conversation", id] });
      void qc.invalidateQueries({ queryKey: ["ai", "conversations"] });
    },
  });
  useEffect(() => {
    logRef.current?.scrollTo?.({ top: logRef.current.scrollHeight });
  }, [q.data?.messages.length, partial]);
  const messages = q.data?.messages ?? [];
  const lastRunId = [...messages].reverse().find((m) => m.role === "assistant")?.run_id;
  return (
    <Card className="assistant-conversation">
      {q.data ? <header className="assistant-thread-heading"><div><h2>{q.data.title}</h2><span className="small muted"><DateTime iso={q.data.updated_at} /></span></div></header> : null}
      {q.isPending ? <Loading /> : null}
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : null}
      <div className="chat-log" ref={logRef} role="log" aria-live="polite" aria-label={t("ai.messages")}>
        {q.data && !messages.length && !send.isPending ? <div className="assistant-empty"><span className="assistant-spark" aria-hidden="true"><SparkIcon /></span><h2>{t("ai.title")}</h2><p className="muted">{t("ai.start")}</p></div> : null}
        {messages.map((m) => (
          <div key={m.id} className={`msg msg-${m.role}`}>
            <div className="assistant-message-meta">{m.role === "assistant" ? <span className="assistant-message-symbol" aria-hidden="true"><SparkIcon /></span> : null}<strong>{m.role === "assistant" ? t("ai.title") : t("ai.message")}</strong><span className="muted"><DateTime iso={m.created_at} /></span></div>
            {m.role === "assistant" ? <AnswerText text={m.content} /> : <div className="pre">{m.content}</div>}
            {m.role === "assistant" ? <AssistantExtras m={m} latest={m.run_id === lastRunId} /> : null}
          </div>
        ))}
        {send.isPending ? (
          <div className="msg msg-assistant">
            {partial ? (
              <>
                <div className="pre muted">{partial}</div>
                <div className="muted small">{t("ai.provisional")}</div>
              </>
            ) : <><span className="spinner" aria-hidden /> {t("ai.thinking")}</>}
            <div><Button variant="ghost" onClick={() => abort.current?.abort()}>{t("ai.stop")}</Button></div>
          </div>
        ) : null}
      </div>
      {err ? <div className="notice bad" role="alert">{err}</div> : null}
      <form className="composer" onSubmit={(e) => { e.preventDefault(); if (text.trim() && !send.isPending) send.mutate(text.trim()); }}>
        <label className="sr-only" htmlFor="ai-input">{t("ai.message")}</label>
        <textarea id="ai-input" value={text} maxLength={4000} placeholder={t("ai.placeholder")}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              if (text.trim() && !send.isPending) send.mutate(text.trim());
            }
          }} />
        <div className="assistant-composer-actions"><span className="muted small">{text.length}/4000</span><Button type="submit" variant="primary" busy={send.isPending} disabled={!text.trim()}>{t("ai.send")}</Button></div>
      </form>
    </Card>
  );
}

function SparkIcon() {
  return <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 2.5l2.3 7.2 7.2 2.3-7.2 2.3-2.3 7.2-2.3-7.2L2.5 12l7.2-2.3L12 2.5Z" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round"/></svg>;
}

// ANSWERED is also used for structured read-only tool results, such as available rooms.
// Only the RAG response shape carries a citation array; the plain answer text is already
// rendered by AnswerText for every completed message.
function isRagAnswer(value: unknown): value is Answer {
  return value !== null && typeof value === "object" && "citations" in value &&
    Array.isArray(value.citations);
}

function AssistantExtras({ m, latest }: { m: ChatMessage; latest: boolean }) {
  const data = (m.data ?? {}) as { status?: string; answer?: unknown; run_id?: string };
  return (
    <>
      {data.status && data.status !== "ANSWERED" ? <div className="small"><Badge value={data.status} /></div> : null}
      {isRagAnswer(data.answer) ? <Citations a={data.answer} /> : null}
      {m.run_id && (latest || data.status === "AWAITING_CONFIRMATION" || data.status === "DONE") && data.status !== "ANSWERED"
        ? <RunPanel runId={m.run_id} /> : null}
    </>
  );
}

function Citations({ a }: { a: Answer }) {
  const { t } = useI18n();
  return (
    <div className="citations">
      {a.abstained ? <div className="muted small">{t("ai.abstained")}</div> : null}
      {a.grounding?.status === "PARTIAL" ? <div className="notice warn small">{t("ai.weakSupport")}</div> : null}
      {a.grounding?.status === "FIGURES_ONLY" ? <div className="muted small">{t("ai.figuresOnly")}</div> : null}
      {a.conflict ? <div className="notice warn small">{a.conflict_note ?? t("ai.conflict")}</div> : null}
      {a.citations.length ? (
        <details>
          <summary>{t("ai.sources")} ({a.citations.length})</summary>
          {a.citations.map((c) => (
            <div className="assistant-source" key={c.ref}>
              <strong>[{c.ref}] {c.title}</strong> <span className="muted small">v{c.version_no} · {c.section}{c.approved ? "" : ` · ${t("ai.notApproved")}`}</span>
              <blockquote>{c.quote ?? c.snippet}</blockquote>
            </div>
          ))}
        </details>
      ) : null}
    </div>
  );
}

function RunPanel({ runId }: { runId: string }) {
  const { t, locale } = useI18n();
  const toast = useToast();
  const qc = useQueryClient();
  const refresh = useRefreshAreas();
  const q = useQuery({ queryKey: ["ai", "run", runId], queryFn: () => get<AiRun>(`ai/runs/${runId}`) });
  // The assistant writes through the same modules as the pages do, and through their plugins.
  const executed = (u: AiRun) => {
    qc.setQueryData(["ai", "run", runId], u);
    void qc.invalidateQueries({ queryKey: ["ai", "conversation"] });
    refresh([...EVENT_AREAS, "plugin"]);
  };
  const cancel = useMutation({
    mutationFn: () => post<AiRun>(`ai/runs/${runId}/cancel`),
    onSuccess: (u) => {
      qc.setQueryData(["ai", "run", runId], u);
      toast(t("ai.cancelled"));
      void qc.invalidateQueries({ queryKey: ["ai", "conversation"] });
    },
    onError: (e) => toast(aiError(e), "bad"),
  });
  const resume = useMutation({
    mutationFn: (actionId: string) => post<AiRun>(`ai/actions/${actionId}/resume`),
    onSuccess: executed,
    onError: (e) => toast(aiError(e), "bad"),
  });
  if (q.isPending) return <Loading />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  if (!q.data) return null;
  const run = q.data;
  const interrupted = run.action?.resumable ? run.action : null;
  return (
    <div className="run">
      {run.action?.status === "PENDING" && run.status === "AWAITING_CONFIRMATION"
        ? <ProposalReview run={run} onDone={executed} />
        : null}
      {run.action && run.action.status !== "PENDING" ? (
        <div className="small">{t("ai.proposal")} <Badge value={run.action.status} /></div>
      ) : null}
      {run.action?.results?.steps?.length ? (
        <ul className="list small" aria-label={t("ai.results")}>
          {run.action.results.steps.map((st, i) => (
            <li key={i}><Badge value={st.status} /> {stepLabel(st.step, locale)}{st.platform_status ? ` → ${enumLabel(st.platform_status, locale)}` : ""}{st.error ? <span className="error-text"> {aiCodeText(st.code) ?? st.error}</span> : null}</li>
          ))}
        </ul>
      ) : null}
      {run.error ? <div className="error-text small">{aiCodeText(run.error_code) ?? run.error}</div> : null}
      {interrupted
        ? <Button busy={resume.isPending} onClick={() => resume.mutate(interrupted.id)}>{t("ai.resume")}</Button> : null}
      {run.status === "NEEDS_INPUT" || run.status === "AWAITING_CONFIRMATION"
        ? <Button variant="ghost" busy={cancel.isPending} onClick={() => cancel.mutate()}>{t("ai.cancelRun")}</Button> : null}
      {run.tool_calls?.length ? (
        <details className="small">
          <summary>{t("ai.toolActivity", { count: run.tool_calls.length })}</summary>
          <ul className="list">
            {run.tool_calls.map((tc, i) => (
              <li key={i}><code>{tc.tool}</code> <Badge value={tc.side_effect === "write" ? "WRITE" : "READ"} /> <Badge value={tc.status} /> {t("ai.ms", { ms: tc.duration_ms })} {tc.result_summary ? `· ${tc.result_summary}` : ""}{tc.error ? <span className="error-text"> {tc.error}</span> : null}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

export function ProposalReview({ run, onDone }: { run: AiRun; onDone: (r: AiRun) => void }) {
  const { t, locale } = useI18n();
  const toast = useToast();
  const action = run.action!;
  const p = action.proposal;
  const [err, setErr] = useState<string | null>(null);
  const confirm = useMutation({
    mutationFn: () => post<AiRun>(`ai/actions/${action.id}/confirm`, { proposal_hash: action.proposal_hash }),
    onSuccess: (r) => { onDone(r); toast(r.status === "DONE" ? t("ai.executed") : t("ai.outcome", { status: enumLabel(r.status, locale) }), r.status === "DONE" ? "ok" : "bad"); },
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
      <header className="assistant-proposal-heading"><h3>{t("ai.review")}</h3><Badge value="AWAITING_CONFIRMATION" /></header>
      {p.kind === "module_tool" ? <ToolCallReview p={p} /> : <PlanReview p={p} />}
      <p className="muted small">{t("ai.p.nothingYet")} <DateTime iso={action.expires_at} /></p>
      {err ? <div className="notice bad" role="alert">{err}</div> : null}
      <div className="row assistant-proposal-actions">
        <Button variant="primary" disabled={expired || reject.isPending} busy={confirm.isPending} onClick={() => confirm.mutate()}>{t("common.confirm")}</Button>
        <Button busy={reject.isPending} disabled={confirm.isPending} onClick={() => reject.mutate()}>{t("common.reject")}</Button>
      </div>
    </section>
  );
}

function ToolCallReview({ p }: { p: ToolProposal }) {
  const { t } = useI18n();
  const value = (v: string | number | boolean) => (typeof v === "boolean" ? t(v ? "common.yes" : "common.no") : String(v));
  return (
    <>
      <p>{p.description}</p>
      <dl className="dl small">
        <dt>{t("ai.p.module")}</dt><dd>{p.module}</dd>
        {Object.entries(p.arguments).map(([name, v]) => <Fragment key={name}><dt>{p.parameters[name] ?? name}</dt><dd>{value(v)}</dd></Fragment>)}
      </dl>
    </>
  );
}

function PlanReview({ p }: { p: Proposal }) {
  const { t, locale } = useI18n();
  return (
    <>
      <dl className="dl small">
        <dt>{t("ai.p.event")}</dt><dd>{p.title} · {t("ai.p.people", { count: p.attendees })} · {enumLabel(p.visibility, locale)}</dd>
        <dt>{t("ai.p.when")}</dt><dd><DateTime iso={p.starts_at} /> – <DateTime iso={p.ends_at} /></dd>
        <dt>{t("ai.p.room")}</dt><dd>{p.room.name}{p.room.capacity ? ` ${t("ai.p.capacity", { count: p.room.capacity })}` : ""}</dd>
        {p.food ? <><dt>{t("ai.p.food")}</dt><dd>{p.food.vendor_name}, ~<Money minor={p.food.estimated_total_minor} currency={p.currency} /> · {t("ai.p.ordersClose")} <DateTime iso={p.food.deadline_at} /></dd></> : null}
        {p.expense ? <><dt>{t("ai.p.expense")}</dt><dd>{p.expense.category_name}: <Money minor={p.expense.estimated_amount_minor} currency={p.expense.currency} /></dd></> : null}
        {p.budget_minor != null ? <><dt>{t("ai.p.budget")}</dt><dd><Money minor={p.budget_minor} currency={p.currency} /></dd></> : null}
        <dt>{t("ai.p.approval")}</dt><dd>{p.template.requires_approval ? t("ai.p.needsApproval") : t("ai.p.noApproval")}</dd>
      </dl>
      <p className="small">{t("ai.p.steps")}</p>
      <ol className="small">{p.steps.map((st) => <li key={st}>{stepLabel(st, locale)}</li>)}</ol>
      {p.warnings.length ? <ul className="notice warn small">{p.warnings.map((w) => <li key={w}>{w}</li>)}</ul> : null}
      {p.policy_references.length ? <p className="muted small">{t("ai.p.policies")} {p.policy_references.map((r) => `${r.title} §${r.section} (v${r.version_no})`).join("; ")}</p> : null}
    </>
  );
}
