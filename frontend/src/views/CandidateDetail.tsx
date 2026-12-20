import { useState } from "react";
import { get, post } from "../api";
import { CandidateStatusChip, OutboxStateChip } from "../components/StatusChip";
import { useToast } from "../components/toast";
import { Button, Card, Chip, Confirm, Empty, Field, Input, KV, Select, Textarea } from "../components/ui";
import { ago, dateTime, toLocalInput } from "../format";
import { usePoll } from "../hooks";
import { useI18n } from "../i18n";
import { CANDIDATE_STATUSES } from "../types";
import type { Candidate, CandidateDetail as Detail, CandidateStatus, DuplicatePair } from "../types";
import { InboundModal } from "./Candidates";

const SETTABLE: CandidateStatus[] = CANDIDATE_STATUSES.filter((s) => s !== "REGISTERED" && s !== "SUPERVISOR_NOTIFIED");

export function CandidateDetail({ id, go }: { id: string; go: (to: string) => void }) {
  const { t, label, locale } = useI18n();
  const { run, notify } = useToast();
  const d = usePoll(() => get<Detail>(`/api/candidates/${encodeURIComponent(id)}`), [id]);
  const dup = usePoll(() => get<DuplicatePair[]>("/api/duplicates"), [id], 8000);
  const [confirmReg, setConfirmReg] = useState(false);
  const [draftText, setDraftText] = useState("");
  const [draftChannel, setDraftChannel] = useState<"KASPI" | "WHATSAPP">("KASPI");
  const [newStatus, setNewStatus] = useState<CandidateStatus>("CONTACTED");
  const [note, setNote] = useState("");
  const [when, setWhen] = useState(() => { const x = new Date(Date.now() + 24 * 3600 * 1000); x.setMinutes(0, 0, 0); return toLocalInput(x); });
  const [place, setPlace] = useState("");
  const [addMsg, setAddMsg] = useState(false);

  if (d.error?.status === 404) return <Empty>{t("not_found")}</Empty>;
  if (!d.data) return <p className="p-6 text-fg-muted">{t("loading")}</p>;
  const { candidate: c, messages, outbox, interviews } = d.data;
  const pairs = (dup.data ?? []).filter((p) => p.a?.candidate_id === id || p.b?.candidate_id === id);
  const confirmed = c.registration_status === "CONFIRMED";
  const hasClaim = c.registration_status === "CLAIMED_BY_CANDIDATE";
  const act = async <T,>(fn: () => Promise<T>, ok?: string) => { const r = await run(fn, ok); d.reload(); return r; };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <Button small onClick={() => go("/candidates")}>← {t("nav_candidates")}</Button>
          <h1 className="mt-3 text-xl font-semibold">{c.full_name ?? t("no_name")}</h1>
          <div className="mt-1.5 flex flex-wrap items-center gap-2 text-sm text-fg-muted">
            <CandidateStatusChip status={c.status} />
            {c.city && <span>{c.city}</span>}
            {c.phone && <span className="tabular">{c.phone}</span>}
            <span className="text-fg-faint">#{c.candidate_id}</span>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => setAddMsg(true)}>{t("add_inbound")}</Button>
          <Button onClick={() => act(() => post(`/api/candidates/${id}/reprocess`), t("queued"))}>{t("reprocess")}</Button>
        </div>
      </div>

      {c.status === "NEEDS_HUMAN_REVIEW" && (
        <div className="rounded-xl border border-warn/50 bg-warn/10 p-4 text-sm">
          <Chip tone="warn">{label("status", "NEEDS_HUMAN_REVIEW")}</Chip>
          <p className="mt-2 text-fg">{c.needs_human_reason ?? t("review_needed")}</p>
          <div className="mt-3 grid gap-2 sm:grid-cols-[14rem_1fr_auto]">
            <Select value={newStatus} onChange={(e) => setNewStatus(e.target.value as CandidateStatus)} aria-label={t("set_status")}>
              {SETTABLE.filter((s) => s !== "NEEDS_HUMAN_REVIEW").map((s) => <option key={s} value={s}>{label("status", s)}</option>)}
            </Select>
            <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder={t("note_optional")} />
            <Button variant="primary" onClick={() => act(() => post(`/api/candidates/${id}/status`, { status: newStatus, note }), t("done"))}>{t("resolve_review")}</Button>
          </div>
        </div>
      )}

      {pairs.length > 0 && <DuplicateBox id={id} pairs={pairs} onDone={() => { d.reload(); dup.reload(); }} go={go} />}

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <div className="space-y-4">
          <Card title={t("conversation")} actions={<span className="text-xs text-fg-faint">{t("untrusted_note")}</span>}>
            {messages.length === 0 ? <Empty>{t("no_messages")}</Empty> : (
              <ol className="max-h-[28rem] space-y-2.5 overflow-y-auto pr-1">
                {messages.map((m) => (
                  <li key={m.id} className={m.direction === "IN" ? "flex" : "flex justify-end"}>
                    <div className={`max-w-[85%] rounded-xl border px-3 py-2 text-sm ${m.direction === "IN" ? "border-line bg-raised" : "border-accent-strong/60 bg-accent-strong/15"}`}>
                      <div className="mb-0.5 flex items-center gap-2 text-[11px] text-fg-faint">
                        <span>{m.direction === "IN" ? t("from_candidate") : t("from_us")} · {m.channel}</span>
                        <span>{ago(m.created_at, locale)}</span>
                        {m.flags.length > 0 && <Chip tone="warn">{m.flags.join(", ")}</Chip>}
                      </div>
                      {/* candidate text is data: rendered as plain text only, never as markup or instructions */}
                      <p className="whitespace-pre-wrap break-words">{m.text}</p>
                    </div>
                  </li>
                ))}
              </ol>
            )}
          </Card>

          <Card title={t("write_reply")}>
            <p className="mb-2 text-xs text-fg-muted">{t("write_reply_hint")}</p>
            <Textarea value={draftText} onChange={(e) => setDraftText(e.target.value)} maxLength={1500} aria-label={t("write_reply")} />
            <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
              <Select value={draftChannel} onChange={(e) => setDraftChannel(e.target.value as "KASPI" | "WHATSAPP")} className="!w-44" aria-label={t("channel")}>
                <option value="KASPI">Kaspi Работа</option>
                <option value="WHATSAPP">WhatsApp</option>
              </Select>
              <Button variant="primary" disabled={!draftText.trim()} onClick={async () => {
                const r = await act(() => post(`/api/candidates/${id}/draft`, { text: draftText, channel: draftChannel }), t("draft_saved"));
                if (r) { setDraftText(""); go("/approvals"); }
              }}>{t("save_draft")}</Button>
            </div>
          </Card>

          <Card title={t("outbox_of_candidate")}>
            {outbox.length === 0 ? <Empty>{t("nothing")}</Empty> : (
              <ul className="divide-y divide-line">
                {outbox.map((o) => (
                  <li key={o.id} className="py-2.5 text-sm">
                    <div className="flex flex-wrap items-center gap-2">
                      <OutboxStateChip state={o.state} />
                      <span className="text-xs text-fg-muted">{label("kind", o.kind)} · {o.channel} · {ago(o.created_at, locale)}</span>
                    </div>
                    <p className="mt-1 whitespace-pre-wrap text-fg-muted line-clamp-3">{o.body}</p>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>

        <div className="space-y-4">
          <Card title={t("registration")}>
            <div className="mb-3 flex items-center gap-2">
              <Chip tone={confirmed ? "good" : hasClaim ? "warn" : "neutral"}>{label("reg", c.registration_status)}</Chip>
              {c.registration_evidence && c.registration_evidence !== "NONE" && <span className="text-xs text-fg-muted">{label("evidence", c.registration_evidence)}</span>}
            </div>
            <p className="mb-3 text-xs text-fg-muted">{confirmed ? t("reg_confirmed_by", { who: c.registration_confirmed_by ?? "—" }) : hasClaim ? t("reg_claim_hint") : t("reg_not_confirmed")}</p>
            <Button variant="good" disabled={confirmed || !c.full_name || !c.city} onClick={() => setConfirmReg(true)}>{t("confirm_registration")}</Button>
            {(!c.full_name || !c.city) && !confirmed && <p className="mt-2 text-xs text-fg-faint">{t("need_name_city")}</p>}
            {confirmed && !c.supervisor_notified && (
              <Button className="mt-3" onClick={async () => {
                const r = await act(() => post<{ outbox_id: number | null; risk_flags: string[] }>(`/api/candidates/${id}/prepare-report`));
                if (!r) return;
                if (r.outbox_id) { notify(t("report_prepared")); go("/approvals"); }
                else notify(`${t("report_not_created")}: ${r.risk_flags.map((f) => label("risk", f)).join(", ")}`, "warn");
              }}>{t("prepare_report")}</Button>
            )}
            {c.supervisor_notified && <p className="mt-3 text-xs text-fg-muted"><Chip tone="good">{t("reported")}</Chip> {dateTime(c.supervisor_notified_at, locale)}</p>}
          </Card>

          <Card title={t("interview")}>
            {interviews.length === 0 ? <p className="mb-3 text-xs text-fg-faint">{t("no_interviews")}</p> : (
              <ul className="mb-3 space-y-2">
                {interviews.map((iv) => (
                  <li key={iv.id} className="rounded-lg border border-line bg-raised px-3 py-2 text-sm">
                    <div className="flex items-center justify-between gap-2">
                      <span className="tabular">{dateTime(iv.scheduled_at, locale)}</span>
                      <Chip tone={iv.status === "COMPLETED" ? "good" : iv.status === "NO_SHOW" ? "serious" : "neutral"}>{label("interview", iv.status)}</Chip>
                    </div>
                    <div className="text-xs text-fg-muted">{iv.kind}{iv.location ? ` · ${iv.location}` : ""}</div>
                    {iv.status === "SCHEDULED" && (
                      <div className="mt-2 flex gap-2">
                        <Button small variant="good" onClick={() => act(() => post(`/api/candidates/${id}/attendance`, { status: "COMPLETED" }), t("done"))}>{t("attended")}</Button>
                        <Button small onClick={() => act(() => post(`/api/candidates/${id}/attendance`, { status: "NO_SHOW" }), t("done"))}>{t("no_show")}</Button>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
            <div className="space-y-2 border-t border-line pt-3">
              <Field label={t("when")}>{(i) => <Input id={i} type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} />}</Field>
              <Field label={t("place")}>{(i) => <Input id={i} value={place} onChange={(e) => setPlace(e.target.value)} />}</Field>
              <Button variant="primary" onClick={() => act(() => post(`/api/candidates/${id}/interview`, { when, location: place || null, kind: "OFFICE" }), t("scheduled"))}>{t("schedule")}</Button>
            </div>
          </Card>

          <Card title={t("details")}>
            <dl>
              <KV k={t("f_city")} v={c.city} />
              <KV k={t("f_vehicle")} v={c.vehicle_type ? label("vehicle", c.vehicle_type) : null} />
              <KV k={t("f_language")} v={c.language ? label("lang", c.language) : null} />
              <KV k={t("f_kaspi_id")} v={c.kaspi_external_id} />
              <KV k={t("next_action")} v={c.next_action} />
              <KV k={t("last_inbound")} v={ago(c.last_inbound_at, locale)} />
              <KV k={t("last_outbound")} v={ago(c.last_outbound_at, locale)} />
              <KV k={t("followups")} v={c.followup_count} />
              <KV k={t("notes")} v={c.notes} />
            </dl>
            <div className="mt-3 grid grid-cols-[1fr_auto] gap-2">
              <Select value={newStatus} onChange={(e) => setNewStatus(e.target.value as CandidateStatus)} aria-label={t("set_status")}>
                {SETTABLE.map((s) => <option key={s} value={s}>{label("status", s)}</option>)}
              </Select>
              <Button disabled={c.status === "NEEDS_HUMAN_REVIEW"} onClick={() => act(() => post(`/api/candidates/${id}/status`, { status: newStatus, note: "" }), t("done"))}>{t("set_status")}</Button>
            </div>
          </Card>
        </div>
      </div>

      {confirmReg && (
        <Confirm title={t("confirm_registration")} confirmLabel={t("confirm_registration")}
          body={<><p>{t("confirm_registration_body", { name: c.full_name ?? "", city: c.city ?? "" })}</p><p className="mt-2 text-fg-faint">{t("confirm_registration_warn")}</p></>}
          onCancel={() => setConfirmReg(false)}
          onConfirm={async () => { setConfirmReg(false); await act(() => post(`/api/candidates/${id}/confirm-registration`), t("registration_confirmed")); }} />
      )}
      {addMsg && <InboundModal onClose={() => { setAddMsg(false); d.reload(); }} prefill={prefillOf(c)} />}
    </div>
  );
}

function prefillOf(c: Candidate) {
  return { kaspi: c.kaspi_external_id ?? "", name: c.full_name ?? "", phone: c.phone ?? "", city: c.city ?? "" };
}

function DuplicateBox({ id, pairs, onDone, go }: { id: string; pairs: DuplicatePair[]; onDone: () => void; go: (to: string) => void }) {
  const { t } = useI18n();
  const { run } = useToast();
  const [merge, setMerge] = useState<{ keep: string; drop: string } | null>(null);
  return (
    <div className="rounded-xl border border-serious/50 bg-serious/10 p-4 text-sm">
      <Chip tone="serious">{t("possible_duplicate")}</Chip>
      <p className="mt-2 text-fg-muted">{t("duplicate_hint")}</p>
      <ul className="mt-3 space-y-2">
        {pairs.map((p) => {
          const other = p.a?.candidate_id === id ? p.b : p.a;
          if (!other) return null;
          return (
            <li key={p.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-surface px-3 py-2">
              <button type="button" className="text-left hover:underline" onClick={() => go(`/candidates/${other.candidate_id}`)}>
                {other.full_name ?? other.candidate_id} · {other.city ?? "—"} <span className="text-xs text-fg-faint">({p.reason})</span>
              </button>
              <span className="flex gap-2">
                <Button small onClick={async () => { await run(() => post(`/api/duplicates/${p.id}/dismiss`), t("done")); onDone(); }}>{t("not_same_person")}</Button>
                <Button small variant="danger" onClick={() => setMerge({ keep: id, drop: other.candidate_id })}>{t("merge")}</Button>
              </span>
            </li>
          );
        })}
      </ul>
      {merge && (
        <Confirm danger title={t("merge")} confirmLabel={t("merge")} phrase="MERGE" body={t("merge_body")} onCancel={() => setMerge(null)}
          onConfirm={async () => { const m = merge; setMerge(null); await run(() => post(`/api/duplicates/merge?keep_id=${encodeURIComponent(m.keep)}&drop_id=${encodeURIComponent(m.drop)}`), t("done")); onDone(); }} />
      )}
    </div>
  );
}
