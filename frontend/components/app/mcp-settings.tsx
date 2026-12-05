"use client";

// Settings tab for the MCP server: what it is, how to connect an assistant, and
// the list of applications that already have access — with the button to cut it.
//
// The revoke button is the important half. An authorization granted from a
// consent screen is easy to forget, and "which assistants can read my books"
// should be answerable without opening a database.

import { useCallback, useState, useSyncExternalStore } from "react";
import { Check, Copy, Plug, ShieldAlert } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, post, ApiError } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";

type Connection = {
  id: string;
  client_name: string;
  organization_id: string;
  organization_name: string | null;
  scopes: string[];
  created_at: string;
  last_used_at: string | null;
};

const SCOPE_LABELS: Record<string, string> = {
  "documents:read": "Ver facturación",
  "documents:write": "Modificar facturación",
  "contacts:read": "Ver contactos",
  "contacts:write": "Modificar contactos",
  "banking:read": "Ver banca",
  "banking:write": "Modificar banca",
  "accounting:read": "Ver contabilidad",
  "accounting:write": "Crear asientos",
};

// The origin never changes while the page is open, so there is nothing to subscribe to.
function subscribeNever() {
  return () => {};
}

function mcpUrl() {
  // Same origin as the panel: the API is served under /api by the same proxy.
  if (typeof window === "undefined") return "/api/mcp";
  return `${window.location.origin}/api/mcp`;
}

function formatDate(value: string | null) {
  if (!value) return "nunca";
  return new Date(value).toLocaleString("es-ES", {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function McpSettings() {
  const [connections, setConnections] = useState<Connection[]>([]);
  const [copied, setCopied] = useState(false);
  // The browser's origin: the server render (and hydration) uses the relative
  // path, the client swaps in the full URL right after.
  const url = useSyncExternalStore(subscribeNever, mcpUrl, () => "/api/mcp");

  const fetchConnections = useCallback(
    () =>
      api<Connection[]>("/oauth/connections")
        .then(setConnections)
        .catch(() => setConnections([])),
    [],
  );
  const { loading, reload: load } = useLoad(fetchConnections);

  const command = `claude mcp add --transport http cubebooks ${url}`;

  async function copy() {
    try {
      await navigator.clipboard.writeText(command);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast.error("No se pudo copiar. Selecciona el texto a mano.");
    }
  }

  async function revoke(connection: Connection) {
    try {
      await post(`/oauth/connections/${connection.id}/revoke`, {});
      toast.success(`Se ha desconectado ${connection.client_name}`);
      load();
    } catch (err) {
      toast.error(
        err instanceof ApiError ? err.message : "No se pudo revocar la conexión",
      );
    }
  }

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Plug className="size-4" aria-hidden />
            Asistentes de IA (MCP)
          </CardTitle>
          <CardDescription>
            CubeBooks puede conectarse a un asistente de IA para que consulte tu
            contabilidad en lenguaje natural: «¿cuánto facturé este trimestre?»,
            «¿qué facturas están vencidas?», «¿cuánto me debe Acme?».
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 text-sm">
          <div className="space-y-2">
            <p className="font-medium">Cómo conectarlo</p>
            <p className="text-muted-foreground">
              En <strong>Claude Code</strong>, ejecuta este comando. En{" "}
              <strong>claude.ai</strong> o <strong>ChatGPT</strong>, añade un
              conector personalizado con esa misma dirección.
            </p>
            <div className="flex items-center gap-2">
              <code className="bg-muted flex-1 overflow-x-auto rounded-md px-3 py-2 font-mono text-xs">
                {command}
              </code>
              <Button variant="outline" size="icon" onClick={copy} aria-label="Copiar">
                {copied ? <Check className="size-4" /> : <Copy className="size-4" />}
              </Button>
            </div>
            <p className="text-muted-foreground text-xs">
              No hace falta ninguna clave: se abrirá una pantalla donde eliges la
              organización y los permisos que le concedes.
            </p>
          </div>

          <Separator />

          <div className="space-y-2">
            <p className="font-medium">Qué puede y qué no puede hacer</p>
            <ul className="text-muted-foreground list-disc space-y-1 pl-5">
              <li>
                Por defecto sólo se le da <strong>lectura</strong>. Para que pueda
                modificar algo tienes que marcarlo tú al autorizarlo.
              </li>
              <li>
                Verá <strong>una sola organización</strong>, la que elijas. No puede
                cambiar de empresa ni tocar la que tengas abierta en el panel.
              </li>
              <li>
                Las operaciones que no tienen vuelta atrás —emitir una factura,
                enviarla, anularla— le piden confirmación antes: primero te enseña
                qué haría, y sólo actúa si dices que sí.
              </li>
              <li>
                Nunca ve números de cuenta bancaria (IBAN) ni contraseñas.
              </li>
              <li>
                Todo lo que haga queda registrado en{" "}
                <a href="/audit" className="underline">
                  Auditoría
                </a>
                , separado de lo que hagas tú desde el panel.
              </li>
            </ul>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Aplicaciones conectadas</CardTitle>
          <CardDescription>
            Revocar el acceso surte efecto de inmediato, en la siguiente petición
            que haga la aplicación.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {loading ? (
            <p className="text-muted-foreground text-sm">Cargando…</p>
          ) : connections.length === 0 ? (
            <p className="text-muted-foreground text-sm">
              Todavía no has autorizado ninguna aplicación.
            </p>
          ) : (
            <ul className="divide-y">
              {connections.map((connection) => {
                const writes = connection.scopes.some((s) => s.endsWith(":write"));
                return (
                  <li
                    key={connection.id}
                    className="flex flex-wrap items-start justify-between gap-3 py-3 first:pt-0 last:pb-0"
                  >
                    <div className="space-y-1">
                      <p className="flex items-center gap-2 font-medium">
                        {connection.client_name}
                        {writes && (
                          <Badge variant="outline" className="gap-1 text-amber-700">
                            <ShieldAlert className="size-3" aria-hidden />
                            puede modificar
                          </Badge>
                        )}
                      </p>
                      <p className="text-muted-foreground text-xs">
                        {connection.organization_name ?? "organización eliminada"} ·
                        último uso: {formatDate(connection.last_used_at)}
                      </p>
                      <div className="flex flex-wrap gap-1 pt-1">
                        {connection.scopes.map((scope) => (
                          <Badge key={scope} variant="secondary" className="font-normal">
                            {SCOPE_LABELS[scope] ?? scope}
                          </Badge>
                        ))}
                      </div>
                    </div>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => revoke(connection)}
                    >
                      Revocar
                    </Button>
                  </li>
                );
              })}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
