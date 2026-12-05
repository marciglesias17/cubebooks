"use client";

// Escáner: review queue for uploaded/emailed supplier documents. AI extracts
// the data; a human reviews and approves (creating the expense) or rejects.

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ClipboardCheck, FileText, Loader2, Trash2, Upload, XIcon } from "lucide-react";
import { api, post, ApiError, formatMoney } from "@/lib/api";
import { parseAmount } from "@/lib/amount";
import { cn } from "@/lib/utils";
import { useUrlFilters } from "@/lib/use-url-filters";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { DataTable, type Column } from "@/components/app/data-table";
import { FilterBar, SelectFilter } from "@/components/app/filter-bar";
import { LongText } from "@/components/app/long-text";
import { PageHeader } from "@/components/app/page-header";
import { PdfDialog, type PdfTarget } from "@/components/app/pdf-dialog";
import { PdfViewer } from "@/components/app/pdf-viewer";
import { StatusBadge } from "@/components/app/status-badge";
import { TagsInput } from "@/components/app/tags-input";
import {
  PAYMENT_METHODS,
  categoryLabel,
  type Category,
  type Contact,
  type ExpenseDoc,
} from "../shared";

// Sentinel values for Radix selects.
const NEW_SUPPLIER = "__new__";
const NONE = "__none__";
// "En revisión" is the default view of the list; the value doubles as the
// `status` URL parameter, so it is a plain word and not a `__x__` sentinel.
const QUEUE = "queue";

const QUEUE_STATUSES = ["pending_review", "received", "extracting"];

const STATUS_FILTER_OPTIONS = [
  { value: QUEUE, label: "En revisión" },
  { value: "pending_review", label: "Por revisar" },
  { value: "received", label: "Recibidos" },
  { value: "extracting", label: "Extrayendo" },
  { value: "approved", label: "Aprobados" },
  { value: "rejected", label: "Rechazados" },
];

// Validation of what arrives in the query string; an unknown status falls back
// to the review queue. "" is the selector's "Todos": it differs from the
// default, so it has to be listed to survive in the URL (?status=).
const FILTER_RULES = { status: ["", ...STATUS_FILTER_OPTIONS.map((option) => option.value)] };

// Map document statuses onto existing StatusBadge styles with custom labels.
const DOC_STATUS: Record<string, { status: string; label: string }> = {
  received: { status: "draft", label: "Recibido" },
  extracting: { status: "sent", label: "Extrayendo" },
  pending_review: { status: "pending", label: "Por revisar" },
  approved: { status: "paid", label: "Aprobado" },
  rejected: { status: "voided", label: "Rechazado" },
  failed: { status: "overdue", label: "Error" },
};

// Action buttons collapse to icons on the narrow desktop table (md to 2xl):
// the caption stays for screen readers and the icon only shows there, so
// phones and wide screens keep the plain text buttons.
const ACTION_LABEL = "md:max-2xl:sr-only";
const ACTION_ICON = "hidden md:max-2xl:block";

/** Where the document came from, with the sender address for emails. */
function sourceLabel(doc: ExpenseDoc): string {
  return doc.source === "email" && doc.from_addr ? `email · ${doc.from_addr}` : doc.source;
}

