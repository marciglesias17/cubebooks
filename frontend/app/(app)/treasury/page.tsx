"use client";

// Treasury overview ("Cuentas"): total balance, 12-month cashflow chart,
// reconciliation rules summary and the bank accounts table.

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Landmark, Plus, Upload } from "lucide-react";
import { toast } from "sonner";
import { useSeedOnOpen } from "@/hooks/use-seed-on-open";
import { api, post, put, ApiError, formatMoney } from "@/lib/api";
import { parseAmount } from "@/lib/amount";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { AmountInput } from "@/components/ui/amount-input";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { CashflowChart, type CashflowMonth } from "@/components/app/cashflow-chart";
import { DataTable, type Column } from "@/components/app/data-table";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";

type TreasuryAccount = {
  id: string;
  name: string;
  kind: string;
  currency: string;
  iban: string | null;
  ledger_account_code: string | null;
  balance: string;
  opening_balance: string;
  opening_balance_date: string | null;
  unmatched_count: number;
};

type TreasurySummary = {
  total_balance_eur: string;
  accounts: TreasuryAccount[];
};

const KIND_LABEL: Record<string, string> = {
  bank: "Banco",
  cash: "Efectivo",
};

// Compact figure shown next to the chart legend for the current month.
function LegendValue({
  label,
  value,
  className,
}: {
  label: string;
  value: string | null;
  className: string;
}) {
  return (
    <div className="text-right">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className={`text-sm font-semibold tabular-nums ${className}`}>
        {value !== null ? formatMoney(value) : "—"}
      </div>
    </div>
  );
}

