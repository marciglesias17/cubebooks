// Shared types for the reconciliation workspace (left list + match panel).

export type SuggestionTarget = {
  target_type: string; // invoice | expense
  target_id: string;
  document_number: string | null;
  amount_applied: string;
};

export type Suggestion = {
  target_type: string; // invoice | expense | transfer | group | ledger
  target_id?: string | null; // counterpart tx for transfer; payslip for ledger; absent for group
  targets?: SuggestionTarget[]; // group only: documents covered by one payment
  document_number: string | null;
  contact_name: string;
  amount_open: string;
  level: number;
  score: number;
  explanation?: string; // absent on AI disambiguation rows (they carry human_summary)
  source?: string; // "engine" | "ai" (absent = engine)
  account_code?: string | null; // ledger only: PGC account this movement settles
  ledger_kind?: string | null; // ledger only: "payroll" | "tax" | "shareholder"
  contact_id?: string | null; // ledger 551 only: the shareholder Contact
  kind?: string | null; // ai suggestion: closed-vocabulary action (writeoff.* / advisory.* / none)
  writeoff_kind?: string | null; // ai write-off suggestion: the WriteoffKind to post
  human_summary?: string | null; // ai suggestion: one-line Spanish summary
  advisory?: boolean; // ai advisory (explanation only, no Accept button)
  skip?: boolean; // ai "analyzed, nothing actionable" marker — never rendered
};

export type Tx = {
  id: string;
  bank_account_id: string;
  booking_date: string;
  amount: string;
  currency: string;
  counterparty_name: string | null;
  description: string | null;
  status: string;
  suggestions: Suggestion[] | null;
};

/** Manual-match option returned by GET /recon/transactions/{id}/candidates. */
export type Candidate = {
  target_type: string; // invoice | expense
  target_id: string;
  document_number: string | null;
  contact_name: string;
  amount_open: string;
  doc_date: string | null;
  settled: boolean;
};

// Engine prefix marking documents settled before the migration; accepting
// them records the link but never posts a journal entry.
export const HISTORICAL_PREFIX = "histórico: ";
