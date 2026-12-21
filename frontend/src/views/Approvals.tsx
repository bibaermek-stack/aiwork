import { useState } from "react";
import { get, post, qs } from "../api";
import { DeadlineChip } from "../components/DeadlineChip";
import { OutboxStateChip } from "../components/StatusChip";
import { useToast } from "../components/toast";
import { AutoTextarea, Button, Card, Chip, Confirm, Empty, Input, Tabs } from "../components/ui";
import { ago } from "../format";
import { usePoll } from "../hooks";
import { useI18n } from "../i18n";
import type { OutboxRow, OutboxState } from "../types";

type Tab = "pending" | "manual" | "attention" | "recent";

const TAB_STATES: Record<Tab, OutboxState[]> = {
  pending: ["PENDING_APPROVAL"],
  manual: ["MANUAL_REQUIRED", "APPROVED", "SENDING"],
  attention: ["UNKNOWN", "FAILED", "BLOCKED"],
  recent: ["SENT", "DELIVERED", "READ", "DRY_RUN_SENT", "REJECTED", "CANCELLED"],
};

export function Approvals({ go }: { go: (to: string) => void }) {
  const { t } = useI18n();
  const [tab, setTab] = useState<Tab>("pending");
  const counts = usePoll(() => get<OutboxRow[]>(`/api/outbox${qs({ state: ["PENDING_APPROVAL", "MANUAL_REQUIRED", "UNKNOWN", "FAILED", "BLOCKED"], limit: 300 })}`), []);
  const rows = usePoll(() => get<OutboxRow[]>(`/api/outbox${qs({ state: TAB_STATES[tab], limit: 100 })}`), [tab]);
  const n = (states: OutboxState[]) => (counts.data ?? []).filter((r) => states.includes(r.state)).length;

  return (
    <div className="space-y-4">
      <Tabs<Tab> value={tab} onChange={setTab} items={[
        { id: "pending", label: t("tab_pending"), badge: n(["PENDING_APPROVAL"]) },
        { id: "manual", label: t("tab_manual"), badge: n(["MANUAL_REQUIRED"]) },
        { id: "attention", label: t("tab_attention"), badge: n(["UNKNOWN", "FAILED", "BLOCKED"]) },
        { id: "recent", label: t("tab_recent") },
      ]} />
      {tab === "manual" && <p className="text-xs text-fg-muted">{t("manual_explainer")}</p>}
      {tab === "attention" && <p className="text-xs text-fg-muted">{t("attention_explainer")}</p>}
      {!rows.data?.length ? <Card><Empty>{rows.loading ? t("loading") : t("nothing")}</Empty></Card> : (
        <ul className="space-y-3">
          {rows.data.map((r) => <OutboxCard key={r.id} row={r} go={go} onChanged={() => { rows.reload(); counts.reload(); }} />)}
        </ul>
      )}
    </div>
  );
}

