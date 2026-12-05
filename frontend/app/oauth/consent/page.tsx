"use client";

// OAuth consent screen. Outside the (app) group: it has its own chrome, and a
// user who is not logged in must land on /login and come back here.
//
// This page is NOT a security boundary. Every rule it appears to enforce — the
// organization must be one you belong to, scopes may only narrow, the request
// can only be answered once — is enforced again server-side in the decision
// handler. What it owns is making the decision legible: who is asking, what
// they get, and on whose books.

import { Suspense, useEffect, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { AlertTriangle, ShieldCheck } from "lucide-react";
import { api, post, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Spinner } from "@/components/ui/spinner";

type ScopeInfo = {
  scope: string;
  group: string;
  label: string;
  writes: boolean;
};

type ConsentRequest = {
  scopes_defaulted: boolean;
  client: {
    name: string;
    uri: string | null;
    redirect_host: string;
    verified: boolean;
  };
  resource: string | null;
  scopes: ScopeInfo[];
  organizations: { id: string; name: string; role: string }[];
  active_organization_id: string | null;
};

function ConsentScreen() {
  const params = useSearchParams();
  const router = useRouter();
  const handle = params.get("request");

  const [info, setInfo] = useState<ConsentRequest | null>(null);
  const [requestError, setError] = useState<string | null>(null);
  // Without a handle there is nothing to fetch, so the message is derived.
  const error = handle ? requestError : "Falta el identificador de la solicitud.";
  const [orgId, setOrgId] = useState<string>("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!handle) return;
    api<ConsentRequest>(`/oauth/authorization-request/${handle}`)
      .then((data) => {
        setInfo(data);
        setOrgId(data.active_organization_id ?? data.organizations[0]?.id ?? "");
        // When the client expressed no preference it is offered the whole
        // catalogue, so pre-select only the reads. Granting write access
        // because a generic client asked for everything is not the default.
        setSelected(
          new Set(
            data.scopes
              .filter((s) => (data.scopes_defaulted ? !s.writes : true))
              .map((s) => s.scope),
          ),
        );
      })
      .catch((err) =>
        setError(
          err instanceof ApiError
            ? err.message
            : "No se pudo cargar la solicitud de autorización",
        ),
      );
  }, [handle]);

  const groups = useMemo(() => {
    const byGroup = new Map<string, ScopeInfo[]>();
    for (const scope of info?.scopes ?? []) {
      const list = byGroup.get(scope.group) ?? [];
      list.push(scope);
      byGroup.set(scope.group, list);
    }
    return [...byGroup.entries()];
  }, [info]);

  const writesSelected = (info?.scopes ?? []).some(
    (s) => s.writes && selected.has(s.scope),
  );

  function toggle(scope: string, on: boolean) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (on) next.add(scope);
      else next.delete(scope);
      return next;
    });
  }

  async function decide(approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      const body = approve
        ? { approve: true, organization_id: orgId, scopes: [...selected] }
        : { approve: false };
      const result = await post<{ redirect_to: string }>(
        `/oauth/authorization-request/${handle}/decision`,
        body,
      );
      // A full navigation, not router.push: the target is the client's own
      // callback and is frequently a loopback URL or a private-use scheme
      // (cursor://), neither of which the Next router can handle.
      window.location.href = result.redirect_to;
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "No se pudo completar la autorización",
      );
      setBusy(false);
    }
  }

  if (error && !info) {
    return (
      <Card className="w-full max-w-lg">
        <CardHeader>
          <CardTitle>No se puede continuar</CardTitle>
          <CardDescription>{error}</CardDescription>
        </CardHeader>
        <CardFooter>
          <Button variant="outline" onClick={() => router.push("/")}>
            Volver al panel
          </Button>
        </CardFooter>
      </Card>
    );
  }

  if (!info) {
    return <Spinner />;
  }

  return (
    <Card className="w-full max-w-lg">
      <CardHeader>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src="/cubebooks-logo.png?v=2"
          alt="CubeBooks"
          className="mb-3 h-9 w-auto dark:hidden"
        />
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src="/cubebooks-logo-white.png?v=2"
          alt="CubeBooks"
          className="mb-3 hidden h-9 w-auto dark:block"
        />
        <CardTitle>Autorizar {info.client.name}</CardTitle>
        <CardDescription>
          Esta aplicación quiere acceder a tu contabilidad en CubeBooks.
        </CardDescription>
      </CardHeader>

      <CardContent className="space-y-5">
        {/* The two honest signals about who is asking. The name is free text
            that anyone who registers a client can choose. */}
        <div className="rounded-md border p-3 text-sm">
          <div className="flex items-center gap-2">
            {info.client.verified ? (
              <>
                <ShieldCheck className="size-4 text-emerald-600" aria-hidden />
                <span>Aplicación verificada por CubeBooks</span>
              </>
            ) : (
              <>
                <AlertTriangle className="size-4 text-amber-600" aria-hidden />
                <span>
                  Aplicación no verificada. Sólo continúa si la reconoces.
                </span>
              </>
            )}
          </div>
          <p className="text-muted-foreground mt-2">
            Te devolverá a <code className="font-mono">{info.client.redirect_host}</code>
          </p>
        </div>

        {info.organizations.length === 0 ? (
          <p className="text-sm text-destructive">
            No perteneces a ninguna organización, así que no hay nada que autorizar.
          </p>
        ) : (
          <div className="space-y-2">
            <Label htmlFor="org">Organización</Label>
            <Select value={orgId} onValueChange={setOrgId}>
              <SelectTrigger id="org">
                <SelectValue placeholder="Elige una organización" />
              </SelectTrigger>
              <SelectContent>
                {info.organizations.map((org) => (
                  <SelectItem key={org.id} value={org.id}>
                    {org.name} · {org.role}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p className="text-muted-foreground text-xs">
              La aplicación sólo verá esta organización. Para otra, tendrá que
              pedirte permiso otra vez.
            </p>
          </div>
        )}

        <Separator />

        <div className="space-y-4">
          <Label>Permisos</Label>
          {groups.map(([group, items]) => (
            <div key={group} className="space-y-2">
              <p className="text-sm font-medium">{group}</p>
              {items.map((item) => (
                <div key={item.scope} className="flex items-start gap-2">
                  <Checkbox
                    id={item.scope}
                    checked={selected.has(item.scope)}
                    onCheckedChange={(value) => toggle(item.scope, value === true)}
                  />
                  <Label
                    htmlFor={item.scope}
                    className="text-sm font-normal leading-snug"
                  >
                    {item.label}
                    {item.writes && (
                      <span className="text-amber-600"> · puede modificar datos</span>
                    )}
                  </Label>
                </div>
              ))}
            </div>
          ))}
          <p className="text-muted-foreground text-xs">
            Puedes desmarcar lo que no necesite. Marcar algo que la aplicación no
            pidió no se lo concede.
          </p>
        </div>

        {writesSelected && (
          <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm dark:bg-amber-950/30">
            Le estás dando permiso para <strong>modificar</strong> tu contabilidad.
            Las operaciones irreversibles (emitir una factura, enviarla o
            anularla) te pedirán confirmación en el momento.
          </div>
        )}

        {error && <p className="text-sm text-destructive">{error}</p>}
      </CardContent>

      <CardFooter className="flex justify-end gap-2">
        <Button variant="outline" onClick={() => decide(false)} disabled={busy}>
          Cancelar
        </Button>
        <Button
          onClick={() => decide(true)}
          disabled={busy || !orgId || selected.size === 0}
        >
          Autorizar
        </Button>
      </CardFooter>
    </Card>
  );
}

export default function ConsentPage() {
  return (
    <main className="flex min-h-screen items-center justify-center p-4">
      {/* useSearchParams needs a Suspense boundary to avoid opting the whole
          route into client-side rendering at build time. */}
      <Suspense fallback={<Spinner />}>
        <ConsentScreen />
      </Suspense>
    </main>
  );
}