export default function ScannerPage() {
  const [docs, setDocs] = useState<ExpenseDoc[]>([]);
  const [loading, setLoading] = useState(true);
  const [contacts, setContacts] = useState<Contact[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  // The status filter lives in the URL. It defaults to the review queue, so
  // "Todos" is written as an explicit `?status=` and survives a reload.
  const [{ status: statusFilter }, setFilters] = useUrlFilters(
    { status: QUEUE },
    { allowed: FILTER_RULES },
  );
  const [reviewing, setReviewing] = useState<ExpenseDoc | null>(null);
  const [pdf, setPdf] = useState<PdfTarget>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  // Upload progress: null when idle, otherwise which file of how many.
  const [uploading, setUploading] = useState<{ done: number; total: number } | null>(null);

  const refresh = useCallback(() => {
    api<ExpenseDoc[]>("/expenses/documents")
      .then(setDocs)
      .catch(console.error)
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    refresh();
    api<Contact[]>("/contacts?kind=supplier").then(setContacts).catch(console.error);
    api<Category[]>("/catalog/categories?kind=expense").then(setCategories).catch(console.error);
  }, [refresh]);

  // While any document is still extracting, refresh the queue periodically.
  useEffect(() => {
    const active = docs.some((d) => d.status === "received" || d.status === "extracting");
    if (!active) return;
    const timer = setInterval(refresh, 5000);
    return () => clearInterval(timer);
  }, [docs, refresh]);

  async function upload(fileList: FileList | null) {
    // Copy first: the input is cleared right after this call, and that empties
    // the live FileList.
    const files = Array.from(fileList ?? []);
    if (!files.length || uploading) return;
    // One request per file: a batch of phone photos stays far from any body
    // size limit on the way, the counter can advance, and one unreadable file
    // does not throw away the rest.
    let sent = 0;
    setUploading({ done: 0, total: files.length });
    for (const [index, file] of files.entries()) {
      setUploading({ done: index, total: files.length });
      const form = new FormData();
      form.append("files", file);
      try {
        await api("/expenses/documents/upload", { method: "POST", body: form });
        sent += 1;
      } catch (err) {
        const reason =
          err instanceof ApiError
            ? err.status === 415
              ? "solo se admiten PDF o fotos (JPG, PNG, WebP)"
              : err.status === 413
                ? "supera los 20 MB"
                : err.message
            : "error subiendo";
        toast.error(`${file.name}: ${reason}`);
      }
    }
    setUploading(null);
    if (sent > 0) {
      toast.success(`${sent} documento(s) subidos — extracción IA en cola`);
      refresh();
    }
  }

  async function remove(doc: ExpenseDoc) {
    if (
      !window.confirm(
        "¿Eliminar este documento del escáner? Esta acción no se puede deshacer.",
      )
    ) {
      return;
    }
    try {
      await api(`/expenses/documents/${doc.id}`, { method: "DELETE" });
      toast.success("Documento eliminado");
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error eliminando");
    }
  }

  const visible = docs.filter((doc) => {
    if (statusFilter === QUEUE) return QUEUE_STATUSES.includes(doc.status);
    if (statusFilter === "") return true;
    return doc.status === statusFilter;
  });

  // Narrow desktops keep the supplier, the total, the status and the actions;
  // the rest steps aside via `showFrom` into the info tooltip next to the
  // supplier, and the action buttons shrink to icons until 2xl.
  const columns: Column<ExpenseDoc>[] = [
    {
      key: "received_at",
      label: "Recibido",
      showFrom: "xl",
      render: (d) => d.received_at.slice(0, 10),
    },
    {
      key: "source",
      label: "Origen",
      showFrom: "xl",
      render: (d) => (
        <Badge variant="outline">
          <span className="max-w-48 truncate md:max-w-28 2xl:max-w-40" title={sourceLabel(d)}>
            {sourceLabel(d)}
          </span>
        </Badge>
      ),
      tooltip: sourceLabel,
    },
    {
      key: "supplier",
      label: "Proveedor (IA)",
      render: (d) =>
        d.ai_extraction?.supplier_name ? (
          <LongText
            text={d.ai_extraction.supplier_name}
            className="max-w-24 lg:max-w-40 2xl:max-w-48"
          />
        ) : (
          <span className="text-muted-foreground">
            {d.status === "extracting" ? "extrayendo…" : "—"}
          </span>
        ),
    },
    {
      key: "total",
      label: "Total (IA)",
      className: "text-right",
      render: (d) =>
        d.ai_extraction?.total != null
          ? formatMoney(d.ai_extraction.total, d.ai_extraction.currency ?? "EUR")
          : "—",
    },
    {
      key: "confidence",
      label: "Confianza",
      showFrom: "xl",
      render: (d) =>
        d.ai_confidence != null ? `${Math.round(d.ai_confidence * 100)}%` : "—",
    },
    {
      key: "flags",
      label: "Avisos",
      showFrom: "lg",
      render: (d) =>
        d.review_flags && d.review_flags.length > 0 ? (
          <span className="flex max-w-56 flex-wrap gap-1">
            {d.review_flags.map((flag) => (
              <Badge key={flag} variant="destructive" className="text-[10px]">
                {/* Failure flags carry the exception text: keep the chip short. */}
                <span className="max-w-48 truncate md:max-w-24" title={flag}>
                  {flag}
                </span>
              </Badge>
            ))}
          </span>
        ) : (
          "—"
        ),
      // Full flag text: the chips are clipped and hard to read on the tooltip.
      tooltip: (d) =>
        d.review_flags && d.review_flags.length > 0 ? d.review_flags.join(", ") : "—",
    },
    {
      key: "status",
      label: "Estado",
      render: (d) => {
        const mapped = DOC_STATUS[d.status];
        return <StatusBadge status={mapped?.status ?? d.status} label={mapped?.label} />;
      },
    },
    {
      key: "actions",
      label: "Acciones",
      className: "text-right",
      render: (d) => (
        <span className="space-x-1 whitespace-nowrap">
          <Button
            size="sm"
            variant="outline"
            title="Ver PDF"
            onClick={() =>
              setPdf({
                url: `/api/expenses/documents/${d.id}/file`,
                title: d.ai_extraction?.supplier_name ?? "Documento",
              })
            }
          >
            <FileText className={ACTION_ICON} />
            <span className={ACTION_LABEL}>Ver PDF</span>
          </Button>
          {QUEUE_STATUSES.includes(d.status) && (
            <Button
              size="sm"
              title="Revisar"
              onClick={() => setReviewing(d)}
              disabled={d.status !== "pending_review"}
            >
              <ClipboardCheck className={ACTION_ICON} />
              <span className={ACTION_LABEL}>Revisar</span>
            </Button>
          )}
          {d.status !== "approved" && (
            <Button size="sm" variant="destructive" title="Eliminar" onClick={() => remove(d)}>
              <Trash2 className={ACTION_ICON} />
              <span className={ACTION_LABEL}>Eliminar</span>
            </Button>
          )}
        </span>
      ),
    },
  ];

  const pendingCount = docs.filter((d) => QUEUE_STATUSES.includes(d.status)).length;

  return (
    <div>
      <PageHeader
        title="Escáner"
        description={
          pendingCount > 0
            ? `${pendingCount} documento(s) pendientes de revisar`
            : "Sube o fotografía facturas y tiques: la IA extraerá los datos"
        }
        actions={
          <>
            {/* label htmlFor opens the picker natively — no JS required, so it
                keeps working even if hydration is broken by a stale bundle */}
            <input
              id="scanner-upload"
              ref={fileInput}
              type="file"
              // No `capture`: iOS then offers Take Photo, Photo Library and
              // Files; with it the camera would be the only choice.
              accept="application/pdf,image/*"
              multiple
              disabled={uploading !== null}
              className="sr-only"
              onChange={(e) => {
                upload(e.target.files);
                e.target.value = "";
              }}
            />
            <Button asChild>
              <label
                htmlFor="scanner-upload"
                aria-disabled={uploading !== null}
                aria-live="polite"
                className={cn(
                  "cursor-pointer",
                  uploading && "pointer-events-none cursor-progress opacity-50",
                )}
              >
                {uploading ? (
                  <>
                    <Loader2 className="size-4 animate-spin" />
                    {uploading.total > 1
                      ? `Subiendo ${uploading.done + 1} de ${uploading.total}…`
                      : "Subiendo…"}
                  </>
                ) : (
                  <>
                    <Upload className="size-4" />
                    <span className="md:hidden">Hacer foto o subir</span>
                    <span className="max-md:hidden">Subir facturas</span>
                  </>
                )}
              </label>
            </Button>
          </>
        }
      />

      <FilterBar>
        <SelectFilter
          value={statusFilter}
          onChange={(status) => setFilters({ status })}
          options={STATUS_FILTER_OPTIONS}
          placeholder="Estado"
          allLabel="Todos"
          className="w-44"
        />
      </FilterBar>

      <DataTable
        columns={columns}
        rows={visible}
        loading={loading}
        emptyText="Nada pendiente de revisar"
      />

      {reviewing && (
        <ReviewDialog
          doc={reviewing}
          contacts={contacts}
          categories={categories}
          onClose={(changed) => {
            setReviewing(null);
            if (changed) refresh();
          }}
        />
      )}
      <PdfDialog target={pdf} onClose={() => setPdf(null)} />
    </div>
  );
}

function ReviewDialog({
  doc,
  contacts,
  categories,
  onClose,
}: {
  doc: ExpenseDoc;
  contacts: Contact[];
  categories: Category[];
  onClose: (changed: boolean) => void;
}) {
  const extraction = doc.ai_extraction;
  const suggestedCategory = categories.find((c) => c.name === extraction?.suggested_category);
  const matchedContact = contacts.find(
    (c) => c.legal_name.toLowerCase() === (extraction?.supplier_name ?? "").toLowerCase(),
  );
  const [form, setForm] = useState({
    contact_id: matchedContact?.id ?? NEW_SUPPLIER,
    new_supplier_name: extraction?.supplier_name ?? "",
    supplier_invoice_number: extraction?.invoice_number ?? "",
    issue_date: extraction?.issue_date ?? "",
    currency: extraction?.currency ?? "EUR",
    subtotal: String(extraction?.subtotal ?? "0"),
    tax_total: String(extraction?.tax_amount ?? "0"),
    total: String(extraction?.total ?? "0"),
    category_id: suggestedCategory?.id ?? NONE,
    payment_method: NONE,
    notes: extraction?.human_summary ?? "",
  });
  const [tags, setTags] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  // Canonical "12.50" strings, or null where the field does not parse: the API
  // rejects "12,50" with a 422, and a comma is all the Spanish keypad offers.
  const amounts = {
    subtotal: parseAmount(form.subtotal),
    tax_total: parseAmount(form.tax_total),
    total: parseAmount(form.total),
  };

  async function approve() {
    if (amounts.subtotal === null || amounts.tax_total === null || amounts.total === null) {
      toast.error("Revisa Base, Impuesto y Total: deben ser importes válidos");
      return;
    }
    if (
      Number(amounts.total) === 0 &&
      !window.confirm("El total es 0,00. ¿Aprobar el gasto igualmente?")
    ) {
      return;
    }
    setBusy(true);
    try {
      await post(`/expenses/documents/${doc.id}/approve`, {
        contact_id: form.contact_id === NEW_SUPPLIER ? null : form.contact_id,
        new_supplier_name: form.contact_id === NEW_SUPPLIER ? form.new_supplier_name : null,
        new_supplier_tax_id: form.contact_id === NEW_SUPPLIER ? extraction?.supplier_tax_id : null,
        new_supplier_iban: form.contact_id === NEW_SUPPLIER ? extraction?.supplier_iban : null,
        new_supplier_email: form.contact_id === NEW_SUPPLIER ? extraction?.supplier_email : null,
        supplier_invoice_number: form.supplier_invoice_number || null,
        issue_date: form.issue_date || null,
        currency: form.currency,
        subtotal: amounts.subtotal,
        tax_total: amounts.tax_total,
        total: amounts.total,
        category_id: form.category_id === NONE ? null : form.category_id,
        tags,
        payment_method: form.payment_method === NONE ? null : form.payment_method,
        notes: form.notes || null,
      });
      toast.success("Gasto aprobado");
      onClose(true);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
      setBusy(false);
    }
  }

  async function reject() {
    setBusy(true);
    try {
      await post(`/expenses/documents/${doc.id}/reject`);
      toast.info("Documento rechazado");
      onClose(true);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
      setBusy(false);
    }
  }

  async function remove() {
    if (
      !window.confirm(
        "¿Eliminar este documento del escáner? Esta acción no se puede deshacer.",
      )
    ) {
      return;
    }
    setBusy(true);
    try {
      await api(`/expenses/documents/${doc.id}`, { method: "DELETE" });
      toast.success("Documento eliminado");
      onClose(true);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={() => onClose(false)}>
      {/* Near full-screen: the PDF needs real estate to be readable. Below md
          it is the whole screen with one scroll (this element), the header
          pinned on top and the actions pinned at the bottom; the important
          flags hold that geometry against the base dialog's own positioning. */}
      <DialogContent
        showCloseButton={false}
        className="flex h-[92vh] flex-col sm:max-w-[min(1500px,95vw)] max-md:top-0! max-md:h-dvh max-md:max-h-none! max-md:max-w-none! max-md:translate-y-0! max-md:overflow-y-auto max-md:overscroll-contain max-md:rounded-none max-md:py-0"
      >
        <DialogHeader className="max-md:sticky max-md:top-0 max-md:z-10 max-md:-mx-4 max-md:flex-row max-md:items-center max-md:border-b max-md:bg-popover max-md:px-4 max-md:pt-[max(0.5rem,env(safe-area-inset-top))] max-md:pb-2">
          <DialogTitle className="max-md:flex-1">
            Revisar documento
            {extraction?.human_summary && (
              // Repeated in "Nota interna" below, so the phone header skips it.
              <span className="ml-2 text-sm font-normal text-muted-foreground max-md:hidden">
                {extraction.human_summary}
              </span>
            )}
          </DialogTitle>
          <DialogClose asChild>
            <Button
              variant="ghost"
              size="icon-sm"
              className="absolute top-2 right-2 max-md:static max-md:-mr-2 max-md:size-11"
            >
              <XIcon className="max-md:size-5" />
              <span className="sr-only">Cerrar</span>
            </Button>
          </DialogClose>
        </DialogHeader>
        <div className="grid grid-cols-1 gap-5 max-md:flex-none md:min-h-0 md:flex-1 md:grid-cols-[1.4fr_1fr]">
          <PdfViewer
            url={`/api/expenses/documents/${doc.id}/file`}
            title="Documento"
            className="h-[40dvh] flex-none md:h-full md:min-h-0"
          />
          <div className="space-y-3 md:min-h-0 md:overflow-y-auto md:pr-1">
            <div className="space-y-1">
              <Label>Proveedor</Label>
              <Select
                value={form.contact_id}
                onValueChange={(v) => setForm({ ...form, contact_id: v })}
              >
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={NEW_SUPPLIER}>+ Crear nuevo proveedor</SelectItem>
                  {contacts.map((c) => (
                    <SelectItem key={c.id} value={c.id}>
                      {c.legal_name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {form.contact_id === NEW_SUPPLIER && (
                <Input
                  placeholder="Nombre del proveedor"
                  value={form.new_supplier_name}
                  onChange={(e) => setForm({ ...form, new_supplier_name: e.target.value })}
                />
              )}
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Nº factura</Label>
                <Input
                  value={form.supplier_invoice_number}
                  onChange={(e) =>
                    setForm({ ...form, supplier_invoice_number: e.target.value })
                  }
                />
              </div>
              <div className="space-y-1">
                <Label>Fecha</Label>
                <Input
                  type="date"
                  value={form.issue_date}
                  onChange={(e) => setForm({ ...form, issue_date: e.target.value })}
                />
              </div>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <div className="space-y-1">
                <Label>Base</Label>
                <Input
                  inputMode="decimal"
                  aria-invalid={amounts.subtotal === null || undefined}
                  value={form.subtotal}
                  onChange={(e) => setForm({ ...form, subtotal: e.target.value })}
                />
              </div>
              <div className="space-y-1">
                <Label>Impuesto</Label>
                <Input
                  inputMode="decimal"
                  aria-invalid={amounts.tax_total === null || undefined}
                  value={form.tax_total}
                  onChange={(e) => setForm({ ...form, tax_total: e.target.value })}
                />
              </div>
              <div className="space-y-1">
                <Label>Total</Label>
                <Input
                  inputMode="decimal"
                  aria-invalid={amounts.total === null || undefined}
                  value={form.total}
                  onChange={(e) => setForm({ ...form, total: e.target.value })}
                />
              </div>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Cuenta contable</Label>
                <Select
                  value={form.category_id}
                  onValueChange={(v) => setForm({ ...form, category_id: v })}
                >
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={NONE}>Sin categoría</SelectItem>
                    {categories.map((c) => (
                      <SelectItem key={c.id} value={c.id}>
                        {categoryLabel(c)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Método de pago</Label>
                <Select
                  value={form.payment_method}
                  onValueChange={(v) => setForm({ ...form, payment_method: v })}
                >
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={NONE}>Sin especificar</SelectItem>
                    {PAYMENT_METHODS.map((m) => (
                      <SelectItem key={m.value} value={m.value}>
                        {m.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="space-y-1">
              <Label>Etiquetas</Label>
              <TagsInput value={tags} onChange={setTags} />
            </div>
            <div className="space-y-1">
              <Label>Nota interna</Label>
              <Textarea
                rows={2}
                value={form.notes}
                onChange={(e) => setForm({ ...form, notes: e.target.value })}
              />
            </div>
            {/* Pinned to the bottom of the phone screen, clear of the home
                indicator; on desktop it stays the last row of the form. */}
            <div className="flex gap-2 pt-2 max-md:sticky max-md:bottom-0 max-md:-mx-4 max-md:border-t max-md:bg-popover max-md:px-4 max-md:pt-3 max-md:pb-[max(0.75rem,env(safe-area-inset-bottom))]">
              <Button className="flex-1" onClick={approve} disabled={busy}>
                Aprobar
              </Button>
              <Button variant="destructive" onClick={reject} disabled={busy}>
                Rechazar
              </Button>
              <Button variant="ghost" onClick={remove} disabled={busy}>
                Eliminar
              </Button>
            </div>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
