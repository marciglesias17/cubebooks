"use client";

// Preview approved hours as invoice lines, then hand off to the existing
// invoice editor with the resulting draft. The preview is recomputed by the
// server on every change, and the server recomputes it again when invoicing —
// the numbers on screen are never the ones that get billed.

import { useCallback, useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { useSeedOnOpen } from "@/hooks/use-seed-on-open";
import { post, formatMoney, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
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
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Skeleton } from "@/components/ui/skeleton";
import {
  GROUP_BY_LABEL,
  formatDate,
  type BillingGroupBy,
  type BillingPreview,
  type ProjectDetail,
} from "./shared";

export function InvoiceHoursDialog({
  open,
  onOpenChange,
  project,
  onInvoiced,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  project: ProjectDetail;
  onInvoiced: () => void;
}) {
  const router = useRouter();
  const [groupBy, setGroupBy] = useState<BillingGroupBy>("task");
  const [dateTo, setDateTo] = useState("");
  // The preview belongs to the options it was computed for; once they change
  // (or the dialog reopens) it no longer counts, so there is no stale flash.
  const previewKey = `${project.id}|${groupBy}|${dateTo}`;
  const [loaded, setLoaded] = useState<{ key: string; data: BillingPreview } | null>(null);
  const preview = loaded?.key === previewKey ? loaded.data : null;
  useSeedOnOpen(open, [], () => setLoaded(null));
  const [invoicing, setInvoicing] = useState(false);

  const fetchPreview = useCallback(
    (isCurrent: () => boolean) => {
      if (!open) return;
      return post<BillingPreview>(`/projects/${project.id}/billing/preview`, {
        group_by: groupBy,
        date_to: dateTo || null,
      })
        .then((data) => {
          if (isCurrent()) setLoaded({ key: previewKey, data });
        })
        .catch((err) => {
          if (!isCurrent()) return;
          toast.error(err instanceof ApiError ? err.message : "Error calculando la previsualización");
          onOpenChange(false);
        });
    },
    [open, project.id, groupBy, dateTo, previewKey, onOpenChange],
  );
  useLoad(fetchPreview);

  async function invoice() {
    setInvoicing(true);
    try {
      const created = await post<{ id: string }>(`/projects/${project.id}/billing/invoice`, {
        group_by: groupBy,
        date_to: dateTo || null,
      });
      toast.success("Borrador de factura creado");
      onOpenChange(false);
      onInvoiced();
      router.push(`/invoices/${created.id}`);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error creando la factura");
    } finally {
      setInvoicing(false);
    }
  }

  const blocked = (preview?.unbillable.length ?? 0) > 0;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Facturar horas</DialogTitle>
        </DialogHeader>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="group-by">Agrupar líneas</Label>
            <Select value={groupBy} onValueChange={(v) => setGroupBy(v as BillingGroupBy)}>
              <SelectTrigger id="group-by" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(Object.keys(GROUP_BY_LABEL) as BillingGroupBy[]).map((value) => (
                  <SelectItem key={value} value={value}>
                    {GROUP_BY_LABEL[value]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="date-to">Hasta la fecha</Label>
            <Input
              id="date-to"
              type="date"
              value={dateTo}
              onChange={(e) => setDateTo(e.target.value)}
            />
          </div>
        </div>

        {preview === null ? (
          <Skeleton className="h-32 w-full" />
        ) : (
          <div className="space-y-3">
            {blocked && (
              <Alert>
                <AlertDescription>
                  {preview.unbillable.length} imputaciones no tienen tarifa y bloquean la
                  factura. Ponles tarifa en la tarea, en el miembro del equipo o en el
                  proyecto.
                  <ul className="mt-1 list-inside list-disc text-xs">
                    {preview.unbillable.slice(0, 5).map((row) => (
                      <li key={row.entry_id}>
                        {formatDate(row.entry_date)} — {Math.round(row.minutes)} min
                      </li>
                    ))}
                  </ul>
                </AlertDescription>
              </Alert>
            )}

            <div className="overflow-x-auto rounded-md border">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b bg-muted/40">
                    <th className="px-3 py-2 text-left font-medium">Concepto</th>
                    <th className="w-20 px-3 py-2 text-right font-medium">Horas</th>
                    <th className="w-24 px-3 py-2 text-right font-medium">Precio</th>
                    <th className="w-28 px-3 py-2 text-right font-medium">Importe</th>
                  </tr>
                </thead>
                <tbody>
                  {preview.lines.length === 0 && (
                    <tr>
                      <td colSpan={4} className="px-3 py-6 text-center text-muted-foreground">
                        Nada que facturar con estos criterios
                      </td>
                    </tr>
                  )}
                  {preview.lines.map((line, index) => (
                    <tr key={`${line.description}-${index}`} className="border-b last:border-0">
                      <td className="px-3 py-1.5">{line.description}</td>
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {Number(line.qty).toLocaleString("es-AD", {
                          maximumFractionDigits: 2,
                        })}
                      </td>
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {formatMoney(line.unit_price, project.currency)}
                      </td>
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {formatMoney(line.amount, project.currency)}
                      </td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr className="border-t bg-muted/40">
                    <td className="px-3 py-2 font-medium" colSpan={3}>
                      Base imponible
                    </td>
                    <td className="px-3 py-2 text-right font-bold tabular-nums">
                      {formatMoney(preview.subtotal, project.currency)}
                    </td>
                  </tr>
                </tfoot>
              </table>
            </div>

            <p className="text-xs text-muted-foreground">
              Se creará un borrador de factura con {preview.entry_count} imputaciones. El
              impuesto y la numeración se aplican al emitirla, como en cualquier otra factura.
            </p>
          </div>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancelar
          </Button>
          <Button
            onClick={invoice}
            disabled={invoicing || blocked || (preview?.lines.length ?? 0) === 0}
          >
            {invoicing ? "Creando…" : "Crear borrador"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
