"use client";

// Error boundary for the panel pages. It renders inside the app shell, so the
// sidebar and the mobile tab bar stay usable while a page is broken.

import { useEffect } from "react";
import { TriangleAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { fullNavigate } from "@/lib/navigate";

export default function PanelError({
  error,
  unstable_retry,
}: {
  error: Error & { digest?: string };
  unstable_retry: () => void;
}) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <div className="flex min-h-[60dvh] flex-col items-center justify-center gap-4 text-center">
      <TriangleAlert className="size-10 text-muted-foreground" />
      <div className="space-y-1">
        <h1 className="text-lg font-semibold">Algo ha fallado</h1>
        <p className="text-sm text-muted-foreground">
          No se ha podido mostrar esta página. Puedes reintentarlo o volver al
          inicio.
        </p>
        {error.digest && (
          <p className="text-xs text-muted-foreground">Referencia: {error.digest}</p>
        )}
      </div>
      <div className="flex flex-wrap justify-center gap-2">
        <Button className="h-11 px-6" onClick={() => unstable_retry()}>
          Reintentar
        </Button>
        {/* A full navigation on purpose: it also clears whatever client
            state made the page fail. */}
        <Button
          variant="outline"
          className="h-11 px-6"
          onClick={() => fullNavigate("/")}
        >
          Ir al inicio
        </Button>
      </div>
    </div>
  );
}
