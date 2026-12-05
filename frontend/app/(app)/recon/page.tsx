"use client";

// Reconciliation workspace: LEFT = pending bank movements (click to select),
// RIGHT = what to match the selection against (engine suggestions first, then
// searchable open documents, then write-offs). Accepting a match drops the
// movement from the list and auto-selects the next pending one. The rules
// manager lives in its own tab. On a phone there is no room for two panes: the
// list takes the screen and the match panel opens in a bottom sheet.
//
// The tab is part of the URL (?tab=ai, ?tab=rules), so each one can be linked
// to and survives a reload; "match" is the default and stays out of it.

import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { api, post, ApiError, type Paged } from "@/lib/api";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { isUuid, useFiltersChanged, useUrlFilters } from "@/lib/use-url-filters";
import { BELOW_MD, useMediaQuery } from "@/hooks/use-media-query";
import { EmptyState } from "@/components/app/empty-state";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { Pagination } from "@/components/app/pagination";
import { MatchPanel } from "./match-panel";
import { AiReviewTab } from "./ai-review-tab";
import { RulesTab } from "./rules-tab";
import type { Tx } from "./types";

type Account = { id: string; name: string };

const PAGE_SIZE = 50;

// Accounts load later, so the id that comes from the URL is checked by shape.
const FILTER_RULES = { account_id: isUuid };

const TAB_RULES = { tab: ["match", "ai", "rules"] };

