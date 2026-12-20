import { useRef, useState } from "react";
import { get, patch, post, qs, upload } from "../api";
import { useToast } from "../components/toast";
import { Button, Card, Chip, Confirm, Empty, Field, Input, Modal, Select, Stat, Tabs, Textarea } from "../components/ui";
import { ago, dateTime, parseIso, toLocalInput } from "../format";
import { usePoll } from "../hooks";
import { useI18n } from "../i18n";
import type { ImportReport, KBEntry, KBGap, KBStats } from "../types";

const CATEGORIES = ["working_conditions", "schedule", "duties", "payment", "thermobag", "vehicles", "registration", "faq", "office", "reporting", "scripts"];
type Tab = "entries" | "gaps" | "import";

export function Knowledge() {
  const { t, label } = useI18n();
  const [tab, setTab] = useState<Tab>("entries");
  const [status, setStatus] = useState("");
  const [category, setCategory] = useState("");
  const [q, setQ] = useState("");
  const [edit, setEdit] = useState<KBEntry | "new" | null>(null);
  const stats = usePoll(() => get<KBStats>("/api/kb/stats"), [], 6000);
  const entries = usePoll(() => get<KBEntry[]>(`/api/kb${qs({ status, category, q })}`), [status, category, q], 5000);
  const gaps = usePoll(() => get<KBGap[]>("/api/kb/gaps"), [], 6000);
  const { run } = useToast();
  const s = stats.data;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label={label("kbstatus", "VERIFIED")} value={s?.VERIFIED ?? "—"} tone="good" foot={t("kb_verified_hint")} />
        <Stat label={label("kbstatus", "DRAFT")} value={s?.DRAFT ?? "—"} tone={s?.DRAFT ? "warn" : undefined} foot={t("kb_draft_hint")} />
        <Stat label={t("kb_expiring")} value={s?.expired_or_expiring_7d ?? "—"} tone={s?.expired_or_expiring_7d ? "serious" : undefined} />
        <Stat label={t("kb_gaps")} value={gaps.data?.length ?? "—"} tone={gaps.data?.length ? "warn" : undefined} />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Tabs<Tab> value={tab} onChange={setTab} items={[
          { id: "entries", label: t("kb_entries") }, { id: "gaps", label: t("kb_gaps"), badge: gaps.data?.length }, { id: "import", label: t("kb_import") },
        ]} />
        <div className="flex gap-2">
          <Button onClick={async () => { await run(() => post<{ created: number }>("/api/kb/seed"), t("done")); entries.reload(); }}>{t("kb_seed")}</Button>
          <Button variant="primary" onClick={() => setEdit("new")}>{t("kb_new")}</Button>
        </div>
      </div>

      {tab === "entries" && (
        <>
          <div className="flex flex-wrap gap-2">
            <Input className="!w-64" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("search")} aria-label={t("search")} />
            <Select className="!w-44" value={status} onChange={(e) => setStatus(e.target.value)} aria-label={t("col_status")}>
              <option value="">{t("all")}</option>
              {["DRAFT", "VERIFIED", "DEPRECATED"].map((x) => <option key={x} value={x}>{label("kbstatus", x)}</option>)}
            </Select>
            <Select className="!w-52" value={category} onChange={(e) => setCategory(e.target.value)} aria-label={t("category")}>
              <option value="">{t("all")}</option>
              {CATEGORIES.map((x) => <option key={x} value={x}>{label("category", x)}</option>)}
            </Select>
          </div>
          {!entries.data?.length ? <Card><Empty>{entries.loading ? t("loading") : t("kb_empty")}</Empty></Card> : (
            <ul className="space-y-2.5">
              {entries.data.map((e) => <EntryRow key={e.id} e={e} onEdit={() => setEdit(e)} onChanged={() => { entries.reload(); stats.reload(); }} />)}
            </ul>
          )}
        </>
      )}
      {tab === "gaps" && <Gaps gaps={gaps.data ?? []} onChanged={() => { gaps.reload(); entries.reload(); }} onAnswer={(g) => setEdit({ id: 0, category: "faq", language: g.language ?? "ru", title: g.question, answer: "", keywords: "", key: null, status: "DRAFT", volatile: false, valid_until: null, source: null, source_excerpt: null, verified_by: null, verified_at: null, version: 1, updated_at: null })} />}
      {tab === "import" && <ImportPanel onDone={() => { entries.reload(); stats.reload(); }} />}
      {edit && <EntryEditor entry={edit === "new" ? null : edit} onClose={() => { setEdit(null); entries.reload(); stats.reload(); gaps.reload(); }} />}
    </div>
  );
}

