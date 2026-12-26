import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, errorMessage, post } from "../api/client";
import type { CsvImportOut } from "../api/types";
import { useI18n } from "../i18n";
import { Button, Dialog } from "./ui";

interface RowError { line: number; message: string }

const rowErrors = (e: unknown): RowError[] => {
  const d = e instanceof ApiError && e.code === "csv_rows_invalid" ? (e.details as { errors?: RowError[] } | null) : null;
  return d?.errors ?? [];
};

/** Choose a file, have the server check it without saving, then import it. All or nothing. */
export function CsvImport({ title, path, columns, optional, note, idempotencyKey, onDone, onClose }: {
  title: string; path: string; columns: string[]; optional: string[]; note?: string;
  idempotencyKey?: (body: unknown) => string; onDone: (r: CsvImportOut) => void; onClose: () => void;
}) {
  const { t } = useI18n();
  const [csv, setCsv] = useState<string | null>(null);
  const send = (dry_run: boolean) => {
    const body = { csv: csv ?? "", dry_run };
    return post<CsvImportOut>(path, body, idempotencyKey && !dry_run ? { headers: { "Idempotency-Key": idempotencyKey(body) } } : undefined);
  };
  const check = useMutation({ mutationFn: () => send(true) });
  const run = useMutation({ mutationFn: () => send(false), onSuccess: (r) => { onDone(r); onClose(); } });
  const error = run.error ?? check.error;
  const rows = rowErrors(error);
  const choose = async (file: File | undefined) => {
    check.reset();
    run.reset();
    setCsv(file ? await file.text() : null);
  };
  return (
    <Dialog open title={title} onClose={onClose} footer={
      <>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        {check.data
          ? <Button variant="primary" busy={run.isPending} onClick={() => run.mutate()}>{t("common.import")}</Button>
          : <Button variant="primary" disabled={!csv} busy={check.isPending} onClick={() => check.mutate()}>{t("csv.check")}</Button>}
      </>
    }>
      <p>{t("csv.columns")} <code>{columns.join(", ")}</code></p>
      <p className="muted small">{t("csv.optional")} <code>{optional.join(", ")}</code></p>
      {note ? <p className="muted small">{note}</p> : null}
      <label className="field">{t("csv.file")}
        <input type="file" accept=".csv,text/csv" onChange={(e) => void choose(e.target.files?.[0])} />
      </label>
      {check.data && !error
        ? <p className="notice" role="status">{t("csv.ready", { created: check.data.created, updated: check.data.updated ?? 0 })}</p> : null}
      {error ? (
        <div className="error-text" role="alert">
          <p>{errorMessage(error)}</p>
          <ul>{rows.map((r) => <li key={r.line}>{t("csv.line", { line: r.line })}: {r.message}</li>)}</ul>
        </div>
      ) : null}
    </Dialog>
  );
}
