"use client";

// Last-resort boundary: replaces the root layout when the layout itself (or
// something no other boundary caught) throws. It must bring its own <html>
// and <body>, and it cannot count on the stylesheet or on any component of
// the app, hence the inline styles.

import { useEffect } from "react";

export default function GlobalError({
  error,
}: {
  error: Error & { digest?: string };
}) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <html lang="es">
      <body
        style={{
          margin: 0,
          minHeight: "100dvh",
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          gap: 16,
          padding: 24,
          boxSizing: "border-box",
          textAlign: "center",
          fontFamily: "system-ui, -apple-system, sans-serif",
          background: "#ffffff",
          color: "#0a0a0a",
        }}
      >
        <title>CubeBooks</title>
        <h1 style={{ margin: 0, fontSize: 18, fontWeight: 600 }}>Algo ha fallado</h1>
        <p style={{ margin: 0, fontSize: 14, color: "#737373" }}>
          La aplicación ha tenido un error inesperado.
        </p>
        <button
          type="button"
          onClick={() => window.location.reload()}
          style={{
            minHeight: 44,
            padding: "0 24px",
            border: 0,
            borderRadius: 10,
            background: "#171717",
            color: "#fafafa",
            fontSize: 14,
            fontWeight: 500,
            cursor: "pointer",
          }}
        >
          Recargar
        </button>
      </body>
    </html>
  );
}
