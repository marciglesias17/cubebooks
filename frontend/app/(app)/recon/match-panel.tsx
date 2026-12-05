"use client";

// Right pane of the reconciliation workspace: summary of the selected bank
// movement, engine suggestions, searchable open documents (manual match) and
// the write-off actions. Mounted with key={tx.id} so its state resets when
// the selection changes.

import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { Search } from "lucide-react";
import { api, post, ApiError, formatMoney } from "@/lib/api";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { Money } from "@/components/app/money";
import { HISTORICAL_PREFIX, type Candidate, type Suggestion, type Tx } from "./types";

export function MatchPanel({
  tx,
  onMatched,
}: {
  tx: Tx;
  /** Called with the settled transaction ids (two for a paired transfer). */
  onMatched: (removedIds: string[]) => void;
}) {
  const [candidates, setCandidates] = useState<Candidate[] | null>(null);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);

  // Manual-match options load once per selected movement (the panel is
  // remounted per transaction), independently from the engine suggestions.
  useEffect(() => {
    api<Candidate[]>(`/recon/transactions/${tx.id}/candidates`)
      .then(setCandidates)
      .catch(() => setCandidates([]));
  }, [tx.id]);

  const filtered = useMemo(() => {
    if (candidates === null) return null;
    const needle = query.trim().toLowerCase();
    if (!needle) return candidates;
    return candidates.filter(
      (candidate) =>
        (candidate.document_number ?? "").toLowerCase().includes(needle) ||
        candidate.contact_name.toLowerCase().includes(needle),
    );
  }, [candidates, query]);

  /** POST the match payload; on success hand the settled ids back to the list. */
  async function submit(payload: unknown, removedIds: string[], successMessage: string) {
    setBusy(true);
    try {
      await post(`/recon/transactions/${tx.id}/match`, payload);
      toast.success(successMessage);
      onMatched(removedIds);
    } catch (err) {
      // Surface the backend detail (e.g. the stale-suggestion Spanish message)
      toast.error(err instanceof ApiError ? err.message : "Error");
      setBusy(false);
    }
  }

  function acceptSuggestion(suggestion: Suggestion) {
    // The match endpoint takes a different shape per target_type: group fans
    // out into its targets; transfer settles both legs via the counterpart
    // transaction id; invoice/expense keep the plain single-target payload.
    const payload =
      suggestion.target_type === "group"
        ? {
            target_type: "group",
            targets: (suggestion.targets ?? []).map((target) => ({
              target_type: target.target_type,
              target_id: target.target_id,
              amount_applied: target.amount_applied,
            })),
          }
        : suggestion.source === "ai" && suggestion.target_type === "writeoff"
          ? {
              // AI write-off suggestion (bank fee / FX / …): post it as a
              // write-off, stamped as an AI-accepted match.
              target_type: "writeoff",
              writeoff_kind: suggestion.writeoff_kind,
              from_ai: true,
            }
          : suggestion.target_type === "ledger"
          ? {
              // Settle a PGC account directly (payroll net → 465, tax → 47x,
              // shareholder draw → 551 as a loan): the account is pre-resolved by
              // the engine; accepting posts D account / C bank.
              target_type: "ledger",
              account_code: suggestion.account_code,
              target_id: suggestion.target_id,
              ...(suggestion.ledger_kind === "shareholder"
                ? { contact_id: suggestion.contact_id, draw_kind: "loan" }
                : {}),
            }
          : {
              // Plain doc match (invoice/expense/single transfer). An AI
              // disambiguation pick lands here too — stamp it as an AI match.
              target_type: suggestion.target_type,
              target_id: suggestion.target_id,
              ...(suggestion.source === "ai" ? { from_ai: true } : {}),
            };
    // A paired transfer settles the counterpart movement too: drop both rows.
    const removed =
      suggestion.target_type === "transfer" && suggestion.target_id
        ? [tx.id, suggestion.target_id]
        : [tx.id];
    void submit(payload, removed, "Conciliado");
  }

  // Hidden AI "analyzed, nothing actionable" markers are never shown.
  const suggestions = (tx.suggestions ?? []).filter((s) => !s.skip);
  const isCredit = Number(tx.amount) >= 0;

  return (
    <Card>
      <CardContent className="px-4 py-4">
        {/* Movement summary */}
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <Money
            value={tx.amount}
            currency={tx.currency}
            className={cn("text-2xl font-bold", isCredit && "text-emerald-700")}
          />
          <span className="text-sm text-muted-foreground">{tx.booking_date}</span>
        </div>
        <div className="mt-1 text-sm">
          {tx.counterparty_name && <span className="font-medium">{tx.counterparty_name}</span>}
          {tx.counterparty_name && tx.description && " · "}
          <span className="text-muted-foreground">{tx.description}</span>
        </div>

        {/* a. Engine suggestions */}
        {suggestions.length > 0 && (
          <div className="mt-4">
            <SectionTitle>Sugerencias</SectionTitle>
            <div className="mt-2 space-y-2">
              {suggestions.map((suggestion) => (
                <SuggestionRow
                  key={
                    suggestion.target_id ??
                    (suggestion.targets ?? []).map((target) => target.target_id).join("+")
                  }
                  suggestion={suggestion}
                  currency={tx.currency}
                  busy={busy}
                  onAccept={() => acceptSuggestion(suggestion)}
                />
              ))}
            </div>
          </div>
        )}

        {/* b. Manual match: searchable open documents */}
        <div className="mt-4">
          <SectionTitle>Buscar documento</SectionTitle>
          <div className="relative mt-2">
            <Search className="absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={query}
              placeholder="Número o contacto…"
              className="pl-8"
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          {filtered === null && (
            <div className="mt-2 space-y-1.5">
              {Array.from({ length: 3 }).map((_, i) => (
                <Skeleton key={i} className="h-10 w-full rounded-md" />
              ))}
            </div>
          )}
          {filtered !== null && filtered.length === 0 && (
            <p className="mt-3 text-sm text-muted-foreground">
              {candidates && candidates.length > 0
                ? "Sin resultados para esa búsqueda."
                : isCredit
                  ? "No hay facturas abiertas que cobrar."
                  : "No hay gastos pendientes que pagar."}
            </p>
          )}
          {filtered !== null && filtered.length > 0 && (
            <div className="mt-2 max-h-72 divide-y overflow-y-auto rounded-md border">
              {filtered.map((candidate) => (
                <div
                  key={candidate.target_id}
                  className="flex items-center justify-between gap-3 px-3 py-2"
                >
                  <div className="min-w-0 text-sm">
                    <div className="flex items-center gap-2">
                      <span className="truncate font-medium">
                        {candidate.document_number ?? "(sin número)"}
                      </span>
                      {candidate.settled && (
                        <Badge variant="outline" className="shrink-0 text-muted-foreground">
                          Histórico
                        </Badge>
                      )}
                    </div>
                    <div className="truncate text-xs text-muted-foreground">
                      {candidate.contact_name}
                      {candidate.doc_date && ` · ${candidate.doc_date}`}
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-3">
                    <Money value={candidate.amount_open} currency={tx.currency} className="text-sm" />
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy}
                      onClick={() =>
                        void submit(
                          {
                            target_type: candidate.target_type,
                            target_id: candidate.target_id,
                          },
                          [tx.id],
                          "Conciliado",
                        )
                      }
                    >
                      Conciliar
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* c. Write-offs */}
        <Separator className="my-4" />
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-medium tracking-wider text-muted-foreground uppercase">
            Otras acciones
          </span>
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() =>
              void submit(
                { target_type: "writeoff", writeoff_kind: "bank_fee" },
                [tx.id],
                "Marcado como write-off",
              )
            }
          >
            Comisión
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() =>
              void submit(
                { target_type: "writeoff", writeoff_kind: "fx_difference" },
                [tx.id],
                "Marcado como write-off",
              )
            }
          >
            Dif. cambio
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function SectionTitle({ children }: { children: React.ReactNode }) {
  return (
    <div className="text-xs font-medium tracking-wider text-muted-foreground uppercase">
      {children}
    </div>
  );
}

function SuggestionRow({
  suggestion,
  currency,
  busy,
  onAccept,
}: {
  suggestion: Suggestion;
  currency: string;
  busy: boolean;
  onAccept: () => void;
}) {
  const isTransfer = suggestion.target_type === "transfer";
  const isGroup = suggestion.target_type === "group";
  const isLedger = suggestion.target_type === "ledger";
  const isAi = suggestion.source === "ai";
  const isAdvisory = isAi && Boolean(suggestion.advisory);
  // AI disambiguation rows carry no `explanation` (only human_summary), so guard it.
  const rawExplanation = suggestion.explanation ?? "";
  const isHistorical = rawExplanation.startsWith(HISTORICAL_PREFIX);
  // The badge already says "Histórico": drop the prefix from the text.
  const explanation = isHistorical
    ? rawExplanation.slice(HISTORICAL_PREFIX.length)
    : rawExplanation;

  return (
    <div className="flex items-center justify-between gap-3 rounded-md border bg-muted/40 px-3 py-2.5">
      <div className="min-w-0 text-sm">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          {isTransfer && <Badge variant="secondary">Transferencia interna</Badge>}
          {isGroup && <Badge variant="secondary">Grupo</Badge>}
          {isLedger && (
            <Badge variant="secondary">
              {suggestion.ledger_kind === "payroll"
                ? "Nómina"
                : suggestion.ledger_kind === "tax"
                  ? "Impuesto"
                  : suggestion.ledger_kind === "shareholder"
                    ? "Socio"
                    : "Contable"}
            </Badge>
          )}
          {isAi && <Badge variant="secondary">IA</Badge>}
          {isHistorical && (
            <Badge variant="outline" className="text-muted-foreground">
              Histórico
            </Badge>
          )}
          <span className="font-medium">
            {isAi
              ? (suggestion.human_summary ?? suggestion.explanation)
              : isTransfer || isGroup
                ? suggestion.contact_name
                : (suggestion.document_number ?? suggestion.target_type)}
          </span>
          {!isTransfer && !isGroup && !isAi && (
            <span className="text-muted-foreground">{suggestion.contact_name}</span>
          )}
          {!isAi && <span>{formatMoney(suggestion.amount_open, currency)}</span>}
        </div>
        <div className="mt-0.5 text-xs text-muted-foreground">
          {/* AI rows carry a Spanish human_summary (shown above); the raw reason
              is an English dev signal, so here we show only the confidence. */}
          {isAi ? `Confianza ${suggestion.score}%` : `${explanation} (score ${suggestion.score})`}
          {isLedger && suggestion.account_code && (
            <span className="ml-1">· salda cuenta {suggestion.account_code}</span>
          )}
          {isAdvisory && <span className="ml-1 italic">— informativo, revísalo a mano</span>}
          {isHistorical && <span className="ml-1 italic">— no genera asiento</span>}
        </div>
        {isGroup && (
          <ul className="mt-1 space-y-0.5 text-xs text-muted-foreground">
            {(suggestion.targets ?? []).map((target) => (
              <li key={target.target_id}>
                {target.document_number ?? "(sin número)"}
                {" · "}
                {formatMoney(target.amount_applied, currency)}
              </li>
            ))}
          </ul>
        )}
      </div>
      {!isAdvisory && (
        <Button size="sm" className="shrink-0" disabled={busy} onClick={onAccept}>
          Conciliar
        </Button>
      )}
    </div>
  );
}
