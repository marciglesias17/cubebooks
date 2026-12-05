"use client";

// Bank statement import wizard (3 steps): file & account -> column mapping
// with live dry-run validation -> confirm & commit. Backend endpoints live in
// backend/app/modules/banking/wizard.py. All state is client-side; the File
// object is kept and re-sent on every /validate and /commit call.

import { useCallback, useEffect, useEffectEvent, useState } from "react";
import { toast } from "sonner";
import { Check } from "lucide-react";
import { api, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { StepFile } from "./step-file";
import { StepMapping } from "./step-mapping";
import { StepConfirm } from "./step-confirm";
import {
  NONE,
  buildImportForm,
  configComplete,
  type Account,
  type CommitOut,
  type ImportProfile,
  type PreviewOut,
  type ValidateOut,
  type WizardConfig,
} from "./types";

const STEPS = [
  { number: 1, label: "Fichero y cuenta" },
  { number: 2, label: "Mapeo" },
  { number: 3, label: "Confirmar" },
] as const;

function configFromSuggestions(preview: PreviewOut): WizardConfig {
  const s = preview.suggestions;
  return {
    encoding: preview.encoding,
    delimiter: preview.delimiter,
    skipRows: 0,
    headerRow: preview.header_row,
    mapping: { ...s.mapping },
    dateFormat: s.date_format,
    decimalSeparator: s.decimal_separator,
    debitCredit: s.debit_credit_mode,
    debitColumn: s.debit_column ?? "",
    creditColumn: s.credit_column ?? "",
  };
}

// Wizard-saved profiles absorb the header offset into skip_rows (see backend
// commit): replaying one means "skip N rows, the next row is the header".
function configFromProfile(profile: ImportProfile, preview: PreviewOut): WizardConfig {
  return {
    encoding: preview.encoding,
    delimiter: preview.delimiter,
    skipRows: profile.skip_rows,
    headerRow: 0,
    mapping: { ...profile.column_mapping },
    dateFormat: profile.date_format,
    decimalSeparator: profile.decimal_separator,
    debitCredit: false,
    debitColumn: "",
    creditColumn: "",
  };
}

// After a structure change the headers may differ: keep user picks that still
// exist and fill the gaps from the fresh suggestions.
function mergeAfterRestructure(prev: WizardConfig, preview: PreviewOut): WizardConfig {
  const headers = new Set(preview.headers.filter(Boolean));
  const stillValid = (source: string | string[] | undefined) =>
    typeof source === "string" ? headers.has(source) : Boolean(source?.every((h) => headers.has(h)));

  const mapping: Record<string, string | string[]> = {};
  for (const [field, source] of Object.entries(prev.mapping)) {
    if (stillValid(source)) mapping[field] = source;
  }
  for (const [field, source] of Object.entries(preview.suggestions.mapping)) {
    if (!(field in mapping)) mapping[field] = source;
  }
  return {
    ...prev,
    encoding: preview.encoding,
    delimiter: preview.delimiter,
    headerRow: preview.header_row,
    mapping,
    debitColumn: headers.has(prev.debitColumn)
      ? prev.debitColumn
      : (preview.suggestions.debit_column ?? ""),
    creditColumn: headers.has(prev.creditColumn)
      ? prev.creditColumn
      : (preview.suggestions.credit_column ?? ""),
  };
}

export function ImportWizard() {
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [profiles, setProfiles] = useState<ImportProfile[]>([]);
  const [accountId, setAccountId] = useState("");
  const [profileId, setProfileId] = useState(NONE);

  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<PreviewOut | null>(null);
  const [config, setConfig] = useState<WizardConfig | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);

  const [validation, setValidation] = useState<ValidateOut | null>(null);
  const [validating, setValidating] = useState(false);
  const [validationError, setValidationError] = useState<string | null>(null);

  const [committing, setCommitting] = useState(false);
  const [commitError, setCommitError] = useState<{ conflict: boolean; message: string } | null>(null);
  const [result, setResult] = useState<CommitOut | null>(null);

  const profileInUse = profileId !== NONE ? profiles.find((p) => p.id === profileId) : undefined;

  const loadCatalogs = useCallback(() => {
    api<Account[]>("/banking/accounts").then(setAccounts).catch(console.error);
    api<ImportProfile[]>("/banking/profiles").then(setProfiles).catch(console.error);
  }, []);

  useEffect(loadCatalogs, [loadCatalogs]);

  /** Upload + auto-detect. With a profile: apply its config and skip mapping. */
  async function startPreview(picked: File, withProfileId: string) {
    const profile = profiles.find((p) => p.id === withProfileId);
    setFile(picked);
    setValidation(null);
    setValidationError(null);
    setCommitError(null);
    setResult(null);
    setPreviewBusy(true);
    const form = new FormData();
    form.append("file", picked);
    if (profile) {
      form.append("encoding", profile.encoding);
      form.append("delimiter", profile.delimiter);
      form.append("skip_rows", String(profile.skip_rows));
      form.append("header_row", "0");
    }
    try {
      const res = await api<PreviewOut>("/banking/import/preview", {
        method: "POST",
        body: form,
      });
      setPreview(res);
      setConfig(profile ? configFromProfile(profile, res) : configFromSuggestions(res));
      setStep(profile ? 3 : 2);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error analizando el fichero");
      setFile(null);
      setPreview(null);
      setConfig(null);
      setStep(1);
    } finally {
      setPreviewBusy(false);
    }
  }

  /** Encoding/delimiter/header-row edits re-run /preview (headers may change). */
  async function restructure(patch: { encoding?: string; delimiter?: string; headerRow?: number }) {
    if (!file || !config) return;
    const encoding = patch.encoding ?? config.encoding;
    const delimiter = patch.delimiter ?? config.delimiter;
    const headerRow = patch.headerRow ?? config.headerRow;
    const form = new FormData();
    form.append("file", file);
    if (encoding) form.append("encoding", encoding);
    if (delimiter) form.append("delimiter", delimiter);
    form.append("header_row", String(headerRow));
    setPreviewBusy(true);
    try {
      const res = await api<PreviewOut>("/banking/import/preview", {
        method: "POST",
        body: form,
      });
      setPreview(res);
      setConfig((prev) => (prev ? mergeAfterRestructure(prev, res) : prev));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error analizando el fichero");
    } finally {
      setPreviewBusy(false);
    }
  }

  // Called from the validation effect below without making the effect
  // re-run whenever the handler it wraps is recreated.
  const fallBackToManualMapping = useEffectEvent(() => switchToManualMapping());

  // Live dry-run validation, debounced on any config change.
  useEffect(() => {
    if (!file || !config || result) return;
    let cancelled = false;
    const timer = setTimeout(async () => {
      if (!configComplete(config)) {
        setValidation(null);
        setValidationError(null);
        return;
      }
      setValidating(true);
      try {
        const res = await api<ValidateOut>("/banking/import/validate", {
          method: "POST",
          body: buildImportForm(file, config),
        });
        if (!cancelled) {
          setValidation(res);
          setValidationError(null);
          // A saved profile that doesn't fit the file yields 0 valid rows and
          // would dead-end at confirm. Drop it and fall back to auto-detected
          // manual mapping so the user is never stuck (the generic profile vs
          // an Andorran bank's Catalan columns is the classic case).
          if (
            res.valid_rows === 0 &&
            profileId !== NONE &&
            step === 3 &&
            preview &&
            preview.total_rows > 0
          ) {
            toast.info(
              "El perfil no encajaba con este fichero; detectamos las columnas automáticamente.",
            );
            fallBackToManualMapping();
          }
        }
      } catch (err) {
        if (!cancelled) {
          setValidation(null);
          setValidationError(err instanceof ApiError ? err.message : "Error de red");
        }
      } finally {
        if (!cancelled) setValidating(false);
      }
    }, 500);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [file, config, result, profileId, step, preview]);

  async function commit(saveProfileName: string) {
    if (!file || !config || !accountId) return;
    setCommitting(true);
    setCommitError(null);
    const form = buildImportForm(file, config);
    form.append("account_id", accountId);
    if (saveProfileName.trim()) form.append("save_profile_name", saveProfileName.trim());
    try {
      const res = await api<CommitOut>("/banking/import/commit", {
        method: "POST",
        body: form,
      });
      setResult(res);
      if (res.profile_id) loadCatalogs(); // the new profile is selectable next time
    } catch (err) {
      if (err instanceof ApiError) {
        setCommitError({ conflict: err.status === 409, message: err.message });
      } else {
        setCommitError({ conflict: false, message: "Error de red" });
      }
    } finally {
      setCommitting(false);
    }
  }

  function reset() {
    setStep(1);
    setFile(null);
    setPreview(null);
    setConfig(null);
    setValidation(null);
    setValidationError(null);
    setCommitError(null);
    setResult(null);
  }

  function goTo(target: 1 | 2 | 3) {
    if (result || target >= step) return;
    if (target === 2 && profileInUse) return; // mapping was skipped
    setCommitError(null);
    setStep(target);
  }

  /** Escape hatch when a saved profile does not fit the file (e.g. the generic
   *  profile against a bank with differently-named columns → 0 valid rows):
   *  drop the profile and go to manual mapping seeded with auto-detection. */
  function switchToManualMapping() {
    if (!preview) return;
    setProfileId(NONE);
    setConfig(configFromSuggestions(preview));
    setCommitError(null);
    setStep(2);
  }

  return (
    <div className="max-w-4xl space-y-6">
      {/* Stepper header */}
      <ol className="flex items-center gap-2">
        {STEPS.map((item, index) => {
          const done = step > item.number || Boolean(result);
          const active = step === item.number && !result;
          const skipped = item.number === 2 && Boolean(profileInUse);
          const clickable = item.number < step && !result && !skipped;
          return (
            <li key={item.number} className="flex items-center gap-2">
              {index > 0 && <div className="h-px w-8 bg-border sm:w-12" />}
              <button
                type="button"
                onClick={() => goTo(item.number)}
                disabled={!clickable}
                className={cn(
                  "flex items-center gap-2",
                  clickable ? "cursor-pointer" : "cursor-default",
                )}
              >
                <span
                  className={cn(
                    "flex size-7 items-center justify-center rounded-full border text-xs font-semibold",
                    active && "border-primary bg-primary text-primary-foreground",
                    done && !skipped && "border-primary text-primary",
                    !active && (!done || skipped) && "text-muted-foreground",
                  )}
                >
                  {done && !skipped ? <Check className="size-4" /> : item.number}
                </span>
                <span
                  className={cn(
                    "hidden text-sm sm:inline",
                    active ? "font-medium" : "text-muted-foreground",
                  )}
                >
                  {item.label}
                  {skipped && step >= 3 && (
                    <span className="ml-1 text-xs">(perfil)</span>
                  )}
                </span>
              </button>
            </li>
          );
        })}
      </ol>

      {step === 1 && (
        <>
          <StepFile
            accounts={accounts}
            profiles={profiles}
            accountId={accountId}
            onAccountChange={setAccountId}
            onAccountCreated={(account) => {
              setAccounts((prev) => [...prev, account]);
              setAccountId(account.id);
            }}
            profileId={profileId}
            onProfileChange={(id) => {
              setProfileId(id);
              // Re-run detection with the new profile if a file is already picked.
              if (file) void startPreview(file, id);
            }}
            fileName={file?.name ?? null}
            busy={previewBusy}
            onFile={(picked) => void startPreview(picked, profileId)}
          />
          {/* Returning from a later step keeps the analyzed file around. */}
          {file && config && !previewBusy && (
            <div className="flex justify-end">
              <Button onClick={() => setStep(profileInUse ? 3 : 2)} disabled={!accountId}>
                Continuar
              </Button>
            </div>
          )}
        </>
      )}

      {step === 2 && preview && config && (
        <>
          <StepMapping
            preview={preview}
            config={config}
            validating={validating}
            validation={validation}
            validationError={validationError}
            structureBusy={previewBusy}
            onConfigPatch={(patch) => setConfig((prev) => (prev ? { ...prev, ...patch } : prev))}
            onFieldMap={(field, header) =>
              setConfig((prev) => {
                if (!prev) return prev;
                const mapping = { ...prev.mapping };
                if (header === null) delete mapping[field];
                else mapping[field] = header;
                return { ...prev, mapping };
              })
            }
            onStructureChange={(patch) => void restructure(patch)}
          />
          <div className="flex justify-between">
            <Button variant="outline" onClick={() => setStep(1)}>
              Atrás
            </Button>
            <Button onClick={() => setStep(3)} disabled={!configComplete(config) || previewBusy}>
              Continuar
            </Button>
          </div>
        </>
      )}

      {step === 3 && file && preview && config && (
        <>
          <StepConfirm
            account={accounts.find((a) => a.id === accountId)}
            file={file}
            profileName={profileInUse?.name ?? null}
            totalRows={preview.total_rows}
            validation={validation}
            validating={validating}
            debitCredit={config.debitCredit}
            committing={committing}
            commitError={commitError}
            result={result}
            onCommit={(name) => void commit(name)}
            onReset={reset}
          />
          {!result && (
            <div className="flex flex-wrap gap-2">
              <Button
                variant="outline"
                onClick={() => {
                  setCommitError(null);
                  setStep(profileInUse ? 1 : 2);
                }}
              >
                Atrás
              </Button>
              {profileInUse && (
                <Button variant="outline" onClick={switchToManualMapping}>
                  Mapear columnas manualmente
                </Button>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
