"use client";

// Full-page create/edit form for a recurring invoice template, shared by
// /invoices/recurring/new and /invoices/recurring/[id]: schedule fields,
// automation switches and a template-lines table with a client-side total
// mirror using the same rounding as the backend.
//
// Note: template lines are plain text concepts on purpose — the backend
// TemplateLineIn schema has no service_id, so there is no catalog picker here.

import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, post, put, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { AmountInput } from "@/components/ui/amount-input";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { Money } from "@/components/app/money";
import { DraftNotice } from "@/components/app/draft-notice";
import { PageHeader } from "@/components/app/page-header";
import { PaymentMethodSelect } from "@/components/app/payment-method-select";
import { TagsInput } from "@/components/app/tags-input";
import { useFormDraft } from "@/hooks/use-form-draft";
import { FREQUENCIES, type Frequency, type TemplateLine } from "./shared";

type Contact = { id: string; legal_name: string; email: string | null };
type Tax = { id: string; name: string; rate: string; is_default: boolean };
type Series = {
  id: string;
  doc_type: string;
  prefix: string;
  format: string;
  is_default: boolean;
};

/** GET /recurring-invoices/{id} response (RecurringOut, without list extras). */
type RecurringTemplate = {
  id: string;
  name: string;
  contact_id: string;
  series_id: string | null;
  frequency: Frequency;
  interval: number;
  next_run_date: string;
  end_date: string | null;
  auto_issue: boolean;
  auto_send: boolean;
  currency: string;
  payment_method: string | null;
  tags: string[] | null;
  notes: string | null;
  template_lines: TemplateLine[] | null;
  active: boolean;
};

type EditorLine = {
  description: string;
  qty: string;
  unit_price: string;
  discount_pct: string;
  tax_id: string | null;
};

const NO_TAX = "__none__";

// ---- Client-side mirror of the backend money rounding -------------------------

/** Round to 2 decimals, half-up away from zero (Decimal ROUND_HALF_UP). */
function round2(value: number): number {
  const sign = value < 0 ? -1 : 1;
  // The epsilon nudge compensates binary float artifacts (1.005 * 100 = 100.4999…).
  return (sign * Math.round((Math.abs(value) + Number.EPSILON) * 100)) / 100;
}

/** Subtotal / tax / total for one line, exactly as the backend computes them. */
function computeLine(line: EditorLine, taxes: Tax[]) {
  const qty = Number(line.qty) || 0;
  const price = Number(line.unit_price) || 0;
  const discount = Number(line.discount_pct) || 0;
  const rate = line.tax_id ? Number(taxes.find((t) => t.id === line.tax_id)?.rate ?? 0) : 0;
  const subtotal = round2(qty * price * (1 - discount / 100));
  const tax = round2((subtotal * rate) / 100);
  return { subtotal, tax, total: round2(subtotal + tax) };
}

function emptyLine(taxId: string | null): EditorLine {
  return { description: "", qty: "1", unit_price: "0", discount_pct: "0", tax_id: taxId };
}

// ---- Editor --------------------------------------------------------------------

