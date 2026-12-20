import { useEffect, useState } from "react";
import { del, get, post, put } from "../api";
import { useToast } from "../components/toast";
import { Button, Card, Chip, Confirm, Empty, Field, Input, KV } from "../components/ui";
import { usePoll } from "../hooks";
import { useI18n } from "../i18n";
import type { Mode, SettingsView, SlotsConfig } from "../types";

const MODES: Mode[] = ["MANUAL", "SEMI_AUTO", "AUTO"];
const DAYS = [1, 2, 3, 4, 5, 6, 7];
const NEVER_AUTO = new Set(["CUSTOM"]);

export function Settings() {
  const { t, label } = useI18n();
  const { run } = useToast();
  const st = usePoll(() => get<SettingsView>("/api/settings"), [], 5000);
  const [liveDialog, setLiveDialog] = useState<null | "on" | "off">(null);
  const [modeDialog, setModeDialog] = useState<Mode | null>(null);
  const s = st.data;
  if (!s) return <p className="p-6 text-fg-muted">{t("loading")}</p>;
  const reload = st.reload;

  return (
    <div className="grid gap-5 xl:grid-cols-2">
      <div className="space-y-5">
        <Card title={t("mode")}>
          <div className="grid gap-2.5">
            {MODES.map((m) => (
              <button key={m} type="button" aria-pressed={s.mode === m} onClick={() => s.mode !== m && setModeDialog(m)}
                className={`rounded-xl border p-3.5 text-left transition-colors ${s.mode === m ? "border-accent bg-accent/10" : "border-line hover:bg-raised"}`}>
                <div className="flex items-center justify-between"><span className="font-medium">{label("mode", m)}</span>{s.mode === m && <Chip tone="accent">{t("active")}</Chip>}</div>
                <p className="mt-1 text-xs text-fg-muted">{t(`mode_${m}_desc` as never)}</p>
              </button>
            ))}
          </div>
          <AutoKinds s={s} onChanged={reload} />
        </Card>

        <Card title={t("live_sending")}>
          <div className="space-y-2 text-sm">
            <div className="flex items-center justify-between"><span className="text-fg-muted">{t("live_key_env")}</span><Chip tone={s.live_env_key ? "warn" : "good"}>{s.live_env_key ? "ALLOW_LIVE_SENDING=true" : "false"}</Chip></div>
            <div className="flex items-center justify-between"><span className="text-fg-muted">{t("live_key_dashboard")}</span><Chip tone={s.live_armed ? "warn" : "good"}>{s.live_armed ? t("on") : t("off")}</Chip></div>
            <div className="flex items-center justify-between"><span className="text-fg-muted">{t("effective")}</span>
              <Chip tone={s.live_armed && s.live_env_key ? "crit" : "good"}>{s.live_armed && s.live_env_key ? t("live_real") : t("dry_run")}</Chip></div>
          </div>
          <p className="mt-3 text-xs text-fg-muted">{t("live_explainer")}</p>
          <div className="mt-3">
            {s.live_armed
              ? <Button variant="danger" onClick={() => setLiveDialog("off")}>{t("disarm_live")}</Button>
              : <Button disabled={!s.live_env_key} onClick={() => setLiveDialog("on")}>{t("arm_live")}</Button>}
            {!s.live_env_key && !s.live_armed && <p className="mt-2 text-xs text-fg-faint">{t("live_needs_env")}</p>}
          </div>
        </Card>

        <RegistrationLink s={s} onChanged={reload} />
        <Supervisors s={s} onChanged={reload} />
      </div>

      <div className="space-y-5">
        <Slots s={s} onChanged={reload} />
        <Card title={t("llm_providers")}>
          {s.llm.length === 0 && <p className="mb-2 text-sm text-fg-muted">{t("no_llm_external")}</p>}
          <ul className="space-y-2">
            {s.llm.map((p) => (
              <li key={p.name} className="flex items-center justify-between gap-2 text-sm">
                <span>{p.name} {p.external && <span className="text-xs text-fg-faint">({t("external")})</span>}</span>
                <span className="flex items-center gap-2 text-xs text-fg-muted">
                  {p.calls} {t("calls")}
                  <Chip tone={p.state === "ok" && p.configured ? "good" : p.state === "open" ? "crit" : "neutral"}>{p.configured ? p.state : t("not_configured")}</Chip>
                </span>
              </li>
            ))}
          </ul>
          <p className="mt-3 text-xs text-fg-muted">{t("llm_pii_note")}</p>
        </Card>
        <Card title={t("system")} actions={<Button small onClick={() => run(() => post<{ file: string }>("/api/backup"), t("backup_done"))}>{t("backup_now")}</Button>}>
          <dl>
            {Object.entries(s.config).filter(([k]) => !["data_dir", "backup_dir"].includes(k)).slice(0, 40).map(([k, v]) => <KV key={k} k={k} v={String(v)} />)}
          </dl>
          <p className="mt-2 text-xs text-fg-faint">{t("config_readonly")}</p>
        </Card>
      </div>

      {liveDialog === "on" && (
        <Confirm danger phrase="LIVE" title={t("arm_live")} confirmLabel={t("arm_live")} body={<p>{t("arm_live_body")}</p>} onCancel={() => setLiveDialog(null)}
          onConfirm={async () => { setLiveDialog(null); await run(() => put("/api/settings/live", { on: true }), t("done")); reload(); }} />
      )}
      {liveDialog === "off" && (
        <Confirm title={t("disarm_live")} confirmLabel={t("disarm_live")} body={<p>{t("disarm_live_body")}</p>} onCancel={() => setLiveDialog(null)}
          onConfirm={async () => { setLiveDialog(null); await run(() => put("/api/settings/live", { on: false }), t("done")); reload(); }} />
      )}
      {modeDialog && (
        <Confirm danger={modeDialog === "AUTO"} phrase={modeDialog === "AUTO" ? "AUTO" : undefined} title={t("change_mode")} confirmLabel={label("mode", modeDialog)}
          body={<p>{t(`mode_${modeDialog}_desc` as never)}</p>} onCancel={() => setModeDialog(null)}
          onConfirm={async () => { const m = modeDialog; setModeDialog(null); await run(() => put("/api/settings/mode", { mode: m }), t("done")); reload(); }} />
      )}
    </div>
  );
}

