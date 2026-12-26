import { useOrgFormat } from "../app/session";
import { formatDate, formatDateTime, formatMoney, formatTime, useI18n } from "../i18n";

export function DateTime({ iso }: { iso: string | null | undefined }) {
  const { tz } = useOrgFormat();
  const { locale } = useI18n();
  return <time dateTime={iso ?? undefined}>{formatDateTime(iso, tz, locale)}</time>;
}

export function DateOnly({ iso }: { iso: string | null | undefined }) {
  const { tz } = useOrgFormat();
  const { locale } = useI18n();
  return <time dateTime={iso ?? undefined}>{formatDate(iso, tz, locale)}</time>;
}

export function TimeRange({ start, end }: { start: string; end: string }) {
  const { tz } = useOrgFormat();
  const { locale } = useI18n();
  const sameDay = formatDate(start, tz, locale) === formatDate(end, tz, locale);
  return (
    <span>
      <time dateTime={start}>{formatDateTime(start, tz, locale)}</time> – <time dateTime={end}>{sameDay ? formatTime(end, tz, locale) : formatDateTime(end, tz, locale)}</time>
    </span>
  );
}

export function Money({ minor, currency }: { minor: number | null | undefined; currency?: string }) {
  const org = useOrgFormat();
  const { locale } = useI18n();
  return <span className="num">{formatMoney(minor, currency ?? org.currency, locale)}</span>;
}
