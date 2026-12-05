// Shared types and helpers for the bank statement import wizard.
// Response shapes mirror backend/app/modules/banking/wizard.py.

export type Account = { id: string; name: string; currency: string; iban: string | null };

// GET /banking/profiles (ProfileOut). column_mapping values may be a list:
// the backend treats it as a fallback order of source columns.
export type ImportProfile = {
  id: string;
  name: string;
  bank_label: string | null;
  column_mapping: Record<string, string | string[]>;
  date_format: string;
  decimal_separator: string;
  delimiter: string;
  encoding: string;
  skip_rows: number;
  is_builtin_seed: boolean;
};

export type PreviewSuggestions = {
  mapping: Record<string, string>;
  date_format: string;
  decimal_separator: string;
  debit_credit_mode: boolean;
  debit_column: string | null;
  credit_column: string | null;
};

// POST /banking/import/preview
export type PreviewOut = {
  encoding: string | null; // null for Excel files
  delimiter: string | null; // null for Excel files
  header_row: number;
  headers: string[];
  rows: string[][];
  total_rows: number;
  suggestions: PreviewSuggestions;
  /** Per-sheet contents; only populated for Excel files that yielded no rows. */
  sheets: SheetInfo[];
};

export type SheetInfo = {
  name: string;
  rows: number;
  columns: number;
  first_row: string[];
};

export type BalanceCheck = {
  as_of: string;
  statement_balance: string;
  computed_balance: string;
  difference: string;
  matches: boolean;
};

export type RowError = { row_number: number; error: string };

export type SampleRow = {
  booking_date: string;
  amount: string;
  description: string | null;
  counterparty_name: string | null;
  currency: string | null;
};

// POST /banking/import/validate
export type ValidateOut = {
  valid_rows: number;
  error_rows: RowError[]; // capped at 50 by the backend
  sample: SampleRow[]; // first 10 parsed rows
};

// POST /banking/import/commit
export type CommitOut = {
  id: string;
  filename: string;
  rows_total: number;
  rows_imported: number;
  rows_duplicated: number;
  profile_id: string | null;
  /** Our figure vs the statement's own; null when it has no balance column. */
  balance_check: BalanceCheck | null;
};

/** Working configuration; feeds /validate and /commit as multipart form fields. */
export type WizardConfig = {
  encoding: string | null; // null for Excel files (not applicable)
  delimiter: string | null; // null for Excel files (not applicable)
  skipRows: number; // >0 only when replaying a saved profile (header offset absorbed)
  headerRow: number;
  mapping: Record<string, string | string[]>; // target field -> source column(s)
  dateFormat: string;
  decimalSeparator: string;
  debitCredit: boolean; // separate debit/credit columns instead of one signed amount
  debitColumn: string; // "" = unset
  creditColumn: string; // "" = unset
};

/**
 * Optional target fields offered in the mapping table. booking_date and the
 * amount (single column or debit/credit pair) are rendered separately because
 * they are required.
 */
export const OPTIONAL_FIELDS: { field: string; label: string }[] = [
  { field: "description", label: "Descripción" },
  { field: "counterparty_name", label: "Contraparte" },
  { field: "counterparty_iban", label: "IBAN contraparte" },
  { field: "structured_ref", label: "Referencia" },
  { field: "external_id", label: "ID externo" },
  { field: "currency", label: "Divisa" },
  { field: "fee", label: "Comisión" },
];

export const DATE_FORMAT_OPTIONS = [
  { value: "%d/%m/%Y", label: "31/12/2025 (día/mes/año)" },
  { value: "%d-%m-%Y", label: "31-12-2025 (día-mes-año)" },
  { value: "%Y-%m-%d", label: "2025-12-31 (año-mes-día)" },
  { value: "%m/%d/%Y", label: "12/31/2025 (mes/día/año)" },
];

export const DECIMAL_OPTIONS = [
  { value: ",", label: "Coma (1.234,56)" },
  { value: ".", label: "Punto (1,234.56)" },
];

export const ENCODING_OPTIONS = ["utf-8", "utf-8-sig", "latin-1", "windows-1252"];

export const DELIMITER_OPTIONS = [
  { value: ";", label: "Punto y coma (;)" },
  { value: ",", label: "Coma (,)" },
  { value: "\t", label: "Tabulador" },
];

/** Sentinel for "no column" — Radix Select items reject empty-string values. */
export const NONE = "__none__";

function hasValue(source: string | string[] | undefined): boolean {
  return typeof source === "string" ? source !== "" : Boolean(source?.length);
}

/** True when the config satisfies the backend's mapping requirements. */
export function configComplete(config: WizardConfig): boolean {
  const hasDate = hasValue(config.mapping.booking_date);
  const hasAmount = config.debitCredit
    ? Boolean(config.debitColumn && config.creditColumn)
    : hasValue(config.mapping.amount);
  return hasDate && hasAmount;
}

/** Multipart body shared by the /validate and /commit wizard endpoints. */
export function buildImportForm(file: File, config: WizardConfig): FormData {
  const mapping: Record<string, string | string[]> = {};
  for (const [field, source] of Object.entries(config.mapping)) {
    // The backend rejects mapping 'amount' together with debit/credit columns.
    if (config.debitCredit && field === "amount") continue;
    if (hasValue(source)) mapping[field] = source;
  }
  const form = new FormData();
  form.append("file", file);
  form.append("mapping", JSON.stringify(mapping));
  form.append("date_format", config.dateFormat);
  form.append("decimal_separator", config.decimalSeparator);
  if (config.encoding) form.append("encoding", config.encoding);
  if (config.delimiter) form.append("delimiter", config.delimiter);
  form.append("skip_rows", String(config.skipRows));
  form.append("header_row", String(config.headerRow));
  if (config.debitCredit && config.debitColumn && config.creditColumn) {
    form.append("debit_column", config.debitColumn);
    form.append("credit_column", config.creditColumn);
  }
  return form;
}
