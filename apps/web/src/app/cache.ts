import { hashKey, useQueryClient, type QueryKey } from "@tanstack/react-query";

/**
 * After a write: keeps the object the server returned and refetches the other cached data of the
 * `areas` (first key segments) it may have changed. The returned object itself is not asked for again.
 */
export function useRefreshAreas() {
  const qc = useQueryClient();
  return (areas: readonly string[], returned?: { key: QueryKey; data: unknown }) => {
    if (returned) qc.setQueryData(returned.key, returned.data);
    const known = returned && hashKey(returned.key);
    void qc.invalidateQueries({ predicate: ({ queryKey, queryHash }) => areas.includes(queryKey[0] as string) && queryHash !== known });
  };
}
