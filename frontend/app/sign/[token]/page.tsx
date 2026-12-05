"use client";

// Public signing page. No session: the token in the URL is the capability.
//
// Renders the exact same geometry as the internal field editor by reusing
// PageStack — if the two diverged, a signature would land somewhere the person
// who placed the field never saw. Here the boxes are not draggable: tapping
// one opens the matching input.

import { use, useCallback, useMemo, useState } from "react";
import { ArrowDown, Check, Download, FileX2, PenLine } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, post, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { boxStyle, PageStack } from "@/components/app/page-stack";
import { SignaturePad, type SignatureResult } from "@/components/app/signature-pad";

type PublicField = {
  id: string;
  kind: string;
  page: number;
  x: number;
  y: number;
  w: number;
  h: number;
  required: boolean;
  label: string | null;
  value: string | null;
};

type PublicContract = {
  title: string;
  company_name: string;
  status: string;
  page_count: number;
  page_sizes: { width: number; height: number }[];
  legal_notice: string | null;
  expires_at: string | null;
  signer_name: string;
  signer_status: string;
  fields: PublicField[];
  can_sign: boolean;
  completed: boolean;
};

const SIGNATURE_KINDS = new Set(["signature", "initials"]);

function todayIso(): string {
  const now = new Date();
  const month = `${now.getMonth() + 1}`.padStart(2, "0");
  const day = `${now.getDate()}`.padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

export default function SignPage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = use(params);

  const [contract, setContract] = useState<PublicContract | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [busy, setBusy] = useState(false);

  const [values, setValues] = useState<Record<string, string>>({});
  const [signature, setSignature] = useState<SignatureResult | null>(null);
  const [padOpen, setPadOpen] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [consent, setConsent] = useState(false);
  const [activeField, setActiveField] = useState<PublicField | null>(null);

  const fetchContract = useCallback(async () => {
    try {
      const data = await api<PublicContract>(`/public/contracts/${token}`);
      setContract(data);
      // Prefill dates with today; it is what the signer would type anyway.
      setValues((current) => {
        const next = { ...current };
        for (const field of data.fields) {
          if (field.kind === "date" && !next[field.id]) next[field.id] = field.value ?? todayIso();
          if (field.kind === "text" && field.value && !next[field.id]) next[field.id] = field.value;
        }
        return next;
      });
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) setNotFound(true);
      else toast.error("No se ha podido cargar el documento");
    }
  }, [token]);
  const { loading, reload: load } = useLoad(fetchContract);

  const pending = useMemo(() => {
    if (!contract) return [];
    return contract.fields.filter((field) => {
      if (!field.required) return false;
      if (SIGNATURE_KINDS.has(field.kind)) return !signature;
      if (field.kind === "checkbox") return values[field.id] !== "true";
      return !(values[field.id] ?? "").trim();
    });
  }, [contract, signature, values]);

  const openField = (field: PublicField) => {
    setActiveField(field);
    if (SIGNATURE_KINDS.has(field.kind)) {
      setPadOpen(true);
    } else if (field.kind === "checkbox") {
      setValues((v) => ({ ...v, [field.id]: v[field.id] === "true" ? "false" : "true" }));
    }
  };

  const scrollToNext = () => {
    const next = pending[0];
    if (!next) return;
    const target = document.querySelector(`[data-field="${next.id}"]`);
    // On touch screens the boxes are only a few pixels tall, so the button
    // also opens the field instead of asking for a second, precise tap. The
    // jump is instant and the field opens inside the tap itself: iOS only
    // raises the keyboard for a focus that happens during a user gesture.
    // Checkboxes are never ticked on the signer's behalf.
    const touch = window.matchMedia("(pointer: coarse)").matches;
    target?.scrollIntoView({ block: "center", behavior: touch ? "instant" : "smooth" });
    if (touch && next.kind !== "checkbox") openField(next);
  };

  const submit = async () => {
    if (!contract) return;
    setBusy(true);
    try {
      await post(`/public/contracts/${token}/sign`, {
        consent: true,
        signature_png: signature?.kind === "drawn" ? signature.dataUrl : null,
        typed_name: signature?.kind === "typed" ? signature.name : null,
        values: Object.fromEntries(
          contract.fields
            .filter((field) => !SIGNATURE_KINDS.has(field.kind))
            .map((field) => [field.id, values[field.id] ?? ""]),
        ),
      });
      setConfirmOpen(false);
      toast.success("Documento firmado");
      await load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "No se ha podido firmar");
    } finally {
      setBusy(false);
    }
  };

  if (loading) {
    return (
      <div className="mx-auto max-w-4xl space-y-4 p-4">
        <Skeleton className="h-10 w-72" />
        <Skeleton className="h-[70vh] w-full" />
      </div>
    );
  }

  if (notFound || !contract) {
    return (
      <div className="flex min-h-dvh items-center justify-center bg-muted/40 p-4">
        <Card className="w-full max-w-sm text-center">
          <CardHeader>
            <FileX2 className="mx-auto size-10 text-muted-foreground" />
            <CardTitle>Documento no disponible</CardTitle>
          </CardHeader>
          <CardContent className="text-sm text-muted-foreground">
            El enlace no existe, ha caducado o se ha anulado. Ponte en contacto con quien
            te lo envió.
          </CardContent>
        </Card>
      </div>
    );
  }

  const overlay = (page: number) => (
    <>
      {contract.fields
        .filter((field) => field.page === page)
        .map((field) => {
          const filled = SIGNATURE_KINDS.has(field.kind)
            ? Boolean(signature)
            : field.kind === "checkbox"
              ? values[field.id] === "true"
              : Boolean((values[field.id] ?? "").trim());
          return (
            <button
              key={field.id}
              type="button"
              data-field={field.id}
              disabled={!contract.can_sign}
              onClick={() => openField(field)}
              style={boxStyle(field.x, field.y, field.w, field.h)}
              className={[
                // No overflow-hidden here (the inner wrapper clips instead):
                // it would also clip the ::after that enlarges the touch target.
                "absolute rounded-sm border-2 px-1 text-[11px] font-medium transition-colors",
                "pointer-coarse:after:absolute pointer-coarse:after:-inset-3 pointer-coarse:after:content-['']",
                filled
                  ? "border-emerald-500 bg-emerald-500/15 text-emerald-900"
                  : "animate-pulse border-blue-500 bg-blue-500/20 text-blue-900 hover:bg-blue-500/30",
                contract.can_sign ? "cursor-pointer" : "cursor-default opacity-70",
              ].join(" ")}
            >
              <span className="flex size-full min-w-0 items-center justify-center overflow-hidden">
                {SIGNATURE_KINDS.has(field.kind) && signature ? (
                  signature.kind === "drawn" ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img
                      src={signature.dataUrl}
                      alt="Firma"
                      className="max-h-full max-w-full object-contain"
                    />
                  ) : (
                    <span className="truncate italic">{signature.name}</span>
                  )
                ) : (
                  <span className="truncate">
                    {field.kind === "checkbox" && values[field.id] === "true"
                      ? "✓"
                      : (values[field.id] || field.label || "Rellenar")}
                  </span>
                )}
              </span>
            </button>
          );
        })}
    </>
  );

  return (
    // Room for the fixed action bar, which is two rows tall below sm.
    <div className="min-h-dvh bg-muted/40 pb-[calc(8rem+env(safe-area-inset-bottom))] sm:pb-28">
      <header className="sticky top-0 z-10 border-b bg-background/95 px-4 py-3 backdrop-blur">
        <div className="mx-auto flex max-w-4xl items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="truncate font-semibold">{contract.title}</p>
            <p className="truncate text-xs text-muted-foreground">
              {contract.company_name} · para {contract.signer_name}
            </p>
          </div>
          <Button variant="outline" size="sm" asChild>
            <a href={`/api/public/contracts/${token}/pdf`} target="_blank" rel="noreferrer">
              <Download className="size-4" /> PDF
            </a>
          </Button>
        </div>
      </header>

      <main className="mx-auto max-w-4xl p-4">
        {contract.completed ? (
          <Card className="mb-4 border-emerald-200 bg-emerald-50">
            <CardContent className="flex items-center gap-3 py-4 text-emerald-900">
              <Check className="size-5 shrink-0" />
              <div className="text-sm">
                <p className="font-medium">Documento firmado</p>
                <p>
                  Ya está todo. Puedes descargar la copia definitiva con el certificado de
                  firma.
                </p>
              </div>
              <Button size="sm" className="ml-auto shrink-0" asChild>
                <a href={`/api/public/contracts/${token}/signed.pdf`}>Descargar</a>
              </Button>
            </CardContent>
          </Card>
        ) : contract.signer_status === "declined" ? (
          <Card className="mb-4">
            <CardContent className="py-4 text-sm text-muted-foreground">
              Has rechazado firmar este documento.
            </CardContent>
          </Card>
        ) : null}

        <PageStack
          pageSizes={contract.page_sizes}
          // Same cache-key reasoning as the panel: the backend switches from
          // the source document to the stamped one the moment the contract
          // completes, and the URL would otherwise be unchanged.
          srcFor={(page, width) =>
            `/api/public/contracts/${token}/pages/${page}.png?w=${width}&v=${
              contract.completed ? "signed" : "source"
            }`
          }
          overlay={overlay}
        />
      </main>

      {contract.can_sign && (
        <div className="fixed inset-x-0 bottom-0 border-t bg-background/95 px-4 pt-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] backdrop-blur">
          <div className="mx-auto flex max-w-4xl flex-col gap-2 sm:flex-row sm:items-center sm:justify-between sm:gap-3">
            <p className="text-sm text-muted-foreground max-sm:text-center">
              {pending.length === 0
                ? "Todo listo para firmar"
                : `Faltan ${pending.length} de ${contract.fields.filter((f) => f.required).length} campos`}
            </p>
            <div className="flex gap-2">
              {pending.length > 0 && (
                <Button variant="outline" className="max-sm:h-11 max-sm:flex-1" onClick={scrollToNext}>
                  <ArrowDown className="size-4" /> Siguiente campo
                </Button>
              )}
              <Button
                className="max-sm:h-11 max-sm:flex-1"
                disabled={pending.length > 0 || busy}
                onClick={() => setConfirmOpen(true)}
              >
                <PenLine className="size-4" /> Firmar documento
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Signature capture */}
      <Dialog open={padOpen} onOpenChange={setPadOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Tu firma</DialogTitle>
          </DialogHeader>
          <SignaturePad defaultName={contract.signer_name} onChange={setSignature} />
          <DialogFooter>
            <Button onClick={() => setPadOpen(false)} disabled={!signature}>
              Aplicar
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Text and date fields */}
      <Dialog
        open={Boolean(activeField) && !padOpen && !SIGNATURE_KINDS.has(activeField?.kind ?? "")
          && activeField?.kind !== "checkbox"}
        onOpenChange={(open) => !open && setActiveField(null)}
      >
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>{activeField?.label || "Rellenar campo"}</DialogTitle>
          </DialogHeader>
          {activeField && (
            <div className="space-y-1">
              <Label htmlFor="field-value">{activeField.label || "Valor"}</Label>
              <Input
                id="field-value"
                type={activeField.kind === "date" ? "date" : "text"}
                value={values[activeField.id] ?? ""}
                autoFocus
                onChange={(event) =>
                  setValues((v) => ({ ...v, [activeField.id]: event.target.value }))
                }
              />
            </div>
          )}
          <DialogFooter>
            <Button onClick={() => setActiveField(null)}>Aceptar</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Consent + submit */}
      <Dialog open={confirmOpen} onOpenChange={setConfirmOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Confirmar firma</DialogTitle>
          </DialogHeader>
          {contract.legal_notice && (
            <p className="max-h-56 overflow-y-auto whitespace-pre-line rounded-md border bg-muted/30 p-3 text-sm">
              {contract.legal_notice}
            </p>
          )}
          <label className="flex items-start gap-2 text-sm">
            <Checkbox
              checked={consent}
              onCheckedChange={(checked) => setConsent(checked === true)}
            />
            <span>He leído y acepto el aviso legal, y firmo este documento.</span>
          </label>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmOpen(false)}>
              Cancelar
            </Button>
            <Button onClick={submit} disabled={!consent || busy}>
              Firmar
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
