"use client";

// Existing service: the shared editor in edit mode.

import { use } from "react";
import { ServiceEditor } from "../service-editor";

export default function ServiceDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <ServiceEditor serviceId={id} />;
}
