// Minimal typed API client. Cookies ride along because /api is same-origin
// (Next.js rewrite in dev, reverse proxy in prod).

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

// Auth routes whose 401 is an answer in itself (wrong credentials, no session
// to renew, public token pages): never try to renew the session for them.
const NO_REFRESH_PREFIXES = [
  "/auth/login",
  "/auth/refresh",
  "/auth/logout",
  "/auth/forgot-password",
  "/auth/password-reset",
  "/auth/verify-email",
];

function skipsRefresh(path: string): boolean {
  return NO_REFRESH_PREFIXES.some((prefix) => path.startsWith(prefix));
}

// Session routes that also answer 401 for a wrong current password or code.
// Renewing and repeating after such a 401 would check the same wrong password
// twice (two hashes, two slots of the attempt limit), so these are renewed
// BEFORE the request when the access token may have run out, and never after.
const PASSWORD_GATED_PREFIXES = [
  "/auth/change-password",
  "/auth/totp/setup",
  "/auth/totp/enable",
  "/auth/totp/disable",
  "/auth/totp/recovery-codes",
];
// The access token lasts 15 minutes; past this age it is renewed up front.
const RENEW_AHEAD_MS = 10 * 60_000;

function isPasswordGated(path: string): boolean {
  return PASSWORD_GATED_PREFIXES.some((prefix) => path.startsWith(prefix));
}

// One renewal at a time for the whole tab: every request that hits a 401
// while it is in flight waits for the same promise.
let refreshInFlight: Promise<"ok" | "expired"> | null = null;
// When the session cookies were last renewed (ms epoch, 0 = not in this tab).
let lastRefreshAt = 0;
let redirectingToLogin = false;

/**
 * Renew the session cookies with the refresh token.
 *
 * Resolves "ok" when the cookies were reissued and "expired" when the server
 * says there is no session to renew (401). Anything else — no network, a 5xx
 * from the proxy during a deploy — throws, so callers never mistake a bad
 * connection for a logout.
 */
export function refreshSession(): Promise<"ok" | "expired"> {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      const res = await fetch("/api/auth/refresh", {
        method: "POST",
        credentials: "include",
      });
      if (res.ok) {
        lastRefreshAt = Date.now();
        return "ok" as const;
      }
      if (res.status === 401) return "expired" as const;
      throw new ApiError(res.status, "No se pudo renovar la sesión. Inténtalo de nuevo.");
    })().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

/** Milliseconds since this tab last renewed the session (Infinity if never). */
export function sessionRefreshAge(): number {
  return lastRefreshAt ? Date.now() - lastRefreshAt : Number.POSITIVE_INFINITY;
}

/** `/login`, carrying the current location so the login page can return to it. */
export function loginHref(): string {
  const { pathname, search } = window.location;
  if (pathname === "/" || pathname.startsWith("/login")) return "/login";
  return `/login?next=${encodeURIComponent(pathname + search)}`;
}

/** Leave for the login page (full navigation, so no stale data stays in memory). */
export function redirectToLogin(): void {
  if (redirectingToLogin || window.location.pathname.startsWith("/login")) return;
  redirectingToLogin = true;
  window.location.replace(loginHref());
}

/** Turn an error body into one readable line. FastAPI answers a 422 with a
 *  list of `{loc, msg}` objects; show "field: message" instead of raw JSON. */
function errorDetail(body: unknown, fallback: string): string {
  const detail = (body as { detail?: unknown } | null)?.detail ?? body;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const lines = detail.map((item) => {
      if (!item || typeof item !== "object") return String(item);
      const { loc, msg } = item as { loc?: unknown; msg?: unknown };
      if (typeof msg !== "string") return JSON.stringify(item);
      const field = Array.isArray(loc)
        ? loc.filter((part) => part !== "body" && part !== "query").join(".")
        : "";
      return field ? `${field}: ${msg}` : msg;
    });
    if (lines.length) return lines.join(" · ");
  }
  return detail === undefined || detail === null ? fallback : JSON.stringify(detail);
}

export async function api<T = unknown>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const send = () =>
    fetch(`/api${path}`, {
      credentials: "include",
      headers:
        options.body && !(options.body instanceof FormData)
          ? { "Content-Type": "application/json", ...options.headers }
          : options.headers,
      ...options,
    });
  // A failed fetch (offline, DNS, aborted) rejects here and reaches the caller
  // as is: a network error is an error, never a logout.
  const passwordGated = isPasswordGated(path);
  if (passwordGated && sessionRefreshAge() > RENEW_AHEAD_MS) {
    if ((await refreshSession()) === "expired") {
      redirectToLogin();
      throw new ApiError(401, "No autenticado");
    }
  }
  const startedAt = Date.now();
  let res = await send();
  if (res.status === 401 && !passwordGated && !skipsRefresh(path)) {
    // The access token lasts minutes; the refresh token renews it. Renew once
    // and repeat the request once — the repeat is never renewed again, so
    // this cannot loop. If another request already renewed the session after
    // this one left, just repeat it with the new cookies.
    const renewed =
      lastRefreshAt > startedAt ? "ok" : await refreshSession();
    if (renewed === "expired") {
      redirectToLogin();
      throw new ApiError(401, "No autenticado");
    }
    // Still 401 after a good renewal means the endpoint itself says no: fall
    // through and report its message.
    res = await send();
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = errorDetail(await res.json(), res.statusText);
    } catch {
      /* keep statusText */
    }
    throw new ApiError(res.status, detail);
  }
  // A 204 carries no body, but FastAPI still labels it `application/json`, so
  // parsing it throws a SyntaxError — and that is not an ApiError, so every
  // caller fell through to its generic error toast and skipped the refresh that
  // follows, even though the request had succeeded. Every DELETE in the app
  // answers 204.
  if (res.status === 204 || res.headers.get("content-length") === "0") {
    return undefined as T;
  }
  const contentType = res.headers.get("content-type") ?? "";
  return contentType.includes("application/json") ? res.json() : (res as unknown as T);
}

export const post = <T,>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export const put = <T,>(path: string, body: unknown) =>
  api<T>(path, { method: "PUT", body: JSON.stringify(body) });

export const patch = <T,>(path: string, body: unknown) =>
  api<T>(path, { method: "PATCH", body: JSON.stringify(body) });

export function formatMoney(value: string | number, currency = "EUR") {
  return new Intl.NumberFormat("es-AD", { style: "currency", currency }).format(Number(value));
}

/** Standard paged list envelope returned by the backend list endpoints. */
export type Paged<T> = {
  items: T[];
  total: number;
  sum_subtotal?: string;
  sum_tax?: string;
  sum_total?: string;
};

/**
 * Serialize query params, skipping null/undefined/empty values.
 * Returns "" or a string starting with "?", ready to append to a path.
 */
export function qs(
  params: Record<string, string | number | boolean | null | undefined>,
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    search.set(key, String(value));
  }
  const encoded = search.toString();
  return encoded ? `?${encoded}` : "";
}
