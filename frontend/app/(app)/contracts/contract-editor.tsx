"use client";

// One component for both /contracts/new and /contracts/[id]. A draft is fully
// editable (upload, signer, field placement, send); anything already sent is
// read-only and shows the evidence trail instead.

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Ban, Copy, FileUp, Send, Share, Trash2, Upload } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, post, patch, put, ApiError } from "@/lib/api";
import { canShareLinks, shareLink } from "@/lib/download";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Skeleton } from "@/components/ui/skeleton";
import { PageHeader } from "@/components/app/page-header";
import { PdfDialog, type PdfTarget } from "@/components/app/pdf-dialog";
import { FieldEditor } from "./field-editor";
import {
  ContractStatusBadge,
  canVoid,
  isDraft,
  type Contract,
  type ContractField,
} from "./shared";

type ContactRow = { id: string; legal_name: string; email: string | null };

type ContractEvent = {
  id: string;
  kind: string;
  actor_email: string | null;
  ip: string | null;
  created_at: string;
};

const EVENT_LABEL: Record<string, string> = {
  created: "Contrato creado",
  sent: "Enviado para firma",
  email_sent: "Correo entregado",
  email_failed: "Fallo al enviar el correo",
  viewed: "Documento visualizado",
  downloaded: "Documento descargado",
  signed: "Documento firmado",
  declined: "Firma rechazada",
  completed: "Proceso completado",
  certificate_generated: "Certificado generado",
  expired: "Caducado",
  voided: "Anulado",
};

function fullDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("es-AD");
}