export default function ReconPage() {
  const [txs, setTxs] = useState<Tx[] | null>(null);
  const [unmatchedTotal, setUnmatchedTotal] = useState(0);
  const [suggestedCount, setSuggestedCount] = useState(0);
  const [offset, setOffset] = useState(0);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [accountsLoaded, setAccountsLoaded] = useState(false);
  // The selected account lives in the URL (?account_id=<uuid>); no parameter
  // means every account, which the selector shows as its "all" item.
  const [filters, setFilters] = useUrlFilters({ account_id: "" }, { allowed: FILTER_RULES });
  // Any filter change, also from outside (back/forward, a link to this same
  // page), returns to the first page.
  useFiltersChanged(filters, () => setOffset(0));
  const accountId = filters.account_id || "all";
  const [running, setRunning] = useState(false);
  const [suggesting, setSuggesting] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [{ tab }, setTabFilter] = useUrlFilters({ tab: "match" }, { allowed: TAB_RULES });
  // Phone: the panel lives in a sheet, opened by tapping a movement. Kept apart
  // from the selection so closing the sheet leaves the row highlighted.
  const isMobile = useMediaQuery(BELOW_MD);
  const [sheetOpen, setSheetOpen] = useState(false);

  // The list endpoint filters by a single status, so we fetch both pending
  // statuses in parallel and merge them (suggested first, each newest first).
  // Suggestions come whole (they need attention and are few); the unmatched
  // backlog is server-paginated — migrated organizations carry hundreds.
  const refresh = useCallback(() => {
    const account = accountId !== "all" ? `&account_id=${accountId}` : "";
    Promise.all([
      api<Paged<Tx>>(`/banking/transactions?status=suggested&limit=500${account}`),
      api<Paged<Tx>>(
        `/banking/transactions?status=unmatched&limit=${PAGE_SIZE}&offset=${offset}${account}`,
      ),
    ])
      .then(([suggested, unmatched]) => {
        const merged = [...suggested.items, ...unmatched.items];
        setSuggestedCount(suggested.items.length);
        setUnmatchedTotal(unmatched.total);
        setTxs(merged);
        // Keep the selection only while the movement is still pending
        setSelectedId((current) =>
          current && merged.some((tx) => tx.id === current) ? current : null,
        );
      })
      .catch(console.error);
  }, [accountId, offset]);

  useEffect(() => {
    api<Account[]>("/banking/accounts")
      .then((rows) => {
        setAccounts(rows);
        setAccountsLoaded(true);
      })
      .catch(console.error);
  }, []);

  // A link to an account that no longer exists (deleted, other organization)
  // falls back to every account instead of showing an empty list.
  useEffect(() => {
    if (!accountsLoaded || !filters.account_id) return;
    if (!accounts.some((account) => account.id === filters.account_id)) {
      setFilters({ account_id: "" });
    }
  }, [accountsLoaded, accounts, filters.account_id, setFilters]);
  useEffect(refresh, [refresh]);

  // Changing accounts restarts the unmatched backlog from its first page
  function changeAccount(id: string) {
    setFilters({ account_id: id === "all" ? "" : id });
    setOffset(0);
  }

  async function runEngine() {
    setRunning(true);
    try {
      const query = accountId !== "all" ? `?account_id=${accountId}` : "";
      const stats = await post<{ auto: number; suggested: number; unmatched: number }>(
        `/recon/run${query}`,
      );
      toast.success(
        `Motor: ${stats.auto} conciliadas · ${stats.suggested} sugeridas · ${stats.unmatched} sin candidato`,
      );
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setRunning(false);
    }
  }

  // Enqueue the opt-in AI pass over the residual. It runs in the worker, so
  // results appear on the next refresh (the toast tells the user to reload).
  async function suggestAi() {
    setSuggesting(true);
    try {
      const query = accountId !== "all" ? `?account_id=${accountId}` : "";
      await post(`/recon/ai-suggest${query}`);
      toast.success("Sugerencias IA en cola — actualiza en unos segundos");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setSuggesting(false);
    }
  }

  // After a successful match: drop the settled movements locally (no refetch)
  // and auto-select the next pending one so the flow keeps moving.
  function handleMatched(removedIds: string[]) {
    if (txs === null) return;
    const anchor = txs.findIndex((tx) => tx.id === (selectedId ?? removedIds[0]));
    const removed = txs.filter((tx) => removedIds.includes(tx.id));
    const remaining = txs.filter((tx) => !removedIds.includes(tx.id));
    const removedSuggested = removed.filter((tx) => tx.status === "suggested").length;
    setSuggestedCount((count) => Math.max(0, count - removedSuggested));
    setUnmatchedTotal((count) => Math.max(0, count - (removed.length - removedSuggested)));
    setTxs(remaining);
    const next =
      remaining.length > 0
        ? remaining[Math.min(Math.max(anchor, 0), remaining.length - 1)]
        : null;
    setSelectedId(next?.id ?? null);
    // On a phone the sheet closes instead of silently swapping to the next
    // movement under the finger; the next one stays highlighted in the list.
    setSheetOpen(false);
  }

  const selected = useMemo(
    () => txs?.find((tx) => tx.id === selectedId) ?? null,
    [txs, selectedId],
  );

  return (
    <div>
      <PageHeader
        title="Conciliación"
        description="Cruza los movimientos bancarios con facturas y gastos"
        actions={
          <>
            <Select value={accountId} onValueChange={changeAccount}>
              {/* Below sm the header's actions share one row: the selector takes
                  a row of its own instead of being squeezed to "Todas l…". The
                  header gives its children flex-1 there, which resets the
                  basis: hence the important flag. Same height as the buttons. */}
              <SelectTrigger className="h-9 w-52 bg-card max-sm:basis-full! max-md:data-[size=default]:h-10">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">Todas las cuentas</SelectItem>
                {accounts.map((account) => (
                  <SelectItem key={account.id} value={account.id}>
                    {account.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button variant="outline" onClick={suggestAi} disabled={suggesting}>
              {suggesting ? "Encolando…" : "Sugerencias IA"}
            </Button>
            <Button onClick={runEngine} disabled={running}>
              {running ? "Ejecutando…" : "Ejecutar motor"}
            </Button>
          </>
        }
      />

      <Tabs value={tab} onValueChange={(value) => setTabFilter({ tab: value })}>
        <TabsList>
          <TabsTrigger value="match">Conciliar</TabsTrigger>
          <TabsTrigger value="ai">Revisión IA</TabsTrigger>
          <TabsTrigger value="rules">Reglas</TabsTrigger>
        </TabsList>

        <TabsContent value="match">
          {txs === null && (
            <div className="space-y-3">
              {Array.from({ length: 3 }).map((_, i) => (
                <Skeleton key={i} className="h-24 w-full rounded-xl" />
              ))}
            </div>
          )}

          {txs !== null && txs.length === 0 && (
            <EmptyState
              title="Todo conciliado"
              description="No hay movimientos pendientes de conciliar en esta cuenta."
            />
          )}

          {txs !== null && txs.length > 0 && (
            <div className="space-y-4 md:grid md:grid-cols-[minmax(0,5fr)_minmax(0,7fr)] md:gap-4 md:space-y-0">
              {/* LEFT: pending movements */}
              <div className="min-w-0">
                <div className="mb-2 text-sm text-muted-foreground">
                  {suggestedCount} sugerencia{suggestedCount === 1 ? "" : "s"} ·{" "}
                  {unmatchedTotal} sin conciliar
                </div>
                {/* The inner scroll is a desktop thing (two panes side by side);
                    on a phone the list scrolls with the page. */}
                <div className="divide-y rounded-lg border bg-card max-md:overflow-hidden md:max-h-[calc(100vh-14rem)] md:overflow-y-auto">
                  {txs.map((tx) => (
                    <TxRow
                      key={tx.id}
                      tx={tx}
                      selected={tx.id === selectedId}
                      onSelect={() => {
                        setSelectedId(tx.id);
                        setSheetOpen(true);
                      }}
                    />
                  ))}
                </div>
                <Pagination
                  total={unmatchedTotal}
                  limit={PAGE_SIZE}
                  offset={offset}
                  onChange={setOffset}
                />
              </div>

              {/* RIGHT: match panel for the selection. A single instance: in
                  this column on desktop, in the bottom sheet on a phone. */}
              {isMobile ? (
                <Sheet open={sheetOpen && selected !== null} onOpenChange={setSheetOpen}>
                  <SheetContent
                    side="bottom"
                    aria-describedby={undefined}
                    className="max-h-[85dvh] gap-0 overflow-y-auto overscroll-contain rounded-t-xl px-2 pt-12 pb-[calc(0.5rem_+_env(safe-area-inset-bottom))]"
                  >
                    <SheetTitle className="sr-only">Conciliar movimiento</SheetTitle>
                    {selected && (
                      // key resets the panel state (search, candidates) per movement
                      <MatchPanel key={selected.id} tx={selected} onMatched={handleMatched} />
                    )}
                  </SheetContent>
                </Sheet>
              ) : (
                <div className="min-w-0">
                  {selected ? (
                    // key resets the panel state (search, candidates) per movement
                    <MatchPanel key={selected.id} tx={selected} onMatched={handleMatched} />
                  ) : (
                    <EmptyState
                      title="Selecciona un movimiento"
                      description="Elige un movimiento de la lista para ver sus sugerencias y conciliarlo."
                    />
                  )}
                </div>
              )}
            </div>
          )}
        </TabsContent>

        <TabsContent value="ai">
          <AiReviewTab accountId={accountId} onChanged={refresh} />
        </TabsContent>

        <TabsContent value="rules">
          <RulesTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}

// --- Left-list row -----------------------------------------------------------

function TxRow({
  tx,
  selected,
  onSelect,
}: {
  tx: Tx;
  selected: boolean;
  onSelect: () => void;
}) {
  const suggestionCount = (tx.suggestions ?? []).filter((s) => !s.skip).length;
  const hasAi = (tx.suggestions ?? []).some((s) => s.source === "ai" && !s.skip);
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-current={selected}
      className={cn(
        "block w-full border-l-2 px-3 py-2 text-left transition-colors max-md:py-3",
        selected ? "border-primary bg-muted" : "border-transparent hover:bg-muted/50",
      )}
    >
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-xs text-muted-foreground">{tx.booking_date}</span>
        <Money
          value={tx.amount}
          currency={tx.currency}
          className={cn(
            "text-sm font-semibold",
            Number(tx.amount) >= 0 ? "text-emerald-700" : "text-red-600",
          )}
        />
      </div>
      <div className="mt-0.5 flex items-center justify-between gap-2">
        <span className="min-w-0 truncate text-sm">
          {tx.counterparty_name || tx.description || "(sin descripción)"}
        </span>
        <span className="flex shrink-0 items-center gap-1">
          {hasAi && (
            <Badge variant="secondary" className="md:text-[10px]">
              IA
            </Badge>
          )}
          {suggestionCount > 0 ? (
            <Badge variant="secondary" className="md:text-[10px]">
              {suggestionCount} sugerencia{suggestionCount === 1 ? "" : "s"}
            </Badge>
          ) : (
            <Badge variant="outline" className="text-muted-foreground md:text-[10px]">
              Sin sugerencias
            </Badge>
          )}
        </span>
      </div>
    </button>
  );
}
