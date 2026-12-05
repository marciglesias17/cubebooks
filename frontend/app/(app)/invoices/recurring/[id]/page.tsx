"use client";

// Existing recurring invoice template: the shared editor loads it by id.

import { use } from "react";
import { RecurringEditor } from "../recurring-editor";

export default function RecurringInvoiceDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  return <RecurringEditor recurringId={id} />;
}