export function ContractEditor({ contractId }: { contractId?: string }) {
  const router = useRouter();
  const fileInput = useRef<HTMLInputElement | null>(null);

  const [contract, setContract] = useState<Contract | null>(null);
  const [busy, setBusy] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [contacts, setContacts] = useState<ContactRow[]>([]);
  const [events, setEvents] = useState<ContractEvent[]>([]);
  const [pdf, setPdf] = useState<PdfTarget>(null);

  const [title, setTitle] = useState("");
  const [contactId, setContactId] = useState("");
  const [signerName, setSignerName] = useState("");
  const [signerEmail, setSignerEmail] = useState("");
  const [message, setMessage] = useState("");
  const [fields, setFields] = useState<ContractField[]>([]);
  const [dirty, setDirty] = useState(false);

  const applyContract = useCallback((data: Contract) => {
    setContract(data);
    setTitle(data.title);
    setContactId(data.contact_id ?? "");
    setMessage(data.message ?? "");
    setFields(data.fields);
    const signer = data.signers[0];
    setSignerName(signer?.name ?? "");
    setSignerEmail(signer?.email ?? "");
    setDirty(false);
  }, []);

  const fetchContract = useCallback(async () => {
    if (!contractId) return;
    try {
      const data = await api<Contract>(`/contracts/${contractId}`);
      applyContract(data);
      setEvents(await api<ContractEvent[]>(`/contracts/${contractId}/events`));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error cargando el contrato");
    }
  }, [contractId, applyContract]);
  const { loading: fetching, reload: load } = useLoad(fetchContract);
  // Nothing is fetched while creating a new contract.
  const loading = fetching && Boolean(contractId);

  useEffect(() => {
    api<ContactRow[]>("/contacts")
      .then((rows) => setContacts(Array.isArray(rows) ? rows : []))
      .catch(() => setContacts([]));
  }, []);

  // Warn before losing an unsaved field layout.
  useEffect(() => {
    if (!dirty) return;
    const handler = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [dirty]);

  const createDraft = async () => {
    if (!title.trim()) {
      toast.error("Pon un título al contrato");
      return;
    }
    setBusy(true);
    try {
      const created = await post<Contract>("/contracts", {
        title: title.trim(),
        contact_id: contactId || null,
        message: message.trim() || null,
      });
      toast.success("Contrato creado");
      router.replace(`/contracts/${created.id}`);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "No se ha podido crear");
    } finally {
      setBusy(false);
    }
  };

  const uploadFile = async (file: File | undefined) => {
    if (!file || !contract) return;
    setBusy(true);
    try {
      const form = new FormData();
      form.append("file", file);
      const updated = await api<Contract>(`/contracts/${contract.id}/document`, {
        method: "POST",
        body: form,
      });
      applyContract(updated);
      toast.success(`PDF subido (${updated.page_count} páginas)`);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "No se ha podido subir el PDF");
    } finally {
      setBusy(false);
    }
  };

  const saveLayout = async () => {
    if (!contract) return;
    setBusy(true);
    try {
      await patch<Contract>(`/contracts/${contract.id}`, {
        title: title.trim(),
        contact_id: contactId || null,
        message: message.trim() || null,
      });
      // Signers must exist before fields can reference them, so this order
      // matters: replacing signers clears the field set on the backend.
      await put<Contract>(`/contracts/${contract.id}/signers`, [
        { name: signerName.trim(), email: signerEmail.trim() },
      ]);
      const refreshed = await api<Contract>(`/contracts/${contract.id}`);
      const newSignerId = refreshed.signers[0]?.id ?? null;
      const updated = await put<Contract>(
        `/contracts/${contract.id}/fields`,
        fields.map((field, index) => ({
          signer_id: newSignerId,
          page: field.page,
          kind: field.kind,
          x: field.x,
          y: field.y,
          w: field.w,
          h: field.h,
          required: field.required,
          label: field.label,
          font_size_pt: field.font_size_pt,
          position: index,
        })),
      );
      applyContract(updated);
      toast.success("Guardado");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "No se ha podido guardar");
    } finally {
      setBusy(false);
    }
  };

  const sendContract = async () => {
    if (!contract) return;
    setBusy(true);
    try {
      const result = await post<{ delivered: string[]; failed: string[] }>(
        `/contracts/${contract.id}/send`,
      );
      if (result.failed.length) {
        toast.warning(
          `Contrato enviado, pero el correo a ${result.failed.join(", ")} ha fallado. Copia el enlace de firma y mándalo a mano.`,
        );
      } else {
        toast.success(`Enviado a ${result.delivered.join(", ")}`);
      }
      await load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "No se ha podido enviar");
    } finally {
      setBusy(false);
    }
  };

  const voidContract = async () => {
    if (!contract) return;
    setBusy(true);
    try {
      await post(`/contracts/${contract.id}/void`, { reason: null });
      toast.success("Contrato anulado");
      await load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "No se ha podido anular");
    } finally {
      setBusy(false);
    }
  };

  const deleteContract = async () => {
    // Only drafts are deletable; anything sent carries an evidence trail and
    // the backend rejects the delete. In-flight contracts are cancelled with
    // "Anular", which revokes the links but keeps the record.
    if (!contract) return;
    if (!window.confirm("¿Eliminar este borrador? Esta acción no se puede deshacer.")) {
      return;
    }
    setBusy(true);
    try {
      await api(`/contracts/${contract.id}`, { method: "DELETE" });
      toast.success("Borrador eliminado");
      router.push("/contracts");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error eliminando");
      setBusy(false);
    }
  };

  // Same condition as the "Copiar enlace" button below.
  const hasSignLink =
    contract !== null &&
    !isDraft(contract.status) &&
    !contract.has_signed_document &&
    canVoid(contract.status);
  const signLinkContractId = hasSignLink ? contract.id : null;

  // The signing link is fetched ahead of the tap: iOS only lets the clipboard
  // and the share sheet be used inside the tap itself, and an await on the
  // network in between is enough to lose it. Keyed by contract so a stale
  // link is never offered; the tap handler fetches when this has not arrived.
  const [signLink, setSignLink] = useState<{ contractId: string; url: string } | null>(null);
  useEffect(() => {
    if (!signLinkContractId) return;
    let cancelled = false;
    api<Record<string, string>>(`/contracts/${signLinkContractId}/sign-links`)
      .then((links) => {
        const url = Object.values(links)[0];
        if (!cancelled && url) setSignLink({ contractId: signLinkContractId, url });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [signLinkContractId]);

  const resolveSignLink = async (): Promise<string | null> => {
    if (!contract) return null;
    if (signLink?.contractId === contract.id) return signLink.url;
    const links = await api<Record<string, string>>(`/contracts/${contract.id}/sign-links`);
    return Object.values(links)[0] ?? null;
  };

  const copySignLink = async () => {
    try {
      const url = await resolveSignLink();
      if (!url) {
        toast.error("No hay ningún enlace activo");
        return;
      }
      await navigator.clipboard.writeText(url);
      toast.success("Enlace de firma copiado");
    } catch {
      toast.error("No se ha podido copiar el enlace");
    }
  };

  const shareSignLink = async () => {
    if (!contract) return;
    try {
      const url = await resolveSignLink();
      if (!url) {
        toast.error("No hay ningún enlace activo");
        return;
      }
      if ((await shareLink({ title: contract.title, url })) === "failed") await copySignLink();
    } catch {
      toast.error("No se ha podido compartir el enlace");
    }
  };

  if (loading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-9 w-64" />
        <Skeleton className="h-80 w-full" />
      </div>
    );
  }

  // --- New contract: just the metadata form ---
  if (!contract) {
    return (
      <>
        <PageHeader title="Nuevo contrato" backHref="/contracts" />
        <div className="max-w-lg space-y-4 rounded-lg border bg-card p-4">
          <div className="space-y-1">
            <Label htmlFor="title">Título</Label>
            <Input
              id="title"
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="Contrato de prestación de servicios"
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="contact">Cliente</Label>
            <select
              id="contact"
              value={contactId}
              onChange={(event) => {
                setContactId(event.target.value);
                const contact = contacts.find((c) => c.id === event.target.value);
                if (contact) {
                  setSignerName(contact.legal_name);
                  setSignerEmail(contact.email ?? "");
                }
              }}
              className="h-9 w-full rounded-md border bg-transparent px-3 text-base md:text-sm"
            >
              <option value="">Sin cliente asociado</option>
              {contacts.map((contact) => (
                <option key={contact.id} value={contact.id}>
                  {contact.legal_name}
                </option>
              ))}
            </select>
          </div>
          <Button onClick={createDraft} disabled={busy || !title.trim()}>
            Crear y subir PDF
          </Button>
        </div>
      </>
    );
  }

  const draft = isDraft(contract.status);

  return (
    <>
      <PageHeader
        title={contract.title}
        backHref="/contracts"
        description={contract.contact_name ?? undefined}
        actions={
          <>
            <ContractStatusBadge status={contract.status} />
            {contract.has_document && (
              <Button
                variant="outline"
                onClick={() =>
                  setPdf({
                    url: `/api/contracts/${contract.id}/pdf`,
                    title: contract.title,
                  })
                }
              >
                Ver PDF
              </Button>
            )}
            {hasSignLink && canShareLinks() && (
              <Button variant="outline" onClick={shareSignLink}>
                <Share className="size-4" /> Compartir enlace
              </Button>
            )}
            {hasSignLink && (
              <Button variant="outline" onClick={copySignLink}>
                <Copy className="size-4" /> Copiar enlace
              </Button>
            )}
            {draft && (
              <>
                <Button
                  variant="ghost"
                  className="text-destructive hover:text-destructive"
                  onClick={deleteContract}
                  disabled={busy}
                >
                  <Trash2 className="size-4" /> Eliminar
                </Button>
                <Button variant="outline" onClick={saveLayout} disabled={busy}>
                  Guardar
                </Button>
                <Button onClick={sendContract} disabled={busy || dirty}>
                  <Send className="size-4" /> Enviar a firmar
                </Button>
              </>
            )}
            {canVoid(contract.status) && (
              <Button variant="outline" onClick={voidContract} disabled={busy}>
                <Ban className="size-4" /> Anular
              </Button>
            )}
          </>
        }
      />

      {dirty && draft && (
        <div className="mb-4 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
          Tienes cambios sin guardar. Guarda antes de enviar.
        </div>
      )}

      {!contract.has_document ? (
        <div
          role="button"
          tabIndex={0}
          onClick={() => fileInput.current?.click()}
          onKeyDown={(event) => event.key === "Enter" && fileInput.current?.click()}
          onDragOver={(event) => {
            event.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragOver(false);
            uploadFile(event.dataTransfer.files?.[0]);
          }}
          className={[
            "flex h-[420px] cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border-2 border-dashed px-6 text-center transition-colors",
            dragOver
              ? "border-primary bg-primary/5"
              : "border-muted-foreground/25 hover:bg-muted/50",
          ].join(" ")}
        >
          <FileUp className="size-8 text-muted-foreground" />
          <p className="font-medium">Arrastra aquí el PDF del contrato</p>
          <p className="text-sm text-muted-foreground">o haz clic para elegirlo (máx. 20 MB)</p>
          <input
            ref={fileInput}
            type="file"
            accept="application/pdf"
            hidden
            onChange={(event) => {
              uploadFile(event.target.files?.[0]);
              event.target.value = "";
            }}
          />
        </div>
      ) : (
        <div className="space-y-4">
          {draft && (
            <div className="grid grid-cols-1 gap-4 rounded-lg border bg-card p-4 sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1">
                <Label htmlFor="edit-title">Título</Label>
                <Input
                  id="edit-title"
                  value={title}
                  onChange={(event) => {
                    setTitle(event.target.value);
                    setDirty(true);
                  }}
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="signer-name">Firmante</Label>
                <Input
                  id="signer-name"
                  value={signerName}
                  placeholder="Nombre y apellidos"
                  onChange={(event) => {
                    setSignerName(event.target.value);
                    setDirty(true);
                  }}
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="signer-email">Correo del firmante</Label>
                <Input
                  id="signer-email"
                  type="email"
                  value={signerEmail}
                  placeholder="cliente@empresa.ad"
                  onChange={(event) => {
                    setSignerEmail(event.target.value);
                    setDirty(true);
                  }}
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="edit-message">Mensaje del correo</Label>
                <Textarea
                  id="edit-message"
                  rows={1}
                  value={message}
                  onChange={(event) => {
                    setMessage(event.target.value);
                    setDirty(true);
                  }}
                />
              </div>
              <div className="sm:col-span-2 lg:col-span-4">
                <Button variant="outline" size="sm" onClick={() => fileInput.current?.click()}>
                  <Upload className="size-4" /> Reemplazar PDF
                </Button>
                <span className="ml-2 text-xs text-muted-foreground">
                  Cambiar el documento borra los campos ya colocados.
                </span>
                <input
                  ref={fileInput}
                  type="file"
                  accept="application/pdf"
                  hidden
                  onChange={(event) => {
                    uploadFile(event.target.files?.[0]);
                    event.target.value = "";
                  }}
                />
              </div>
            </div>
          )}

          <FieldEditor
            contractId={contract.id}
            pageSizes={contract.page_sizes ?? []}
            fields={fields}
            signerId={contract.signers[0]?.id ?? null}
            readOnly={!draft}
            stamped={contract.has_signed_document}
            version={(contract.signed_sha256 ?? contract.original_sha256 ?? "0").slice(0, 12)}
            onChange={(next) => {
              setFields(next);
              setDirty(true);
            }}
          />

          {!draft && (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div className="rounded-lg border bg-card p-4">
                <h3 className="mb-3 text-sm font-semibold">Firmantes</h3>
                <ul className="space-y-3 text-sm">
                  {contract.signers.map((signer) => (
                    <li key={signer.id} className="flex items-start justify-between gap-2">
                      <div>
                        <p className="font-medium">{signer.name}</p>
                        <p className="text-xs text-muted-foreground">{signer.email}</p>
                        {signer.signed_ip && (
                          <p className="text-xs text-muted-foreground">
                            IP {signer.signed_ip}
                          </p>
                        )}
                        {signer.decline_reason && (
                          <p className="text-xs text-destructive">{signer.decline_reason}</p>
                        )}
                      </div>
                      <ContractStatusBadge
                        status={signer.status === "signed" ? "completed" : signer.status}
                      />
                    </li>
                  ))}
                </ul>
                {contract.signed_sha256 && (
                  <p className="mt-3 break-all border-t pt-3 text-[11px] text-muted-foreground">
                    SHA-256 del documento firmado: {contract.signed_sha256}
                  </p>
                )}
              </div>

              <div className="rounded-lg border bg-card p-4">
                <h3 className="mb-3 text-sm font-semibold">Traza de auditoría</h3>
                <ul className="space-y-2 text-sm">
                  {events.map((event) => (
                    <li key={event.id} className="flex items-baseline justify-between gap-3">
                      <span>{EVENT_LABEL[event.kind] ?? event.kind}</span>
                      <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
                        {fullDate(event.created_at)}
                        {event.ip ? ` · ${event.ip}` : ""}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          )}
        </div>
      )}

      <PdfDialog target={pdf} onClose={() => setPdf(null)} />
    </>
  );
}
