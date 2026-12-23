import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, del, get, patch, post } from "../../api/client";
import type { Department, KnowledgeDocument } from "../../api/types";
import { useSession } from "../../app/session";
import { enumLabel, roleLabel, useI18n } from "../../i18n";
import { DateTime } from "../../ui/format";
import {
  Badge, Button, Card, ConfirmDialog, DataTable, Dialog, Query, SelectInput, TextInput, useToast,
} from "../../ui/ui";
import { ROLES } from "../admin/roleFields";
import { aiError } from "./errors";

type Visibility = "ORGANIZATION" | "ROLES" | "DEPARTMENTS";
interface Acl { visibility: Visibility; roles: string[]; departments: string[] }

const KINDS = ["POLICY", "GUIDE", "FAQ", "OTHER"];
const ACCEPT = ".pdf,.docx,.txt,.md,.markdown";
const complete = (a: Acl) =>
  a.visibility === "ORGANIZATION" || (a.visibility === "ROLES" ? a.roles.length > 0 : a.departments.length > 0);
const toggle = (list: string[], v: string) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);

function AclFields({ value, onChange }: { value: Acl; onChange: (a: Acl) => void }) {
  const { t, locale } = useI18n();
  const depts = useQuery({
    queryKey: ["departments"], queryFn: () => get<Department[]>("departments"),
    enabled: value.visibility === "DEPARTMENTS",
  });
  return (
    <>
      <SelectInput label={t("kb.visibility")} value={value.visibility}
        onChange={(e) => onChange({ ...value, visibility: e.target.value as Visibility })}>
        {(["ORGANIZATION", "ROLES", "DEPARTMENTS"] as const).map((v) => <option key={v} value={v}>{t(`kb.vis.${v}`)}</option>)}
      </SelectInput>
      {value.visibility === "ROLES" ? (
        <fieldset>
          <legend>{t("kb.roles")}</legend>
          {ROLES.map((r) => (
            <label key={r} className="check"><input type="checkbox" checked={value.roles.includes(r)}
              onChange={() => onChange({ ...value, roles: toggle(value.roles, r) })} /> {roleLabel(r, locale)}</label>
          ))}
        </fieldset>
      ) : null}
      {value.visibility === "DEPARTMENTS" ? (
        <fieldset>
          <legend>{t("kb.departments")}</legend>
          <Query q={depts} empty={(d) => d.length === 0}>
            {(rows) => <>{rows.map((d) => (
              <label key={d.id} className="check"><input type="checkbox" checked={value.departments.includes(d.id)}
                onChange={() => onChange({ ...value, departments: toggle(value.departments, d.id) })} /> {d.name}</label>
            ))}</>}
          </Query>
        </fieldset>
      ) : null}
    </>
  );
}

