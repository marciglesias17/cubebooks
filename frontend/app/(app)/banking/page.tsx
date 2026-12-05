"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { api, patch, post, put, qs, ApiError, formatMoney } from "@/lib/api";
import { isIsoDate, isUuid, useFiltersChanged, useUrlFilters } from "@/lib/use-url-filters";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { StatusBadge } from "@/components/app/status-badge";
import { STATEMENT_ACCEPT } from "@/lib/statement-files";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Switch } from "@/components/ui/switch";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader,
  DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { DataTable, type Column } from "@/components/app/data-table";
import { useSession } from "@/components/app/session-context";
import {
  DateRangeFilter, FilterBar, SearchInput, SelectFilter,
} from "@/components/app/filter-bar";
import { Pagination } from "@/components/app/pagination";
import { LongText } from "@/components/app/long-text";
import { CategorySelect } from "@/components/app/category-select";
import { CategoryManager } from "@/components/app/category-manager";
import { fetchCategories } from "@/lib/categories";

type Account = {
  id: string; name: string; currency: string; iban: string | null;
  kind?: string; ledger_account_code?: string; current_balance?: string;
  default_import_profile_id?: string | null;
};
type Profile = { id: string; name: string; bank_label: string | null };
type Preview = { rows_total: number; rows_valid: number; errors: string[]; sample: Record<string, unknown>[] };
type Category = { id: string; name: string; kind: string };
type Tx = {
  id: string; bank_account_id: string; booking_date: string; amount: string; currency: string;
  counterparty_name: string | null; description: string | null; status: string;
  category_id: string | null; category_name: string | null;
};

// Totals of the whole filtered set (not just the visible page), per currency.
type TxSum = { currency: string; count: number; inflow: string; outflow: string; net: string };

type Rule = {
  id: string; pattern: string; category_id: string;
  category_name: string | null; enabled: boolean; hits: number;
};

// Radix Select items reject empty-string values, so "no category" is a sentinel.
const NO_CATEGORY = "__none__";

const TX_PAGE = 50;
const DIRECTION_OPTIONS = [
  { value: "in", label: "Ingresos" },
  { value: "out", label: "Gastos" },
];

// Value of the category filter (and of `?category_id=`) for "no category".
const UNCATEGORIZED = "none";

// What the URL may carry for each filter; anything else falls back to the
// default. Accounts and categories load later, so their ids are checked by shape.
const FILTER_RULES = {
  account_id: isUuid,
  date_from: isIsoDate,
  date_to: isIsoDate,
  direction: DIRECTION_OPTIONS.map((option) => option.value),
  category_id: (value: string) => value === UNCATEGORIZED || isUuid(value),
};

// Reconciliation state of a movement, as StatusBadge words it (plain text for
// the dark info tooltip, where the coloured chip gets lost).
const TX_STATUS_LABEL: Record<string, string> = {
  matched_auto: "Conciliado",
  matched_manual: "Conciliado",
  suggested: "Sugerido",
  unmatched: "Sin conciliar",
  excluded: "Excluido",
};

/** YYYY-MM-DD as "5 nov" (plus the year when it is not the current one). */
function shortDate(iso: string): string {
  const [year, month, day] = iso.split("-").map(Number);
  if (!year || !month || !day) return iso;
  return new Date(year, month - 1, day).toLocaleDateString("es-ES", {
    day: "numeric",
    month: "short",
    ...(year === new Date().getFullYear() ? {} : { year: "2-digit" }),
  });
}

const TAB_RULES = { tab: ["transactions", "import", "rules", "categories"] };