function AutoKinds({ s, onChanged }: { s: SettingsView; onChanged: () => void }) {
  const { t, label } = useI18n();
  const { run } = useToast();
  const [mode, setMode] = useState<Mode>(s.mode === "MANUAL" ? "SEMI_AUTO" : s.mode);
  const current = new Set(s.auto_kinds[mode] ?? []);
  const [sel, setSel] = useState<Set<string>>(current);
  useEffect(() => setSel(new Set(s.auto_kinds[mode] ?? [])), [mode, s.auto_kinds]);
  const dirty = [...sel].sort().join() !== [...current].sort().join();
  return (
    <details className="mt-4 rounded-xl border border-line p-3">
      <summary className="cursor-pointer text-sm text-fg-muted">{t("auto_kinds")}</summary>
      <div className="mt-3 space-y-3">
        <p className="text-xs text-fg-muted">{t("auto_kinds_hint")}</p>
        <div className="flex gap-2">{(["SEMI_AUTO", "AUTO"] as Mode[]).map((m) => <Button key={m} small variant={m === mode ? "primary" : "ghost"} onClick={() => setMode(m)}>{label("mode", m)}</Button>)}</div>
        <ul className="grid gap-1.5 sm:grid-cols-2">
          {s.all_kinds.filter((k) => !NEVER_AUTO.has(k)).map((k) => (
            <li key={k}>
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" className="size-4 accent-[var(--color-accent)]" checked={sel.has(k)} onChange={(e) => { const n = new Set(sel); if (e.target.checked) n.add(k); else n.delete(k); setSel(n); }} />
                {label("kind", k)}
              </label>
            </li>
          ))}
        </ul>
        <Button variant="primary" small disabled={!dirty} onClick={async () => { await run(() => put("/api/settings/auto-kinds", { mode, kinds: [...sel] }), t("saved")); onChanged(); }}>{t("save")}</Button>
      </div>
    </details>
  );
}