export function Knowledge() {
  const { t, locale } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const manage = s.canOrgWide("knowledge.manage_acl");
  const docs = useQuery({ queryKey: ["knowledge", "documents"], queryFn: () => get<KnowledgeDocument[]>("knowledge/documents") });
  const [open, setOpen] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [indexState, setIndexState] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [inputKey, setInputKey] = useState(0);
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState("POLICY");
  const [approved, setApproved] = useState(false);
  const [acl, setAcl] = useState<Acl>({ visibility: "ORGANIZATION", roles: [], departments: [] });
  const refresh = () => void qc.invalidateQueries({ queryKey: ["knowledge"] });
  const upload = useMutation({
    mutationFn: () => {
      const form = new FormData();
      form.set("file", file!);
      form.set("title", title.trim());
      form.set("kind", kind);
      form.set("visibility", acl.visibility);
      if (acl.visibility === "ROLES") form.set("allowed_roles", acl.roles.join(","));
      if (acl.visibility === "DEPARTMENTS") form.set("department_ids", acl.departments.join(","));
      form.set("approved", String(approved));
      return api<KnowledgeDocument>("POST", "knowledge/documents", { form });
    },
    onSuccess: () => {
      toast(t("kb.uploaded"));
      setFile(null);
      setInputKey((k) => k + 1);
      setTitle("");
      setApproved(false);
      refresh();
    },
    onError: (e) => toast(aiError(e), "bad"),
  });
  const reindexAll = useMutation({
    mutationFn: () => post<{ reindexed: number; failed: number }>("knowledge/reindex"),
    onSuccess: (r) => { toast(t("kb.reindexSummary", { done: r.reindexed, failed: r.failed }), r.failed ? "bad" : "ok"); refresh(); },
    onError: (e) => toast(aiError(e), "bad"),
  });
  const ready = !!file && !!title.trim() && complete(acl);
  const indexed = (d: KnowledgeDocument) => String(d.active_version?.status ?? d.status);
  const shown = (rows: KnowledgeDocument[]) => rows.filter((d) => d.title.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()) && (!indexState || indexed(d) === indexState));
  const indexedStates = [...new Set((docs.data ?? []).map(indexed))].sort();
  return (
    <div className="stack assistant-knowledge">
      {docs.data ? <div className="knowledge-metrics"><div><span>{t("kb.documents")}</span><strong className="num">{docs.data.length}</strong></div><div><span>{t("kb.approved")}</span><strong className="num">{docs.data.filter((d) => d.approved).length}</strong></div><div><span>{t("kb.index")}: {enumLabel("READY", locale)}</span><strong className="num">{docs.data.filter((d) => indexed(d) === "READY" && d.status === "ACTIVE").length}</strong></div></div> : null}
      {s.can("knowledge.upload") ? (
        <Card title={t("kb.upload")} className="knowledge-upload">
          <form className="form-row knowledge-upload-grid" onSubmit={(e) => { e.preventDefault(); if (ready && !upload.isPending) upload.mutate(); }}>
            <div className="field"><label htmlFor="kfile">{t("kb.file")}</label>
              <input key={inputKey} id="kfile" type="file" accept={ACCEPT} onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></div>
            <TextInput label={t("kb.title")} value={title} onChange={(e) => setTitle(e.target.value)} />
            <SelectInput label={t("kb.kind")} value={kind} onChange={(e) => setKind(e.target.value)}>
              {KINDS.map((k) => <option key={k} value={k}>{enumLabel(k, locale)}</option>)}
            </SelectInput>
            <AclFields value={acl} onChange={setAcl} />
            {manage ? <label className="check"><input type="checkbox" checked={approved} onChange={(e) => setApproved(e.target.checked)} /> {t("kb.approvedSource")}</label> : null}
            <Button type="submit" variant="primary" disabled={!ready} busy={upload.isPending}>{t("kb.uploadButton")}</Button>
          </form>
        </Card>
      ) : null}
      <Card title={t("kb.documents")} className="knowledge-list-card" actions={manage
        ? <Button busy={reindexAll.isPending} onClick={() => reindexAll.mutate()}>{t("kb.reindexStale")}</Button> : undefined}>
        <div className="knowledge-toolbar"><TextInput type="search" label={t("common.search")} value={search} onChange={(e) => setSearch(e.target.value)} /><SelectInput label={t("kb.index")} value={indexState} onChange={(e) => setIndexState(e.target.value)}><option value="">{t("common.all")}</option>{indexedStates.map((value) => <option key={value} value={value}>{enumLabel(value, locale)}</option>)}</SelectInput></div>
        <Query q={docs} empty={(d) => d.length === 0}>
          {(rows) => (
            <DataTable caption={t("kb.documents")} rows={shown(rows)} rowKey={(d) => d.id} columns={[
              { header: t("kb.title"), cell: (d) => <div className="knowledge-title"><span className="knowledge-document-mark" aria-hidden="true"><svg viewBox="0 0 20 20" width="17" height="17" fill="none"><path d="M5 2.5h6l4 4V17a.5.5 0 0 1-.5.5h-9A.5.5 0 0 1 5 17V3a.5.5 0 0 1 .5-.5ZM11 2.5v4h4M7.5 10h5M7.5 13h5" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" strokeLinecap="round"/></svg></span><span>{d.title}</span></div> },
              { header: t("kb.kind"), cell: (d) => enumLabel(d.kind, locale) },
              { header: t("kb.visibility"), cell: (d) => t(`kb.vis.${d.visibility as Visibility}`) },
              { header: t("kb.approved"), cell: (d) => <span className={d.approved ? "knowledge-approval is-approved" : "knowledge-approval"}>{t(d.approved ? "common.yes" : "common.no")}</span> },
              { header: t("kb.index"), cell: (d) => <div className="knowledge-index"><Badge value={indexed(d)} />{d.status === "INACTIVE" && indexed(d) !== "INACTIVE" ? <Badge value="INACTIVE" /> : null}{d.active_version ? <span className="muted small">{t("kb.chunks", { count: d.active_version.chunk_count })}</span> : null}</div> },
              { header: t("kb.updated"), cell: (d) => <DateTime iso={d.updated_at} /> },
              { header: t("common.actions"), cell: (d) => <Button aria-label={t("kb.openNamed", { title: d.title })} onClick={() => setOpen(d.id)}>{t("kb.open")}</Button> },
            ]} />
          )}
        </Query>
      </Card>
      {open ? <DocumentDialog id={open} onClose={() => setOpen(null)} /> : null}
    </div>
  );
}

function DocumentDialog({ id, onClose }: { id: string; onClose: () => void }) {
  const { t } = useI18n();
  const q = useQuery({ queryKey: ["knowledge", "document", id], queryFn: () => get<KnowledgeDocument>(`knowledge/documents/${id}`) });
  return (
    <Dialog open title={q.data?.title ?? t("kb.documents")} onClose={onClose}>
      <Query q={q}>{(doc) => <DocumentBody doc={doc} onClose={onClose} />}</Query>
    </Dialog>
  );
}