function EntryRow({ e, onEdit, onChanged }: { e: KBEntry; onEdit: () => void; onChanged: () => void }) {
  const { t, label, locale } = useI18n();
  const { run } = useToast();
  const [verify, setVerify] = useState(false);
  const [deprecate, setDeprecate] = useState(false);
  const [ttl, setTtl] = useState("");
  const expired = e.valid_until ? (parseIso(e.valid_until)?.getTime() ?? Infinity) < Date.now() : false;
  const placeholder = e.answer.includes("⚠ TODO");
  return (
    <li className="rounded-xl border border-line bg-surface p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <Chip tone={e.status === "VERIFIED" ? (expired ? "serious" : "good") : e.status === "DRAFT" ? "warn" : "neutral"}>{expired ? t("expired") : label("kbstatus", e.status)}</Chip>
            <span className="text-xs text-fg-muted">{label("category", e.category)} · {e.language}{e.volatile ? ` · ${t("volatile")}` : ""}</span>
          </div>
          <h3 className="mt-1.5 text-sm font-medium text-fg">{e.title}</h3>
        </div>
        <div className="flex gap-2">
          <Button small onClick={onEdit}>{t("edit")}</Button>
          {e.status !== "VERIFIED" || expired ? <Button small variant="good" disabled={placeholder} onClick={() => setVerify(true)}>{t("verify")}</Button> : null}
          {e.status !== "DEPRECATED" && <Button small variant="danger" onClick={() => setDeprecate(true)}>{t("deprecate")}</Button>}
        </div>
      </div>
      <p className="mt-2 whitespace-pre-wrap text-sm text-fg-muted">{e.answer}</p>
      <p className="mt-2 text-xs text-fg-faint">
        {e.source ? `${t("source")}: ${e.source}` : ""}
        {e.verified_by ? ` · ${t("verified_by")}: ${e.verified_by} (${ago(e.verified_at, locale)})` : ""}
        {e.valid_until ? ` · ${t("valid_until")}: ${dateTime(e.valid_until, locale)}` : ""}
      </p>
      {e.status === "DRAFT" && e.source?.startsWith("whatsapp-export") && <p className="mt-1 text-xs text-warn">{t("draft_from_chat_warning")}</p>}
      {placeholder && <p className="mt-1 text-xs text-warn">{t("placeholder_warning")}</p>}

      {verify && (
        <Confirm title={t("verify")} confirmLabel={t("verify")} onCancel={() => setVerify(false)}
          body={<div className="space-y-3"><p>{t("verify_body")}</p>
            <Field label={t("ttl_days")} hint={e.volatile ? t("ttl_required_for_volatile") : t("ttl_optional")}>{(id) => <Input id={id} type="number" min={1} max={365} value={ttl} onChange={(x) => setTtl(x.target.value)} />}</Field></div>}
          onConfirm={async () => { setVerify(false); await run(() => post(`/api/kb/${e.id}/verify`, ttl ? { ttl_days: Number(ttl) } : {}), t("done")); onChanged(); }} />
      )}
      {deprecate && (
        <Confirm danger title={t("deprecate")} confirmLabel={t("deprecate")} body={t("deprecate_body")} onCancel={() => setDeprecate(false)}
          onConfirm={async () => { setDeprecate(false); await run(() => post(`/api/kb/${e.id}/deprecate`, { reason: "operator" }), t("done")); onChanged(); }} />
      )}
    </li>
  );
}

function EntryEditor({ entry, onClose }: { entry: KBEntry | null; onClose: () => void }) {
  const { t, label } = useI18n();
  const { run } = useToast();
  const isNew = !entry || entry.id === 0;
  const [f, setF] = useState({
    category: entry?.category ?? "faq", title: entry?.title ?? "", answer: entry?.answer ?? "", language: entry?.language ?? "ru",
    keywords: entry?.keywords ?? "", volatile: entry?.volatile ?? false, source: entry?.source ?? "",
    valid_until: entry?.valid_until ? toLocalInput(parseIso(entry.valid_until) ?? new Date()) : "",
  });
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((x) => ({ ...x, [k]: v }));
  return (
    <Modal wide title={isNew ? t("kb_new") : t("edit")} onClose={onClose}>
      <div className="space-y-3">
        {!isNew && entry?.status === "VERIFIED" && <p className="rounded-lg border border-warn/50 bg-warn/10 p-2 text-xs text-fg">{t("edit_resets_verification")}</p>}
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label={t("category")}>{(id) => <Select id={id} value={f.category} onChange={(e) => set("category", e.target.value)}>{CATEGORIES.map((x) => <option key={x} value={x}>{label("category", x)}</option>)}</Select>}</Field>
          <Field label={t("f_language")}>{(id) => <Select id={id} value={f.language} onChange={(e) => set("language", e.target.value)}><option value="ru">ru</option><option value="kk">kk</option></Select>}</Field>
          <Field label={t("valid_until")}>{(id) => <Input id={id} type="datetime-local" value={f.valid_until} onChange={(e) => set("valid_until", e.target.value)} />}</Field>
        </div>
        <Field label={t("question_title")}>{(id) => <Input id={id} value={f.title} onChange={(e) => set("title", e.target.value)} maxLength={300} />}</Field>
        <Field label={t("answer")} hint={t("answer_hint")}>{(id) => <Textarea id={id} className="min-h-40" value={f.answer} onChange={(e) => set("answer", e.target.value)} maxLength={3000} />}</Field>
        <Field label={t("keywords")}>{(id) => <Input id={id} value={f.keywords} onChange={(e) => set("keywords", e.target.value)} maxLength={500} />}</Field>
        <Field label={t("source")} hint={t("source_hint")}>{(id) => <Input id={id} value={f.source} onChange={(e) => set("source", e.target.value)} maxLength={300} />}</Field>
        <label className="flex items-center gap-2 text-sm text-fg-muted"><input type="checkbox" checked={f.volatile} onChange={(e) => set("volatile", e.target.checked)} className="size-4 accent-[var(--color-accent)]" />{t("volatile_hint")}</label>
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>{t("cancel")}</Button>
          <Button variant="primary" disabled={f.title.trim().length < 3 || f.answer.trim().length < 3} onClick={async () => {
            const body = { ...f, valid_until: f.valid_until || null, source: f.source || null };
            const r = isNew ? await run(() => post("/api/kb", body), t("saved")) : await run(() => patch(`/api/kb/${entry!.id}`, body), t("saved"));
            if (r) onClose();
          }}>{t("save")}</Button>
        </div>
      </div>
    </Modal>
  );
}