export default function TreasuryPage() {
  const [summary, setSummary] = useState<TreasurySummary | null>(null);
  const [months, setMonths] = useState<CashflowMonth[]>([]);
  const [rulesCount, setRulesCount] = useState<number | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [editingAccount, setEditingAccount] = useState<TreasuryAccount | null>(null);
  const [isPersonal, setIsPersonal] = useState(false);

  const refresh = useCallback(() => {
    api<TreasurySummary>("/treasury/summary").then(setSummary).catch(console.error);
  }, []);

  useEffect(() => {
    refresh();
    api<{ months: CashflowMonth[] }>("/treasury/cashflow?months=12")
      .then((r) => setMonths(r.months))
      .catch(console.error);
    api<unknown[]>("/recon/rules")
      .then((rows) => setRulesCount(rows.length))
      .catch(console.error);
    api<{ active_organization_kind: string | null }>("/auth/me")
      .then((me) => setIsPersonal(me.active_organization_kind === "personal"))
      .catch(console.error);
  }, [refresh]);

  // build_cashflow ends with the current calendar month.
  const currentMonth = months.at(-1) ?? null;

  const columns: Column<TreasuryAccount>[] = [
    {
      key: "name",
      label: "Cuenta",
      render: (row) => (
        <div>
          <div className="font-medium">
            <LongText text={row.name} className="max-w-28 lg:max-w-60 2xl:max-w-80" />
          </div>
          <div className="text-xs text-muted-foreground">
            {KIND_LABEL[row.kind] ?? row.kind}
            {row.currency !== "EUR" && ` · ${row.currency}`}
          </div>
        </div>
      ),
    },
    {
      key: "info",
      label: "Información",
      showFrom: "xl",
      render: (row) => (
        <div>
          <div className="font-mono text-xs">{row.iban ?? "—"}</div>
          {row.ledger_account_code && (
            <div className="text-xs text-muted-foreground">
              Cuenta contable {row.ledger_account_code}
            </div>
          )}
        </div>
      ),
    },
    {
      key: "balance",
      label: "Saldo",
      className: "text-right",
      render: (row) => <Money value={row.balance} currency={row.currency} />,
    },
    // Personal organizations have no documents to reconcile against, so every
    // movement sits unmatched forever. That is the normal resting state there,
    // not a backlog, and showing it in amber reads as pending work.
    ...(isPersonal
      ? []
      : [
          {
            key: "unmatched",
            label: "Por conciliar",
            className: "text-right",
            render: (row: TreasuryAccount) =>
              row.unmatched_count > 0 ? (
                <Link href="/recon" className="font-medium text-amber-700 hover:underline">
                  {row.unmatched_count} movimientos
                </Link>
              ) : (
                <span className="text-muted-foreground">0 movimientos</span>
              ),
          },
        ]),
    {
      key: "actions",
      label: "",
      className: "w-20 text-right",
      render: (row) => (
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            setEditingAccount(row);
            setDialogOpen(true);
          }}
        >
          Editar
        </Button>
      ),
    },
  ];

  return (
    <div>
      <PageHeader
        title="Tesorería"
        description="Cuentas bancarias, saldos y conciliación"
        actions={
          <>
            <Button variant="outline" asChild>
              <Link href="/banking">
                <Upload className="size-4" />
                Importar extracto
              </Link>
            </Button>
            <Button
              onClick={() => {
                setEditingAccount(null);
                setDialogOpen(true);
              }}
            >
              <Plus className="size-4" />
              Añadir cuenta
            </Button>
          </>
        }
      />

      <div className="mb-4 grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div className="space-y-4">
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-sm font-medium text-muted-foreground">
                Saldo
              </CardTitle>
            </CardHeader>
            <CardContent>
              {summary === null ? (
                <Skeleton className="h-8 w-40" />
              ) : (
                <div className="text-2xl font-bold tracking-tight tabular-nums">
                  {formatMoney(summary.total_balance_eur)}
                </div>
              )}
              <div className="mt-1 text-xs text-muted-foreground">Actualizado ahora</div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-sm font-medium text-muted-foreground">
                Reglas de conciliación
              </CardTitle>
            </CardHeader>
            <CardContent>
              {rulesCount === null ? (
                <Skeleton className="h-8 w-24" />
              ) : (
                <div className="text-2xl font-bold tabular-nums">{rulesCount}</div>
              )}
              <p className="mt-1 text-xs text-muted-foreground">
                Reglas activas para casar movimientos automáticamente.
              </p>
              <Button variant="outline" size="sm" className="mt-3" asChild>
                <Link href="/recon">Ir a conciliación</Link>
              </Button>
            </CardContent>
          </Card>
        </div>

        <Card className="lg:col-span-2">
          <CardHeader className="flex flex-col gap-2 space-y-0 pb-2 sm:flex-row sm:items-start sm:justify-between">
            <CardTitle className="text-sm font-medium text-muted-foreground">
              Cashflow · últimos 12 meses
            </CardTitle>
            <div className="flex flex-wrap gap-4">
              <LegendValue
                label="Entradas"
                value={currentMonth?.inflow ?? null}
                className="text-emerald-700"
              />
              <LegendValue
                label="Salidas"
                value={currentMonth?.outflow ?? null}
                className="text-red-700"
              />
              <LegendValue
                label="Saldo"
                value={currentMonth?.balance_end ?? null}
                className="text-blue-700"
              />
            </div>
          </CardHeader>
          <CardContent>
            {months.length === 0 ? (
              <Skeleton className="h-72 w-full" />
            ) : (
              <CashflowChart months={months} />
            )}
          </CardContent>
        </Card>
      </div>

      <DataTable
        columns={columns}
        rows={summary?.accounts ?? []}
        loading={summary === null}
        emptyText="Sin cuentas bancarias"
        footer={
          summary !== null && (
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1.5 text-muted-foreground">
                <Landmark className="size-3.5" />
                {summary.accounts.length} cuentas
              </span>
              <span>
                Total EUR <Money value={summary.total_balance_eur} />
              </span>
            </div>
          )
        }
      />

      <AccountDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        account={editingAccount}
        onSaved={refresh}
      />
    </div>
  );
}

// --- Add / edit account dialog ------------------------------------------------

const EMPTY_FORM = {
  name: "",
  currency: "EUR",
  iban: "",
  ledger_account_code: "",
  opening_balance: "",
  opening_balance_date: "",
};

