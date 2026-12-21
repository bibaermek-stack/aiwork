import { useEffect, useState } from "react";
import { get, post, qs } from "../api";
import { DeadlineChip } from "../components/DeadlineChip";
import { CandidateStatusChip } from "../components/StatusChip";
import { useToast } from "../components/toast";
import { Button, Card, Empty, Field, Input, Modal, Tabs, Textarea } from "../components/ui";
import { ago } from "../format";
import { usePoll } from "../hooks";
import { useI18n } from "../i18n";
import { CANDIDATE_STATUSES } from "../types";
import type { CandidateList, CandidateStatus } from "../types";

export function Candidates({ go, initialStatus }: { go: (to: string) => void; initialStatus?: string }) {
  const { t, label, locale } = useI18n();
  const [status, setStatus] = useState<string>(initialStatus ?? "");
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [adding, setAdding] = useState(false);
  useEffect(() => {
    const id = window.setTimeout(() => setDebounced(q), 300);
    return () => window.clearTimeout(id);
  }, [q]);
  useEffect(() => setStatus(initialStatus ?? ""), [initialStatus]);

  const list = usePoll(() => get<CandidateList>(`/api/candidates${qs({ status, q: debounced, limit: 100 })}`), [status, debounced]);
  const items = list.data?.items ?? [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("search_candidates")} aria-label={t("search_candidates")} className="w-72" />
          <span className="text-xs text-fg-faint tabular">{t("total_n", { n: list.data?.total ?? 0 })}</span>
        </div>
        <Button variant="primary" onClick={() => setAdding(true)}>{t("add_inbound")}</Button>
      </div>
      <Tabs value={status} onChange={setStatus}
        items={[{ id: "", label: t("all") }, ...CANDIDATE_STATUSES.map((s) => ({ id: s as string, label: label("status", s) }))]} />

      <Card className="overflow-hidden !p-0">
        {items.length === 0 ? <Empty>{list.loading ? t("loading") : t("no_candidates")}</Empty> : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-left text-sm">
              <thead className="border-b border-line text-xs text-fg-muted">
                <tr>
                  <th className="px-4 py-2.5 font-medium">{t("col_name")}</th>
                  <th className="px-4 py-2.5 font-medium">{t("col_city")}</th>
                  <th className="px-4 py-2.5 font-medium">{t("col_status")}</th>
                  <th className="px-4 py-2.5 font-medium">{t("col_next")}</th>
                  <th className="px-4 py-2.5 font-medium">{t("col_last")}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((c) => (
                  <tr key={c.candidate_id} tabIndex={0} role="link" onClick={() => go(`/candidates/${c.candidate_id}`)}
                    onKeyDown={(e) => e.key === "Enter" && go(`/candidates/${c.candidate_id}`)}
                    className="cursor-pointer border-b border-line/60 last:border-0 hover:bg-raised/60">
                    <td className="px-4 py-2.5">
                      <div className="text-fg">{c.full_name ?? <span className="text-fg-faint">{t("no_name")}</span>}</div>
                      <div className="text-xs text-fg-faint tabular">{c.phone ?? c.kaspi_external_id ?? c.candidate_id}</div>
                    </td>
                    <td className="px-4 py-2.5 text-fg-muted">{c.city ?? "—"}</td>
                    <td className="px-4 py-2.5">
                      <div className="flex flex-col items-start gap-1">
                        <CandidateStatusChip status={c.status} />
                        {c.reply_deadline && <DeadlineChip d={c.reply_deadline} />}
                      </div>
                    </td>
                    <td className="px-4 py-2.5 text-xs text-fg-muted max-w-60 truncate">{c.next_action ?? c.needs_human_reason ?? "—"}</td>
                    <td className="px-4 py-2.5 text-xs text-fg-muted whitespace-nowrap">{ago(c.last_message_at ?? c.updated_at, locale)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      {adding && <InboundModal onClose={() => { setAdding(false); list.reload(); }} go={go} />}
    </div>
  );
}

/** The operator pastes what a candidate wrote in Kaspi Работа (there is no official API to read it automatically). */
export function InboundModal({ onClose, go, prefill }: { onClose: () => void; go?: (to: string) => void; prefill?: { kaspi?: string; name?: string; phone?: string; city?: string } }) {
  const { t } = useI18n();
  const { run } = useToast();
  const [f, setF] = useState({ text: "", kaspi: prefill?.kaspi ?? "", name: prefill?.name ?? "", phone: prefill?.phone ?? "", city: prefill?.city ?? "" });
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF((x) => ({ ...x, [k]: e.target.value }));
  const valid = f.text.trim().length > 0 && (f.kaspi.trim() || f.phone.trim() || f.name.trim());

  const submit = async () => {
    setBusy(true);
    const r = await run(() => post<{ new_candidates: number; new_messages: number; unattached: number }>("/api/inbox", {
      text: f.text, kaspi_candidate_id: f.kaspi || null, name: f.name || null, phone: f.phone || null, city: f.city || null,
    }), t("inbound_saved"));
    setBusy(false);
    if (r) {
      onClose();
      if (go) go("/candidates");
    }
  };

  return (
    <Modal title={t("add_inbound")} onClose={onClose}>
      <div className="space-y-3">
        <p className="text-xs text-fg-muted">{t("add_inbound_hint")}</p>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label={t("f_name")}>{(id) => <Input id={id} value={f.name} onChange={set("name")} />}</Field>
          <Field label={t("f_phone")}>{(id) => <Input id={id} value={f.phone} onChange={set("phone")} placeholder="+7 7xx xxx xx xx" inputMode="tel" />}</Field>
          <Field label={t("f_kaspi_id")}>{(id) => <Input id={id} value={f.kaspi} onChange={set("kaspi")} />}</Field>
          <Field label={t("f_city")}>{(id) => <Input id={id} value={f.city} onChange={set("city")} />}</Field>
        </div>
        <Field label={t("f_message_text")}>{(id) => <Textarea id={id} value={f.text} onChange={set("text")} maxLength={4000} />}</Field>
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>{t("cancel")}</Button>
          <Button variant="primary" disabled={!valid || busy} onClick={submit}>{t("save")}</Button>
        </div>
      </div>
    </Modal>
  );
}

export type { CandidateStatus };