function Gaps({ gaps, onChanged, onAnswer }: { gaps: KBGap[]; onChanged: () => void; onAnswer: (g: KBGap) => void }) {
  const { t, locale } = useI18n();
  const { run } = useToast();
  if (!gaps.length) return <Card><Empty>{t("no_gaps")}</Empty></Card>;
  return (
    <Card title={t("kb_gaps")}>
      <p className="mb-3 text-xs text-fg-muted">{t("gaps_hint")}</p>
      <ul className="divide-y divide-line">
        {gaps.map((g) => (
          <li key={g.id} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
            <div className="min-w-0">
              <p className="text-sm text-fg break-words">{g.question}</p>
              <p className="text-xs text-fg-faint">{t("asked_n", { n: g.count })} · {ago(g.updated_at, locale)}</p>
            </div>
            <div className="flex gap-2">
              <Button small variant="primary" onClick={() => onAnswer(g)}>{t("add_answer")}</Button>
              <Button small onClick={async () => { await run(() => post(`/api/kb/gaps/${g.id}/resolve`, {}), t("done")); onChanged(); }}>{t("dismiss")}</Button>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function ImportPanel({ onDone }: { onDone: () => void }) {
  const { t } = useI18n();
  const { run } = useToast();
  const fileRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [staff, setStaff] = useState("");
  const [report, setReport] = useState<ImportReport | null>(null);
  const [apply, setApply] = useState(false);

  const go = async (dry: boolean) => {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    const r = await run(() => upload<ImportReport>(`/api/kb/import-file${qs({ dry_run: String(dry), staff })}`, form), dry ? undefined : t("done"));
    if (r) { setReport(r); if (!dry) onDone(); }
  };

  return (
    <Card title={t("kb_import")}>
      <p className="mb-4 text-sm text-fg-muted">{t("import_explainer")}</p>
      <div className="grid gap-3 md:grid-cols-2">
        <Field label={t("import_file")} hint={t("import_file_hint")}>{(id) => <input id={id} ref={fileRef} type="file" accept=".txt,.zip" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setReport(null); }} className="block w-full text-sm text-fg-muted file:mr-3 file:rounded-lg file:border file:border-line-strong file:bg-raised file:px-3 file:py-2 file:text-fg" />}</Field>
        <Field label={t("import_staff")} hint={t("import_staff_hint")}>{(id) => <Input id={id} value={staff} onChange={(e) => setStaff(e.target.value)} placeholder="Айгүл (менеджер), Нұрлан" />}</Field>
      </div>
      <div className="mt-4 flex gap-2">
        <Button disabled={!file} onClick={() => go(true)}>{t("import_preview")}</Button>
        <Button variant="primary" disabled={!file || !report?.dry_run} onClick={() => setApply(true)}>{t("import_apply")}</Button>
      </div>
      {report && (
        <div className="mt-4 rounded-lg border border-line bg-page p-3 text-sm">
          <p className="mb-2"><Chip tone={report.dry_run ? "neutral" : "good"}>{report.dry_run ? t("dry_run") : t("done")}</Chip></p>
          <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-xs sm:grid-cols-3">
            {([["messages", report.messages], ["candidates", report.candidates], ["created", report.created], ["skipped_duplicate", report.skipped_duplicate],
              ["skipped_injection", report.skipped_injection], ["skipped_short", report.skipped_short], ["secrets_redacted", report.secrets_redacted]] as [string, number][]).map(([k, v]) => (
              <div key={k} className="flex justify-between gap-2"><dt className="text-fg-muted">{t(`imp_${k}` as never)}</dt><dd className="tabular text-fg">{v}</dd></div>
            ))}
          </dl>
          <p className="mt-2 text-xs text-fg-faint">{t("import_authors")}: {Object.entries(report.authors).map(([a, n]) => `${a} (${n})`).join(", ")}</p>
        </div>
      )}
      {apply && <Confirm title={t("import_apply")} confirmLabel={t("import_apply")} body={t("import_apply_body")} onCancel={() => setApply(false)} onConfirm={async () => { setApply(false); await go(false); }} />}
    </Card>
  );
}
