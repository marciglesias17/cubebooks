"use client";

// Purchase detail: full expense info on its own URL, with the imported
// supplier document (PDF/image) embedded when the purchase came from a
// scanned/emailed/uploaded file.

import { use, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ArrowLeft, ExternalLink } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, patch, ApiError } from "@/lib/api";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { PdfViewer } from "@/components/app/pdf-viewer";
import { StatusBadge } from "@/components/app/status-badge";
import { Skeleton } from "@/components/ui/skeleton";
import { todayIso } from "../shared";

type Purchase = {
  id: string;
  expense_document_id: string | null;
  internal_number: string | null;
  contact_id: string | null;
  contact_name: string | null;
  merchant: string | null;
  supplier_invoice_number: string | null;
  issue_date: string | null;
  due_date: string | null;
  currency: string;
  subtotal: string;
  tax_total: string;
  total: string;
  category_name: string | null;
  project_id: string | null;
  status: string;
  tags: string[] | null;
  payment_method: string | null;
  notes: string | null;
};

const STATUS_LABEL: Record<string, string> = {
  pending: "Pendiente",
  paid: "Pagado",
  overdue: "Vencido",
};

const PAYMENT_LABEL: Record<string, string> = {
  transfer: "Transferencia",
  card: "Tarjeta",
  direct_debit: "Domiciliación",
  cash: "Efectivo",
  other: "Otro",
};

/** Pending purchases past their due date render as Vencido, like the list. */
function effectiveStatus(p: Purchase): string {
  if (p.status === "pending" && p.due_date && p.due_date < todayIso()) {
    return "overdue";
  }
  return p.status;
}

const NO_PROJECT = "__none__";

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 py-2">
      <span className="shrink-0 text-sm text-muted-foreground">{label}</span>
      <span className="min-w-0 text-right text-sm break-words">{children}</span>
    </div>
  );
}

export default function PurchaseDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const [purchase, setPurchase] = useState<Purchase | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [projects, setProjects] = useState<{ id: string; name: string }[]>([]);

  // Projects are business-only; on a personal organization the request 403s and
  // the row simply stays empty rather than erroring on a purchase page.
  useEffect(() => {
    api<{ id: string; name: string }[]>("/projects")
      .then(setProjects)
      .catch(() => setProjects([]));
  }, []);

  async function assignProject(value: string) {
    const projectId = value === NO_PROJECT ? null : value;
    try {
      await patch(`/expenses/${id}`, { project_id: projectId });
      setPurchase((current) => (current ? { ...current, project_id: projectId } : current));
      toast.success(projectId ? "Gasto imputado al proyecto" : "Gasto desvinculado");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error imputando el gasto");
    }
  }

  const fetchPurchase = useCallback(
    (isCurrent: () => boolean) =>
      api<Purchase>(`/expenses/${id}`)
        .then((res) => {
          if (isCurrent()) setPurchase(res);
        })
        .catch((err) => {
          if (isCurrent()) setError(err instanceof ApiError ? err.message : "Error");
        }),
    [id],
  );
  const { loading } = useLoad(fetchPurchase);

  const status = purchase ? effectiveStatus(purchase) : null;
  const docUrl = purchase?.expense_document_id
    ? `/api/expenses/documents/${purchase.expense_document_id}/file`
    : null;

  return (
    <div>
      <PageHeader
        title={
          purchase?.supplier_invoice_number ||
          purchase?.internal_number ||
          "Compra"
        }
        description={purchase?.contact_name ?? undefined}
        actions={
          <Button asChild variant="outline">
            <Link href="/purchases">
              <ArrowLeft className="size-4" />
              Volver
            </Link>
          </Button>
        }
      />

      {error && (
        <div className="rounded-lg border bg-card p-6 text-sm text-muted-foreground">
          {error}
        </div>
      )}

      {loading && (
        <div className="space-y-2">
          <Skeleton className="h-40 w-full" />
        </div>
      )}

      {purchase && (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-[minmax(0,26rem)_minmax(0,1fr)]">
          {/* Details */}
          <div className="min-w-0 space-y-5">
            <div className="rounded-lg border bg-card p-4">
              <div className="divide-y">
                <Row label="Proveedor">
                  {purchase.contact_id && purchase.contact_name ? (
                    <Link
                      href={`/contacts/${purchase.contact_id}`}
                      className="hover:underline"
                    >
                      {purchase.contact_name}
                    </Link>
                  ) : (
                    purchase.contact_name ?? "—"
                  )}
                </Row>
                <Row label="Nº factura">
                  {purchase.supplier_invoice_number ?? "—"}
                </Row>
                <Row label="Nº interno">{purchase.internal_number ?? "—"}</Row>
                <Row label="Fecha emisión">{purchase.issue_date ?? "—"}</Row>
                <Row label="Vencimiento">{purchase.due_date ?? "—"}</Row>
                <Row label="Cuenta">{purchase.category_name ?? "—"}</Row>
                {projects.length > 0 && (
                  <Row label="Proyecto">
                    <Select
                      value={purchase.project_id ?? NO_PROJECT}
                      onValueChange={assignProject}
                    >
                      <SelectTrigger className="h-8 w-52" aria-label="Proyecto">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value={NO_PROJECT}>Sin proyecto</SelectItem>
                        {projects.map((project) => (
                          <SelectItem key={project.id} value={project.id}>
                            {project.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </Row>
                )}
                <Row label="Método de pago">
                  {purchase.payment_method
                    ? PAYMENT_LABEL[purchase.payment_method] ??
                      purchase.payment_method
                    : "—"}
                </Row>
                <Row label="Estado">
                  {status && (
                    <StatusBadge status={status} label={STATUS_LABEL[status]} />
                  )}
                </Row>
                {purchase.tags && purchase.tags.length > 0 && (
                  <Row label="Tags">
                    <span className="flex flex-wrap justify-end gap-1">
                      {purchase.tags.map((tag) => (
                        <Badge key={tag} variant="secondary" className="text-[10px]">
                          {tag}
                        </Badge>
                      ))}
                    </span>
                  </Row>
                )}
                {purchase.notes && <Row label="Descripción">{purchase.notes}</Row>}
              </div>
            </div>

            {/* Totals */}
            <div className="rounded-lg border bg-card p-4">
              <div className="divide-y">
                <Row label="Subtotal">
                  <Money value={purchase.subtotal} currency={purchase.currency} />
                </Row>
                <Row label="Impuestos">
                  <Money value={purchase.tax_total} currency={purchase.currency} />
                </Row>
                <div className="flex items-center justify-between gap-4 py-2 font-medium">
                  <span className="text-sm">Total</span>
                  <Money value={purchase.total} currency={purchase.currency} />
                </div>
              </div>
            </div>
          </div>

          {/* Imported document */}
          <div className="rounded-lg border bg-card p-4">
            <div className="mb-3 flex items-center justify-between">
              <span className="text-sm font-medium">Documento importado</span>
              {docUrl && (
                <Button asChild variant="outline" size="sm">
                  <a href={docUrl} target="_blank" rel="noreferrer">
                    <ExternalLink className="size-4" />
                    Abrir en pestaña
                  </a>
                </Button>
              )}
            </div>
            {docUrl ? (
              // Iframe on desktop; on touch screens it paints every page as
              // an image, since iOS shows only the first page of a framed PDF.
              <PdfViewer
                url={docUrl}
                title="Documento"
                className="h-[75vh] flex-none bg-white max-md:h-[70dvh]"
              />
            ) : (
              <div className="flex h-40 items-center justify-center text-sm text-muted-foreground">
                Esta compra no tiene documento importado.
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
