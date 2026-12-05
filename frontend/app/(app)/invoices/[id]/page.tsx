"use client";

// Existing invoice: draft editor or read-only detail, resolved by the editor.

import { use } from "react";
import { InvoiceEditor } from "../invoice-editor";

export default function InvoiceDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <InvoiceEditor invoiceId={id} />;
}
