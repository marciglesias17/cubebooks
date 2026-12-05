// Legacy route: expenses now live under /purchases (Compras).

import { redirect } from "next/navigation";

export default function ExpensesRedirect() {
  redirect("/purchases");
}
