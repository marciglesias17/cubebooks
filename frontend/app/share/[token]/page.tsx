"use client";

// Public shared-document page (outside the (app) group, no auth guard).
// Resolves a share token to a clean, invoice-styled read-only view of the
// document (invoice, credit note or quote) with a PDF download; unknown or
// revoked tokens render an error card. Mirrors the backend PDF layout.

import { use, useEffect, useState } from "react";
import { Download, FileX2 } from "lucide-react";
import { api, formatMoney } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Money } from "@/components/app/money";
import { StatusBadge } from "@/components/app/status-badge";
import { QuoteStatusBadge } from "@/app/(app)/quotes/shared";

// ---- Public API shape (backend PublicDocumentOut) ------------------------------

type PublicLine = {
  description: string;
  qty: string;
  unit_price: string;
  tax_rate_snapshot: string;
  line_total: string;
};

type PublicDocument = {
  kind: "invoice" | "credit_note" | "quote";
  full_number: string | null;
  issue_date: string | null;
  due_date: string | null;
  status: string;
  currency: string;
  subtotal: string;
  tax_total: string;
  total: string;
  company: { legal_name: string; tax_id: string; address: string };
  contact_name: string | null;
  lines: PublicLine[];
  payment_method: string | null;
  notes: string | null;
};

// Same wording as the backend PDF template.
const KIND_TITLE: Record<PublicDocument["kind"], string> = {
  invoice: "FACTURA",
  credit_note: "ABONO",
  quote: "PRESUPUESTO",
};

