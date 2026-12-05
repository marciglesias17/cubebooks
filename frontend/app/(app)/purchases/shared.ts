// Shared types and helpers for the Compras (purchases) section.

/** AI extraction payload attached to an uploaded expense document. */
export type Extraction = {
  is_invoice: boolean;
  supplier_name: string | null;
  supplier_tax_id: string | null;
  supplier_iban: string | null;
  supplier_email: string | null;
  invoice_number: string | null;
  issue_date: string | null;
  due_date: string | null;
  currency: string | null;
  subtotal: number | null;
  tax_amount: number | null;
  total: number | null;
  suggested_category: string | null;
  human_summary: string | null;
};

export type ExpenseDoc = {
  id: string;
  source: string;
  status: string;
  received_at: string;
  ai_extraction: Extraction | null;
  ai_confidence: number | null;
  review_flags: string[] | null;
  from_addr: string | null;
};

export type Contact = { id: string; legal_name: string };

export type Category = {
  id: string;
  name: string;
  kind: string;
  account_code?: string | null;
};

export type Tax = { id: string; name: string; rate: string; is_default: boolean };

/** Payment method options shared by the editor and the review dialog. */
export const PAYMENT_METHODS = [
  { value: "transfer", label: "Transferencia" },
  { value: "card", label: "Tarjeta" },
  { value: "direct_debit", label: "Domiciliación" },
  { value: "cash", label: "Efectivo" },
  { value: "other", label: "Otro" },
];

/** Render an expense category as "account_code · name" when a code exists. */
export function categoryLabel(category: Category): string {
  return category.account_code
    ? `${category.account_code} · ${category.name}`
    : category.name;
}

/** Today's date as YYYY-MM-DD in local time (for due-date comparisons). */
export function todayIso(): string {
  const now = new Date();
  const month = `${now.getMonth() + 1}`.padStart(2, "0");
  const day = `${now.getDate()}`.padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

/**
 * Pull the created document id out of the upload response, whose exact shape
 * (single object, bare array, or {items|documents: [...]}) is not pinned down.
 */
export function extractDocId(res: unknown): string | null {
  if (!res || typeof res !== "object") return null;
  const obj = res as Record<string, unknown>;
  if (typeof obj.id === "string") return obj.id;
  const list = Array.isArray(res)
    ? res
    : Array.isArray(obj.items)
      ? obj.items
      : Array.isArray(obj.documents)
        ? obj.documents
        : null;
  const first = list?.[0] as Record<string, unknown> | undefined;
  return first && typeof first.id === "string" ? first.id : null;
}

/**
 * Find the tax whose rate best explains extracted subtotal/tax amounts.
 * Returns null when the implied rate is not close to any configured tax.
 */
export function matchTaxByAmounts(
  taxes: Tax[],
  subtotal: number | null,
  taxAmount: number | null,
): string | null {
  if (!subtotal || subtotal <= 0) return null;
  const impliedRate = ((taxAmount ?? 0) / subtotal) * 100;
  let best: Tax | null = null;
  let bestDiff = Infinity;
  for (const tax of taxes) {
    const diff = Math.abs(Number(tax.rate) - impliedRate);
    if (diff < bestDiff) {
      best = tax;
      bestDiff = diff;
    }
  }
  return best && bestDiff <= 0.5 ? best.id : null;
}
