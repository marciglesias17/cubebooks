"use client";

// Public password-reset page (outside the (app) group, no auth guard).
// Mirrors the /invite/[token] flow: check the token first so we can render a
// helpful invalid/expired state, then show the new-password form.

import { use, useEffect, useState } from "react";
import Link from "next/link";
import { api, post, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type ResetInfo = {
  valid: boolean;
  expired: boolean;
  email: string | null; // masked, e.g. m***@empresa.com
};

export default function ResetPasswordPage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = use(params);

  const [info, setInfo] = useState<ResetInfo | null>(null);
  const [failed, setFailed] = useState(false);
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  useEffect(() => {
    api<ResetInfo>(`/auth/password-reset/${token}`)
      .then(setInfo)
      .catch(() => setFailed(true));
  }, [token]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    if (password.length < 8) {
      setError("La contraseña debe tener al menos 8 caracteres");
      return;
    }
    if (password !== password2) {
      setError("Las contraseñas no coinciden");
      return;
    }
    setBusy(true);
    try {
      await post(`/auth/password-reset/${token}`, { password });
      setDone(true);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "No se pudo restablecer la contraseña");
      setBusy(false);
    }
  }

  let content: React.ReactNode;
  if (failed) {
    content = (
      <p className="text-sm text-destructive">
        No se pudo comprobar el enlace. Inténtalo de nuevo más tarde.
      </p>
    );
  } else if (!info) {
    content = <p className="text-sm text-muted-foreground">Cargando…</p>;
  } else if (!info.valid) {
    content = (
      <div className="space-y-4">
        <p className="text-sm text-destructive">
          {info.expired
            ? "Este enlace ha caducado. Solicita uno nuevo para restablecer tu contraseña."
            : "Este enlace no es válido o ya se ha utilizado."}
        </p>
        <Button asChild className="w-full">
          <Link href="/forgot-password">Solicitar un enlace nuevo</Link>
        </Button>
        <Button asChild variant="outline" className="w-full">
          <Link href="/login">Ir a iniciar sesión</Link>
        </Button>
      </div>
    );
  } else if (done) {
    content = (
      <div className="space-y-4">
        <p className="text-sm">
          Tu contraseña se ha actualizado. Ya puedes acceder con la nueva contraseña.
        </p>
        <Button asChild className="w-full">
          <Link href="/login">Ir a iniciar sesión</Link>
        </Button>
      </div>
    );
  } else {
    content = (
      <form onSubmit={submit} className="space-y-4">
        <div className="space-y-2">
          <Label htmlFor="reset-password">Nueva contraseña</Label>
          <Input
            id="reset-password"
            type="password"
            autoComplete="new-password"
            minLength={8}
            value={password}
            required
            autoFocus
            onChange={(e) => setPassword(e.target.value)}
          />
          <p className="text-xs text-muted-foreground">Mínimo 8 caracteres.</p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="reset-password2">Repetir contraseña</Label>
          <Input
            id="reset-password2"
            type="password"
            autoComplete="new-password"
            minLength={8}
            value={password2}
            required
            onChange={(e) => setPassword2(e.target.value)}
          />
        </div>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <Button type="submit" className="w-full" disabled={busy}>
          {busy ? "Guardando…" : "Cambiar contraseña"}
        </Button>
      </form>
    );
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-muted/40">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle className="text-2xl">CubeBooks</CardTitle>
          {info?.valid && !done && (
            <CardDescription>
              Elige una contraseña nueva para{" "}
              <span className="font-medium text-foreground">{info.email}</span>
            </CardDescription>
          )}
        </CardHeader>
        <CardContent>{content}</CardContent>
      </Card>
    </div>
  );
}
