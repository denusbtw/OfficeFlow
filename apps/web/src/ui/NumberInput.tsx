import { isWhole } from "../app/numbers";
import { useI18n } from "../i18n";
import { TextInput } from "./ui";

/** A whole number field that says which range the server accepts. */
export function NumberInput({ label, value, min, max, optional, error, onChange }: {
  label: string; value: string; min: number; max: number; optional?: boolean; error?: string | null; onChange: (value: string) => void;
}) {
  const { t } = useI18n();
  const range = isWhole(value, min, max, optional) ? null : t("common.wholeNumber", { min, max });
  return (
    <TextInput label={label} type="number" min={min} max={max} value={value} error={range ?? error}
      onChange={(e) => onChange(e.target.value)} />
  );
}
