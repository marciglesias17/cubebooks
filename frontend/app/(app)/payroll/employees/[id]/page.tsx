"use client";

// Existing employee: the shared editor in edit mode.

import { use } from "react";
import { EmployeeEditor } from "../employee-editor";

export default function EmployeeDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <EmployeeEditor employeeId={id} />;
}
