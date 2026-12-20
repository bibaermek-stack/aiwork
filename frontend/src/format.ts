export function parseIso(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  // The API returns UTC timestamps; a value without a zone designator is treated as UTC.
  const hasZone = /([zZ]|[+-]\d\d:?\d\d)$/.test(iso);
  const d = new Date(hasZone ? iso : `${iso}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

const REL = {
  ru: { now: "сейчас", past: (n: string) => `${n} назад`, future: (n: string) => `через ${n}`, min: "мин", hour: "ч", day: "дн" },
  kk: { now: "қазір", past: (n: string) => `${n} бұрын`, future: (n: string) => `${n} кейін`, min: "мин", hour: "сағ", day: "күн" },
};

/** Relative time ("5 мин бұрын"). Written by hand: browsers ship incomplete Kazakh relative-time data. */
export function ago(iso: string | null | undefined, locale: string): string {
  const d = parseIso(iso);
  if (!d) return "—";
  const r = locale.startsWith("ru") ? REL.ru : REL.kk;
  const sec = Math.round((d.getTime() - Date.now()) / 1000);
  const abs = Math.abs(sec);
  if (abs < 45) return r.now;
  const text = abs < 3600 ? `${Math.round(abs / 60)} ${r.min}` : abs < 86400 ? `${Math.round(abs / 3600)} ${r.hour}` : `${Math.round(abs / 86400)} ${r.day}`;
  return sec < 0 ? r.past(text) : r.future(text);
}

/** DD.MM.YYYY HH:MM in the browser's time zone, identical in every browser. */
export function dateTime(iso: string | null | undefined, _locale?: string): string {
  const d = parseIso(iso);
  if (!d) return "—";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function shortTime(iso: string | null | undefined, locale: string): string {
  const d = parseIso(iso);
  if (!d) return "—";
  return new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(d);
}

/** datetime-local value (no zone) for an ISO timestamp, in the browser's local zone. */
export function toLocalInput(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function pct(n: number, d: number): string {
  return d > 0 ? `${Math.round((n / d) * 100)}%` : "—";
}
