import { Chip } from "./ui";
import { dateTime } from "../format";
import { useI18n } from "../i18n";
import type { DeadlineLevel, ReplyDeadline } from "../types";

const TONE: Record<DeadlineLevel, "neutral" | "warn" | "serious" | "crit"> = {
  ok: "neutral", soon: "warn", urgent: "serious", overdue: "crit",
};

/** "37 h" / "12 min": hours above one hour, minutes below it. */
export function useHoursText() {
  const { t } = useI18n();
  return (hours: number): string => {
    const abs = Math.abs(hours);
    if (abs >= 1) return `${Math.round(abs)} ${t("dl_h_short")}`;
    return `${Math.max(1, Math.round(abs * 60))} ${t("dl_m_short")}`;
  };
}

/**
 * Estimated Kaspi reply timer. Icon + text carry the meaning (never colour alone); the tooltip says
 * whether the number is only our estimate or was synced by the operator with the Kaspi app.
 */
export function DeadlineChip({ d }: { d: ReplyDeadline }) {
  const { t, locale } = useI18n();
  const hoursText = useHoursText();
  const synced = d.source === "operator";
  const title = t(synced ? "dl_tip_synced" : "dl_tip_estimate", { start: dateTime(d.started_at, locale), due: dateTime(d.due_at, locale) });
  const text = d.level === "overdue"
    ? t("dl_overdue")
    : t(`dl_${d.level}`, { h: hoursText(d.hours_left) });
  return (
    <Chip tone={TONE[d.level]} title={title}>
      {text}
      {!synced && <span className="text-fg-faint">· {t("dl_estimate")}</span>}
    </Chip>
  );
}
