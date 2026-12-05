"use client";

// Contact detail: full-page replacement for the old list drawer. Left column
// shows every stored contact field; the main area shows the billing summary
// (GET /contacts/{id}/summary) as stat cards plus the latest invoices and
// purchases for the contact.

import { use, useCallback, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { ArrowLeft, ArrowRight, FilePlus, Pencil } from "lucide-react";
import { api, formatMoney, qs, type Paged } from "@/lib/api";
import { findByCode, findByDial } from "@/lib/countries";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { DataTable, type Column } from "@/components/app/data-table";
import { EmptyState } from "@/components/app/empty-state";
import { Flag } from "@/components/app/flag";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { StatCard } from "@/components/app/stat-card";
import { StatusBadge } from "@/components/app/status-badge";
import {
  ContactDialog,
  KIND_LABEL,
  categoryLabel,
  type Contact,
} from "../contact-dialog";

// --- Types -------------------------------------------------------------------

type SummaryBlock = {
  total: string | number;
  count: number;
  average: string | number;
  pending: string | number;
};

type ContactSummary = {
  sales: SummaryBlock;
  purchases: SummaryBlock;
};

type InvoiceRow = {
  id: string;
  full_number: string | null;
  issue_date: string | null;
  currency: string;
  total: string;
  status: string;
  effective_status: string;
};

type ExpenseRow = {
  id: string;
  internal_number: string | null;
  supplier_invoice_number: string | null;
  issue_date: string | null;
  due_date: string | null;
  currency: string;
  total: string;
  status: string;
};

type Category = { id: string; name: string; account_code?: string | null };

const LIST_LIMIT = 10;

/** Width cap of a document number in the lists: tightest at lg, beside the contact card. */
const NUMBER_WIDTH = "max-w-56 lg:max-w-36 xl:max-w-72";

const EXPENSE_STATUS_LABEL: Record<string, string> = {
  pending: "Pendiente",
  paid: "Pagado",
  overdue: "Vencido",
};

// --- Helpers -------------------------------------------------------------------

/** Render ISO date (YYYY-MM-DD) as DD/MM/YYYY without timezone surprises. */
function formatDate(iso: string | null): string {
  if (!iso) return "—";
  const [year, month, day] = iso.split("-");
  return `${day}/${month}/${year}`;
}

/** Format a date as YYYY-MM-DD in local time. */
function todayIso(): string {
  const d = new Date();
  const month = `${d.getMonth() + 1}`.padStart(2, "0");
  const day = `${d.getDate()}`.padStart(2, "0");
  return `${d.getFullYear()}-${month}-${day}`;
}

/** Derive the display status: pending past its due date renders as Vencido. */
function expenseStatus(row: ExpenseRow): string {
  if (row.status === "pending" && row.due_date && row.due_date < todayIso()) {
    return "overdue";
  }
  return row.status;
}

/** Up to two uppercase initials for the header avatar. */
function initials(name: string): string {
  const letters = name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word[0]!.toUpperCase())
    .join("");
  return letters || "?";
}

// --- Small presentational pieces -------------------------------------------------

/** Label/value line inside the contact data card. */
function InfoRow({ label, children }: { label: string; children?: ReactNode }) {
  return (
    <div className="flex gap-3 text-sm">
      <dt className="w-28 shrink-0 text-muted-foreground">{label}</dt>
      <dd className="min-w-0 flex-1 break-words">
        {children ?? <span className="text-muted-foreground/60">—</span>}
      </dd>
    </div>
  );
}

/** Phone value with the flag of the country detected from its dial prefix. */
function PhoneLine({ phone }: { phone: string }) {
  const country = findByDial(phone);
  return (
    <span className="flex items-center gap-1.5">
      {country && <Flag code={country.code} />}
      {phone}
    </span>
  );
}

function SectionTitle({ children }: { children: ReactNode }) {
  return (
    <h2 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">
      {children}
    </h2>
  );
}

/** Section header row: title on the left, "Ver todas" link on the right. */
function ListHeader({ title, href }: { title: string; href: string }) {
  return (
    <div className="mb-2 flex items-center justify-between">
      <SectionTitle>{title}</SectionTitle>
      <Button asChild variant="ghost" size="sm" className="text-muted-foreground">
        <Link href={href}>
          Ver todas
          <ArrowRight className="size-4" />
        </Link>
      </Button>
    </div>
  );
}

