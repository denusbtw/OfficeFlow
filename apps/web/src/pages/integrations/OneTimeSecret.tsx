import { useI18n } from "../../i18n";
import { Button, Dialog } from "../../ui/ui";

/** A secret shown exactly once, with copy support and a clear warning. */
export function OneTimeSecret({ label, value, onClose }: { label: string; value: string; onClose: () => void }) {
  const { t } = useI18n();
  return (
    <Dialog open title={label} onClose={onClose} footer={<Button variant="primary" onClick={onClose}>{t("integrations.secretStored")}</Button>}>
      <p className="notice warn">{t("integrations.secretOnce")}</p>
      <code className="secret">{value}</code>
      <Button variant="ghost" onClick={() => void navigator.clipboard?.writeText(value)}>{t("integrations.copy")}</Button>
    </Dialog>
  );
}
