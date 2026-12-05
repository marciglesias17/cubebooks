"use client";

// Contract status metadata shared by the list page, the editor and the
// signing page. Masculine Spanish labels (un contrato) and the e-signature
// lifecycle, which the generic StatusBadge map doesn't cover.

import { StatusBadge } from "@/components/app/status-badge";

type ContractStatusStyle = { label: string; className?: string };

const GREEN = "border-emerald-200 bg-emerald-100 text-emerald-700";
const RED = "border-red-200 bg-red-100 text-red-700";
const AMBER = "border-amber-200 bg-amber-100 text-amber-800";
const ZINC = "border-zinc-300 bg-zinc-200 text-zinc-600";

export const CONTRACT_STATUS: Record<string, ContractStatusStyle> = {
  draft: { label: "Borrador" },
  sent: { label: "Enviado" },
  viewed: { label: "Visto", className: AMBER },
  partially_signed: { label: "Firma parcial", className: AMBER },
  completed: { label: "Firmado", className: GREEN },
  declined: { label: "Rechazado", className: RED },
  expired: { label: "Caducado", className: ZINC },
  voided: { label: "Anulado", className: ZINC },
};

export const CONTRACT_STATUS_OPTIONS = Object.entries(CONTRACT_STATUS).map(
  ([value, meta]) => ({ value, label: meta.label }),
);

// Field types the editor can place, with sensible default box sizes in PDF
// points (converted to normalized units against the real page size on drop).
export const FIELD_KINDS = [
  { value: "signature", label: "Firma", wPt: 180, hPt: 55 },
  { value: "initials", label: "Iniciales", wPt: 70, hPt: 45 },
  { value: "date", label: "Fecha", wPt: 130, hPt: 22 },
  { value: "text", label: "Texto", wPt: 200, hPt: 22 },
  { value: "checkbox", label: "Casilla", wPt: 18, hPt: 18 },
] as const;

export type FieldKind = (typeof FIELD_KINDS)[number]["value"];

export const FIELD_LABEL: Record<string, string> = Object.fromEntries(
  FIELD_KINDS.map((f) => [f.value, f.label]),
);

// Lifecycle gates mirrored from the backend transitions (service.py).
export const isDraft = (status: string) => status === "draft";
export const isOpen = (status: string) =>
  status === "sent" || status === "viewed" || status === "partially_signed";
export const canVoid = (status: string) => isOpen(status);

export function ContractStatusBadge({ status }: { status: string }) {
  const meta = CONTRACT_STATUS[status];
  return <StatusBadge status={status} label={meta?.label} className={meta?.className} />;
}

export type PageSize = { width: number; height: number };

export type ContractField = {
  id?: string;
  signer_id: string | null;
  page: number;
  kind: string;
  x: number;
  y: number;
  w: number;
  h: number;
  required: boolean;
  label: string | null;
  font_size_pt: number;
  position: number;
  value?: string | null;
};

export type ContractSigner = {
  id: string;
  name: string;
  email: string;
  role_label: string | null;
  status: string;
  signed_at: string | null;
  declined_at: string | null;
  decline_reason: string | null;
  signed_ip: string | null;
  view_count: number;
};

export type Contract = {
  id: string;
  title: string;
  status: string;
  contact_id: string | null;
  contact_name: string | null;
  page_count: number;
  page_sizes: PageSize[] | null;
  notes: string | null;
  message: string | null;
  legal_notice: string | null;
  original_sha256: string | null;
  signed_sha256: string | null;
  has_document: boolean;
  has_signed_document: boolean;
  expires_at: string | null;
  sent_at: string | null;
  completed_at: string | null;
  created_at: string;
  signers: ContractSigner[];
  fields: ContractField[];
};
