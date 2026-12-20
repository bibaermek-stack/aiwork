import { useCallback, useState } from "react";
import { ApiError, auth, get, post } from "./api";
import { ToastProvider, useToast } from "./components/toast";
import { Button, Chip, Confirm, Field, Input } from "./components/ui";
import { usePoll, useHashRoute } from "./hooks";
import { useI18n } from "./i18n";
import type { Overview as OverviewT } from "./types";
import { Approvals } from "./views/Approvals";
import { CandidateDetail } from "./views/CandidateDetail";
import { Candidates } from "./views/Candidates";
import { Knowledge } from "./views/Knowledge";
import { Overview } from "./views/Overview";
import { Settings } from "./views/Settings";

export default function App() {
  const [token, setToken] = useState(auth.token());
  const [loginError, setLoginError] = useState<string | null>(null);
  const logout = useCallback((message?: string) => {
    auth.clear();
    setToken("");
    setLoginError(message ?? null);
  }, []);
  const { t } = useI18n();

  if (!token) {
    return <Login error={loginError} onLogin={(tok, op) => { auth.setToken(tok); auth.setOperator(op); setLoginError(null); setToken(tok); }} />;
  }
  return (
    <ToastProvider onUnauthorized={() => logout(t("err_unauthorized"))}>
      <Shell onLogout={() => logout()} />
    </ToastProvider>
  );
}

