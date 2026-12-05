"use client";

// Public invitation acceptance page (outside the (app) group, no auth guard).
// Existing users accept with one click; new users register name + password.

import { use, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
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

type InvitationInfo = {
  organization_name: string;
  email: string;
  needs_registration: boolean;
  status: string;
  expired: boolean;
};

export default function InvitePage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = use(params);
  const router = useRouter();

  const [info, setInfo] = useState<InvitationInfo | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [registered, setRegistered] = useState(false);

  useEffect(() => {
    api<InvitationInfo>(`/orgs/invitations/${token}`)
      .then(setInfo)
      .catch(() => setNotFound(true));
  }, [token]);

  // A non-pending or expired invitation cannot be accepted anymore.
  const invalidMessage = !info
    ? null
    : info.expired
      ? "Esta invitación ha caducado. Pide a un administrador que te envíe una nueva."
      : info.status === "revoked"
        ? "Esta invitación ha sido revocada. Pide a un administrador que te envíe una nueva."
        : info.status === "accepted"
          ? "Esta invitación ya ha sido utilizada."
          : info.status !== "pending"
            ? "Esta invitación ya no es válida."
            : null;

  async function acceptExisting() {
    setError(null);
    setBusy(true);
    try {
      await post(`/orgs/invitations/${token}/accept`, {});
      toast.success("Invitación aceptada. Inicia sesión para acceder a la organización.");
      router.push("/login");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "No se pudo aceptar la invitación");
      setBusy(false);
    }
  }

  async function acceptWithRegistration(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    if (password !== password2) {
      setError("Las contraseñas no coinciden");
      return;
    }
    setBusy(true);
    try {
      await post(`/orgs/invitations/${token}/accept`, { name: name.trim(), password });
      setRegistered(true);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "No se pudo crear la cuenta");
      setBusy(false);
    }
  }

  let content: React.ReactNode;
  if (notFound) {
    content = (
      <p className="text-sm text-destructive">
        Invitación no encontrada o no válida. Comprueba que el enlace sea correcto.
      </p>
    );
  } else if (!info) {
    content = <p className="text-sm text-muted-foreground">Cargando…</p>;
  } else if (invalidMessage) {
    content = (
      <div className="space-y-4">
        <p className="text-sm text-destructive">{invalidMessage}</p>
        <Button asChild variant="outline" className="w-full">
          <Link href="/login">Ir a iniciar sesión</Link>
        </Button>
      </div>
    );
  } else if (registered) {
    content = (
      <div className="space-y-4">
        <p className="text-sm">
          Tu cuenta se ha creado y ya formas parte de{" "}
          <span className="font-medium">{info.organization_name}</span>.
        </p>
        <Button asChild className="w-full">
          <Link href="/login">Ir a iniciar sesión</Link>
        </Button>
      </div>
    );
  } else if (info.needs_registration) {
    content = (
      <form onSubmit={acceptWithRegistration} className="space-y-4">
        <div className="space-y-2">
          <Label htmlFor="invite-email">Email</Label>
          <Input id="invite-email" type="email" value={info.email} autoComplete="username" disabled />
        </div>
        <div className="space-y-2">
          <Label htmlFor="invite-name">Nombre</Label>
          <Input id="invite-name" value={name} required autoFocus autoComplete="name"
            onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="space-y-2">
          <Label htmlFor="invite-password">Contraseña</Label>
          <Input id="invite-password" type="password" value={password} required
            autoComplete="new-password"
            onChange={(e) => setPassword(e.target.value)} />
        </div>
        <div className="space-y-2">
          <Label htmlFor="invite-password2">Repetir contraseña</Label>
          <Input id="invite-password2" type="password" value={password2} required
            autoComplete="new-password"
            onChange={(e) => setPassword2(e.target.value)} />
        </div>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <Button type="submit" className="w-full" disabled={busy}>
          {busy ? "Creando cuenta…" : "Crear cuenta y unirme"}
        </Button>
      </form>
    );
  } else {
    content = (
      <div className="space-y-4">
        <p className="text-sm text-muted-foreground">
          Aceptarás la invitación con la cuenta{" "}
          <span className="font-medium text-foreground">{info.email}</span>.
        </p>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <Button className="w-full" disabled={busy} onClick={acceptExisting}>
          {busy ? "Aceptando…" : "Aceptar invitación"}
        </Button>
      </div>
    );
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-muted/40">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle className="text-2xl">CubeBooks</CardTitle>
          {info && !invalidMessage && (
            <CardDescription>
              Te han invitado a unirte a{" "}
              <span className="font-medium text-foreground">{info.organization_name}</span>
            </CardDescription>
          )}
        </CardHeader>
        <CardContent>{content}</CardContent>
      </Card>
    </div>
  );
}
