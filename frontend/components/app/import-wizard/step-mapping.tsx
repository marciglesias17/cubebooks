"use client";

// Wizard step 2: adjust detected structure (encoding / delimiter / header row),
// map CSV columns to transaction fields and watch a live dry-run validation.

import { Badge } from "@/components/ui/badge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Spinner } from "@/components/ui/spinner";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatMoney } from "@/lib/api";
import {
  DATE_FORMAT_OPTIONS,
  DECIMAL_OPTIONS,
  DELIMITER_OPTIONS,
  ENCODING_OPTIONS,
  NONE,
  OPTIONAL_FIELDS,
  type PreviewOut,
  type ValidateOut,
  type WizardConfig,
} from "./types";

/** formatMoney throws on invalid ISO codes; CSV currency cells are untrusted. */
function safeMoney(amount: string, currency: string | null): string {
  try {
    return formatMoney(amount, currency ?? "EUR");
  } catch {
    return currency ? `${amount} ${currency}` : amount;
  }
}

type StepMappingProps = {
  preview: PreviewOut;
  config: WizardConfig;
  validating: boolean;
  validation: ValidateOut | null;
  validationError: string | null;
  structureBusy: boolean;
  /** Patch mapping-level fields (mapping, formats, debit/credit switch). */
  onConfigPatch: (patch: Partial<WizardConfig>) => void;
  /** Map one target field to a source column (null clears it). */
  onFieldMap: (field: string, header: string | null) => void;
  /** Structure changes re-run /preview because headers may change. */
  onStructureChange: (patch: { encoding?: string; delimiter?: string; headerRow?: number }) => void;
};

/** Current mapping value for a field, shown as a plain string in the select. */
function mappedHeader(config: WizardConfig, field: string): string {
  const source = config.mapping[field];
  if (typeof source === "string") return source;
  return source?.[0] ?? "";
}

