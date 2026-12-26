import { useQueryClient, type QueryKey } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, errorMessage, get } from "../api/client";
import { useI18n } from "../i18n";
import { Button, useToast } from "./ui";

/**
 * Optimistic locking for an edit form. The form saves with the version it was filled from, not
 * with the newest one on the page: a background refresh must not make a stale form look current.
 * After the server refused the version, the form has to be refilled before it can be saved.
 */
export function useVersionGuard<T extends { version: number }>(
  current: T, { path, queryKey, message, refill }: { path: string; queryKey: QueryKey; message: string; refill: (latest: T) => void },
) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const toast = useToast();
  const [base, setBase] = useState(current);
  const [conflict, setConflict] = useState(false);
  const reload = async () => {
    try {
      const latest = await get<T>(path);
      qc.setQueryData(queryKey, latest);
      setBase(latest);
      refill(latest);
      setConflict(false);
    } catch (e) {
      toast(errorMessage(e), "bad");
    }
  };
  return {
    base,
    conflict,
    ifMatch: { headers: { "If-Match": `"${base.version}"` } },
    /** Takes over the error if it is a refused version. */
    caught: (e: unknown) => {
      const refused = e instanceof ApiError && e.status === 412;
      if (refused) setConflict(true);
      return refused;
    },
    notice: conflict ? (
      <div className="notice warn" role="alert">
        <p>{message}</p>
        <Button onClick={() => void reload()}>{t("common.reloadLatest")}</Button>
      </div>
    ) : null,
  };
}
