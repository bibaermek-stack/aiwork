import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode, SelectHTMLAttributes, TextareaHTMLAttributes } from "react";
import { useI18n } from "../i18n";

export function cx(...c: (string | false | null | undefined)[]): string {
  return c.filter(Boolean).join(" ");
}

type Tone = "neutral" | "good" | "warn" | "serious" | "crit" | "accent";

const TONE_TEXT: Record<Tone, string> = {
  neutral: "text-fg-muted",
  good: "text-good",
  warn: "text-warn",
  serious: "text-serious",
  crit: "text-crit",
  accent: "text-accent",
};

const TONE_ICON: Record<Tone, string> = { neutral: "•", good: "✓", warn: "!", serious: "▲", crit: "✕", accent: "●" };

/** Status chip: coloured icon + text label (colour never carries the meaning alone). Text stays in the ink colour. */
export function Chip({ tone = "neutral", children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span
      title={title}
      className="inline-flex items-center gap-1.5 rounded-full border border-line bg-raised px-2 py-0.5 text-xs text-fg whitespace-nowrap"
    >
      <span aria-hidden className={cx("text-[10px] leading-none font-bold", TONE_TEXT[tone])}>{TONE_ICON[tone]}</span>
      {children}
    </span>
  );
}

export function Card({ title, actions, children, className }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cx("rounded-xl border border-line bg-surface", className)}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
          <h2 className="text-sm font-medium text-fg">{title}</h2>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

type BtnVariant = "primary" | "ghost" | "danger" | "good";

export function Button({
  variant = "ghost", small, className, ...p
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: BtnVariant; small?: boolean }) {
  const base = "inline-flex items-center justify-center gap-1.5 rounded-lg font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed select-none";
  const size = small ? "px-2.5 py-1 text-xs" : "px-3.5 py-2 text-sm";
  const v: Record<BtnVariant, string> = {
    primary: "bg-accent-strong text-white hover:bg-accent border border-transparent",
    ghost: "bg-transparent text-fg border border-line-strong hover:bg-raised",
    danger: "bg-crit/15 text-fg border border-crit/60 hover:bg-crit/30",
    good: "bg-good/15 text-fg border border-good/60 hover:bg-good/30",
  };
  return <button type="button" {...p} className={cx(base, size, v[variant], className)} />;
}

const FIELD = "w-full rounded-lg border border-line-strong bg-page px-3 py-2 text-sm text-fg placeholder:text-fg-faint focus:border-accent";

export function Input(p: InputHTMLAttributes<HTMLInputElement>) {
  return <input {...p} className={cx(FIELD, p.className)} />;
}
export function Select(p: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select {...p} className={cx(FIELD, p.className)} />;
}
export function Textarea(p: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea {...p} className={cx(FIELD, "min-h-24 leading-relaxed", p.className)} />;
}

/** Textarea that grows with its content (capped), so the operator always sees the WHOLE text before approving it. */
export function AutoTextarea(p: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const ref = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight + 2, 420)}px`;
  }, [p.value]);
  return <textarea {...p} ref={ref} className={cx(FIELD, "min-h-24 resize-none leading-relaxed", p.className)} />;
}

export function Field({ label, hint, children }: { label: string; hint?: string; children: (id: string) => ReactNode }) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-xs font-medium text-fg-muted">{label}</label>
      {children(id)}
      {hint && <p className="text-xs text-fg-faint">{hint}</p>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="px-2 py-8 text-center text-sm text-fg-faint">{children}</p>;
}

export function Spinner() {
  return <span aria-hidden className="inline-block size-4 animate-spin rounded-full border-2 border-line-strong border-t-accent" />;
}

/** Hero/stat tile: label, big tabular number, optional foot note. */
export function Stat({ label, value, tone, foot, onClick }: { label: string; value: ReactNode; tone?: Tone; foot?: ReactNode; onClick?: () => void }) {
  const inner = (
    <>
      <div className="flex items-center gap-1.5 text-xs text-fg-muted">
        {tone && tone !== "neutral" && <span aria-hidden className={cx("text-[10px] font-bold", TONE_TEXT[tone])}>{TONE_ICON[tone]}</span>}
        {label}
      </div>
      <div className="tabular mt-1 text-2xl font-semibold tracking-tight text-fg">{value}</div>
      {foot && <div className="mt-1 text-xs text-fg-faint">{foot}</div>}
    </>
  );
  const cls = "rounded-xl border border-line bg-surface p-4 text-left";
  return onClick ? (
    <button type="button" onClick={onClick} className={cx(cls, "hover:border-line-strong hover:bg-raised transition-colors")}>{inner}</button>
  ) : (
    <div className={cls}>{inner}</div>
  );
}

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  const { t } = useI18n();
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    ref.current?.focus();
    const on = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", on);
    return () => {
      window.removeEventListener("keydown", on);
      prev?.focus?.();
    };
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/70 p-4 sm:p-8" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div ref={ref} tabIndex={-1} role="dialog" aria-modal="true" aria-label={title}
        className={cx("w-full rounded-2xl border border-line-strong bg-surface shadow-2xl outline-none", wide ? "max-w-3xl" : "max-w-lg")}>
        <header className="flex items-center justify-between border-b border-line px-5 py-3.5">
          <h2 className="text-base font-semibold">{title}</h2>
          <Button small onClick={onClose} aria-label={t("close")}>✕</Button>
        </header>
        <div className="p-5">{children}</div>
      </div>
    </div>
  );
}

/** Confirmation dialog for consequential, human-only actions. `phrase` forces typing a word to proceed. */
export function Confirm({
  title, body, confirmLabel, danger, phrase, onConfirm, onCancel,
}: { title: string; body: ReactNode; confirmLabel: string; danger?: boolean; phrase?: string; onConfirm: () => void; onCancel: () => void }) {
  const { t } = useI18n();
  const [typed, setTyped] = useState("");
  const ok = !phrase || typed.trim().toUpperCase() === phrase.toUpperCase();
  return (
    <Modal title={title} onClose={onCancel}>
      <div className="space-y-4 text-sm text-fg-muted">
        <div>{body}</div>
        {phrase && (
          <Field label={t("type_to_confirm", { word: phrase })}>
            {(id) => <Input id={id} value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />}
          </Field>
        )}
        <div className="flex justify-end gap-2">
          <Button onClick={onCancel}>{t("cancel")}</Button>
          <Button variant={danger ? "danger" : "primary"} disabled={!ok} onClick={onConfirm}>{confirmLabel}</Button>
        </div>
      </div>
    </Modal>
  );
}

export function Tabs<T extends string>({ value, onChange, items }: { value: T; onChange: (v: T) => void; items: { id: T; label: string; badge?: number }[] }) {
  return (
    <div role="tablist" className="flex flex-wrap gap-1.5">
      {items.map((it) => (
        <button key={it.id} role="tab" aria-selected={value === it.id} type="button" onClick={() => onChange(it.id)}
          className={cx("rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors",
            value === it.id ? "border-accent bg-accent/15 text-fg" : "border-line text-fg-muted hover:bg-raised")}>
          {it.label}
          {it.badge ? <span className="tabular ml-1.5 rounded-full bg-raised px-1.5 text-[11px] text-fg">{it.badge}</span> : null}
        </button>
      ))}
    </div>
  );
}

export function KV({ k, v }: { k: string; v: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-line/60 py-1.5 last:border-0">
      <dt className="text-xs text-fg-muted">{k}</dt>
      <dd className="text-right text-sm text-fg break-words">{v ?? "—"}</dd>
    </div>
  );
}