function Login({ onLogin, error }: { onLogin: (token: string, operator: string) => void; error: string | null }) {
  const { t, lang, setLang } = useI18n();
  const [tok, setTok] = useState("");
  const [op, setOp] = useState(auth.operator());
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(error);

  const submit = async () => {
    setBusy(true);
    setErr(null);
    auth.setToken(tok.trim());
    try {
      await get("/api/overview");
      onLogin(tok.trim(), op.trim());
    } catch (e) {
      auth.clear();
      setErr(e instanceof ApiError && e.status === 401 ? t("err_unauthorized") : e instanceof ApiError && e.status === 0 ? t("err_network") : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-full items-center justify-center p-6">
      <form className="w-full max-w-sm space-y-5 rounded-2xl border border-line bg-surface p-6" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <div className="flex items-start justify-between">
          <div>
            <h1 className="text-lg font-semibold">{t("app_title")}</h1>
            <p className="mt-1 text-xs text-fg-muted">{t("login_hint")}</p>
          </div>
          <LangSwitch lang={lang} setLang={setLang} />
        </div>
        <Field label={t("api_token")} hint={t("api_token_hint")}>{(id) => <Input id={id} type="password" autoComplete="off" value={tok} onChange={(e) => setTok(e.target.value)} autoFocus />}</Field>
        <Field label={t("operator_name")} hint={t("operator_name_hint")}>{(id) => <Input id={id} value={op} onChange={(e) => setOp(e.target.value)} maxLength={40} />}</Field>
        {err && <p role="alert" className="text-sm text-crit">{err}</p>}
        <Button type="submit" variant="primary" className="w-full" disabled={busy || tok.trim().length < 8 || op.trim().length < 2}>{t("sign_in")}</Button>
      </form>
    </div>
  );
}

function LangSwitch({ lang, setLang }: { lang: string; setLang: (l: "kk" | "ru") => void }) {
  return (
    <div role="group" aria-label="language" className="flex overflow-hidden rounded-lg border border-line-strong text-xs">
      {(["kk", "ru"] as const).map((l) => (
        <button key={l} type="button" aria-pressed={lang === l} onClick={() => setLang(l)} className={`px-2.5 py-1 ${lang === l ? "bg-accent-strong text-white" : "text-fg-muted hover:bg-raised"}`}>{l.toUpperCase()}</button>
      ))}
    </div>
  );
}

function Shell({ onLogout }: { onLogout: () => void }) {
  const { t, label, lang, setLang } = useI18n();
  const [route, go] = useHashRoute();
  const ov = usePoll(() => get<OverviewT>("/api/overview"), []);
  const { run } = useToast();
  const [clearDialog, setClearDialog] = useState(false);

  const [pathAndQuery] = [route];
  const [path, query = ""] = pathAndQuery.split("?");
  const params = new URLSearchParams(query);
  const o = ov.data;
  const sys = o?.system;
  const act = async (a: string, ok: string) => { await run(() => post(`/api/system/${a}`), ok); ov.reload(); };

  const attention = o ? o.stats.pending_approval + o.stats.manual_send_required + o.stats.unknown_delivery + o.stats.failed_messages : 0;
  const nav: { path: string; label: string; badge?: number }[] = [
    { path: "/overview", label: t("nav_overview") },
    { path: "/candidates", label: t("nav_candidates"), badge: o?.stats.needs_human_review },
    { path: "/approvals", label: t("nav_approvals"), badge: attention },
    { path: "/knowledge", label: t("nav_knowledge"), badge: o?.stats.kb_gaps },
    { path: "/settings", label: t("nav_settings") },
  ];

  let view;
  if (path.startsWith("/candidates/")) view = <CandidateDetail id={decodeURIComponent(path.slice("/candidates/".length))} go={go} />;
  else if (path === "/candidates") view = <Candidates go={go} initialStatus={params.get("status") ?? undefined} />;
  else if (path === "/approvals") view = <Approvals go={go} />;
  else if (path === "/knowledge") view = <Knowledge />;
  else if (path === "/settings") view = <Settings />;
  else view = <Overview ov={ov} go={go} />;

  const live = !!sys && sys.live_armed && sys.live_env_key;

  return (
    <div className="mx-auto flex min-h-full max-w-[1500px] flex-col px-4 pb-10 sm:px-6">
      <header className="sticky top-0 z-30 -mx-4 border-b border-line bg-page/95 px-4 pb-3 pt-3 backdrop-blur sm:-mx-6 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-4">
            <span className="text-sm font-semibold tracking-tight">{t("app_title")}</span>
            <nav className="flex flex-wrap gap-1" aria-label="main">
              {nav.map((n) => {
                const active = path === n.path || (n.path !== "/overview" && path.startsWith(n.path + "/")) || (n.path === "/overview" && path === "/");
                return (
                  <a key={n.path} href={`#${n.path}`} aria-current={active ? "page" : undefined}
                    className={`rounded-lg px-3 py-1.5 text-sm transition-colors ${active ? "bg-raised text-fg" : "text-fg-muted hover:text-fg"}`}>
                    {n.label}
                    {n.badge ? <span className="tabular ml-1.5 rounded-full bg-warn/20 px-1.5 text-[11px] text-fg">{n.badge}</span> : null}
                  </a>
                );
              })}
            </nav>
          </div>
          <div className="flex items-center gap-3">
            <LangSwitch lang={lang} setLang={setLang} />
            <span className="hidden text-xs text-fg-faint sm:inline">{auth.operator() || "operator"}</span>
            <Button small onClick={onLogout}>{t("sign_out")}</Button>
          </div>
        </div>

        <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {sys ? (
              <>
                <Chip tone={sys.emergency_stop ? "crit" : sys.state === "RUNNING" ? "good" : "warn"}>{sys.emergency_stop ? t("emergency") : label("state", sys.state)}</Chip>
                <Chip tone="accent">{label("mode", sys.mode)}</Chip>
                <Chip tone={live ? "crit" : "good"} title={t("live_explainer")}>{live ? t("live_real") : t("dry_run")}</Chip>
                <Chip tone={sys.worker_alive ? "good" : "crit"}>{sys.worker_alive ? t("worker_alive") : t("worker_down")}</Chip>
                <span className="text-xs text-fg-faint">Kaspi: {sys.kaspi} · WhatsApp: {sys.whatsapp}</span>
              </>
            ) : ov.error ? <Chip tone="crit">{ov.error.status === 0 ? t("err_network") : ov.error.message}</Chip> : <span className="text-xs text-fg-faint">{t("loading")}</span>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button small variant="good" disabled={!sys || (sys.state === "RUNNING" && !sys.emergency_stop)} onClick={() => act("start", t("done"))}>▶ {t("start")}</Button>
            <Button small disabled={!sys || sys.state === "PAUSED"} onClick={() => act("pause", t("done"))}>❚❚ {t("pause")}</Button>
            <Button small disabled={!sys || sys.state === "STOPPED"} onClick={() => act("stop", t("done"))}>■ {t("stop")}</Button>
            {sys?.emergency_stop
              ? <Button small variant="danger" onClick={() => setClearDialog(true)}>{t("emergency_clear")}</Button>
              : <Button small variant="danger" disabled={!sys} onClick={() => act("emergency-stop", t("emergency"))}>⛔ {t("emergency_stop")}</Button>}
          </div>
        </div>
      </header>

      {sys?.emergency_stop && (
        <div role="alert" className="mt-4 rounded-xl border border-crit/60 bg-crit/10 px-4 py-3 text-sm">{t("emergency_banner")}</div>
      )}
      <main className="mt-5 flex-1">{view}</main>
      {clearDialog && (
        <Confirm title={t("emergency_clear")} confirmLabel={t("emergency_clear")} body={t("emergency_clear_body")} onCancel={() => setClearDialog(false)}
          onConfirm={async () => { setClearDialog(false); await act("emergency-clear", t("done")); }} />
      )}
    </div>
  );
}