function DocumentBody({ doc, onClose }: { doc: KnowledgeDocument; onClose: () => void }) {
  const { t } = useI18n();
  const s = useSession();
  const qc = useQueryClient();
  const toast = useToast();
  const manage = s.canOrgWide("knowledge.manage_acl");
  // The server enforces the same rule: uploader or knowledge administrator.
  const edit = manage || (s.can("knowledge.upload") && doc.created_by === s.me.user.id);
  const [acl, setAcl] = useState<Acl>({
    visibility: doc.visibility as Visibility, roles: doc.allowed_roles, departments: doc.department_ids,
  });
  const [approved, setApproved] = useState(doc.approved);
  const [confirming, setConfirming] = useState(false);
  const refresh = () => void qc.invalidateQueries({ queryKey: ["knowledge"] });
  const ok = (message: string) => () => { toast(message); refresh(); };
  const fail = (e: unknown) => { toast(aiError(e), "bad"); refresh(); };
  const path = `knowledge/documents/${doc.id}`;
  const update = useMutation({ mutationFn: (body: object) => patch(path, body), onSuccess: ok(t("kb.saved")), onError: fail });
  const reindex = useMutation({ mutationFn: () => post(`${path}/reindex`), onSuccess: ok(t("kb.reindexed")), onError: fail });
  const version = useMutation({
    mutationFn: (file: File) => {
      const form = new FormData();
      form.set("file", file);
      return api("POST", `${path}/versions`, { form });
    },
    onSuccess: ok(t("kb.versionAdded")),
    onError: fail,
  });
  const remove = useMutation({
    mutationFn: () => del(path),
    onSuccess: () => { toast(t("kb.deleted")); onClose(); refresh(); },
    onError: fail,
  });
  return (
    <div className="stack knowledge-document-details">
      <div className="row between"><div className="row"><Badge value={doc.status} />{doc.active_version ? <Badge value={doc.active_version.status} /> : null}</div><span className="muted small"><DateTime iso={doc.updated_at} /></span></div>
      <h3>{t("kb.versions")}</h3>
      <ul className="list small">
        {(doc.versions ?? []).map((v) => (
          <li key={v.id}>
            <strong>{t("kb.version", { version: v.version_no })}</strong> {v.filename} <Badge value={v.status} />
            {v.id === doc.active_version_id ? <span className="muted"> · {t("kb.activeVersion")}</span> : null}
            <span className="muted"> · {t("kb.chunks", { count: v.chunk_count })} · <DateTime iso={v.created_at} /></span>
            {v.error ? <div className="error-text">{v.error}</div> : null}
          </li>
        ))}
      </ul>
      {edit ? (
        <>
          <div className="field">
            <label htmlFor="kversion">{t("kb.newVersion")}</label>
            <input id="kversion" type="file" accept={ACCEPT} disabled={version.isPending}
              onChange={(e) => { const f = e.target.files?.[0]; if (f) version.mutate(f); e.target.value = ""; }} />
          </div>
          <div className="row">
            <Button busy={update.isPending} onClick={() => update.mutate({ status: doc.status === "ACTIVE" ? "INACTIVE" : "ACTIVE" })}>
              {doc.status === "ACTIVE" ? t("kb.deactivate") : t("kb.activate")}
            </Button>
            {doc.status === "ACTIVE" && doc.active_version_id
              ? <Button busy={reindex.isPending} onClick={() => reindex.mutate()}>{t("kb.reindex")}</Button> : null}
          </div>
        </>
      ) : null}
      {manage ? (
        <>
          <AclFields value={acl} onChange={setAcl} />
          <label className="check"><input type="checkbox" checked={approved} onChange={(e) => setApproved(e.target.checked)} /> {t("kb.approvedSource")}</label>
          <div className="row">
            <Button variant="primary" disabled={!complete(acl)} busy={update.isPending}
              onClick={() => update.mutate({
                visibility: acl.visibility, approved,
                allowed_roles: acl.visibility === "ROLES" ? acl.roles : [],
                department_ids: acl.visibility === "DEPARTMENTS" ? acl.departments : [],
              })}>{t("kb.saveAccess")}</Button>
            <Button variant="danger" onClick={() => setConfirming(true)}>{t("kb.delete")}</Button>
          </div>
          <ConfirmDialog open={confirming} message={t("kb.deleteConfirm", { title: doc.title })} confirmLabel={t("kb.delete")}
            busy={remove.isPending} onConfirm={() => { setConfirming(false); remove.mutate(); }} onClose={() => setConfirming(false)} />
        </>
      ) : null}
    </div>
  );
}