export default function SharePage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = use(params);

  const [doc, setDoc] = useState<PublicDocument | null>(null);
  const [notFound, setNotFound] = useState(false);

  useEffect(() => {
    api<PublicDocument>(`/public/documents/${token}`)
      .then(setDoc)
      .catch(() => setNotFound(true));
  }, [token]);

  if (notFound) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-muted/40 px-4">
        <Card className="w-full max-w-sm">
          <CardHeader>
            <FileX2 className="mb-2 size-8 text-muted-foreground" />
            <CardTitle>Documento no disponible</CardTitle>
            <CardDescription>
              Este enlace no es válido o ha sido revocado. Pide a quien te lo envió que
              genere uno nuevo.
            </CardDescription>
          </CardHeader>
          <CardContent />
        </Card>
      </div>
    );
  }

  if (!doc) {
    return (
      <div className="min-h-screen bg-muted/40 px-4 py-6 sm:py-10">
        <div className="mx-auto max-w-3xl space-y-4">
          <Skeleton className="h-9 w-40" />
          <Skeleton className="h-[28rem] w-full" />
        </div>
      </div>
    );
  }

  const isQuote = doc.kind === "quote";

  return (
    <div className="min-h-screen bg-muted/40 px-4 py-6 sm:py-10">
      <div className="mx-auto max-w-3xl">
        {/* Toolbar */}
        <div className="mb-4 flex items-center justify-between gap-3">
          <div className="text-sm text-muted-foreground">
            Documento compartido{doc.full_number ? ` · ${doc.full_number}` : ""}
          </div>
          <Button asChild>
            <a href={`/api/public/documents/${token}/pdf`} target="_blank" rel="noreferrer">
              <Download className="size-4" />
              Descargar PDF
            </a>
          </Button>
        </div>

        {/* Document sheet */}
        <div className="rounded-lg border bg-card p-6 shadow-sm sm:p-10">
          {/* Header: issuer block + document identity */}
          <div className="flex flex-col justify-between gap-6 sm:flex-row">
            <div className="text-sm leading-relaxed text-muted-foreground">
              <div className="text-base font-semibold text-foreground">
                {doc.company.legal_name}
              </div>
              <div>{doc.company.tax_id}</div>
              <div className="whitespace-pre-line">{doc.company.address}</div>
            </div>
            <div className="shrink-0 sm:text-right">
              <h1 className="text-2xl font-bold tracking-wide">{KIND_TITLE[doc.kind]}</h1>
              <div className="mt-1 flex items-center gap-2 sm:justify-end">
                <span className="font-semibold">{doc.full_number ?? "—"}</span>
                {isQuote ? (
                  <QuoteStatusBadge status={doc.status} />
                ) : (
                  <StatusBadge status={doc.status} />
                )}
              </div>
              <dl className="mt-3 space-y-1 text-sm">
                <div className="flex gap-3 sm:justify-end">
                  <dt className="text-xs uppercase tracking-wider text-muted-foreground">
                    Fecha
                  </dt>
                  <dd>{doc.issue_date ?? "—"}</dd>
                </div>
                <div className="flex gap-3 sm:justify-end">
                  <dt className="text-xs uppercase tracking-wider text-muted-foreground">
                    {isQuote ? "Válido hasta" : "Vencimiento"}
                  </dt>
                  <dd>{doc.due_date ?? "—"}</dd>
                </div>
              </dl>
            </div>
          </div>

          {/* Customer block */}
          <div className="mt-8 w-full rounded-md border-l-2 border-foreground/20 bg-muted/50 p-4 sm:w-1/2">
            <div className="text-xs uppercase tracking-wider text-muted-foreground">
              {isQuote ? "Presupuesto para" : "Facturar a"}
            </div>
            <div className="mt-1 text-sm font-semibold">{doc.contact_name ?? "—"}</div>
          </div>

          {/* Lines */}
          <div className="mt-6 overflow-x-auto">
            <Table className="min-w-[32rem] text-sm">
              <TableHeader>
                <TableRow className="bg-muted/50 hover:bg-muted/50">
                  <TableHead className="h-9 text-xs font-medium text-muted-foreground">
                    Concepto
                  </TableHead>
                  <TableHead className="h-9 w-20 text-right text-xs font-medium text-muted-foreground">
                    Cantidad
                  </TableHead>
                  <TableHead className="h-9 w-28 text-right text-xs font-medium text-muted-foreground">
                    Precio
                  </TableHead>
                  <TableHead className="h-9 w-20 text-right text-xs font-medium text-muted-foreground">
                    Imp. %
                  </TableHead>
                  <TableHead className="h-9 w-28 text-right text-xs font-medium text-muted-foreground">
                    Total
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {doc.lines.map((line, i) => (
                  <TableRow key={i}>
                    <TableCell className="whitespace-pre-line py-2">
                      {line.description}
                    </TableCell>
                    <TableCell className="py-2 text-right tabular-nums">
                      {Number(line.qty)}
                    </TableCell>
                    <TableCell className="py-2 text-right tabular-nums">
                      {formatMoney(line.unit_price, doc.currency)}
                    </TableCell>
                    <TableCell className="py-2 text-right tabular-nums">
                      {Number(line.tax_rate_snapshot)}%
                    </TableCell>
                    <TableCell className="py-2 text-right">
                      <Money value={line.line_total} currency={doc.currency} />
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>

          {/* Totals */}
          <div className="mt-6 flex justify-end">
            <div className="w-full max-w-xs space-y-2 text-sm">
              <div className="flex justify-between text-muted-foreground">
                <span>Base imponible</span>
                <Money
                  value={doc.subtotal}
                  currency={doc.currency}
                  className="text-foreground"
                />
              </div>
              <div className="flex justify-between text-muted-foreground">
                <span>IGI</span>
                <Money
                  value={doc.tax_total}
                  currency={doc.currency}
                  className="text-foreground"
                />
              </div>
              <Separator />
              <div className="flex justify-between text-base font-semibold">
                <span>Total</span>
                <Money value={doc.total} currency={doc.currency} />
              </div>
            </div>
          </div>

          {/* Extra: payment method + notes, like the PDF's footer section */}
          {(doc.payment_method || doc.notes) && (
            <div className="mt-8 space-y-2 border-t pt-4 text-sm">
              {doc.payment_method && (
                <div>
                  <span className="mr-2 text-xs uppercase tracking-wider text-muted-foreground">
                    Método de pago
                  </span>
                  {doc.payment_method}
                </div>
              )}
              {doc.notes && (
                <div>
                  <span className="mr-2 text-xs uppercase tracking-wider text-muted-foreground">
                    Observaciones
                  </span>
                  <span className="whitespace-pre-line">{doc.notes}</span>
                </div>
              )}
            </div>
          )}
        </div>

        <p className="mt-4 text-center text-xs text-muted-foreground">
          Documento emitido con CubeBooks
        </p>
      </div>
    </div>
  );
}
