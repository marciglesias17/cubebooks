// Shared category types and helpers for the pickers and the category manager.

import { api } from "@/lib/api";

export type CategoryKind = "income" | "expense";

export type CategoryLite = { id: string; name: string; kind: string };

export type CategoryUsage = {
  transactions: number;
  rules: number;
  expenses: number;
  contacts: number;
  services: number;
  recon_rules: number;
  reconciliations: number;
  total: number;
};

export type CategoryRow = {
  id: string;
  parent_id: string | null;
  name: string;
  kind: CategoryKind;
  account_code: string | null;
  // True when the merchant dictionary assigns this category by its name.
  builtin: boolean;
  usage: CategoryUsage;
};

/**
 * Mirror of the backend's duplicate key: NFKD, combining marks stripped,
 * lowercase, whitespace collapsed. Two names with the same key are the same
 * category for the server, whatever their kind.
 */
export function categoryNameKey(name: string): string {
  return name
    .normalize("NFKD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}

/** Expense first, then income; each group by name. */
export function sortCategories<T extends { name: string; kind: string }>(rows: T[]): T[] {
  const rank = (kind: string) => (kind === "expense" ? 0 : 1);
  return [...rows].sort(
    (a, b) => rank(a.kind) - rank(b.kind) || a.name.localeCompare(b.name, "es"),
  );
}

export async function fetchCategories(): Promise<CategoryLite[]> {
  const rows = await api<CategoryLite[]>("/catalog/categories");
  return sortCategories(rows.map(({ id, name, kind }) => ({ id, name, kind })));
}

function count(n: number, singular: string, plural: string): string {
  return `${n} ${n === 1 ? singular : plural}`;
}

/** "128 movimientos · 2 reglas", or "Sin uso" when nothing references it. */
export function usageLabel(usage: CategoryUsage): string {
  const parts: string[] = [];
  if (usage.transactions) parts.push(count(usage.transactions, "movimiento", "movimientos"));
  if (usage.rules) parts.push(count(usage.rules, "regla", "reglas"));
  if (usage.expenses) parts.push(count(usage.expenses, "gasto", "gastos"));
  if (usage.contacts) parts.push(count(usage.contacts, "contacto", "contactos"));
  if (usage.services) parts.push(count(usage.services, "servicio", "servicios"));
  if (usage.recon_rules) {
    parts.push(count(usage.recon_rules, "regla de conciliación", "reglas de conciliación"));
  }
  if (usage.reconciliations) {
    parts.push(count(usage.reconciliations, "conciliación", "conciliaciones"));
  }
  return parts.length ? parts.join(" · ") : "Sin uso";
}
