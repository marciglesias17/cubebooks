// Bank statement import wizard: upload a CSV/Excel export, map its columns
// (or reuse a saved profile) and commit the transactions.

import { PageHeader } from "@/components/app/page-header";
import { ImportWizard } from "@/components/app/import-wizard/import-wizard";

export default function BankingImportPage() {
  return (
    <div>
      <PageHeader
        title="Importar extracto"
        description="Sube un extracto bancario (CSV o Excel), mapea sus columnas e importa los movimientos"
        backHref="/banking"
      />
      <ImportWizard />
    </div>
  );
}
