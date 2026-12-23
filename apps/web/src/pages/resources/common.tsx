import { ApiError, errorMessage } from "../../api/client";
import { getLocale, translate, useI18n, type MessageKey } from "../../i18n";

export const RESOURCE_TYPES = ["ROOM", "WORKSTATION", "PARKING", "EQUIPMENT", "CUSTOM", "OTHER"] as const;

export const TYPE_LABEL: Record<(typeof RESOURCE_TYPES)[number], MessageKey> = {
  ROOM: "resources.typeRoom", WORKSTATION: "resources.typeWorkstation", PARKING: "resources.typeParking",
  EQUIPMENT: "resources.typeEquipment", CUSTOM: "resources.typeCustom", OTHER: "resources.typeOther",
};

export function ResourceTypeOptions({ includeAll }: { includeAll?: boolean }) {
  const { t } = useI18n();
  return (
    <>
      {includeAll ? <option value="">{t("common.all")}</option> : null}
      {RESOURCE_TYPES.map((x) => <option key={x} value={x}>{t(TYPE_LABEL[x])}</option>)}
    </>
  );
}

export function typeName(t: (k: MessageKey) => string, r: { resource_type: string; custom_type?: string | null }): string {
  if (r.resource_type === "CUSTOM" && r.custom_type) return r.custom_type;
  const key = TYPE_LABEL[r.resource_type as keyof typeof TYPE_LABEL];
  return key ? t(key) : r.resource_type;
}

/** A 409 booking_conflict gets its own, actionable message instead of a generic error. */
export function bookingError(e: unknown): string {
  if (e instanceof ApiError && e.code === "booking_conflict") return translate(getLocale(), "resources.conflict");
  return errorMessage(e);
}
