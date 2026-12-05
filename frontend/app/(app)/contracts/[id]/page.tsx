"use client";

import { use } from "react";
import { ContractEditor } from "../contract-editor";

export default function ContractDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  return <ContractEditor contractId={id} />;
}
