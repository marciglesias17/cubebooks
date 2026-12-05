"use client";

// Public email-verification page (outside the (app) group, no auth guard).
// Fires the verification POST on mount and renders the outcome.

import { use, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { CheckCircle2 } from "lucide-react";
import { post, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

export default function VerifyEmailPage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = use(params);

  const [status, setStatus] = useState<"pending" | "ok" | "error">("pending");
  const [message, setMessage] = useState<string | null>(null);
  // The token is single-use: guard against the StrictMode double effect so
  // the second POST does not turn a successful verification into an error.
  const fired = useRef(false);

  useEffect(() => {
    if (fired.current) return;
    fired.current = true;
    post(`/auth/verify-email/${token}`)
      .then(() => setStatus("ok"))
      .catch((err) => {
        setMessage(err instanceof ApiError ? err.message : null);
        setStatus("error");
      });
  }, [token]);

  let content: React.ReactNode;
  if (status === "pending") {
    content = <p className="text-sm text-muted-foreground">Verificando tu correo…</p>;
  } else if (status === "ok") {
    content = (
      <div className="space-y-4">
        <div className="flex items-center gap-2 text-sm">
          <CheckCircle2 className="size-5 text-green-600" />
          <span className="font-medium">Correo verificado</span>
        </div>
        <p className="text-sm text-muted-foreground">
          Tu dirección de correo ha quedado confirmada. Ya puedes volver a la
          aplicación.
        </p>
        <Button asChild className="w-full">
          <Link href="/">Ir a CubeBooks</Link>
        </Button>
      </div>
    );
  } else {
    content = (
      <div className="space-y-4">
        <p className="text-sm text-destructive">
          {message ?? "No se pudo verificar el correo. Inténtalo de nuevo más tarde."}
        </p>
        <p className="text-sm text-muted-foreground">
          Puedes solicitar un enlace nuevo desde Configuración → Mi cuenta.
        </p>
        <Button asChild variant="outline" className="w-full">
          <Link href="/">Volver a CubeBooks</Link>
        </Button>
      </div>
    );
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-muted/40">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle className="text-2xl">CubeBooks</CardTitle>
        </CardHeader>
        <CardContent>{content}</CardContent>
      </Card>
    </div>
  );
}