function AccountDialog({
  open,
  onOpenChange,
  account,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  account: TreasuryAccount | null;
  onSaved: () => void;
}) {
  const [form, setForm] = useState(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const editing = account !== null;

  // Reset/prefill each time the dialog opens for a different account.
  useSeedOnOpen(open, [account], () =>
    setForm(
      account
        ? {
            name: account.name,
            currency: account.currency,
            iban: account.iban ?? "",
            ledger_account_code: account.ledger_account_code ?? "",
            opening_balance: account.opening_balance ?? "",
            opening_balance_date: account.opening_balance_date ?? "",
          }
        : EMPTY_FORM,
    ),
  );

  async function save() {
    // Typed with a comma on a phone, or left as a bare minus sign.
    const typed = form.opening_balance.trim();
    const openingBalance = typed === "" || typed === "-" ? "0.00" : parseAmount(typed);
    if (openingBalance === null) {
      toast.error("El saldo inicial no es un importe válido");
      return;
    }
    setBusy(true);
    // Partial body — the PUT only overwrites the fields sent, so kind/profile
    // stay intact.
    const body = {
      name: form.name,
      currency: form.currency,
      iban: form.iban || null,
      ledger_account_code: form.ledger_account_code || null,
      opening_balance: openingBalance,
      opening_balance_date: form.opening_balance_date || null,
    };
    try {
      if (editing) {
        await put(`/banking/accounts/${account.id}`, body);
        toast.success("Cuenta actualizada");
      } else {
        await post("/banking/accounts", body);
        toast.success("Cuenta creada");
      }
      onOpenChange(false);
      onSaved();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{editing ? "Editar cuenta" : "Añadir cuenta"}</DialogTitle>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1">
            <Label>Nombre *</Label>
            <Input
              placeholder="Wise EUR / MoraBanc…"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label>Divisa</Label>
              <Input
                value={form.currency}
                maxLength={3}
                onChange={(e) => setForm({ ...form, currency: e.target.value.toUpperCase() })}
              />
            </div>
            <div className="space-y-1">
              <Label>Cuenta contable</Label>
              <Input
                placeholder="57200000"
                inputMode="numeric"
                autoComplete="off"
                value={form.ledger_account_code}
                onChange={(e) => setForm({ ...form, ledger_account_code: e.target.value })}
              />
            </div>
          </div>
          {/* The balance is the sum of imported movements, so it is short by
              whatever the account held before that history starts. */}
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label>Saldo inicial</Label>
              <div className="flex gap-1.5">
                {/* The decimal keypad of a phone has no minus key, and an
                    overdrawn or credit account starts below zero. */}
                <Button
                  type="button"
                  variant="outline"
                  aria-label="Cambiar el signo del saldo"
                  aria-pressed={form.opening_balance.startsWith("-")}
                  className="hidden w-10 shrink-0 px-0 text-base [@media(pointer:coarse)]:inline-flex"
                  onClick={() =>
                    setForm({
                      ...form,
                      opening_balance: form.opening_balance.startsWith("-")
                        ? form.opening_balance.slice(1)
                        : `-${form.opening_balance}`,
                    })
                  }
                >
                  {form.opening_balance.startsWith("-") ? "−" : "+"}
                </Button>
                <AmountInput
                  allowNegative
                  aria-label="Saldo inicial"
                  placeholder="0,00"
                  value={form.opening_balance}
                  onValueChange={(v) => setForm({ ...form, opening_balance: v })}
                />
              </div>
            </div>
            <div className="space-y-1">
              <Label>Fecha del saldo inicial</Label>
              <Input
                type="date"
                value={form.opening_balance_date}
                onChange={(e) => setForm({ ...form, opening_balance_date: e.target.value })}
              />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">
            Lo que la cuenta tenía antes del primer movimiento importado. Sin esto el saldo
            se queda corto por esa cantidad para siempre.
          </p>
          <div className="space-y-1">
            <Label>IBAN</Label>
            <Input
              placeholder="AD12 0001 2030 2003 5910 0100"
              autoCapitalize="characters"
              autoCorrect="off"
              autoComplete="off"
              spellCheck={false}
              value={form.iban}
              onChange={(e) => setForm({ ...form, iban: e.target.value })}
            />
          </div>
          <Button className="w-full" onClick={save} disabled={!form.name || busy}>
            {editing ? "Guardar cambios" : "Crear cuenta"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