export function RecurringEditor({ recurringId }: { recurringId?: string }) {
  const router = useRouter();
  const isNew = !recurringId;

  const [template, setTemplate] = useState<RecurringTemplate | null>(null);
  const [contacts, setContacts] = useState<Contact[]>([]);
  const [taxes, setTaxes] = useState<Tax[]>([]);
  const [series, setSeries] = useState<Series[]>([]);
  const [saving, setSaving] = useState(false);

  const [name, setName] = useState("");
  const [contactId, setContactId] = useState("");
  const [seriesId, setSeriesId] = useState("");
  const [frequency, setFrequency] = useState<Frequency>("monthly");
  const [intervalValue, setIntervalValue] = useState("1");
  const [nextRunDate, setNextRunDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [autoIssue, setAutoIssue] = useState(false);
  const [autoSend, setAutoSend] = useState(false);
  const [paymentMethod, setPaymentMethod] = useState("");
  const [tags, setTags] = useState<string[]>([]);
  const [notes, setNotes] = useState("");
  const [lines, setLines] = useState<EditorLine[]>([]);

  // New template only: both catalogs answered, so the default series and the
  // first line are in place (the starting point useFormDraft compares to).
  const [seriesSeeded, setSeriesSeeded] = useState(false);
  const [linesSeeded, setLinesSeeded] = useState(false);

  const currency = template?.currency ?? "EUR";

  // Catalogs; the default tax also seeds the first line on a fresh template,
  // and the default series preselects the numbering for a new one.
  useEffect(() => {
    api<Contact[]>("/contacts?kind=customer").then(setContacts).catch(console.error);
    api<Series[]>("/catalog/series")
      .then((rows) => {
        const invoiceSeries = rows.filter((s) => s.doc_type === "invoice");
        setSeries(invoiceSeries);
        if (isNew) {
          const preferred =
            invoiceSeries.find((s) => s.is_default) ?? invoiceSeries[0];
          if (preferred) setSeriesId((prev) => prev || preferred.id);
        }
        setSeriesSeeded(true);
      })
      .catch(console.error);
    api<Tax[]>("/catalog/taxes")
      .then((rows) => {
        setTaxes(rows);
        if (isNew) {
          setLines((prev) =>
            prev.length === 0 ? [emptyLine(rows.find((t) => t.is_default)?.id ?? null)] : prev,
          );
        }
        setLinesSeeded(true);
      })
      .catch(console.error);
  }, [isNew]);

  const fetchTemplate = useCallback(async (isCurrent: () => boolean) => {
    if (!recurringId) return;
    try {
      const data = await api<RecurringTemplate>(`/recurring-invoices/${recurringId}`);
      // Answer of a load that a newer one superseded (the effect runs twice in
      // StrictMode): applying it late would wipe a draft restored in between.
      if (!isCurrent()) return;
      setTemplate(data);
      setName(data.name);
      setContactId(data.contact_id);
      setSeriesId(data.series_id ?? "");
      setFrequency(data.frequency);
      setIntervalValue(String(data.interval));
      setNextRunDate(data.next_run_date);
      setEndDate(data.end_date ?? "");
      setAutoIssue(data.auto_issue);
      setAutoSend(data.auto_send);
      setPaymentMethod(data.payment_method ?? "");
      setTags(data.tags ?? []);
      setNotes(data.notes ?? "");
      setLines(
        (data.template_lines ?? []).map((line) => ({
          description: line.description,
          qty: String(line.qty),
          unit_price: String(line.unit_price),
          discount_pct: String(line.discount_pct),
          tax_id: line.tax_id,
        })),
      );
    } catch (err) {
      if (isCurrent()) {
        toast.error(err instanceof ApiError ? err.message : "Error cargando la recurrente");
      }
    }
  }, [recurringId]);

  const { loading: fetching } = useLoad(fetchTemplate);
  // Nothing is fetched while creating a new document.
  const loading = fetching && Boolean(recurringId);

  const totals = useMemo(() => {
    const perLine = lines.map((line) => computeLine(line, taxes));
    const subtotal = round2(perLine.reduce((acc, l) => acc + l.subtotal, 0));
    const tax = round2(perLine.reduce((acc, l) => acc + l.tax, 0));
    return { perLine, subtotal, tax, total: round2(subtotal + tax) };
  }, [lines, taxes]);

  const selectedContact = contacts.find((c) => c.id === contactId);
  const missingEmail = autoSend && selectedContact !== undefined && !selectedContact.email;

  // Local draft: what is typed survives a tab tap, the back gesture or iOS
  // dropping the app in the background.
  const draft = useFormDraft({
    type: "recurring",
    id: recurringId,
    state: {
      name,
      contactId,
      seriesId,
      frequency,
      intervalValue,
      nextRunDate,
      endDate,
      autoIssue,
      autoSend,
      paymentMethod,
      tags,
      notes,
      lines,
    },
    ready: isNew ? seriesSeeded && linesSeeded : !loading && template !== null,
    restore: (saved) => {
      setName(saved.name);
      setContactId(saved.contactId);
      setSeriesId(saved.seriesId);
      setFrequency(saved.frequency);
      setIntervalValue(saved.intervalValue);
      setNextRunDate(saved.nextRunDate);
      setEndDate(saved.endDate);
      setAutoIssue(saved.autoIssue);
      setAutoSend(saved.autoSend);
      setPaymentMethod(saved.paymentMethod);
      setTags(saved.tags);
      setNotes(saved.notes);
      setLines(saved.lines);
    },
  });

  function patchLine(index: number, patch: Partial<EditorLine>) {
    setLines((prev) => prev.map((line, i) => (i === index ? { ...line, ...patch } : line)));
  }

  async function save() {
    const templateLines = lines
      .filter((line) => line.description.trim())
      .map((line) => ({
        description: line.description.trim(),
        qty: line.qty || "0",
        unit_price: line.unit_price || "0",
        discount_pct: line.discount_pct || "0",
        tax_id: line.tax_id,
      }));
    if (templateLines.length === 0) {
      toast.error("Añade al menos una línea con concepto");
      return;
    }
    const payload = {
      name: name.trim(),
      contact_id: contactId,
      // null lets the backend resolve the organization's default series
      series_id: seriesId || null,
      frequency,
      interval: Math.max(1, Math.trunc(Number(intervalValue) || 1)),
      next_run_date: nextRunDate,
      end_date: endDate || null,
      auto_issue: autoIssue,
      auto_send: autoSend,
      currency,
      payment_method: paymentMethod || null,
      tags: tags.length > 0 ? tags : null,
      notes: notes.trim() || null,
      template_lines: templateLines,
    };
    setSaving(true);
    try {
      if (recurringId) await put(`/recurring-invoices/${recurringId}`, payload);
      else await post("/recurring-invoices", payload);
      toast.success(recurringId ? "Recurrente actualizada" : "Recurrente creada");
      draft.clear();
      router.push("/invoices/recurring");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error guardando la recurrente");
      setSaving(false);
    }
  }

  // ---- Render ----

  if (recurringId && loading && template === null) {
    return (
      <div className="mx-auto max-w-5xl space-y-4">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-40 w-full" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  if (recurringId && !loading && template === null) {
    return (
      <div className="mx-auto max-w-5xl">
        <PageHeader backHref="/invoices/recurring" title="Recurrente no encontrada" />
      </div>
    );
  }

  const title = isNew ? "Nueva recurrente" : template?.name ?? "Editar recurrente";

  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader
        backHref="/invoices/recurring"
        title={title}
        actions={
          <>
            <Button
              variant="outline"
              onClick={() => {
                // Cancelling is a decision to drop the changes, draft included.
                draft.clear();
                router.push("/invoices/recurring");
              }}
            >
              Cancelar
            </Button>
            <Button
              onClick={save}
              disabled={saving || !name.trim() || !contactId || !nextRunDate}
            >
              {isNew ? "Crear recurrente" : "Guardar cambios"}
            </Button>
          </>
        }
      />

      <DraftNotice draft={draft} />

      <div className="space-y-4">
        {/* Template identity + schedule */}
        <div className="space-y-4 rounded-lg border bg-card p-4">
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="space-y-1">
              <Label htmlFor="rec-name">Nombre *</Label>
              <Input
                id="rec-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Ej. Mantenimiento mensual"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="rec-contact">Cliente *</Label>
              <Select value={contactId} onValueChange={setContactId}>
                <SelectTrigger id="rec-contact" className="w-full">
                  <SelectValue placeholder="Selecciona cliente" />
                </SelectTrigger>
                <SelectContent>
                  {contacts.map((c) => (
                    <SelectItem key={c.id} value={c.id}>
                      {c.legal_name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="rec-series">Serie de numeración</Label>
              <Select value={seriesId} onValueChange={setSeriesId}>
                <SelectTrigger id="rec-series" className="w-full">
                  <SelectValue placeholder="Serie por defecto" />
                </SelectTrigger>
                <SelectContent>
                  {series.map((s) => (
                    <SelectItem key={s.id} value={s.id}>
                      {`${s.prefix}${s.format}`}
                      {s.is_default ? " · por defecto" : ""}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">
                Numera las facturas emitidas por esta recurrente.
              </p>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-4">
            <div className="space-y-1">
              <Label htmlFor="rec-frequency">Frecuencia</Label>
              <Select value={frequency} onValueChange={(v) => setFrequency(v as Frequency)}>
                <SelectTrigger id="rec-frequency" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(Object.keys(FREQUENCIES) as Frequency[]).map((key) => (
                    <SelectItem key={key} value={key}>
                      {FREQUENCIES[key].label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="rec-interval">Intervalo</Label>
              <Input
                id="rec-interval"
                type="number"
                inputMode="numeric"
                min={1}
                step={1}
                value={intervalValue}
                onChange={(e) => setIntervalValue(e.target.value)}
              />
              <p className="text-xs text-muted-foreground">
                Cada {Number(intervalValue) > 1 ? intervalValue : 1}{" "}
                {FREQUENCIES[frequency].unit}
              </p>
            </div>
            <div className="space-y-1">
              <Label htmlFor="rec-next-run">Próxima emisión *</Label>
              <Input
                id="rec-next-run"
                type="date"
                value={nextRunDate}
                onChange={(e) => setNextRunDate(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="rec-end-date">Fecha fin</Label>
              <Input
                id="rec-end-date"
                type="date"
                value={endDate}
                onChange={(e) => setEndDate(e.target.value)}
              />
              <p className="text-xs text-muted-foreground">Vacío = sin fin</p>
            </div>
          </div>

          <div className="grid gap-3 rounded-lg border bg-muted/30 p-3 sm:grid-cols-2">
            <div className="flex items-start justify-between gap-3">
              <div>
                <Label htmlFor="rec-auto-issue">Emitir automáticamente</Label>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  Si está apagado, la factura se crea como borrador.
                </p>
              </div>
              <Switch id="rec-auto-issue" checked={autoIssue} onCheckedChange={setAutoIssue} />
            </div>
            <div className="flex items-start justify-between gap-3">
              <div>
                <Label htmlFor="rec-auto-send">Enviar automáticamente</Label>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  El envío requiere que el cliente tenga email.
                </p>
                {missingEmail && (
                  <p className="mt-0.5 text-xs font-medium text-amber-600">
                    El cliente seleccionado no tiene email: el envío fallará.
                  </p>
                )}
              </div>
              <Switch id="rec-auto-send" checked={autoSend} onCheckedChange={setAutoSend} />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <Label htmlFor="rec-payment-method">Método de pago</Label>
              <PaymentMethodSelect
                id="rec-payment-method"
                value={paymentMethod}
                onChange={setPaymentMethod}
                placeholder="Selecciona método"
              />
            </div>
            <div className="space-y-1">
              <Label>Etiquetas</Label>
              <TagsInput value={tags} onChange={setTags} />
            </div>
          </div>
        </div>

        {/* Template lines */}
        <div className="overflow-hidden rounded-lg border bg-card">
          {/* Desktop: editable line-item table (unchanged at md+) */}
          <Table className="hidden text-sm md:table">
            <TableHeader>
              <TableRow className="bg-muted/50 hover:bg-muted/50">
                <TableHead className="h-9 text-xs font-medium text-muted-foreground">
                  Concepto
                </TableHead>
                <TableHead className="h-9 w-20 text-right text-xs font-medium text-muted-foreground">
                  Cantidad
                </TableHead>
                <TableHead className="h-9 w-24 text-right text-xs font-medium text-muted-foreground">
                  Precio
                </TableHead>
                <TableHead className="h-9 w-20 text-right text-xs font-medium text-muted-foreground">
                  Dto. %
                </TableHead>
                <TableHead className="h-9 w-36 text-xs font-medium text-muted-foreground">
                  Impuesto
                </TableHead>
                <TableHead className="h-9 w-28 text-right text-xs font-medium text-muted-foreground">
                  Total
                </TableHead>
                <TableHead className="h-9 w-10" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {lines.map((line, i) => (
                <TableRow key={i} className="hover:bg-transparent">
                  <TableCell className="py-1.5">
                    <Input
                      aria-label="Concepto"
                      placeholder="Descripción del concepto"
                      value={line.description}
                      onChange={(e) => patchLine(i, { description: e.target.value })}
                      className="h-8"
                    />
                  </TableCell>
                  <TableCell className="py-1.5">
                    <AmountInput
                      aria-label="Cantidad"
                      allowNegative
                      value={line.qty}
                      onValueChange={(v) => patchLine(i, { qty: v })}
                      className="h-8 text-right"
                    />
                  </TableCell>
                  <TableCell className="py-1.5">
                    <AmountInput
                      aria-label="Precio"
                      allowNegative
                      value={line.unit_price}
                      onValueChange={(v) => patchLine(i, { unit_price: v })}
                      className="h-8 text-right"
                    />
                  </TableCell>
                  <TableCell className="py-1.5">
                    <AmountInput
                      aria-label="Descuento %"
                      value={line.discount_pct}
                      onValueChange={(v) => patchLine(i, { discount_pct: v })}
                      className="h-8 text-right"
                    />
                  </TableCell>
                  <TableCell className="py-1.5">
                    <Select
                      value={line.tax_id ?? NO_TAX}
                      onValueChange={(v) => patchLine(i, { tax_id: v === NO_TAX ? null : v })}
                    >
                      <SelectTrigger aria-label="Impuesto" className="h-8 w-full">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value={NO_TAX}>Sin impuesto</SelectItem>
                        {taxes.map((tax) => (
                          <SelectItem key={tax.id} value={tax.id}>
                            {tax.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </TableCell>
                  <TableCell className="py-1.5 text-right">
                    <Money value={totals.perLine[i]?.total ?? 0} currency={currency} />
                  </TableCell>
                  <TableCell className="py-1.5">
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label="Eliminar línea"
                      className="text-muted-foreground hover:text-destructive"
                      onClick={() => setLines((prev) => prev.filter((_, idx) => idx !== i))}
                    >
                      <Trash2 className="size-4" />
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          {/* Mobile: one stacked card per line, same state/handlers as the table */}
          <div className="space-y-3 p-3 md:hidden">
            {lines.map((line, i) => (
              <div key={i} className="space-y-2 rounded-lg border bg-background p-3">
                <div className="flex items-start justify-between gap-2">
                  <Label className="pt-2 text-xs text-muted-foreground">Concepto</Label>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label="Eliminar línea"
                    className="shrink-0 text-muted-foreground hover:text-destructive"
                    onClick={() => setLines((prev) => prev.filter((_, idx) => idx !== i))}
                  >
                    <Trash2 className="size-4" />
                  </Button>
                </div>
                <Input
                  aria-label="Concepto"
                  placeholder="Descripción del concepto"
                  value={line.description}
                  onChange={(e) => patchLine(i, { description: e.target.value })}
                  className="h-8 w-full min-w-0"
                />
                <div className="flex items-center justify-between gap-2">
                  <Label className="text-xs text-muted-foreground">Cantidad</Label>
                  <AmountInput
                    aria-label="Cantidad"
                    allowNegative
                    value={line.qty}
                    onValueChange={(v) => patchLine(i, { qty: v })}
                    className="h-8 w-32 min-w-0 text-right"
                  />
                </div>
                <div className="flex items-center justify-between gap-2">
                  <Label className="text-xs text-muted-foreground">Precio</Label>
                  <AmountInput
                    aria-label="Precio"
                    allowNegative
                    value={line.unit_price}
                    onValueChange={(v) => patchLine(i, { unit_price: v })}
                    className="h-8 w-32 min-w-0 text-right"
                  />
                </div>
                <div className="flex items-center justify-between gap-2">
                  <Label className="text-xs text-muted-foreground">Dto. %</Label>
                  <AmountInput
                    aria-label="Descuento %"
                    value={line.discount_pct}
                    onValueChange={(v) => patchLine(i, { discount_pct: v })}
                    className="h-8 w-32 min-w-0 text-right"
                  />
                </div>
                <div className="flex items-center justify-between gap-2">
                  <Label className="shrink-0 text-xs text-muted-foreground">Impuesto</Label>
                  <Select
                    value={line.tax_id ?? NO_TAX}
                    onValueChange={(v) => patchLine(i, { tax_id: v === NO_TAX ? null : v })}
                  >
                    <SelectTrigger aria-label="Impuesto" className="h-8 w-40 min-w-0">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={NO_TAX}>Sin impuesto</SelectItem>
                      {taxes.map((tax) => (
                        <SelectItem key={tax.id} value={tax.id}>
                          {tax.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="flex items-center justify-between gap-2 border-t pt-2">
                  <Label className="text-xs text-muted-foreground">Total</Label>
                  <Money value={totals.perLine[i]?.total ?? 0} currency={currency} />
                </div>
              </div>
            ))}
          </div>
          {/* Add-line action + client-side totals mirror */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t bg-muted/50 px-3 py-2">
            <Button
              variant="ghost"
              size="sm"
              onClick={() =>
                setLines((prev) => [
                  ...prev,
                  emptyLine(taxes.find((t) => t.is_default)?.id ?? null),
                ])
              }
            >
              <Plus className="size-4" />
              Añadir línea
            </Button>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
              <span className="text-muted-foreground">
                Subtotal{" "}
                <Money value={totals.subtotal} currency={currency} className="text-foreground" />
              </span>
              <span className="text-muted-foreground">
                IGI <Money value={totals.tax} currency={currency} className="text-foreground" />
              </span>
              <span className="font-semibold">
                Total <Money value={totals.total} currency={currency} />
              </span>
            </div>
          </div>
        </div>

        <div className="space-y-1 rounded-lg border bg-card p-4">
          <Label htmlFor="rec-notes">Nota interna</Label>
          <Textarea
            id="rec-notes"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            placeholder="Visible solo internamente"
            rows={3}
          />
        </div>
      </div>
    </div>
  );
}