export function StepMapping({
  preview,
  config,
  validating,
  validation,
  validationError,
  structureBusy,
  onConfigPatch,
  onFieldMap,
  onStructureChange,
}: StepMappingProps) {
  // Unique non-empty headers (duplicates would collide as select values/keys).
  const headerOptions = [...new Set(preview.headers.filter(Boolean))];
  const isExcel = preview.encoding === null && preview.delimiter === null;
  const errorCount = validation
    ? Math.max(preview.total_rows - validation.valid_rows, validation.error_rows.length)
    : 0;

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle>Estructura del fichero</CardTitle>
          <CardDescription>
            {isExcel
              ? "Fichero Excel — codificación y separador no aplican."
              : "Detectada automáticamente; ajústala si la vista previa no cuadra."}
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-wrap items-end gap-4">
          {!isExcel && (
            <>
              <div className="space-y-1">
                <Label className="text-xs">Codificación</Label>
                <Select
                  value={config.encoding ?? ""}
                  onValueChange={(v) => onStructureChange({ encoding: v })}
                  disabled={structureBusy}
                >
                  <SelectTrigger size="sm" className="w-36">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {(config.encoding && !ENCODING_OPTIONS.includes(config.encoding)
                      ? [config.encoding, ...ENCODING_OPTIONS]
                      : ENCODING_OPTIONS
                    ).map((enc) => (
                      <SelectItem key={enc} value={enc}>
                        {enc}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-1">
                <Label className="text-xs">Separador</Label>
                <Select
                  value={config.delimiter ?? ""}
                  onValueChange={(v) => onStructureChange({ delimiter: v })}
                  disabled={structureBusy}
                >
                  <SelectTrigger size="sm" className="w-40">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {DELIMITER_OPTIONS.map((option) => (
                      <SelectItem key={option.value} value={option.value}>
                        {option.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </>
          )}
          <div className="space-y-1">
            <Label className="text-xs">Fila de cabecera</Label>
            <Input
              type="number"
              min={0}
              className="h-8 w-24"
              value={config.headerRow}
              disabled={structureBusy}
              onChange={(e) => {
                const n = Number(e.target.value);
                if (Number.isInteger(n) && n >= 0) onStructureChange({ headerRow: n });
              }}
            />
          </div>
          {structureBusy && <Spinner className="mb-2 size-4" />}
          <div className="mb-2 text-xs text-muted-foreground">
            {preview.total_rows} filas de datos detectadas
          </div>
          {/* When a file yields nothing, "0 filas" alone gives the user nothing
              to act on. Showing what each sheet actually holds tells them at a
              glance whether the export is empty or we read the wrong thing. */}
          {preview.total_rows === 0 && preview.sheets.length > 0 && (
            <div className="mt-3 rounded-md border border-dashed p-3 text-xs">
              <p className="mb-2 font-medium">Contenido del fichero Excel</p>
              <ul className="space-y-1 text-muted-foreground">
                {preview.sheets.map((sheet) => (
                  <li key={sheet.name}>
                    <span className="font-medium text-foreground">{sheet.name}</span>:{" "}
                    {sheet.rows} {sheet.rows === 1 ? "fila" : "filas"} · {sheet.columns}{" "}
                    {sheet.columns === 1 ? "columna" : "columnas"}
                    {sheet.first_row.length > 0 && (
                      <span className="block truncate">
                        Primera fila: {sheet.first_row.join(" · ")}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
              <p className="mt-2 text-muted-foreground">
                Si aquí ves filas pero arriba pone 0, ajusta la fila de cabecera. Si todas
                las hojas están vacías, el extracto no contiene movimientos.
              </p>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Mapeo de columnas</CardTitle>
          <CardDescription>
            Asigna a cada campo la columna del fichero. Fecha e importe son obligatorios.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-x-8 gap-y-3 md:grid-cols-2">
            <FieldRow label="Fecha *">
              <HeaderSelect
                headers={headerOptions}
                value={mappedHeader(config, "booking_date")}
                onChange={(h) => onFieldMap("booking_date", h)}
              />
            </FieldRow>

            {config.debitCredit ? (
              <>
                <FieldRow label="Debe (cargos) *">
                  <HeaderSelect
                    headers={headerOptions}
                    value={config.debitColumn}
                    onChange={(h) => onConfigPatch({ debitColumn: h ?? "" })}
                  />
                </FieldRow>
                <FieldRow label="Haber (abonos) *">
                  <HeaderSelect
                    headers={headerOptions}
                    value={config.creditColumn}
                    onChange={(h) => onConfigPatch({ creditColumn: h ?? "" })}
                  />
                </FieldRow>
              </>
            ) : (
              <FieldRow label="Importe *">
                <HeaderSelect
                  headers={headerOptions}
                  value={mappedHeader(config, "amount")}
                  onChange={(h) => onFieldMap("amount", h)}
                />
              </FieldRow>
            )}

            {OPTIONAL_FIELDS.map(({ field, label }) => (
              <FieldRow key={field} label={label}>
                <HeaderSelect
                  headers={headerOptions}
                  value={mappedHeader(config, field)}
                  onChange={(h) => onFieldMap(field, h)}
                />
              </FieldRow>
            ))}
          </div>

          <div className="flex items-center gap-2 border-t pt-3">
            <Switch
              id="debit-credit-switch"
              checked={config.debitCredit}
              onCheckedChange={(checked) => onConfigPatch({ debitCredit: checked })}
            />
            <Label htmlFor="debit-credit-switch" className="text-sm font-normal">
              Columnas Debe/Haber separadas (sin columna de importe con signo)
            </Label>
          </div>

          <div className="flex flex-wrap gap-4">
            <div className="space-y-1">
              <Label className="text-xs">Formato de fecha</Label>
              <Select
                value={config.dateFormat}
                onValueChange={(v) => onConfigPatch({ dateFormat: v })}
              >
                <SelectTrigger size="sm" className="w-56">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(DATE_FORMAT_OPTIONS.some((o) => o.value === config.dateFormat)
                    ? DATE_FORMAT_OPTIONS
                    : [{ value: config.dateFormat, label: config.dateFormat }, ...DATE_FORMAT_OPTIONS]
                  ).map((option) => (
                    <SelectItem key={option.value} value={option.value}>
                      {option.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label className="text-xs">Separador decimal</Label>
              <Select
                value={config.decimalSeparator}
                onValueChange={(v) => onConfigPatch({ decimalSeparator: v })}
              >
                <SelectTrigger size="sm" className="w-44">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {DECIMAL_OPTIONS.map((option) => (
                    <SelectItem key={option.value} value={option.value}>
                      {option.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            Vista previa
            {validating && <Spinner className="size-4" />}
          </CardTitle>
          <CardDescription>
            {validation ? (
              <span>
                <Badge variant="secondary" className="mr-1 bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-300">
                  {validation.valid_rows} válidas
                </Badge>
                ·
                <Badge
                  variant={errorCount > 0 ? "destructive" : "outline"}
                  className="ml-1"
                >
                  {errorCount} con error
                </Badge>
              </span>
            ) : (
              "Completa fecha e importe para validar el fichero."
            )}
          </CardDescription>
        </CardHeader>
        <CardContent>
          {validationError && (
            <Alert variant="destructive" className="mb-3">
              <AlertTitle>No se pudo validar</AlertTitle>
              <AlertDescription>{validationError}</AlertDescription>
            </Alert>
          )}
          {validation && (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Fecha</TableHead>
                  <TableHead className="text-right">Importe</TableHead>
                  <TableHead>Descripción</TableHead>
                  <TableHead>Contraparte</TableHead>
                  <TableHead>Divisa</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {validation.sample.map((row, index) => (
                  <TableRow
                    key={`ok-${index}`}
                    className="bg-green-50/60 hover:bg-green-50 dark:bg-green-950/20 dark:hover:bg-green-950/30"
                  >
                    <TableCell>{row.booking_date}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {safeMoney(row.amount, row.currency)}
                    </TableCell>
                    <TableCell className="max-w-64 truncate">{row.description ?? "—"}</TableCell>
                    <TableCell className="max-w-48 truncate">
                      {row.counterparty_name ?? "—"}
                    </TableCell>
                    <TableCell>{row.currency ?? "—"}</TableCell>
                  </TableRow>
                ))}
                {validation.error_rows.map((row) => (
                  <TableRow
                    key={`err-${row.row_number}`}
                    className="bg-red-50/60 hover:bg-red-50 dark:bg-red-950/20 dark:hover:bg-red-950/30"
                  >
                    <TableCell className="text-destructive" colSpan={5}>
                      Fila {row.row_number}: {row.error}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function FieldRow({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <Label className="shrink-0 text-sm font-normal">{label}</Label>
      {children}
    </div>
  );
}

function HeaderSelect({
  headers,
  value,
  onChange,
}: {
  headers: string[];
  value: string; // "" = unmapped
  onChange: (header: string | null) => void;
}) {
  // A previously mapped header may no longer exist after a structure change;
  // include it so the select still renders its value.
  const options = value && !headers.includes(value) ? [value, ...headers] : headers;
  return (
    <Select
      value={value === "" ? NONE : value}
      onValueChange={(v) => onChange(v === NONE ? null : v)}
    >
      <SelectTrigger size="sm" className="w-52">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={NONE}>—</SelectItem>
        {options.map((header) => (
          <SelectItem key={header} value={header}>
            {header}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
