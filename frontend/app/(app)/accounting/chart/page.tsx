"use client";

// Plan de cuentas: chart of accounts management (create/edit) plus the
// yearly trial balance ("sumas y saldos") with a balance check.

import { useCallback, useState } from "react";
import { CheckCircle2, Plus, TriangleAlert } from "lucide-react";
import { toast } from "sonner";
import { api, post, put, ApiError, formatMoney, qs } from "@/lib/api";
import { useLoad } from "@/hooks/use-load";
import { useSeedOnOpen } from "@/hooks/use-seed-on-open";
import { useUrlFilters } from "@/lib/use-url-filters";
import { DataTable, type Column } from "@/components/app/data-table";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { Button } from "@/components/ui/button";
import {
  Dialog,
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
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";
import {
  Amount,
  KindBadge,
  KIND_LABELS,
  type Account,
  type AccountKind,
} from "../shared";

// --- Chart of accounts tab ---------------------------------------------------------

// Narrow desktops drop the account type first (it moves into the code's info
// tooltip) and clip long names; code, name and the active flag always stay.
const ACCOUNT_COLUMNS: Column<Account>[] = [
  {
    key: "code",
    label: "Código",
    className: "w-28",
    render: (row) => <span className="font-mono text-xs">{row.code}</span>,
  },
  {
    key: "name",
    label: "Nombre",
    render: (row) => <LongText text={row.name} className="max-w-64 lg:max-w-md xl:max-w-2xl" />,
  },
  {
    key: "kind",
    label: "Tipo",
    className: "w-32",
    showFrom: "lg",
    render: (row) => <KindBadge kind={row.kind} />,
    tooltip: (row) => KIND_LABELS[row.kind],
  },
  {
    key: "is_active",
    label: "Activa",
    className: "w-20",
    // Read-only in the table; editable inside the account dialog.
    render: (row) => <Switch size="sm" checked={row.is_active} disabled aria-readonly />,
  },
];

type AccountForm = { code: string; name: string; kind: AccountKind; is_active: boolean };

const EMPTY_FORM: AccountForm = { code: "", name: "", kind: "expense", is_active: true };

function AccountDialog({
  account,
  open,
  onOpenChange,
  onSaved,
}: {
  /** null = create mode, otherwise edit that account. */
  account: Account | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
}) {
  const [form, setForm] = useState<AccountForm>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);

  // Sync the form when opening for a different account (or for create mode).
  useSeedOnOpen(open, [account], () =>
    setForm(
      account
        ? { code: account.code, name: account.name, kind: account.kind, is_active: account.is_active }
        : EMPTY_FORM,
    ),
  );

  async function save() {
    setSaving(true);
    try {
      if (account) {
        await put(`/accounting/accounts/${account.id}`, form);
        toast.success("Cuenta actualizada");
      } else {
        await post("/accounting/accounts", form);
        toast.success("Cuenta creada");
      }
      onOpenChange(false);
      onSaved();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error guardando la cuenta");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* No max-width override: an unprefixed one removed the side margins on
          phones, and from sm up the base sm:max-w-sm applied anyway. */}
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{account ? "Editar cuenta" : "Nueva cuenta"}</DialogTitle>
        </DialogHeader>
        <div className="space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div className="space-y-1">
              <Label>Código *</Label>
              <Input
                placeholder="70000000"
                value={form.code}
                onChange={(e) => setForm({ ...form, code: e.target.value.trim() })}
                className="font-mono"
                maxLength={10}
              />
            </div>
            <div className="sm:col-span-2 space-y-1">
              <Label>Nombre *</Label>
              <Input
                placeholder="Ventas de servicios"
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
              />
            </div>
          </div>
          <div className="space-y-1">
            <Label>Tipo</Label>
            <Select
              value={form.kind}
              onValueChange={(kind) => setForm({ ...form, kind: kind as AccountKind })}
            >
              <SelectTrigger className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(Object.keys(KIND_LABELS) as AccountKind[]).map((kind) => (
                  <SelectItem key={kind} value={kind}>
                    {KIND_LABELS[kind]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex items-center justify-between rounded-md border px-3 py-2">
            <Label htmlFor="account-active">Cuenta activa</Label>
            <Switch
              id="account-active"
              checked={form.is_active}
              onCheckedChange={(is_active) => setForm({ ...form, is_active })}
            />
          </div>
          <Button className="w-full" onClick={save} disabled={!form.code || !form.name || saving}>
            {saving ? "Guardando…" : account ? "Guardar cambios" : "Crear cuenta"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

// --- Trial balance tab ----------------------------------------------------------------

type TrialBalanceRow = {
  code: string;
  name: string | null;
  kind: AccountKind | null;
  debit_total: string;
  credit_total: string;
  balance: string;
};

type TrialBalance = {
  rows: TrialBalanceRow[];
  sum_debit: string;
  sum_credit: string;
};

// The balance always stays; the debit/credit sums wait for lg and live in the
// code's info tooltip until then.
const TRIAL_COLUMNS: Column<TrialBalanceRow>[] = [
  {
    key: "code",
    label: "Código",
    className: "w-28",
    render: (row) => <span className="font-mono text-xs">{row.code}</span>,
  },
  {
    key: "name",
    label: "Nombre",
    render: (row) =>
      row.name ? <LongText text={row.name} className="max-w-48 lg:max-w-56 xl:max-w-md" /> : "—",
  },
  {
    key: "debit_total",
    label: "Debe",
    className: "w-32 text-right",
    showFrom: "lg",
    render: (row) => <Amount value={row.debit_total} />,
  },
  {
    key: "credit_total",
    label: "Haber",
    className: "w-32 text-right",
    showFrom: "lg",
    render: (row) => <Amount value={row.credit_total} />,
  },
  {
    key: "balance",
    label: "Saldo",
    className: "w-32 text-right font-medium",
    render: (row) => <Money value={row.balance} />,
  },
];

// Years offered in the selector: current year going back a few.
const YEARS = Array.from({ length: 6 }, (_, i) => new Date().getFullYear() - i);

// What the URL may carry; anything else falls back to the default.
const YEAR_RULES = { year: (value: string) => YEARS.map(String).includes(value) };
const TAB_RULES = { tab: ["accounts", "trial"] };

function TrialBalanceTab() {
  // The year lives in the URL (?year=2024); the current year is left out.
  const [{ year }, setFilters] = useUrlFilters(
    { year: String(YEARS[0]) },
    { allowed: YEAR_RULES },
  );
  const [data, setData] = useState<TrialBalance | null>(null);

  const fetchTrial = useCallback(
    () =>
      api<TrialBalance>(`/accounting/trial-balance${qs({ year })}`)
        .then(setData)
        .catch((err) =>
          toast.error(err instanceof ApiError ? err.message : "Error cargando sumas y saldos"),
        ),
    [year],
  );
  const { loading } = useLoad(fetchTrial);

  const balanced = data !== null && Number(data.sum_debit) === Number(data.sum_credit);

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <Label>Ejercicio</Label>
        <Select value={year} onValueChange={(v) => setFilters({ year: v })}>
          <SelectTrigger className="h-9 w-28 bg-card">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {YEARS.map((y) => (
              <SelectItem key={y} value={String(y)}>
                {y}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <DataTable
        columns={TRIAL_COLUMNS}
        rows={data?.rows ?? []}
        loading={loading}
        emptyText={`Sin movimientos en ${year}`}
        footer={
          data && (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span
                className={cn(
                  "flex items-center gap-1.5",
                  balanced ? "text-emerald-700" : "text-red-700",
                )}
              >
                {balanced ? (
                  <>
                    <CheckCircle2 className="size-4" />
                    Cuadrado: debe y haber coinciden
                  </>
                ) : (
                  <>
                    <TriangleAlert className="size-4" />
                    Descuadre: {formatMoney(Number(data.sum_debit) - Number(data.sum_credit))}
                  </>
                )}
              </span>
              <span className="tabular-nums">
                Total debe <Money value={data.sum_debit} /> · Total haber{" "}
                <Money value={data.sum_credit} />
              </span>
            </div>
          )
        }
      />
    </div>
  );
}

// --- Page -------------------------------------------------------------------------------

export default function ChartPage() {
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [editing, setEditing] = useState<Account | null>(null);
  // The open tab lives in the URL (?tab=trial) so that a link to the trial
  // balance of a year lands on it; the accounts tab is the default.
  const [{ tab }, setTabFilter] = useUrlFilters({ tab: "accounts" }, { allowed: TAB_RULES });

  const fetchAccounts = useCallback(
    () =>
      api<Account[]>("/accounting/accounts")
        .then(setAccounts)
        .catch((err) => toast.error(err instanceof ApiError ? err.message : "Error cargando cuentas")),
    [],
  );
  const { loading, reload: load } = useLoad(fetchAccounts);

  return (
    <div>
      <PageHeader
        title="Plan de cuentas"
        description="Cuentas contables y sumas y saldos del ejercicio"
        actions={
          <Button
            onClick={() => {
              setEditing(null);
              setDialogOpen(true);
            }}
          >
            <Plus className="size-4" />
            Nueva cuenta
          </Button>
        }
      />

      <Tabs value={tab} onValueChange={(value) => setTabFilter({ tab: value })}>
        <TabsList className="mb-2">
          <TabsTrigger value="accounts">Plan de cuentas</TabsTrigger>
          <TabsTrigger value="trial">Sumas y saldos</TabsTrigger>
        </TabsList>

        <TabsContent value="accounts">
          <DataTable
            columns={ACCOUNT_COLUMNS}
            rows={accounts}
            loading={loading}
            emptyText="Sin cuentas definidas"
            onRowClick={(account) => {
              setEditing(account);
              setDialogOpen(true);
            }}
            footer={<span>{accounts.length} cuentas</span>}
          />
        </TabsContent>

        <TabsContent value="trial">
          <TrialBalanceTab />
        </TabsContent>
      </Tabs>

      <AccountDialog
        account={editing}
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        onSaved={load}
      />
    </div>
  );
}
