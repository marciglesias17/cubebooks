"use client";

// Login screen following the shadcn two-column block pattern: dark brand
// panel (matching the app sidebar) + form built on Field/InputGroup/InputOTP.

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import Script from "next/script";
import { useRouter } from "next/navigation";
import { AlertCircle, Eye, EyeOff, LockKeyhole, Mail } from "lucide-react";
import { api, post, ApiError } from "@/lib/api";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Field,
  FieldDescription,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from "@/components/ui/input-group";
import {
  InputOTP,
  InputOTPGroup,
  InputOTPSlot,
} from "@/components/ui/input-otp";
import { Spinner } from "@/components/ui/spinner";

/** Where to go after logging in: the `next` query parameter when it is a path
 *  on this site, "/" otherwise. Read from window.location at submit time
 *  (the page is static, so no useSearchParams). Anything that resolves to
 *  another origin — "//evil.example", "/\evil.example", absolute URLs — is
 *  dropped, so the login page cannot be used as an open redirect. */
function nextDestination(): string {
  const next = new URLSearchParams(window.location.search).get("next");
  if (!next || !next.startsWith("/")) return "/";
  const origin = window.location.origin;
  try {
    const url = new URL(next, origin);
    if (url.origin !== origin) return "/";
    if (url.pathname.startsWith("/login")) return "/";
    // Judge the string that is actually returned, not the one that came in:
    // parsing collapses dot segments, so "/.//evil.example" passes the check
    // above and comes out as the protocol-relative "//evil.example".
    const destination = url.pathname + url.search + url.hash;
    if (!destination.startsWith("/") || /^\/[/\\]/.test(destination)) return "/";
    if (new URL(destination, origin).origin !== origin) return "/";
    return destination;
  } catch {
    return "/";
  }
}

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [totp, setTotp] = useState("");
  const [needsTotp, setNeedsTotp] = useState(false);
  // Fallback when the authenticator app is unavailable (lost or wiped phone).
  const [useRecovery, setUseRecovery] = useState(false);
  const [recoveryCode, setRecoveryCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  // The token lives in a ref, not in state: submit() has to read the value the
  // widget produced *after* the click, which a captured state value can't see.
  const tokenRef = useRef("");
  const waitersRef = useRef<((token: string) => void)[]>([]);
  const formRef = useRef<HTMLFormElement>(null);
  // Public Turnstile site key, served by the backend at runtime so the image
  // carries no key. null until loaded, "" when the bot check is off.
  const [siteKey, setSiteKey] = useState<string | null>(null);
  useEffect(() => {
    api<{ turnstile_site_key: string | null }>("/auth/config")
      .then((c) => setSiteKey(c.turnstile_site_key ?? ""))
      .catch(() => setSiteKey(""));
  }, []);

  // Turnstile calls these globals (referenced by name in the widget's data-*).
  useEffect(() => {
    const w = window as unknown as Record<string, unknown>;
    w.onTurnstileSuccess = (token: string) => {
      tokenRef.current = token;
      waitersRef.current.splice(0).forEach((resolve) => resolve(token));
    };
    w.onTurnstileExpired = () => {
      tokenRef.current = "";
    };
    return () => {
      delete w.onTurnstileSuccess;
      delete w.onTurnstileExpired;
    };
  }, []);

  /** Resolve with the current token, waiting for the widget if it is still
   *  solving. Password managers fill and submit the form in well under the
   *  second the challenge takes, so submitting without waiting would send no
   *  token at all and the backend would reject it as a failed bot check. */
  function awaitTurnstileToken(timeoutMs = 20000): Promise<string> {
    if (tokenRef.current) return Promise.resolve(tokenRef.current);
    return new Promise((resolve) => {
      const waiter = (token: string) => {
        clearTimeout(timer);
        resolve(token);
      };
      const timer = setTimeout(() => {
        waitersRef.current = waitersRef.current.filter((w) => w !== waiter);
        resolve("");
      }, timeoutMs);
      waitersRef.current.push(waiter);
    });
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setLoading(true);
    setError(null);
    try {
      // Without a site key the backend does not ask for a token either.
      const turnstileToken = siteKey ? await awaitTurnstileToken() : "";
      if (siteKey && !turnstileToken) {
        throw new Error(
          "No se pudo completar la verificación anti-bot. Recarga la página e inténtalo de nuevo.",
        );
      }
      await post("/auth/login", {
        email, password,
        totp_code: useRecovery ? null : totp || null,
        recovery_code: useRecovery ? recoveryCode || null : null,
        turnstile_token: turnstileToken || null,
      });
      router.replace(nextDestination());
    } catch (err) {
      // Turnstile tokens are single-use; reset so the next attempt re-verifies.
      // The new solve runs in the background and the next submit waits for it.
      const w = window as unknown as { turnstile?: { reset?: () => void } };
      tokenRef.current = "";
      w.turnstile?.reset?.();
      if (err instanceof ApiError && err.message.toLowerCase().includes("totp")) {
        setNeedsTotp(true);
        // Report on the field the user is actually looking at: `totp` may still
        // hold a stale value from before they switched to recovery mode.
        if (useRecovery) {
          setError(
            recoveryCode
              ? "El código de recuperación no es válido o ya se ha usado"
              : "Introduce uno de tus códigos de recuperación",
          );
        } else if (totp) {
          setError("Código de verificación incorrecto");
        }
      } else {
        setError(err instanceof Error ? err.message : "Error de acceso");
      }
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="grid min-h-screen lg:grid-cols-2">
      {/* Brand panel — same palette as the app sidebar */}
      <div className="relative hidden flex-col justify-between bg-zinc-950 p-10 text-zinc-100 lg:flex">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src="/cubebooks-logo-white.png?v=2" alt="CubeBooks" className="h-16 w-auto self-start" />
        <div className="space-y-3">
          <p className="text-2xl leading-snug font-medium text-balance">
            Facturación, tesorería y contabilidad de tu empresa, en tu propio
            servidor.
          </p>
          <p className="text-sm text-zinc-400">
            Multi-organización · Conciliación bancaria · Escáner con IA
          </p>
        </div>
        <p className="text-xs text-zinc-500">
          © {new Date().getFullYear()} CubeBooks — self-hosted
        </p>
      </div>

      {/* Form column */}
      <div className="flex items-center justify-center p-6">
        <form ref={formRef} onSubmit={submit} className="w-full max-w-sm">
          <FieldGroup>
            <div className="space-y-1 text-center lg:text-left">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src="/cubebooks-logo.png?v=2" alt="CubeBooks"
                   className="mx-auto mb-3 h-12 w-auto lg:mx-0 lg:hidden" />
              <h2 className="text-xl font-semibold">Inicia sesión</h2>
              <p className="text-sm text-muted-foreground">
                Accede con tu cuenta de la organización
              </p>
            </div>

            {error && (
              <Alert variant="destructive">
                <AlertCircle />
                <AlertTitle>No se pudo iniciar sesión</AlertTitle>
                <AlertDescription>{error}</AlertDescription>
              </Alert>
            )}

            <Field>
              <FieldLabel htmlFor="email">Email</FieldLabel>
              <InputGroup>
                <InputGroupAddon>
                  <Mail />
                </InputGroupAddon>
                <InputGroupInput
                  id="email"
                  type="email"
                  placeholder="tu@empresa.com"
                  autoComplete="email"
                  value={email}
                  required
                  onChange={(e) => setEmail(e.target.value)}
                />
              </InputGroup>
            </Field>

            <Field>
              <FieldLabel htmlFor="password">Contraseña</FieldLabel>
              <InputGroup>
                <InputGroupAddon>
                  <LockKeyhole />
                </InputGroupAddon>
                <InputGroupInput
                  id="password"
                  type={showPassword ? "text" : "password"}
                  autoComplete="current-password"
                  value={password}
                  required
                  onChange={(e) => setPassword(e.target.value)}
                />
                <InputGroupAddon align="inline-end">
                  <InputGroupButton
                    type="button"
                    aria-label={showPassword ? "Ocultar contraseña" : "Mostrar contraseña"}
                    onClick={() => setShowPassword((v) => !v)}
                  >
                    {showPassword ? <EyeOff /> : <Eye />}
                  </InputGroupButton>
                </InputGroupAddon>
              </InputGroup>
            </Field>

            {needsTotp && !useRecovery && (
              <Field>
                <FieldLabel htmlFor="totp">Código de verificación</FieldLabel>
                <InputOTP
                  id="totp"
                  maxLength={6}
                  value={totp}
                  onChange={setTotp}
                  // The field appears right after the password is accepted:
                  // take the focus and submit on the sixth digit. Deferred a
                  // tick so submit() runs with the completed code in state.
                  autoFocus
                  onComplete={() => setTimeout(() => formRef.current?.requestSubmit(), 0)}
                >
                  <InputOTPGroup className="w-full justify-center">
                    {[0, 1, 2, 3, 4, 5].map((slot) => (
                      <InputOTPSlot key={slot} index={slot} className="size-11" />
                    ))}
                  </InputOTPGroup>
                </InputOTP>
                <FieldDescription>
                  Introduce el código de 6 dígitos de tu aplicación de autenticación.{" "}
                  <button
                    type="button"
                    className="underline underline-offset-2"
                    onClick={() => {
                      setUseRecovery(true);
                      setError(null);
                    }}
                  >
                    Usar un código de recuperación
                  </button>
                </FieldDescription>
              </Field>
            )}

            {needsTotp && useRecovery && (
              <Field>
                <FieldLabel htmlFor="recovery">Código de recuperación</FieldLabel>
                <Input
                  id="recovery"
                  autoComplete="one-time-code"
                  placeholder="XXXXX-XXXXX"
                  value={recoveryCode}
                  onChange={(e) => setRecoveryCode(e.target.value)}
                />
                <FieldDescription>
                  Uno de los códigos que guardaste al activar la verificación en dos
                  pasos. Sólo sirve una vez.{" "}
                  <button
                    type="button"
                    className="underline underline-offset-2"
                    onClick={() => {
                      setUseRecovery(false);
                      setError(null);
                    }}
                  >
                    Volver al código de la aplicación
                  </button>
                </FieldDescription>
              </Field>
            )}

            {siteKey && (
              <>
                <Script
                  src="https://challenges.cloudflare.com/turnstile/v0/api.js"
                  strategy="afterInteractive"
                />
                <div
                  className="cf-turnstile"
                  data-sitekey={siteKey}
                  data-callback="onTurnstileSuccess"
                  data-expired-callback="onTurnstileExpired"
                />
              </>
            )}

            <Button type="submit" className="w-full" disabled={loading}>
              {loading && <Spinner />}
              {loading ? "Entrando…" : "Entrar"}
            </Button>

            <p className="text-center text-sm text-muted-foreground">
              <Link
                href="/forgot-password"
                className="underline-offset-4 hover:text-foreground hover:underline"
              >
                ¿Has olvidado tu contraseña?
              </Link>
            </p>
          </FieldGroup>
        </form>
      </div>
    </div>
  );
}