function StatsRow({ children }: { children: ReactNode }) {
  return <div className="grid grid-cols-2 gap-3 xl:grid-cols-4 [&>*]:min-w-0">{children}</div>;
}

function StatsSkeleton() {
  return (
    <StatsRow>
      {Array.from({ length: 4 }).map((_, i) => (
        <Skeleton key={i} className="h-[86px] rounded-xl" />
      ))}
    </StatsRow>
  );
}

// --- Page ----------------------------------------------------------------------

export default function ContactDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const [contact, setContact] = useState<Contact | null>(null);
  const [missing, setMissing] = useState(false);
  const [summary, setSummary] = useState<ContactSummary | null>(null);
  const [invoices, setInvoices] = useState<Paged<InvoiceRow> | null>(null);
  const [expenses, setExpenses] = useState<Paged<ExpenseRow> | null>(null);
  const [categories, setCategories] = useState<Category[]>([]);
  const [editOpen, setEditOpen] = useState(false);

  const loadContact = useCallback(() => {
    api<Contact>(`/contacts/${id}`)
      .then(setContact)
      .catch(() => setMissing(true));
  }, [id]);

  useEffect(loadContact, [loadContact]);

  useEffect(() => {
    api<ContactSummary>(`/contacts/${id}/summary`).then(setSummary).catch(console.error);
    api<Paged<InvoiceRow>>(`/invoices${qs({ contact_id: id, limit: LIST_LIMIT })}`)
      .then(setInvoices)
      .catch(console.error);
    api<Paged<ExpenseRow>>(`/expenses${qs({ contact_id: id, limit: LIST_LIMIT })}`)
      .then(setExpenses)
      .catch(console.error);
  }, [id]);

  // Resolve the default accounting account name (shown as "Cuenta contable").
  useEffect(() => {
    if (!contact?.default_category_id) return;
    api<Category[]>("/catalog/categories").then(setCategories).catch(console.error);
  }, [contact?.default_category_id]);

  if (missing) {
    return (
      <EmptyState
        title="Contacto no encontrado"
        description="El contacto no existe o fue eliminado."
        action={
          <Button asChild variant="outline">
            <Link href="/contacts">Volver a contactos</Link>
          </Button>
        }
      />
    );
  }

  if (!contact) {
    return (
      <div>
        <div className="mb-4 flex items-center gap-3">
          <Skeleton className="size-10 rounded-full" />
          <Skeleton className="h-6 w-56" />
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[20rem_minmax(0,1fr)]">
          <Skeleton className="h-96 rounded-xl" />
          <StatsSkeleton />
        </div>
      </div>
    );
  }

  const isCustomer = contact.kind === "customer" || contact.kind === "both";
  const isSupplier = contact.kind === "supplier" || contact.kind === "both";

  const category =
    categories.find((c) => c.id === contact.default_category_id) ?? null;

  // Address as stacked lines: street / postal code + city / province, country.
  // The country line shows the Spanish name (fallback: the stored code) with
  // its flag prepended.
  const addressLines = [
    contact.address,
    [contact.postal_code, contact.city].filter(Boolean).join(" "),
  ].filter(Boolean) as string[];
  const countryName = contact.country
    ? (findByCode(contact.country)?.name ?? contact.country)
    : "";
  const countryLine = [contact.province, countryName].filter(Boolean).join(", ");

  const websiteHref = contact.website
    ? /^https?:\/\//.test(contact.website)
      ? contact.website
      : `https://${contact.website}`
    : null;

  // Sections are shown by contact kind, but never hidden when there is real
  // activity (e.g. a customer with recorded purchases).
  const showSales = isCustomer || (summary !== null && summary.sales.count > 0);
  const showPurchases = isSupplier || (summary !== null && summary.purchases.count > 0);

  const paid = (block: SummaryBlock) => Number(block.total) - Number(block.pending);

  // Both lists share the main column with the contact card from lg, which
  // leaves them narrower at lg than at md: the date waits for xl (it shows in
  // the number's info tooltip until then) and long document numbers, such as
  // Stripe invoice IDs, are clipped to one line.
  const invoiceColumns: Column<InvoiceRow>[] = [
    {
      key: "issue_date",
      label: "Fecha",
      className: "w-28 whitespace-nowrap",
      showFrom: "xl",
      render: (row) => formatDate(row.issue_date),
    },
    {
      key: "full_number",
      label: "Número",
      className: "font-medium",
      render: (row) =>
        row.full_number ? (
          <LongText text={row.full_number} className={NUMBER_WIDTH} />
        ) : (
          <span className="font-normal text-muted-foreground">Borrador</span>
        ),
    },
    {
      key: "total",
      label: "Total",
      className: "w-28 text-right",
      render: (row) => <Money value={row.total} currency={row.currency} />,
    },
    {
      key: "status",
      label: "Estado",
      className: "w-28",
      render: (row) => <StatusBadge status={row.effective_status} />,
    },
  ];

  const expenseColumns: Column<ExpenseRow>[] = [
    {
      key: "issue_date",
      label: "Fecha",
      className: "w-28 whitespace-nowrap",
      showFrom: "xl",
      render: (row) => formatDate(row.issue_date),
    },
    {
      key: "number",
      label: "Número",
      className: "font-medium",
      render: (row) => {
        const number = row.supplier_invoice_number ?? row.internal_number;
        return number ? <LongText text={number} className={NUMBER_WIDTH} /> : "—";
      },
    },
    {
      key: "total",
      label: "Total",
      className: "w-28 text-right",
      render: (row) => <Money value={row.total} currency={row.currency} />,
    },
    {
      key: "status",
      label: "Estado",
      className: "w-28",
      render: (row) => {
        const status = expenseStatus(row);
        return <StatusBadge status={status} label={EXPENSE_STATUS_LABEL[status]} />;
      },
    },
  ];

  return (
    <div>
      {/* Header: back link + avatar + name + kind badge + actions */}
      <div className="mb-4 flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-start gap-2">
          <Link
            href="/contacts"
            aria-label="Volver"
            className="mt-2 rounded-md p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <ArrowLeft className="size-4" />
          </Link>
          <div className="flex size-10 shrink-0 items-center justify-center rounded-full bg-primary/10 text-sm font-semibold text-primary">
            {initials(contact.legal_name)}
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-xl font-bold tracking-tight">{contact.legal_name}</h1>
              <Badge variant="outline">{KIND_LABEL[contact.kind]}</Badge>
              {contact.archived_at && <Badge variant="secondary">Archivado</Badge>}
            </div>
            {contact.trade_name && (
              <p className="mt-0.5 text-sm text-muted-foreground">{contact.trade_name}</p>
            )}
          </div>
        </div>
        <div className="flex w-full shrink-0 flex-wrap items-center gap-2 sm:w-auto">
          <Button variant="outline" onClick={() => setEditOpen(true)}>
            <Pencil className="size-4" />
            Editar
          </Button>
          {isCustomer && (
            <Button asChild>
              <Link href={`/invoices/new?contact=${contact.id}`}>
                <FilePlus className="size-4" />
                Nueva factura
              </Link>
            </Button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[20rem_minmax(0,1fr)]">
        {/* Left column: every stored contact field */}
        <Card>
          <CardHeader>
            <CardTitle>Datos del contacto</CardTitle>
          </CardHeader>
          <CardContent>
            <dl className="space-y-2.5">
              <InfoRow label="NRT / NIF">{contact.tax_id ?? undefined}</InfoRow>
              {contact.vat_number && (
                <InfoRow label="VAT">{contact.vat_number}</InfoRow>
              )}
              <InfoRow label="Email">
                {contact.email ? (
                  <a href={`mailto:${contact.email}`} className="hover:underline">
                    {contact.email}
                  </a>
                ) : undefined}
              </InfoRow>
              <InfoRow label="Teléfono">
                {contact.phone ? <PhoneLine phone={contact.phone} /> : undefined}
              </InfoRow>
              <InfoRow label="Móvil">
                {contact.mobile ? <PhoneLine phone={contact.mobile} /> : undefined}
              </InfoRow>
              <InfoRow label="Dirección">
                {addressLines.length > 0 || countryLine ? (
                  <span className="block">
                    {addressLines.map((line) => (
                      <span key={line} className="block">
                        {line}
                      </span>
                    ))}
                    {countryLine && (
                      <span className="flex items-center gap-1.5">
                        <Flag code={contact.country} />
                        {countryLine}
                      </span>
                    )}
                  </span>
                ) : undefined}
              </InfoRow>
              <InfoRow label="Web">
                {websiteHref ? (
                  <a
                    href={websiteHref}
                    target="_blank"
                    rel="noreferrer"
                    className="text-primary hover:underline"
                  >
                    {contact.website}
                  </a>
                ) : undefined}
              </InfoRow>
              <InfoRow label="IBAN">
                {contact.iban ? (
                  <span className="tabular-nums">{contact.iban}</span>
                ) : undefined}
              </InfoRow>
              <InfoRow label="Método de pago">{contact.payment_method ?? undefined}</InfoRow>
              <InfoRow label="Plazo de pago">{`${contact.payment_terms_days} días`}</InfoRow>
              <InfoRow label="Tags">
                {contact.tags && contact.tags.length > 0 ? (
                  <span className="flex flex-wrap gap-1">
                    {contact.tags.map((tag) => (
                      <Badge key={tag} variant="secondary" className="text-[10px]">
                        {tag}
                      </Badge>
                    ))}
                  </span>
                ) : undefined}
              </InfoRow>
              {category && (
                <InfoRow label="Cuenta contable">{categoryLabel(category)}</InfoRow>
              )}
            </dl>
          </CardContent>
        </Card>

        {/* Main area: billing summary + latest documents */}
        <div className="space-y-6">
          {showSales && (
            <section className="space-y-2">
              <SectionTitle>Ventas</SectionTitle>
              {summary ? (
                <StatsRow>
                  <StatCard
                    title="Total facturado"
                    value={<Money value={summary.sales.total} currency={contact.currency} />}
                    hint={`Promedio: ${formatMoney(summary.sales.average, contact.currency)}`}
                  />
                  <StatCard
                    title="Cobrado"
                    value={<Money value={paid(summary.sales)} currency={contact.currency} />}
                  />
                  <StatCard
                    title="Pendiente de cobro"
                    value={<Money value={summary.sales.pending} currency={contact.currency} />}
                  />
                  <StatCard title="Facturas" value={summary.sales.count} />
                </StatsRow>
              ) : (
                <StatsSkeleton />
              )}
            </section>
          )}

          {showPurchases && (
            <section className="space-y-2">
              <SectionTitle>Compras</SectionTitle>
              {summary ? (
                <StatsRow>
                  <StatCard
                    title="Total comprado"
                    value={<Money value={summary.purchases.total} currency={contact.currency} />}
                    hint={`Promedio: ${formatMoney(summary.purchases.average, contact.currency)}`}
                  />
                  <StatCard
                    title="Pagado"
                    value={<Money value={paid(summary.purchases)} currency={contact.currency} />}
                  />
                  <StatCard
                    title="Pendiente de pago"
                    value={<Money value={summary.purchases.pending} currency={contact.currency} />}
                  />
                  <StatCard title="Compras" value={summary.purchases.count} />
                </StatsRow>
              ) : (
                <StatsSkeleton />
              )}
            </section>
          )}

          {showSales && (
            <section>
              <ListHeader title="Facturas" href="/invoices" />
              <DataTable
                columns={invoiceColumns}
                rows={invoices?.items ?? []}
                loading={invoices === null}
                rowHref={(row) => `/invoices/${row.id}`}
                emptyText="Sin facturas"
              />
            </section>
          )}

          {showPurchases && (
            <section>
              <ListHeader title="Compras" href="/purchases" />
              <DataTable
                columns={expenseColumns}
                rows={expenses?.items ?? []}
                loading={expenses === null}
                emptyText="Sin compras"
              />
            </section>
          )}
        </div>
      </div>

      {editOpen && (
        <ContactDialog
          contact={contact}
          onClose={(saved) => {
            setEditOpen(false);
            if (saved) loadContact();
          }}
        />
      )}
    </div>
  );
}