// Mirror of the backend's pattern normalization (lowercase, accents stripped),
// so the prefilled pattern shows exactly what will be stored. NFKD — not NFD —
// to match Python's unicodedata: compatibility chars (º, ligatures) decompose too.
function normalizePattern(text: string): string {
  return text
    .normalize("NFKD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase()
    .trim()
    .slice(0, 120);
}

export default function BankingPage() {
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [txs, setTxs] = useState<Tx[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  // Movement filters live in the URL. account_id "" = every
  // account of the organization.
  const [filters, setFilters] = useUrlFilters(
    { account_id: "", q: "", date_from: "", date_to: "", direction: "", category_id: "" },
    { allowed: FILTER_RULES },
  );
  const selectedAccount = filters.account_id;
  const [accountsLoaded, setAccountsLoaded] = useState(false);
  const [categoriesLoaded, setCategoriesLoaded] = useState(false);
  // The tab has its own URL parameter so Reglas and Categorías can be linked
  // to; "transactions" is the default and stays out of the URL.
  const [{ tab: urlTab }, setTabFilter] = useUrlFilters(
    { tab: "transactions" },
    { allowed: TAB_RULES },
  );
  // Importing needs one account: without it the tab does not exist.
  const tab = urlTab === "import" && !selectedAccount ? "transactions" : urlTab;
  const setTab = (value: string) => setTabFilter({ tab: value });
  const [txTotal, setTxTotal] = useState(0);
  const [txSums, setTxSums] = useState<TxSum[]>([]);
  const [txLoading, setTxLoading] = useState(true);
  const [txOffset, setTxOffset] = useState(0);
  // Any filter change, also from outside (back/forward, a link to this same
  // page), returns to the first page.
  useFiltersChanged(filters, () => setTxOffset(0));
  const [newAccountOpen, setNewAccountOpen] = useState(false);
  const [accountForm, setAccountForm] = useState({ name: "", currency: "EUR", iban: "" });
  const [purgeOpen, setPurgeOpen] = useState(false);
  const [purging, setPurging] = useState(false);
  const [categorizing, setCategorizing] = useState(false);
  const [editOpen, setEditOpen] = useState(false);
  const [editForm, setEditForm] = useState({ name: "", currency: "EUR", iban: "", ledger: "" });
  // Offer-to-learn dialog shown right after a manual categorization. `matches`
  // counts uncategorized movements the pattern catches; `recategorizable`
  // counts those filed under a different category (AI mistakes), which the
  // second opt-in checkbox can overwrite.
  const [rulePrompt, setRulePrompt] = useState<{
    pattern: string; categoryId: string; categoryName: string;
    matches: number | null; recategorizable: number | null;
    applyExisting: boolean; applyCategorized: boolean;
    // Normalized texts the pattern can be taken from ("" when the movement
    // lacks that field); the dialog offers them as one-click sources.
    fromCounterparty: string; fromDescription: string;
  } | null>(null);
  const [savingRule, setSavingRule] = useState(false);
  const [rules, setRules] = useState<Rule[]>([]);
  // A personal organization reaches this page as "Movimientos" (sidebar and
  // tab bar); a business one as "Bancos". The shell already knows which.
  const orgKind = useSession()?.active_organization_kind ?? "business";

  // Categories feed the per-row categorizer; fetched once (expense + income).
  useEffect(() => {
    Promise.all([
      api<Category[]>("/catalog/categories?kind=expense"),
      api<Category[]>("/catalog/categories?kind=income"),
    ])
      .then(([expense, income]) => {
        setCategories([...expense, ...income]);
        setCategoriesLoaded(true);
      })
      .catch(console.error);
  }, []);

  const refresh = useCallback(() => {
    api<Account[]>("/banking/accounts")
      .then((list) => {
        setAccounts(list);
        setAccountsLoaded(true);
      })
      .catch(console.error);
    api<Profile[]>("/banking/profiles").then(setProfiles).catch(console.error);
  }, []);

  useEffect(refresh, [refresh]);

  const reloadTransactions = useCallback(() => {
    const query = qs({
      account_id: filters.account_id,
      q: filters.q,
      date_from: filters.date_from,
      date_to: filters.date_to,
      category_id: filters.category_id === UNCATEGORIZED ? "" : filters.category_id,
      uncategorized: filters.category_id === UNCATEGORIZED ? "true" : "",
      direction: filters.direction,
      limit: TX_PAGE,
      offset: txOffset,
    });
    api<{ items: Tx[]; total: number; sums?: TxSum[] }>(`/banking/transactions${query}`)
      .then((res) => {
        setTxs(res.items);
        setTxTotal(res.total);
        setTxSums(res.sums ?? []);
      })
      .catch(console.error)
      .finally(() => setTxLoading(false));
  }, [filters, txOffset]);

  // Every filter change goes back to the first page.
  function patchFilters(patch: Partial<typeof filters>) {
    setFilters(patch);
    setTxOffset(0);
  }

  // A link to an account that no longer exists (deleted, other organization)
  // falls back to every account instead of showing an empty list.
  useEffect(() => {
    if (!accountsLoaded || !selectedAccount) return;
    if (!accounts.some((account) => account.id === selectedAccount)) {
      setFilters({ account_id: "" });
    }
  }, [accountsLoaded, accounts, selectedAccount, setFilters]);

  // Same for a category that no longer exists: back to every category.
  const selectedCategory = filters.category_id;
  useEffect(() => {
    if (!categoriesLoaded || !selectedCategory || selectedCategory === UNCATEGORIZED) return;
    if (!categories.some((category) => category.id === selectedCategory)) {
      setFilters({ category_id: "" });
    }
  }, [categoriesLoaded, categories, selectedCategory, setFilters]);

  // Phone strip of accounts: keep the selected one on screen (a link can
  // select an account that sits past the right edge). Only the strip scrolls.
  const accountStrip = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const strip = accountStrip.current;
    const active = strip?.querySelector<HTMLElement>('[aria-pressed="true"]');
    if (!strip || !active || strip.scrollWidth <= strip.clientWidth) return;
    const box = strip.getBoundingClientRect();
    const item = active.getBoundingClientRect();
    if (item.left < box.left || item.right > box.right) {
      strip.scrollLeft += item.left - box.left - 24;
    }
  }, [selectedAccount, accountsLoaded]);

  function selectAccount(id: string) {
    // Import only makes sense on one account: `tab` falls back by itself.
    patchFilters({ account_id: id });
  }

  useEffect(reloadTransactions, [reloadTransactions]);

  useEffect(() => {
    api<Rule[]>("/banking/rules").then(setRules).catch(console.error);
  }, []);

  // Live preview of how many existing movements the edited pattern would catch.
  useEffect(() => {
    const pattern = rulePrompt?.pattern ?? "";
    const categoryId = rulePrompt?.categoryId ?? "";
    if (pattern.length < 3) return;
    const timer = setTimeout(() => {
      api<{ matches: number; recategorizable: number }>(
        `/banking/rules/preview?pattern=${encodeURIComponent(pattern)}&category_id=${categoryId}`,
      )
        .then((res) =>
          setRulePrompt((prev) =>
            prev && prev.pattern === pattern
              ? { ...prev, matches: res.matches, recategorizable: res.recategorizable }
              : prev,
          ),
        )
        .catch(console.error);
    }, 300);
    return () => clearTimeout(timer);
  }, [rulePrompt?.pattern, rulePrompt?.categoryId]);

  // The Categorías tab renamed, merged or deleted something: refresh every
  // place that shows a category name.
  function onCategoriesChanged() {
    api<Rule[]>("/banking/rules").then(setRules).catch(console.error);
    fetchCategories()
      .then((list) => {
        setCategories(list);
        const selected = filters.category_id;
        const filterGone =
          selected !== "" &&
          selected !== UNCATEGORIZED &&
          !list.some((c) => c.id === selected);
        if (!filterGone) return reloadTransactions();
        // The filtered category was merged or deleted: drop the filter rather
        // than list nothing. The effect on reloadTransactions fetches again.
        patchFilters({ category_id: "" });
      })
      .catch((err) => {
        console.error(err);
        reloadTransactions();
      });
  }

  // Inline categorization: PATCH the transaction and mirror the change locally.
  // `created` is the category just made from the picker (not in state yet).
  async function setCategory(tx: Tx, value: string, created?: Category) {
    const categoryId = value === NO_CATEGORY ? null : value;
    try {
      await patch(`/banking/transactions/${tx.id}`, { category_id: categoryId });
      setTxs((prev) =>
        prev.map((row) =>
          row.id === tx.id
            ? {
                ...row,
                category_id: categoryId,
                category_name:
                  (created ?? categories.find((c) => c.id === categoryId))?.name ?? null,
              }
            : row,
        ),
      );
      toast.success("Categoría actualizada");
      // Offer to learn a rule so similar movements categorize themselves.
      if (categoryId !== null) {
        const fromCounterparty = normalizePattern(tx.counterparty_name ?? "");
        const fromDescription = normalizePattern(tx.description ?? "");
        const pattern = fromCounterparty || fromDescription;
        if (pattern.length >= 3) {
          setRulePrompt({
            fromCounterparty,
            fromDescription,
            pattern,
            categoryId,
            categoryName: (created ?? categories.find((c) => c.id === categoryId))?.name ?? "",
            matches: null,
            recategorizable: null,
            applyExisting: true,
            applyCategorized: false,
          });
        }
      }
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  async function createRule() {
    if (!rulePrompt) return;
    setSavingRule(true);
    try {
      const created = await post<
        Rule & { applied_existing: number; applied_recategorized: number }
      >("/banking/rules", {
        pattern: rulePrompt.pattern,
        category_id: rulePrompt.categoryId,
        apply_existing: rulePrompt.applyExisting,
        apply_categorized: rulePrompt.applyCategorized,
      });
      setRules((prev) => [created, ...prev.filter((r) => r.id !== created.id)]);
      const touched = created.applied_existing + created.applied_recategorized;
      const parts = [];
      if (created.applied_existing) parts.push(`${created.applied_existing} categorizados`);
      if (created.applied_recategorized) parts.push(`${created.applied_recategorized} recategorizados`);
      toast.success(parts.length ? `Regla creada · ${parts.join(" + ")}` : "Regla creada");
      setRulePrompt(null);
      if (touched > 0) reloadTransactions();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setSavingRule(false);
    }
  }

  async function toggleRule(rule: Rule, enabled: boolean) {
    try {
      const updated = await patch<Rule>(`/banking/rules/${rule.id}`, { enabled });
      setRules((prev) => prev.map((r) => (r.id === rule.id ? updated : r)));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  async function deleteRule(rule: Rule) {
    try {
      await api(`/banking/rules/${rule.id}`, { method: "DELETE" });
      setRules((prev) => prev.filter((r) => r.id !== rule.id));
      toast.success("Regla eliminada");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  async function createAccount() {
    try {
      await post("/banking/accounts", {
        name: accountForm.name, currency: accountForm.currency,
        iban: accountForm.iban || null,
      });
      toast.success("Cuenta creada");
      setNewAccountOpen(false);
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  function openEdit() {
    const a = accounts.find((x) => x.id === selectedAccount);
    if (!a) return;
    setEditForm({
      name: a.name, currency: a.currency, iban: a.iban ?? "",
      ledger: a.ledger_account_code ?? "",
    });
    setEditOpen(true);
  }

  // PUT overwrites every column, so preserve kind/ledger/profile from the
  // loaded account instead of letting them fall back to their defaults.
  async function saveAccount() {
    const a = accounts.find((x) => x.id === selectedAccount);
    try {
      await put(`/banking/accounts/${selectedAccount}`, {
        name: editForm.name, currency: editForm.currency,
        iban: editForm.iban || null,
        ledger_account_code: editForm.ledger || a?.ledger_account_code || "57200000",
        kind: a?.kind ?? "bank",
        default_import_profile_id: a?.default_import_profile_id ?? null,
      });
      toast.success("Cuenta actualizada");
      setEditOpen(false);
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  // Hybrid auto-categorization: free merchant dictionary first, then AI for the
  // rest (capped per call — repeat while there are pending movements).
  async function autoCategorize() {
    setCategorizing(true);
    try {
      const res = await post<{
        categorized_org_rules: number; categorized_rules: number; categorized_ai: number;
        remaining: number; ai_error: string | null;
      }>("/banking/transactions/auto-categorize", {
        account_id: selectedAccount || null, use_ai: true,
      });
      // categorized_rules includes the learned-rule hits; split for the toast.
      const parts = [`${res.categorized_rules - res.categorized_org_rules} por reglas`];
      if (res.categorized_org_rules) parts.unshift(`${res.categorized_org_rules} por tus reglas`);
      if (res.categorized_ai) parts.push(`${res.categorized_ai} con IA`);
      let msg = `Categorizados ${parts.join(" + ")}`;
      if (res.remaining > 0) msg += ` · ${res.remaining} pendientes (pulsa de nuevo)`;
      if (res.ai_error) toast.warning(`IA no disponible: ${res.ai_error}`);
      toast.success(msg);
      reloadTransactions();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setCategorizing(false);
    }
  }

  // Hard-delete every movement of the selected account so a bad import can be
  // redone from scratch. Reconciled movements are preserved by the backend.
  async function purgeTransactions() {
    if (!selectedAccount) return;
    setPurging(true);
    try {
      const res = await api<{ deleted: number; kept_reconciled: number }>(
        `/banking/accounts/${selectedAccount}/transactions`,
        { method: "DELETE" },
      );
      toast.success(
        `Vaciados ${res.deleted} movimientos` +
          (res.kept_reconciled ? ` · ${res.kept_reconciled} conciliados conservados` : ""),
      );
      setPurgeOpen(false);
      reloadTransactions();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setPurging(false);
    }
  }

  // The concept is the row's identity (every bank exports it; many leave the
  // counterparty empty). Date, counterparty and status step into the row's info
  // tooltip on narrow screens; the category picker always stays on screen.
  const accountName = (id: string) => accounts.find((a) => a.id === id)?.name ?? "—";
  const txColumns: Column<Tx>[] = [
    { key: "booking_date", label: "Fecha", showFrom: "lg" },
    // Only worth a column when several accounts are mixed in the list
    ...(selectedAccount
      ? []
      : [{
          key: "account",
          label: "Cuenta",
          showFrom: "xl" as const,
          render: (tx: Tx) => <LongText text={accountName(tx.bank_account_id)} className="max-w-28" />,
        }]),
    {
      key: "counterparty_name",
      label: "Contraparte",
      showFrom: "xl",
      render: (tx) =>
        tx.counterparty_name ? (
          <LongText text={tx.counterparty_name} className="max-w-40 2xl:max-w-64" />
        ) : (
          "—"
        ),
    },
    {
      key: "description",
      label: "Concepto",
      mobile: "title",
      render: (tx) =>
        tx.description ? (
          <LongText text={tx.description} className="max-w-40 xl:max-w-56 2xl:max-w-80" />
        ) : (
          "—"
        ),
    },
    {
      key: "amount",
      label: "Importe",
      className: "text-right",
      render: (tx) => (
        <span className={Number(tx.amount) >= 0 ? "text-green-700" : ""}>
          {formatMoney(tx.amount, tx.currency)}
        </span>
      ),
    },
    {
      key: "category",
      label: "Categoría",
      render: (tx) => (
        <CategorySelect
          categories={categories}
          value={tx.category_id}
          placeholder={tx.category_name ?? "Sin categoría"}
          defaultKind={Number(tx.amount) > 0 ? "income" : "expense"}
          triggerClassName="w-full md:w-36 xl:w-44"
          onCreated={(c) => setCategories((prev) => [...prev, c])}
          onRefreshed={setCategories}
          onChange={(id, created) => setCategory(tx, id ?? NO_CATEGORY, created)}
        />
      ),
    },
    {
      key: "status",
      label: "Estado",
      showFrom: "lg",
      render: (tx) => <StatusBadge status={tx.status} />,
      // Plain text: these badges are styled for a light background and get
      // lost on the dark tooltip.
      tooltip: (tx) => TX_STATUS_LABEL[tx.status] ?? tx.status,
    },
  ];

  // Phone card: three tight lines instead of one "label / value" pair per
  // column. Who and how much; when, what and where; then the category picker.
  const showAccount = !selectedAccount && accounts.length > 1;
  const txCard = (tx: Tx) => {
    const heading = tx.counterparty_name || tx.description || "(sin concepto)";
    // The concept goes on the second line only when the first one is the counterparty.
    const concept = tx.counterparty_name ? tx.description : null;
    return (
      <div className="space-y-1.5">
        <div className="flex items-baseline justify-between gap-3">
          <span className="min-w-0 truncate font-medium">{heading}</span>
          <span
            className={cn(
              "shrink-0 font-semibold tabular-nums",
              Number(tx.amount) >= 0 && "text-green-700",
            )}
          >
            {formatMoney(tx.amount, tx.currency)}
          </span>
        </div>
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <span className="shrink-0">{shortDate(tx.booking_date)}</span>
          {concept && <span className="line-clamp-1 min-w-0 break-all">{concept}</span>}
          {showAccount && (
            <span className="ml-auto max-w-[30%] shrink-0 truncate">
              {accountName(tx.bank_account_id)}
            </span>
          )}
          {/* "Sin conciliar" is the normal state: only the others earn a chip. */}
          {tx.status !== "unmatched" && (
            <StatusBadge status={tx.status} className={cn("shrink-0", !showAccount && "ml-auto")} />
          )}
        </div>
        <CategorySelect
          categories={categories}
          value={tx.category_id}
          placeholder={tx.category_name ?? "Sin categoría"}
          defaultKind={Number(tx.amount) > 0 ? "income" : "expense"}
          triggerClassName="w-full"
          onCreated={(c) => setCategories((prev) => [...prev, c])}
          onRefreshed={setCategories}
          onChange={(id, created) => setCategory(tx, id ?? NO_CATEGORY, created)}
        />
      </div>
    );
  };

  // Totals of the filtered set: above the cards on a phone (the first thing
  // looked for, and the list is long), under the table on desktop.
  const totals = txSums.length > 0 && (
    <div className="space-y-1 rounded-lg border bg-card px-3 py-2 text-sm">
      {txSums.map((sum) => (
        <div
          key={sum.currency}
          className="flex flex-wrap items-center justify-between gap-x-6 gap-y-1"
        >
          <span className="text-muted-foreground">
            Total de {sum.count} {sum.count === 1 ? "movimiento" : "movimientos"}
            {txSums.length > 1 ? ` · ${sum.currency}` : ""}
          </span>
          <span className="flex flex-wrap gap-x-6 gap-y-1 tabular-nums max-md:gap-x-4">
            <span>
              Ingresos{" "}
              <b className="text-green-700">{formatMoney(sum.inflow, sum.currency)}</b>
            </span>
            <span>
              Gastos <b>{formatMoney(sum.outflow, sum.currency)}</b>
            </span>
            <span>
              Neto <b>{formatMoney(sum.net, sum.currency)}</b>
            </span>
          </span>
        </div>
      ))}
    </div>
  );

  const ruleColumns: Column<Rule>[] = [
    {
      key: "pattern",
      label: "Patrón",
      render: (rule) => (
        <span className="font-mono text-xs">
          <LongText text={rule.pattern} className="max-w-32 lg:max-w-60 2xl:max-w-96" />
        </span>
      ),
    },
    {
      key: "category_name",
      label: "Categoría",
      render: (rule) =>
        rule.category_name ? (
          <LongText text={rule.category_name} className="max-w-36 xl:max-w-56" />
        ) : (
          "—"
        ),
    },
    { key: "hits", label: "Aciertos", className: "text-right", showFrom: "lg" },
    {
      key: "enabled",
      label: "Activa",
      render: (rule) => (
        <Switch
          checked={rule.enabled}
          onCheckedChange={(checked) => toggleRule(rule, checked)}
        />
      ),
    },
    {
      key: "actions",
      label: "",
      className: "text-right",
      render: (rule) => (
        <Button variant="ghost" size="sm"
          className="text-destructive hover:text-destructive"
          onClick={() => deleteRule(rule)}>
          Eliminar
        </Button>
      ),
    },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-2xl font-bold">
          {orgKind === "personal" ? "Movimientos" : "Bancos"}
        </h1>
        <div className="flex flex-wrap items-center gap-2">
          <Button asChild>
            <Link href="/banking/import">Importar extracto</Link>
          </Button>
          <Dialog open={newAccountOpen} onOpenChange={setNewAccountOpen}>
            <DialogTrigger asChild><Button variant="outline">Nueva cuenta</Button></DialogTrigger>
            <DialogContent>
              <DialogHeader><DialogTitle>Nueva cuenta bancaria</DialogTitle></DialogHeader>
              <div className="space-y-3">
                <div className="space-y-1">
                  <Label>Nombre *</Label>
                  <Input placeholder="Wise EUR / MoraBanc…" value={accountForm.name}
                    onChange={(e) => setAccountForm({ ...accountForm, name: e.target.value })} />
                </div>
                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-1">
                    <Label>Divisa</Label>
                    <Input value={accountForm.currency} maxLength={3}
                      onChange={(e) =>
                        setAccountForm({ ...accountForm, currency: e.target.value.toUpperCase() })} />
                  </div>
                  <div className="space-y-1">
                    <Label>IBAN</Label>
                    <Input value={accountForm.iban}
                      onChange={(e) => setAccountForm({ ...accountForm, iban: e.target.value })} />
                  </div>
                </div>
                <Button className="w-full" onClick={createAccount} disabled={!accountForm.name}>
                  Crear
                </Button>
              </div>
            </DialogContent>
          </Dialog>
        </div>
      </div>

      {/* Phones: one row that scrolls sideways (edge to edge, hence the negative
          margin against the page padding) so the accounts do not push the
          movements off the first screen. From md up they wrap as before. */}
      <div ref={accountStrip} className="flex flex-wrap items-center gap-3 max-md:-mx-6 max-md:flex-nowrap max-md:gap-2 max-md:overflow-x-auto max-md:px-6 max-md:py-0.5 max-md:[scrollbar-width:none]">
        {[{ id: "", name: "Todas las cuentas" } as Account, ...accounts].map((account) => {
          const active = account.id === selectedAccount;
          return (
            <button
              key={account.id || "all"}
              type="button"
              onClick={() => selectAccount(account.id)}
              aria-pressed={active}
              className={cn(
                "rounded-lg border px-3 py-2 text-left text-sm transition-colors max-md:max-w-[62vw] max-md:shrink-0",
                active
                  ? "border-primary bg-primary/5 ring-1 ring-primary"
                  : "bg-card hover:bg-muted/50",
              )}
            >
              <div className="font-medium max-md:truncate">{account.name}</div>
              <div className="text-xs text-muted-foreground tabular-nums">
                {account.id
                  ? account.current_balance != null
                    ? formatMoney(account.current_balance, account.currency)
                    : account.currency
                  : `${accounts.length} ${accounts.length === 1 ? "cuenta" : "cuentas"}`}
              </div>
            </button>
          );
        })}
        {selectedAccount && (
          <Dialog open={editOpen} onOpenChange={setEditOpen}>
            <DialogTrigger asChild>
              <Button variant="outline" size="sm" className="max-md:shrink-0" onClick={openEdit}>Editar</Button>
            </DialogTrigger>
            <DialogContent>
              <DialogHeader><DialogTitle>Editar cuenta bancaria</DialogTitle></DialogHeader>
              <div className="space-y-3">
                <div className="space-y-1">
                  <Label>Nombre *</Label>
                  <Input value={editForm.name}
                    onChange={(e) => setEditForm({ ...editForm, name: e.target.value })} />
                </div>
                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-1">
                    <Label>Divisa</Label>
                    <Input value={editForm.currency} maxLength={3}
                      onChange={(e) =>
                        setEditForm({ ...editForm, currency: e.target.value.toUpperCase() })} />
                  </div>
                  <div className="space-y-1">
                    <Label>IBAN</Label>
                    <Input value={editForm.iban} placeholder="AD… / ES…"
                      onChange={(e) => setEditForm({ ...editForm, iban: e.target.value })} />
                  </div>
                </div>
                <div className="space-y-1">
                  <Label>Cuenta contable</Label>
                  <Input value={editForm.ledger} placeholder="57200000"
                    onChange={(e) => setEditForm({ ...editForm, ledger: e.target.value })} />
                </div>
                <Button className="w-full" onClick={saveAccount} disabled={!editForm.name}>
                  Guardar cambios
                </Button>
              </div>
            </DialogContent>
          </Dialog>
        )}
      </div>

      {(
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList className="max-w-full justify-start overflow-x-auto overflow-y-hidden [scrollbar-width:none]">
            <TabsTrigger value="transactions">Movimientos ({txTotal})</TabsTrigger>
            {selectedAccount && <TabsTrigger value="import">Importar extracto</TabsTrigger>}
            <TabsTrigger value="rules">Reglas ({rules.length})</TabsTrigger>
            <TabsTrigger value="categories">Categorías</TabsTrigger>
          </TabsList>
          <TabsContent value="import" className="space-y-4">
            {/* Primary path: the auto-detecting wizard (handles any bank).
                The profile-based quick import is tucked away for saved profiles. */}
            <div className="flex max-w-2xl flex-col items-start gap-3 rounded-lg border bg-muted/30 p-4 sm:flex-row sm:items-center sm:justify-between">
              <p className="text-sm text-muted-foreground">
                Sube tu extracto (CSV, XLS o XLSX) y el asistente detecta y mapea
                las columnas automáticamente — recomendado para cualquier banco.
              </p>
              <Button asChild className="shrink-0">
                <Link href="/banking/import">Abrir asistente</Link>
              </Button>
            </div>
            <details className="max-w-2xl">
              <summary className="cursor-pointer text-sm text-muted-foreground">
                Importación rápida con un perfil guardado
              </summary>
              <div className="mt-3">
                <ImportWizard
                  accountId={selectedAccount}
                  profiles={profiles}
                  onImported={reloadTransactions}
                />
              </div>
            </details>
          </TabsContent>
          <TabsContent value="transactions" className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <FilterBar className="mb-0 max-md:mb-0">
                <SearchInput
                  value={filters.q}
                  onChange={(q) => patchFilters({ q })}
                  placeholder="Contraparte o concepto…"
                />
                <DateRangeFilter
                  from={filters.date_from}
                  to={filters.date_to}
                  onChange={(date_from, date_to) => patchFilters({ date_from, date_to })}
                />
                <SelectFilter
                  value={filters.direction}
                  onChange={(direction) => patchFilters({ direction })}
                  options={DIRECTION_OPTIONS}
                  allLabel="Ingresos y gastos"
                  placeholder="Dirección"
                />
                <SelectFilter
                  value={filters.category_id}
                  onChange={(category_id) => patchFilters({ category_id })}
                  options={[
                    { value: UNCATEGORIZED, label: "Sin categoría" },
                    ...categories.map((c) => ({ value: c.id, label: c.name })),
                  ]}
                  allLabel="Todas las categorías"
                  placeholder="Categoría"
                  className="w-48"
                />
              </FilterBar>
              <div className="flex flex-wrap items-center gap-2">
              {txs.length > 0 && (
                <Button variant="outline" size="sm" onClick={autoCategorize} disabled={categorizing}>
                  {categorizing ? "Categorizando…" : "Categorizar automáticamente"}
                </Button>
              )}
              {selectedAccount && txs.length > 0 && (
                <Dialog open={purgeOpen} onOpenChange={setPurgeOpen}>
                  <DialogTrigger asChild>
                    <Button variant="outline" size="sm"
                      className="text-destructive hover:text-destructive">
                      Vaciar movimientos
                    </Button>
                  </DialogTrigger>
                  <DialogContent>
                    <DialogHeader>
                      <DialogTitle>Vaciar movimientos de la cuenta</DialogTitle>
                      <DialogDescription>
                        Se borrarán todos los movimientos de{" "}
                        <b>{accounts.find((a) => a.id === selectedAccount)?.name}</b> para poder
                        reimportar el extracto desde cero. Los movimientos ya conciliados se
                        conservan. Esta acción no se puede deshacer.
                      </DialogDescription>
                    </DialogHeader>
                    <DialogFooter>
                      <Button variant="outline" onClick={() => setPurgeOpen(false)}>
                        Cancelar
                      </Button>
                      <Button variant="destructive" onClick={purgeTransactions} disabled={purging}>
                        {purging ? "Vaciando…" : "Vaciar movimientos"}
                      </Button>
                    </DialogFooter>
                  </DialogContent>
                </Dialog>
              )}
              </div>
            </div>
            {totals && <div className="md:hidden">{totals}</div>}
            <DataTable
              columns={txColumns}
              rows={txs}
              loading={txLoading}
              emptyText="Sin movimientos"
              mobileCard={txCard}
            />
            {totals && <div className="max-md:hidden">{totals}</div>}
            <Pagination total={txTotal} limit={TX_PAGE} offset={txOffset} onChange={setTxOffset} />
          </TabsContent>
          <TabsContent value="rules" className="space-y-3">
            <p className="text-sm text-muted-foreground">
              Reglas aprendidas de tus categorizaciones: cuando la contraparte o el
              concepto de un movimiento contiene el patrón, se le asigna la categoría
              automáticamente al importar extractos.
            </p>
            {rules.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                Aún no hay reglas. Categoriza un movimiento y podrás crear una.
              </p>
            ) : (
              <DataTable columns={ruleColumns} rows={rules} />
            )}
          </TabsContent>
          <TabsContent value="categories">
            <CategoryManager onChanged={onCategoriesChanged} />
          </TabsContent>
        </Tabs>
      )}

      <Dialog
        open={rulePrompt !== null}
        onOpenChange={(open) => !open && setRulePrompt(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>¿Categorizar los similares automáticamente?</DialogTitle>
            <DialogDescription>
              Los movimientos cuya contraparte o concepto contenga el patrón se
              asignarán a <b>{rulePrompt?.categoryName}</b> — en los próximos
              extractos y, si quieres, también en los ya importados.
            </DialogDescription>
          </DialogHeader>
          {rulePrompt && (
            <div className="space-y-3">
              <div className="space-y-1">
                <Label>Patrón</Label>
                {rulePrompt.fromCounterparty.length >= 3 &&
                  rulePrompt.fromDescription.length >= 3 &&
                  rulePrompt.fromCounterparty !== rulePrompt.fromDescription && (
                    <div className="flex gap-2">
                      {([
                        ["Contraparte", rulePrompt.fromCounterparty],
                        ["Concepto", rulePrompt.fromDescription],
                      ] as const).map(([label, source]) => (
                        <Button
                          key={label}
                          type="button"
                          size="sm"
                          variant={rulePrompt.pattern === source ? "default" : "outline"}
                          onClick={() =>
                            setRulePrompt({ ...rulePrompt, pattern: source, matches: null })
                          }
                        >
                          {label}
                        </Button>
                      ))}
                    </div>
                  )}
                <Input
                  className="max-md:h-11"
                  autoCapitalize="none"
                  autoCorrect="off"
                  spellCheck={false}
                  value={rulePrompt.pattern}
                  onChange={(e) =>
                    setRulePrompt({
                      ...rulePrompt,
                      pattern: normalizePattern(e.target.value),
                      matches: null,
                    })
                  }
                />
                <p className="text-xs text-muted-foreground">
                  {rulePrompt.pattern.length < 3
                    ? "Mínimo 3 caracteres"
                    : rulePrompt.matches === null
                      ? "Contando coincidencias…"
                      : `Coinciden ${rulePrompt.matches} sin categoría` +
                        (rulePrompt.recategorizable
                          ? ` y ${rulePrompt.recategorizable} con otra categoría`
                          : "")}
                </p>
              </div>
              <label className="flex items-center gap-2 text-sm">
                <Checkbox
                  checked={rulePrompt.applyExisting}
                  onCheckedChange={(checked) =>
                    setRulePrompt({ ...rulePrompt, applyExisting: checked === true })
                  }
                />
                Aplicar también a los movimientos existentes sin categoría
              </label>
              {(rulePrompt.recategorizable ?? 0) > 0 && (
                <label className="flex items-center gap-2 text-sm">
                  <Checkbox
                    checked={rulePrompt.applyCategorized}
                    onCheckedChange={(checked) =>
                      setRulePrompt({ ...rulePrompt, applyCategorized: checked === true })
                    }
                  />
                  Recategorizar los {rulePrompt.recategorizable} que ya tienen otra
                  categoría (p. ej. mal puestos por la IA)
                </label>
              )}
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setRulePrompt(null)}>
              No, solo esta vez
            </Button>
            <Button
              onClick={createRule}
              disabled={savingRule || (rulePrompt?.pattern.length ?? 0) < 3}
            >
              {savingRule ? "Creando…" : "Crear regla"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function ImportWizard({
  accountId, profiles, onImported,
}: {
  accountId: string;
  profiles: Profile[];
  onImported: () => void;
}) {
  const [profileId, setProfileId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  async function runPreview() {
    if (!file || !profileId) return;
    setBusy(true);
    const form = new FormData();
    form.append("file", file);
    try {
      const result = await api<Preview>(
        `/banking/accounts/${accountId}/import/preview?profile_id=${profileId}`,
        { method: "POST", body: form },
      );
      setPreview(result);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setBusy(false);
    }
  }

  async function confirm() {
    if (!file || !profileId) return;
    setBusy(true);
    const form = new FormData();
    form.append("file", file);
    try {
      const result = await api<{ rows_imported: number; rows_duplicated: number }>(
        `/banking/accounts/${accountId}/import?profile_id=${profileId}`,
        { method: "POST", body: form },
      );
      toast.success(
        `Importadas ${result.rows_imported} · duplicadas ${result.rows_duplicated}`,
      );
      setPreview(null);
      setFile(null);
      onImported();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="max-w-2xl space-y-4 rounded-lg border p-4">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <Label>Perfil de importación</Label>
          <Select value={profileId} onValueChange={setProfileId}>
            <SelectTrigger><SelectValue placeholder="Selecciona banco/perfil" /></SelectTrigger>
            <SelectContent>
              {profiles.map((profile) => (
                <SelectItem key={profile.id} value={profile.id}>{profile.name}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1">
          <Label>Fichero (CSV o Excel)</Label>
          <input ref={fileInput} type="file"
            accept={STATEMENT_ACCEPT}
            hidden
            onChange={(e) => { setFile(e.target.files?.[0] ?? null); setPreview(null); }} />
          <Button variant="outline" className="w-full justify-start font-normal"
            onClick={() => fileInput.current?.click()}>
            {file?.name ?? "Seleccionar fichero…"}
          </Button>
        </div>
      </div>
      <div className="flex gap-2">
        <Button variant="outline" onClick={runPreview} disabled={!file || !profileId || busy}>
          Vista previa
        </Button>
        <Button onClick={confirm} disabled={!preview || busy || preview.rows_valid === 0}>
          Importar {preview ? `${preview.rows_valid} movimientos` : ""}
        </Button>
      </div>
      {preview && (
        <div className="space-y-2 text-sm">
          <div>
            <Badge variant="secondary">{preview.rows_valid} válidas</Badge>{" "}
            {preview.errors.length > 0 && (
              <Badge variant="destructive">{preview.errors.length} errores</Badge>
            )}
          </div>
          {preview.errors.slice(0, 5).map((error) => (
            <div key={error} className="text-destructive">{error}</div>
          ))}
          {preview.sample.length > 0 && (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Fecha</TableHead>
                  <TableHead>Concepto</TableHead>
                  <TableHead className="text-right">Importe</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {preview.sample.map((row, i) => (
                  <TableRow key={i}>
                    <TableCell>{String(row.booking_date ?? "")}</TableCell>
                    <TableCell>
                      <LongText text={String(row.description ?? "")} className="max-w-60 lg:max-w-sm" />
                    </TableCell>
                    <TableCell className="text-right">{String(row.amount ?? "")}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </div>
      )}
    </div>
  );
}
