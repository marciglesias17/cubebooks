import Link from "next/link";
import { Button } from "@/components/ui/button";

// Shown for any URL the app does not know (and for notFound() calls). The
// installed app has no address bar or back button, so the page must offer a
// way out by itself.
export default function NotFound() {
  return (
    <div className="flex min-h-dvh flex-col items-center justify-center gap-4 bg-background p-6 text-center">
      {/* loading="lazy" keeps React from hoisting a <link rel="preload"> for
          this logo: the root not-found element is part of every page's
          payload, so without it every route that does not paint this logo
          (the signing page, the app) warned about an unused preload. Above the
          fold, a lazy image still loads right away. */}
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        src="/cubebooks-logo.png?v=2"
        alt="CubeBooks"
        loading="lazy"
        className="h-12 w-auto"
      />
      <div className="space-y-1">
        <h1 className="text-lg font-semibold">Página no encontrada</h1>
        <p className="text-sm text-muted-foreground">
          La dirección no existe o el contenido ya no está disponible.
        </p>
      </div>
      <Button asChild className="h-11 px-6">
        <Link href="/">Ir al inicio</Link>
      </Button>
    </div>
  );
}
