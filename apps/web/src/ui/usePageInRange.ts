/**
 * Returns to the last page that still has rows when the open one ran empty, as after deciding
 * the only item left on it. Without this the list shows "nothing here" and no way back.
 */
export function usePageInRange(total: number | undefined, limit: number, offset: number, setOffset: (offset: number) => void) {
  if (total !== undefined && offset > 0 && offset >= total) {
    setOffset(Math.max(0, Math.ceil(total / limit) - 1) * limit);
  }
}