function OutboxCard({ row, go, onChanged }: { row: OutboxRow; go: (to: string) => void; onChanged: () => void }) {
  const { t, label, locale } = useI18n();
  const { run, notify } = useToast();
  const [body, setBody] = useState(row.body);
  const [reason, setReason] = useState("");
  const [dialog, setDialog] = useState<null | "sent" | "unknown_sent" | "unknown_requeue" | "approve_report">(null);
  const edited = body !== row.body;
  const isReport = row.kind === "SUPERVISOR_REPORT";
  const act = async (fn: () => Promise<unknown>, ok: string) => { const r = await run(fn, ok); onChanged(); return r; };

  return (
    <li className="rounded-xl border border-line bg-surface p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <OutboxStateChip state={row.state} />
          <span className="text-sm text-fg">{label("kind", row.kind)}</span>
          <span className="text-xs text-fg-muted">{row.channel}{row.recipient ? ` → ${row.recipient}` : ""}</span>
          {row.dry_run && <Chip tone="neutral">dry-run</Chip>}
          {row.reply_deadline && row.channel === "KASPI" && <DeadlineChip d={row.reply_deadline} />}
        </div>
        <div className="flex items-center gap-2 text-xs text-fg-faint">
          {row.candidate_id && <button type="button" className="underline-offset-2 hover:underline" onClick={() => go(`/candidates/${row.candidate_id}`)}>#{row.candidate_id}</button>}
          <span>{ago(row.created_at, locale)}</span>
        </div>
      </div>

      {row.state === "PENDING_APPROVAL" ? (
        <AutoTextarea className="mt-3" value={body} onChange={(e) => setBody(e.target.value)} maxLength={1500} aria-label={t("message_text")} />
      ) : (
        <p className="mt-3 whitespace-pre-wrap rounded-lg border border-line bg-page px-3 py-2 text-sm">{row.body}</p>
      )}
      {row.original_body && <p className="mt-1 text-xs text-fg-faint">{t("edited_by_human")}</p>}

      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-fg-muted">
        {row.confidence !== null && <span>{t("confidence")}: <b className="tabular text-fg">{Math.round(row.confidence * 100)}%</b></span>}
        {row.kb_entry_ids.length > 0 && <span>KB: {row.kb_entry_ids.map((i) => `#${i}`).join(", ")}</span>}
        {row.risk_flags.map((f) => <Chip key={f} tone={["PAYMENT_REQUEST", "SENSITIVE_DATA", "UNKNOWN_RECIPIENT", "REGISTRATION_NOT_CONFIRMED", "DUPLICATE_CONTENT"].includes(f) ? "crit" : "warn"}>{label("risk", f)}</Chip>)}
      </div>
      {row.decision_reason && row.state !== "PENDING_APPROVAL" && (row.risk_flags.length === 0 || row.state === "BLOCKED") && <p className="mt-1.5 text-xs text-fg-faint">{row.decision_reason}</p>}
      {row.last_error && <p className="mt-1.5 text-xs text-serious">{row.last_error}</p>}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        {row.state === "PENDING_APPROVAL" && (
          <>
            <Button variant="good" disabled={!body.trim()} onClick={() => (isReport ? setDialog("approve_report") : act(() => post(`/api/outbox/${row.id}/approve`, edited ? { edited_body: body } : {}), t("approved")))}>
              {edited ? t("approve_edited") : t("approve")}
            </Button>
            <Input className="!w-56" value={reason} onChange={(e) => setReason(e.target.value)} placeholder={t("reason_optional")} aria-label={t("reason_optional")} />
            <Button variant="danger" onClick={() => act(() => post(`/api/outbox/${row.id}/reject`, { reason }), t("rejected"))}>{t("reject")}</Button>
          </>
        )}
        {row.state === "MANUAL_REQUIRED" && (
          <>
            <Button onClick={async () => { try { await navigator.clipboard.writeText(row.body); notify(t("copied")); } catch { notify(t("copy_failed"), "warn"); } }}>{t("copy_text")}</Button>
            {row.manual_link && /^https:\/\/(wa\.me|api\.whatsapp\.com)\//.test(row.manual_link) && (
              <a href={row.manual_link} target="_blank" rel="noopener noreferrer" className="inline-flex rounded-lg border border-line-strong px-3.5 py-2 text-sm hover:bg-raised">{t("open_whatsapp")}</a>
            )}
            <Button variant="good" onClick={() => setDialog("sent")}>{t("mark_sent")}</Button>
            <Button variant="danger" onClick={() => act(() => post(`/api/outbox/${row.id}/cancel`, { reason: "operator cancelled" }), t("cancelled"))}>{t("cancel_message")}</Button>
          </>
        )}
        {row.state === "APPROVED" && <Button variant="danger" onClick={() => act(() => post(`/api/outbox/${row.id}/cancel`, { reason: "operator cancelled" }), t("cancelled"))}>{t("cancel_message")}</Button>}
        {row.state === "UNKNOWN" && (
          <>
            <Button variant="good" onClick={() => setDialog("unknown_sent")}>{t("unknown_was_sent")}</Button>
            <Button variant="danger" onClick={() => setDialog("unknown_requeue")}>{t("unknown_not_sent")}</Button>
          </>
        )}
        {row.state === "FAILED" && <Button onClick={() => act(() => post(`/api/outbox/${row.id}/requeue`, { confirm_not_delivered: false }), t("queued"))}>{t("retry")}</Button>}
      </div>

      {dialog === "sent" && (
        <Confirm title={t("mark_sent")} confirmLabel={t("mark_sent")} body={t("mark_sent_body")} onCancel={() => setDialog(null)}
          onConfirm={async () => { setDialog(null); await act(() => post(`/api/outbox/${row.id}/confirm-sent`), t("done")); }} />
      )}
      {dialog === "unknown_sent" && (
        <Confirm title={t("unknown_was_sent")} confirmLabel={t("unknown_was_sent")} body={t("unknown_sent_body")} onCancel={() => setDialog(null)}
          onConfirm={async () => { setDialog(null); await act(() => post(`/api/outbox/${row.id}/confirm-sent`), t("done")); }} />
      )}
      {dialog === "unknown_requeue" && (
        <Confirm danger title={t("unknown_not_sent")} confirmLabel={t("requeue")} phrase="RESEND" body={t("unknown_requeue_body")} onCancel={() => setDialog(null)}
          onConfirm={async () => { setDialog(null); await act(() => post(`/api/outbox/${row.id}/requeue`, { confirm_not_delivered: true }), t("queued")); }} />
      )}
      {dialog === "approve_report" && (
        <Confirm title={t("approve")} confirmLabel={t("approve")} body={<><p>{t("approve_report_body")}</p><pre className="mt-3 whitespace-pre-wrap rounded-lg border border-line bg-page p-3 text-fg">{body}</pre></>} onCancel={() => setDialog(null)}
          onConfirm={async () => { setDialog(null); await act(() => post(`/api/outbox/${row.id}/approve`, edited ? { edited_body: body } : {}), t("approved")); }} />
      )}
    </li>
  );
}
