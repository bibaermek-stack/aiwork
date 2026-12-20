import { createContext, useCallback, useContext, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { ApiError } from "../api";
import { useI18n } from "../i18n";
import { Chip } from "./ui";

interface Toast { id: number; tone: "good" | "crit" | "warn"; text: string }

interface ToastApi {
  notify: (text: string, tone?: Toast["tone"]) => void;
  /** Run an action; show success text or the server's error message. Resolves to the result or undefined on error. */
  run: <T>(fn: () => Promise<T>, okText?: string) => Promise<T | undefined>;
}

const Ctx = createContext<ToastApi>({ notify: () => undefined, run: async () => undefined });
export const useToast = (): ToastApi => useContext(Ctx);

export function ToastProvider({ children, onUnauthorized }: { children: ReactNode; onUnauthorized: () => void }) {
  const { t } = useI18n();
  const [items, setItems] = useState<Toast[]>([]);

  const notify = useCallback((text: string, tone: Toast["tone"] = "good") => {
    const id = Date.now() + Math.random();
    setItems((x) => [...x.slice(-3), { id, tone, text }]);
    window.setTimeout(() => setItems((x) => x.filter((i) => i.id !== id)), tone === "crit" ? 9000 : 4000);
  }, []);

  const run = useCallback(async <T,>(fn: () => Promise<T>, okText?: string) => {
    try {
      const r = await fn();
      if (okText) notify(okText, "good");
      return r;
    } catch (e) {
      if (e instanceof ApiError) {
        if (e.status === 401) {
          onUnauthorized();
          return undefined;
        }
        notify(e.status === 0 ? t("err_network") : e.message, "crit");
      } else notify(String(e), "crit");
      return undefined;
    }
  }, [notify, onUnauthorized, t]);

  const api = useMemo(() => ({ notify, run }), [notify, run]);
  return (
    <Ctx.Provider value={api}>
      {children}
      <div aria-live="polite" className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2">
        {items.map((i) => (
          <div key={i.id} className="pointer-events-auto rounded-xl border border-line-strong bg-raised px-3 py-2.5 text-sm shadow-xl">
            <Chip tone={i.tone}>{i.text}</Chip>
          </div>
        ))}
      </div>
    </Ctx.Provider>
  );
}