function RegistrationLink({ s, onChanged }: { s: SettingsView; onChanged: () => void }) {
  const { t } = useI18n();
  const { run } = useToast();
  const [url, setUrl] = useState("");
  const [by, setBy] = useState("");
  return (
    <Card title={t("registration_link")}>
      <p className="mb-3 text-xs text-fg-muted">{t("reg_link_explainer")}</p>
      <p className="mb-3 text-sm">{s.registration_link ? <><Chip tone="good">{t("configured")}</Chip> <span className="ml-2 break-all text-fg-muted">{s.registration_link}</span></> : <Chip tone="warn">{t("not_configured")}</Chip>}</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="https://…">{(id) => <Input id={id} value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://" inputMode="url" />}</Field>
        <Field label={t("confirmed_by")} hint={t("confirmed_by_hint")}>{(id) => <Input id={id} value={by} onChange={(e) => setBy(e.target.value)} />}</Field>
      </div>
      <Button className="mt-3" variant="primary" disabled={!/^https:\/\//i.test(url) || by.trim().length < 2} onClick={async () => { await run(() => put("/api/settings/registration-link", { url, confirmed_by: by }), t("saved")); setUrl(""); onChanged(); }}>{t("save")}</Button>
    </Card>
  );
}

function Supervisors({ s, onChanged }: { s: SettingsView; onChanged: () => void }) {
  const { t } = useI18n();
  const { run } = useToast();
  const [f, setF] = useState({ name: "", phone: "", city: "" });
  const [removing, setRemoving] = useState<number | null>(null);
  return (
    <Card title={t("supervisors")}>
      <p className="mb-3 text-xs text-fg-muted">{t("supervisors_explainer")}</p>
      {s.supervisors.length === 0 && s.env_supervisors.length === 0 ? <Empty>{t("no_supervisors")}</Empty> : (
        <ul className="mb-3 divide-y divide-line">
          {s.env_supervisors.map((p) => <li key={p} className="flex justify-between py-2 text-sm"><span className="tabular">{p}</span><Chip>.env</Chip></li>)}
          {s.supervisors.map((x) => (
            <li key={x.id} className="flex items-center justify-between gap-2 py-2 text-sm">
              <span>{x.name} <span className="tabular text-fg-muted">{x.phone}</span>{x.city ? <span className="text-fg-faint"> · {x.city}</span> : ""}</span>
              <span className="flex items-center gap-2"><Chip tone={x.active ? "good" : "neutral"}>{x.active ? t("active") : t("inactive")}</Chip>{x.active && <Button small variant="danger" onClick={() => setRemoving(x.id)}>{t("remove")}</Button>}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="grid gap-2 sm:grid-cols-3">
        <Input placeholder={t("f_name")} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} aria-label={t("f_name")} />
        <Input placeholder="+7 7xx xxx xx xx" value={f.phone} onChange={(e) => setF({ ...f, phone: e.target.value })} aria-label={t("f_phone")} inputMode="tel" />
        <Input placeholder={t("f_city_optional")} value={f.city} onChange={(e) => setF({ ...f, city: e.target.value })} aria-label={t("f_city")} />
      </div>
      <Button className="mt-3" variant="primary" disabled={f.name.trim().length < 2 || f.phone.trim().length < 6} onClick={async () => { const r = await run(() => post("/api/supervisors", { name: f.name, phone: f.phone, city: f.city || null }), t("saved")); if (r) setF({ name: "", phone: "", city: "" }); onChanged(); }}>{t("add")}</Button>
      {removing !== null && <Confirm danger title={t("remove")} confirmLabel={t("remove")} body={t("remove_supervisor_body")} onCancel={() => setRemoving(null)} onConfirm={async () => { const id = removing; setRemoving(null); await run(() => del(`/api/supervisors/${id}`), t("done")); onChanged(); }} />}
    </Card>
  );
}

function Slots({ s, onChanged }: { s: SettingsView; onChanged: () => void }) {
  const { t, label } = useI18n();
  const { run } = useToast();
  const base: SlotsConfig = s.interview_slots ?? { days: [1, 2, 3, 4, 5], times: ["11:00", "15:00"], location: "", horizon_days: 7, capacity: 3, max_offers: 3, min_lead_hours: 2 };
  const [f, setF] = useState<SlotsConfig>(base);
  const [times, setTimes] = useState(base.times.join(", "));
  const num = (k: keyof SlotsConfig) => (e: { target: { value: string } }) => setF((x) => ({ ...x, [k]: Number(e.target.value) }));
  return (
    <Card title={t("interview_slots")}>
      <p className="mb-3 text-xs text-fg-muted">{s.interview_slots ? t("slots_explainer") : t("slots_not_set")}</p>
      <div className="space-y-3">
        <div className="flex flex-wrap gap-1.5" role="group" aria-label={t("days")}>
          {DAYS.map((d) => (
            <button key={d} type="button" aria-pressed={f.days.includes(d)} onClick={() => setF((x) => ({ ...x, days: x.days.includes(d) ? x.days.filter((y) => y !== d) : [...x.days, d].sort() }))}
              className={`rounded-lg border px-3 py-1.5 text-xs ${f.days.includes(d) ? "border-accent bg-accent/15" : "border-line text-fg-muted hover:bg-raised"}`}>{label("weekday", String(d))}</button>
          ))}
        </div>
        <Field label={t("times")} hint="HH:MM, …">{(id) => <Input id={id} value={times} onChange={(e) => setTimes(e.target.value)} placeholder="11:00, 15:00" />}</Field>
        <Field label={t("place")}>{(id) => <Input id={id} value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} />}</Field>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Field label={t("horizon_days")}>{(id) => <Input id={id} type="number" min={1} max={30} value={f.horizon_days} onChange={num("horizon_days")} />}</Field>
          <Field label={t("capacity")}>{(id) => <Input id={id} type="number" min={1} max={50} value={f.capacity} onChange={num("capacity")} />}</Field>
          <Field label={t("max_offers")}>{(id) => <Input id={id} type="number" min={1} max={6} value={f.max_offers} onChange={num("max_offers")} />}</Field>
          <Field label={t("min_lead_hours")}>{(id) => <Input id={id} type="number" min={0} max={72} value={f.min_lead_hours} onChange={num("min_lead_hours")} />}</Field>
        </div>
        <Button variant="primary" disabled={f.days.length === 0} onClick={async () => {
          const list = times.split(/[,\s]+/).map((x) => x.trim()).filter(Boolean);
          await run(() => put("/api/settings/interview-slots", { ...f, times: list }), t("saved"));
          onChanged();
        }}>{t("save")}</Button>
      </div>
    </Card>
  );
}
