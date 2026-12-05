"use client";

// Existing quote: draft editor or read-only detail, resolved by the editor.

import { use } from "react";
import { QuoteEditor } from "../quote-editor";

export default function QuoteDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <QuoteEditor quoteId={id} />;
}
