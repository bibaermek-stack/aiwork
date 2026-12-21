import { useState } from "react";
import { get, post } from "../api";
import { DeadlineChip } from "../components/DeadlineChip";
import { Button, Card, Chip, Empty, Stat } from "../components/ui";
import { useToast } from "../components/toast";
import { ago, pct, shortTime } from "../format";
import { usePoll } from "../hooks";
import type { Polled } from "../hooks";
import { useI18n } from "../i18n";
import type { AuditRow, Overview as OverviewT, PendingItem } from "../types";

const FUNNEL: { key: string; stat: string }[] = [
  { key: "NEW", stat: "new" },
  { key: "CONTACTED", stat: "contacted" },
  { key: "INTERVIEW_SCHEDULED", stat: "interview_scheduled" },
  { key: "INTERVIEW_COMPLETED", stat: "interview_completed" },
  { key: "REGISTRATION_PENDING", stat: "registration_pending" },
  { key: "REGISTERED", stat: "registered" },
  { key: "SUPERVISOR_NOTIFIED", stat: "supervisor_notified" },
];

export function Overview({ ov, go }: { ov: Polled<OverviewT>; go: (to: string) => void }) {
  const { t, label, locale } = useI18n();
  const feed = usePoll(() => get<AuditRow[]>("/api/activity?limit=40"), []);
  const { run } = useToast();
  const [ackBusy, setAckBusy] = useState(false);

  const o = ov.data;
  if (!o) return <p className="p-6 text-fg-muted">{t("loading")}</p>;
  const s = o.stats;
  const funnelMax = Math.max(1, ...FUNNEL.map((f) => s[f.stat] ?? 0));

  const open = (p: PendingItem) => {
    if (p.type === "approve_message" || p.type === "send_manually" || p.type === "delivery_unknown" || p.type === "failed_message") go("/approvals");
    else if (p.type === "kb_gap") go("/knowledge");
    else if (p.candidate_id) go(`/candidates/${p.candidate_id}`);
  };

  return (
    <div className="space-y-5">
      {/* hero + KPI row */}
      <div className="grid gap-3 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,2.9fr)]">
        <div className="rounded-xl border border-line bg-surface p-5">
          <div className="text-xs text-fg-muted">{t("kpi_registered")}</div>
          <div className="tabular mt-1 text-5xl font-semibold tracking-tight text-fg">{s.registered}</div>
          <div className="mt-2 text-xs text-fg-faint">{t("kpi_registered_hint")}</div>
          <div className="mt-4 space-y-0.5 text-xs text-fg-muted">
            <div><b className="tabular text-fg">{s.supervisor_notified}</b> {t("kpi_reported")}</div>
            <div><b className="tabular text-fg">{pct(s.registered, s.total_candidates)}</b> {t("of_total")}</div>
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
          <Stat label={t("kpi_total")} value={s.total_candidates} />
          <Stat label={t("kpi_new")} value={s.new} tone={s.new ? "accent" : undefined} onClick={() => go("/candidates?status=NEW")} />
          <Stat label={t("kpi_interview_scheduled")} value={s.interview_scheduled} />
          <Stat label={t("kpi_interviewed")} value={s.interview_completed} />
          <Stat label={t("kpi_ai_processed")} value={s.ai_processed_24h} foot={t("last_24h")} />
          <Stat label={t("kpi_replies_sent")} value={s.replies_sent_24h} foot={t("last_24h")} />
          <Stat label={t("kpi_pending_approval")} value={s.pending_approval} tone={s.pending_approval ? "warn" : undefined} onClick={() => go("/approvals")} />
          <Stat label={t("kpi_errors")} value={s.failed_messages + s.unknown_delivery} tone={s.failed_messages + s.unknown_delivery ? "crit" : undefined}
            foot={s.unknown_delivery ? t("kpi_unknown_hint", { n: s.unknown_delivery }) : undefined} onClick={() => go("/approvals")} />
        </div>
      </div>

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
        <div className="space-y-5">
          {/* Kaspi first-reply timer: most urgent first (the backend sorts by hours left) */}
          <Card title={t("dl_title")}
            actions={o.deadlines ? (
              <>
                {o.deadlines.counts.overdue > 0 && <Chip tone="crit">{t("dl_overdue")}: {o.deadlines.counts.overdue}</Chip>}
                {o.deadlines.counts.urgent > 0 && <Chip tone="serious">{label("deadline", "urgent")}: {o.deadlines.counts.urgent}</Chip>}
                <Chip tone={o.deadlines.items.length ? "neutral" : "good"}>{o.deadlines.items.length}</Chip>
              </>
            ) : undefined}>
            <p className="mb-3 text-xs text-fg-muted">{t("dl_explainer", { n: o.deadlines?.window_hours ?? 48 })}</p>
            {!o.deadlines || o.deadlines.items.length === 0 ? <Empty>{t("dl_none")}</Empty> : (
              <ul className="divide-y divide-line" data-testid="deadline-list">
                {o.deadlines.items.slice(0, 8).map((d) => (
                  <li key={d.candidate_id}>
                    <button type="button" onClick={() => go(`/candidates/${d.candidate_id}`)}
                      className="flex w-full items-center justify-between gap-3 rounded-lg px-2 py-2.5 -mx-2 text-left hover:bg-raised/60">
                      <span className="min-w-0">
                        <span className="block truncate text-sm text-fg">{d.full_name ?? t("no_name")}</span>
                        <span className="block truncate text-xs text-fg-faint">{d.city ?? "—"} · {label("status", d.status)}</span>
                      </span>
                      <DeadlineChip d={d} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          {/* attention queue */}
          <Card title={t("needs_attention")} actions={<Chip tone={o.pending.length ? "warn" : "good"}>{o.pending.length}</Chip>}>
            {o.pending.length === 0 ? <Empty>{t("nothing_pending")}</Empty> : (
              <ul className="divide-y divide-line">
                {o.pending.slice(0, 12).map((p, i) => (
                  <li key={`${p.type}-${i}`}>
                    <button type="button" onClick={() => open(p)} className="flex w-full items-center justify-between gap-3 rounded-lg px-2 py-2.5 -mx-2 text-left hover:bg-raised/60">
                      <span className="min-w-0">
                        <span className="block truncate text-sm text-fg">{label("pending", p.type)}{p.outbox_id ? ` #${p.outbox_id}` : ""}</span>
                        <span className="block truncate text-xs text-fg-faint">{p.title} · {ago(p.created_at, locale)}</span>
                      </span>
                      <span aria-hidden className={p.priority <= 2 ? "text-serious" : "text-fg-faint"}>›</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          {/* funnel: ranked horizontal bars, one hue, direct value labels */}
          <Card title={t("funnel")}>
            <ul className="space-y-2.5">
              {FUNNEL.map((f) => {
                const v = s[f.stat] ?? 0;
                return (
                  <li key={f.key} className="grid grid-cols-[12rem_1fr_2.5rem] items-center gap-3 text-sm">
                    <span className="truncate text-fg-muted">{label("status", f.key)}</span>
                    <span className="h-2.5 rounded-r-[4px] bg-line/60">
                      <span className="block h-full rounded-r-[4px] bg-accent" style={{ width: `${(v / funnelMax) * 100}%`, minWidth: v ? 4 : 0 }} />
                    </span>
                    <span className="tabular text-right text-fg">{v}</span>
                  </li>
                );
              })}
            </ul>
            <div className="mt-3 flex flex-wrap gap-4 border-t border-line pt-3 text-xs text-fg-muted">
              <span>{label("status", "NEEDS_HUMAN_REVIEW")}: <b className="tabular text-fg">{s.needs_human_review}</b></span>
              <span>{label("status", "CLOSED")}: <b className="tabular text-fg">{s.closed}</b></span>
              <span>{t("kb_gaps")}: <b className="tabular text-fg">{s.kb_gaps}</b></span>
            </div>
          </Card>
        </div>

        <div className="space-y-5">
          {/* agent statuses */}
          <Card title={t("agents")} actions={<Chip tone={o.system.worker_alive ? "good" : "crit"}>{o.system.worker_alive ? t("worker_alive") : t("worker_down")}</Chip>}>
            {o.agents.length === 0 ? <Empty>{t("no_heartbeats")}</Empty> : (
              <ul className="space-y-1.5">
                {o.agents.map((a) => (
                  <li key={a.component} className="flex items-center justify-between gap-2 text-sm">
                    <span className="truncate text-fg">{a.component}</span>
                    <span className="flex items-center gap-2 text-xs text-fg-muted">
                      {Math.round(a.age_seconds)}s
                      <Chip tone={a.status === "ok" ? "good" : a.status === "stale" ? "crit" : "warn"}>{label("agent", a.status)}</Chip>
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 border-t border-line pt-3 text-xs text-fg-muted">
              {Object.entries(o.queue).map(([k, v]) => <span key={k}>{k}: <b className="tabular text-fg">{v}</b></span>)}
            </div>
          </Card>

          {/* alerts */}
          {o.alerts.length > 0 && (
            <Card title={t("alerts")} actions={<Button small disabled={ackBusy} onClick={async () => { setAckBusy(true); await run(() => post("/api/alerts/ack"), t("done")); setAckBusy(false); ov.reload(); }}>{t("ack_all")}</Button>}>
              <ul className="space-y-2">
                {o.alerts.map((a) => (
                  <li key={a.id} className="text-sm">
                    <Chip tone={a.level === "critical" ? "crit" : "warn"}>{a.level}</Chip>
                    <span className="ml-2 text-fg-muted">{a.message}</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}

          {/* live activity */}
          <Card title={t("live_activity")} actions={<span className="pulse-dot size-2 rounded-full bg-good" aria-hidden />}>
            {!feed.data?.length ? <Empty>{t("no_activity")}</Empty> : (
              <ul className="max-h-96 space-y-1.5 overflow-y-auto pr-1">
                {feed.data.map((a) => (
                  <li key={a.id} className="grid grid-cols-[4.5rem_1fr] gap-2 text-xs">
                    <span className="tabular text-fg-faint">{shortTime(a.ts, locale)}</span>
                    <span className="min-w-0 text-fg-muted"><span className="text-fg">{a.action}</span> <span className="text-fg-faint">{a.actor}</span>{a.entity_id ? ` · ${a.entity_id}` : ""}</span>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      </div>
    </div>
  );
}
