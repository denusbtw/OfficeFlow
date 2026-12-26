import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { downloadFile, errorMessage, get } from "../../api/client";
import type { EventReport, EventT } from "../../api/types";
import { formatNumber, useI18n, type MessageKey } from "../../i18n";
import { Button, Card, Query, Stat, useToast } from "../../ui/ui";

export function Report({ ev }: { ev: EventT }) {
  const { t, locale } = useI18n();
  const toast = useToast();
  const [exporting, setExporting] = useState(false);
  const q = useQuery({ queryKey: ["event", ev.id, "report"], queryFn: () => get<EventReport>(`events/${ev.id}/report`) });
  const exportCsv = async () => {
    setExporting(true);
    try {
      await downloadFile(`events/${ev.id}/report.csv`, "event-report.csv");
    } catch (e) {
      toast(errorMessage(e), "bad");
    } finally {
      setExporting(false);
    }
  };
  const num = (v: number | null) => (v === null ? "—" : formatNumber(v, locale));
  const percent = (v: number | null) => (v === null ? "—" : `${formatNumber(v, locale)}%`);
  return (
    <Card title={t("events.report")} actions={<Button busy={exporting} onClick={() => void exportCsv()}>{t("common.exportCsv")}</Button>}>
      <Query q={q}>
        {(r) => {
          const stats: [MessageKey, string][] = [
            ["events.repInvited", num(r.invited)], ["events.repAccepted", num(r.accepted)],
            ["events.repTentative", num(r.tentative)], ["events.repDeclined", num(r.declined)],
            ["events.repWaitlisted", num(r.waitlisted)], ["events.repNoAnswer", num(r.no_answer)],
            ["events.repResponseRate", percent(r.response_rate)],
            ["events.repCame", num(r.present + r.late)], ["events.repNoShow", num(r.no_show)],
            ["events.repTurnout", percent(r.turnout_rate)],
            ["events.repGuests", `${num(r.guests_checked_in)} / ${num(r.guests)}`],
          ];
          return (
            <>
              <div className="stats">{stats.map(([k, v]) => <Stat key={k} label={t(k)} value={v} />)}</div>
              {r.turnout_rate === null ? <p className="muted small">{t("events.repPending")}</p> : null}
            </>
          );
        }}
      </Query>
    </Card>
  );
}
