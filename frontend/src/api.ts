// Thin typed client. The API token lives in sessionStorage only (cleared when the tab closes).

const TOKEN_KEY = "recruiter.token";
const OPERATOR_KEY = "recruiter.operator";

export const auth = {
  token: (): string => sessionStorage.getItem(TOKEN_KEY) ?? "",
  setToken: (t: string): void => sessionStorage.setItem(TOKEN_KEY, t),
  clear: (): void => sessionStorage.removeItem(TOKEN_KEY),
  operator: (): string => localStorage.getItem(OPERATOR_KEY) ?? "",
  setOperator: (n: string): void => localStorage.setItem(OPERATOR_KEY, n),
};

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

type Json = Record<string, unknown> | unknown[] | string | number | boolean | null;

async function request<T>(method: string, path: string, body?: Json | FormData): Promise<T> {
  const headers: Record<string, string> = { Authorization: `Bearer ${auth.token()}` };
  const op = auth.operator().trim();
  if (op) headers["X-Operator"] = encodeURIComponent(op); // header values must be Latin-1: server decodes
  let payload: BodyInit | undefined;
  if (body instanceof FormData) payload = body;
  else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  let res: Response;
  try {
    res = await fetch(path, { method, headers, body: payload });
  } catch {
    throw new ApiError(0, "network");
  }
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const data = await res.json();
      msg = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? data);
    } catch {
      /* keep statusText */
    }
    throw new ApiError(res.status, msg);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const get = <T>(path: string): Promise<T> => request<T>("GET", path);
export const post = <T>(path: string, body?: Json): Promise<T> => request<T>("POST", path, body ?? {});
export const put = <T>(path: string, body: Json): Promise<T> => request<T>("PUT", path, body);
export const patch = <T>(path: string, body: Json): Promise<T> => request<T>("PATCH", path, body);
export const del = <T>(path: string): Promise<T> => request<T>("DELETE", path);
export const upload = <T>(path: string, form: FormData): Promise<T> => request<T>("POST", path, form);

export async function ping(): Promise<{ ok: boolean; version: string }> {
  const res = await fetch("/api/ping");
  if (!res.ok) throw new ApiError(res.status, res.statusText);
  return res.json();
}

export const qs = (params: Record<string, string | number | undefined | null | string[]>): string => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    if (Array.isArray(v)) v.forEach((x) => u.append(k, x));
    else u.set(k, String(v));
  }
  const s = u.toString();
  return s ? `?${s}` : "";
};
