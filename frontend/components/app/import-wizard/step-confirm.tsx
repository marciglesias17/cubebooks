"use client";

// Wizard step 3: summary + commit, then the result screen with next actions.

import { useEffect, useState } from "react";
import Link from "next/link";
import { CircleCheck, TriangleAlert } from "lucide-react";
import { api, formatMoney } from "@/lib/api";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Spinner } from "@/components/ui/spinner";
import { cn } from "@/lib/utils";
import type { Account, CommitOut, ValidateOut } from "./types";

type StepConfirmProps = {
  account: Account | undefined;
  file: File;
  /** Name of the saved profile in use, when mapping was skipped. */
  profileName: string | null;
  totalRows: number;
  validation: ValidateOut | null;
  validating: boolean;
  /** Debit/credit configs cannot be saved as a profile (backend restriction). */
  debitCredit: boolean;
  committing: boolean;
  commitError: { conflict: boolean; message: string } | null;
  result: CommitOut | null;
  onCommit: (saveProfileName: string) => void;
  onReset: () => void;
};

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function StepConfirm({
  account,
  file,
  profileName,
  totalRows,
  validation,
  validating,
  debitCredit,
  committing,
  commitError,
  result,
  onCommit,
  onReset,
}: StepConfirmProps) {
  const [saveName, setSaveName] = useState("");
  // Personal orgs get transfers paired and movements categorized by a worker
  // job right after the commit, so the result screen points at the outcome
  // instead of sending the user off to do it by hand.
  const [isPersonal, setIsPersonal] = useState(false);

  useEffect(() => {
    api<{ active_organization_kind: string | null }>("/auth/me")
      .then((me) => setIsPersonal(me.active_organization_kind === "personal"))
      .catch(() => {});
  }, []);

  if (result) {
    return (
      <Card>
        <CardContent className="flex flex-col items-center gap-4 py-10 text-center">
          <CircleCheck className="size-12 text-green-600" />
          <div>
            <div className="text-lg font-semibold">Importación completada</div>
            <p className="mt-1 text-sm text-muted-foreground">
              {result.rows_imported} movimientos importados ·{" "}
              {result.rows_duplicated} duplicados omitidos
              {result.profile_id && " · perfil guardado"}
            </p>
            {isPersonal && (
              <p className="mt-2 text-sm text-muted-foreground">
                Estamos emparejando los traspasos entre tus cuentas y
                categorizando los movimientos en segundo plano. Actualiza en unos
                segundos.
              </p>
            )}
          </div>

          {/* The statement's own running balance is ground truth. Comparing it
              catches an incomplete history or a missing opening balance now,
              instead of weeks later when a total looks wrong. */}
          {result.balance_check && (
            <div
              className={cn(
                "w-full rounded-md border p-3 text-left text-sm",
                result.balance_check.matches
                  ? "border-green-600/30 bg-green-50 dark:bg-green-950/20"
                  : "border-amber-600/40 bg-amber-50 dark:bg-amber-950/20",
              )}
            >
              {result.balance_check.matches ? (
                <p>
                  <span className="font-medium">El saldo cuadra con el extracto</span> a{" "}
                  {result.balance_check.as_of}:{" "}
                  {formatMoney(result.balance_check.statement_balance)}.
                </p>
              ) : (
                <>
                  <p className="font-medium">El saldo no cuadra con el extracto</p>
                  <p className="mt-1">
                    A {result.balance_check.as_of} el extracto dice{" "}
                    {formatMoney(result.balance_check.statement_balance)} y tus movimientos
                    suman {formatMoney(result.balance_check.computed_balance)}. Faltan{" "}
                    <span className="font-medium">
                      {formatMoney(result.balance_check.difference)}
                    </span>
                    .
                  </p>
                  <p className="mt-1 text-muted-foreground">
                    Suele ser el saldo que la cuenta ya tenía antes de tu primer movimiento
                    importado: ponlo en «Saldo inicial» al editar la cuenta. Si no, te falta
                    algún extracto por importar.
                  </p>
                </>
              )}
            </div>
          )}
          <div className="flex flex-wrap justify-center gap-2">
            <Button asChild>
              <Link href="/banking">Ver movimientos</Link>
            </Button>
            {!isPersonal && (
              <Button asChild variant="outline">
                <Link href="/recon">Ir a conciliación</Link>
              </Button>
            )}
            <Button variant="ghost" onClick={onReset}>
              Importar otro fichero
            </Button>
          </div>
        </CardContent>
      </Card>
    );
  }

  const errorCount = validation ? Math.max(totalRows - validation.valid_rows, 0) : 0;

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle>Resumen</CardTitle>
          <CardDescription>Revisa antes de importar; los duplicados se omiten.</CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="grid gap-x-8 gap-y-2 text-sm sm:grid-cols-2">
            <div className="flex justify-between gap-4">
              <dt className="text-muted-foreground">Cuenta destino</dt>
              <dd className="font-medium">
                {account ? `${account.name} (${account.currency})` : "—"}
              </dd>
            </div>
            <div className="flex justify-between gap-4">
              <dt className="text-muted-foreground">Fichero</dt>
              <dd className="max-w-64 truncate font-medium" title={file.name}>
                {file.name} · {formatSize(file.size)}
              </dd>
            </div>
            {profileName && (
              <div className="flex justify-between gap-4">
                <dt className="text-muted-foreground">Perfil aplicado</dt>
                <dd className="font-medium">{profileName}</dd>
              </div>
            )}
            <div className="flex justify-between gap-4">
              <dt className="text-muted-foreground">Filas válidas</dt>
              <dd className="font-medium text-green-700 dark:text-green-400">
                {validating || !validation ? <Spinner className="size-4" /> : validation.valid_rows}
              </dd>
            </div>
            <div className="flex justify-between gap-4">
              <dt className="text-muted-foreground">Filas con error</dt>
              <dd className={errorCount > 0 ? "font-medium text-destructive" : "font-medium"}>
                {validating || !validation ? "…" : errorCount}
              </dd>
            </div>
          </dl>
          {errorCount > 0 && !validating && (
            <p className="mt-3 text-xs text-muted-foreground">
              Las filas con error no se importarán. Vuelve al mapeo para corregirlas.
            </p>
          )}
        </CardContent>
      </Card>

      {/* Zero data rows is not a mapping problem, so the auto-remap rescue in
          import-wizard.tsx deliberately skips it. Say what happened instead of
          leaving a disabled "Importar 0 movimientos" button with no reason. */}
      {totalRows === 0 && (
        <Alert>
          <TriangleAlert className="size-4" />
          <AlertTitle>Este extracto no contiene movimientos</AlertTitle>
          <AlertDescription>
            Hemos leído el fichero y localizado la cabecera, pero no hay ninguna fila de
            datos debajo. Normalmente significa que el banco ha exportado un periodo sin
            actividad: comprueba las fechas del extracto y vuelve a descargarlo si
            esperabas movimientos.
          </AlertDescription>
        </Alert>
      )}

      {commitError && (
        <Alert variant="destructive">
          <TriangleAlert className="size-4" />
          <AlertTitle>
            {commitError.conflict ? "Fichero ya importado" : "No se pudo importar"}
          </AlertTitle>
          <AlertDescription>
            {commitError.conflict ? (
              <>
                <p>
                  Este fichero (contenido idéntico) ya se importó anteriormente, así que no se
                  ha importado nada nuevo. Si necesitas repetir la importación, revisa los
                  movimientos existentes en la cuenta.
                </p>
                <p className="text-xs">{commitError.message}</p>
              </>
            ) : (
              commitError.message
            )}
          </AlertDescription>
        </Alert>
      )}

      {!profileName && (
        <div className="space-y-1">
          <Label htmlFor="save-profile-name">Guardar como perfil (opcional)</Label>
          <Input
            id="save-profile-name"
            placeholder="p. ej. MoraBanc EUR"
            className="max-w-sm"
            value={saveName}
            disabled={debitCredit}
            onChange={(e) => setSaveName(e.target.value)}
          />
          <p className="text-xs text-muted-foreground">
            {debitCredit
              ? "Las configuraciones con columnas Debe/Haber no se pueden guardar como perfil."
              : "El mapeo quedará disponible en «Usar perfil guardado» para próximos extractos."}
          </p>
        </div>
      )}

      <Button
        onClick={() => onCommit(debitCredit ? "" : saveName)}
        disabled={committing || validating || !validation || validation.valid_rows === 0}
      >
        {committing && <Spinner className="size-4" />}
        Importar {validation ? `${validation.valid_rows} movimientos` : ""}
      </Button>
    </div>
  );
}
