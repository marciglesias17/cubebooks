"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { usePathname, useRouter } from "next/navigation";
import { MoreHorizontal } from "lucide-react";
import { toast } from "sonner";
import { api, patch, post, put, ApiError } from "@/lib/api";
import { fullNavigate } from "@/lib/navigate";
import { DataTable, type Column } from "@/components/app/data-table";
import { LongText } from "@/components/app/long-text";
import { McpSettings } from "@/components/app/mcp-settings";
import { PdfDialog, type PdfTarget } from "@/components/app/pdf-dialog";
import { useTouchViewer } from "@/components/app/pdf-viewer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { InputOTP, InputOTPGroup, InputOTPSlot } from "@/components/ui/input-otp";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";

type Company = {
  legal_name: string; tax_id: string; address: string; country: string;
  email: string; phone: string; bank_details: string;
  base_currency: string; invoice_footer: string; pdf_accent_color: string;
};
type AISettings = {
  model: string; monthly_budget_eur: number;
  confidence_review_threshold: number; extra_instructions: string;
  auto_approve_enabled: boolean; auto_approve_min_confidence: number;
};
type ReconSettings = {
  date_window_days: number; amount_tolerance_abs: number; amount_tolerance_pct: number;
  fuzzy_auto_threshold: number; fuzzy_margin: number; suggest_threshold: number;
  detect_transfers: boolean; group_matching: boolean; match_settled: boolean;
};
type ReconToggleKey = "detect_transfers" | "group_matching" | "match_settled";
type AccountantExport = {
  enabled: boolean; day_of_month: number; send_hour: number;
  recipients: string[]; include_sales: boolean; include_purchases: boolean;
  period: string; file_format: string;
};
type SmtpAccount = {
  id: string; name: string; host: string; port: number; use_tls: boolean;
  username: string; from_addr: string; reply_to: string | null;
  is_default: boolean; active: boolean;
};
type ImapAccount = {
  id: string; name: string; host: string; port: number; auth_kind: string;
  username: string; folder_inbox: string;
  poll_seconds: number; active: boolean; invoice_aliases: string[];
};
type Flag = { key: string; enabled: boolean };
type PdfTemplate = {
  id: string; name: string; html: string; css: string;
  version: number; is_default: boolean; active: boolean;
};
/** Editor working copy: id === null means "create new template". */
type TemplateDraft = {
  id: string | null; name: string; html: string; css: string;
  is_default: boolean; active: boolean;
};

function useSetting<T>(key: string): [T | null, (v: T) => void, () => Promise<void>] {
  const [value, setValue] = useState<T | null>(null);
  useEffect(() => {
    api<{ value: T }>(`/settings/values/${key}`).then((r) => setValue(r.value)).catch(console.error);
  }, [key]);
  const save = async () => {
    if (value == null) return;
    try {
      await put(`/settings/values/${key}`, value);
      toast.success("Guardado");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  };
  return [value, setValue, save];
}

const subscribeNever = () => () => {};

/** True on touch devices that expose the native share sheet (iPhone, iPad,
 * Android). Desktop browsers keep the copy/download flows untouched. */
function useTouchShare(): boolean {
  return useSyncExternalStore(
    subscribeNever,
    () =>
      typeof navigator.share === "function" &&
      window.matchMedia("(pointer: coarse)").matches,
    () => false,
  );
}

/** Open the native share sheet. Returns false when it could not be shown, so
 * the caller can fall back; a sheet the user dismissed counts as handled. */
async function shareNative(data: ShareData): Promise<boolean> {
  try {
    await navigator.share(data);
    return true;
  } catch (err) {
    return err instanceof DOMException && err.name === "AbortError";
  }
}

// Native <select>: 16px text below md, otherwise iOS zooms the page on focus.
const NATIVE_SELECT_CLASS =
  "h-9 w-full rounded-md border bg-transparent px-3 text-base md:text-sm";

// Each tab is addressable at /settings/<slug>; the order here is the tab order.
// The first entry is the default rendered at the bare /settings URL.
const SETTINGS_TABS = [
  { slug: "empresa", label: "Empresa", Content: CompanyTab },
  { slug: "facturas", label: "Facturas", Content: InvoicesTab },
  { slug: "impuestos", label: "Impuestos y series", Content: CatalogTab },
  { slug: "usuarios", label: "Usuarios", Content: UsersTab },
  { slug: "mi-cuenta", label: "Mi cuenta", Content: AccountTab },
  { slug: "email", label: "Email", Content: EmailTab },
  { slug: "ia", label: "IA", Content: AITab },
  { slug: "conciliacion", label: "Conciliación", Content: ReconTab },
  { slug: "gestoria", label: "Gestoría", Content: AccountantExportTab },
  { slug: "asistentes", label: "Asistentes IA", Content: McpSettings },
  { slug: "modulos", label: "Módulos", Content: FlagsTab },
] as const;

const DEFAULT_TAB = SETTINGS_TABS[0].slug;

export default function SettingsPage() {
  const pathname = usePathname();
  const router = useRouter();
  // The active tab is the last path segment; a bare /settings (or an unknown
  // slug) falls back to the first tab.
  const segment = pathname.replace(/^\/settings\/?/, "");
  const active = SETTINGS_TABS.some((t) => t.slug === segment) ? segment : DEFAULT_TAB;

  // The strip overflows on a phone: keep the active tab centred and fade the
  // right edge while there is more to scroll to.
  const stripRef = useRef<HTMLDivElement>(null);
  const [moreTabs, setMoreTabs] = useState(false);
  const updateMoreTabs = useCallback(() => {
    const strip = stripRef.current;
    if (!strip) return;
    setMoreTabs(strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 4);
  }, []);
  useEffect(() => {
    const strip = stripRef.current;
    if (!strip) return;
    // Scroll the strip itself instead of scrollIntoView(), which could also
    // move the page. A no-op when every tab fits (desktop).
    const tab = strip.querySelector<HTMLElement>('[role="tab"][data-state="active"]');
    if (tab) {
      const stripBox = strip.getBoundingClientRect();
      const tabBox = tab.getBoundingClientRect();
      strip.scrollLeft += tabBox.left - stripBox.left - (stripBox.width - tabBox.width) / 2;
    }
    const observer = new ResizeObserver(updateMoreTabs);
    observer.observe(strip);
    return () => observer.disconnect();
  }, [active, updateMoreTabs]);

  return (
    <div className="space-y-4">
      <h1 className="text-2xl font-bold">Configuración</h1>
      <Tabs
        value={active}
        onValueChange={(slug) =>
          router.push(slug === DEFAULT_TAB ? "/settings" : `/settings/${slug}`)
        }
      >
        <div className="relative -mx-1">
          <div ref={stripRef} onScroll={updateMoreTabs} className="overflow-x-auto px-1">
            <TabsList className="w-max">
              {SETTINGS_TABS.map((t) => (
                <TabsTrigger key={t.slug} value={t.slug} className="max-md:px-3">
                  {t.label}
                </TabsTrigger>
              ))}
            </TabsList>
          </div>
          {moreTabs && (
            <div
              aria-hidden
              className="pointer-events-none absolute inset-y-0 right-0 w-10 bg-linear-to-l from-background to-transparent md:hidden"
            />
          )}
        </div>
        {SETTINGS_TABS.map(({ slug, Content }) => (
          <TabsContent key={slug} value={slug}><Content /></TabsContent>
        ))}
      </Tabs>
    </div>
  );
}

function Field({
  label, value, onChange, type = "text", inputMode, autoCapitalize, autoCorrect,
}: {
  label: string; value: string | number; onChange: (v: string) => void; type?: string;
  // On-screen keyboard hints; they change nothing with a hardware keyboard.
  inputMode?: React.ComponentProps<"input">["inputMode"];
  autoCapitalize?: React.ComponentProps<"input">["autoCapitalize"];
  autoCorrect?: "on" | "off";
}) {
  return (
    <div className="space-y-1">
      <Label>{label}</Label>
      <Input
        type={type}
        inputMode={inputMode}
        autoCapitalize={autoCapitalize}
        autoCorrect={autoCorrect}
        // Identifiers and hosts must not be spell-checked or "fixed" either.
        spellCheck={autoCorrect === "off" ? false : undefined}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
    </div>
  );
}

function CompanyTab() {
  const [company, setCompany, save] = useSetting<Company>("company");
  if (!company) return null;
  return (
    <div className="max-w-2xl space-y-4">
    <Card>
      <CardHeader><CardTitle>Datos de la empresa</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <Field label="Razón social" value={company.legal_name}
          onChange={(v) => setCompany({ ...company, legal_name: v })} />
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Field label="NRT" value={company.tax_id}
            autoCapitalize="characters" autoCorrect="off"
            onChange={(v) => setCompany({ ...company, tax_id: v })} />
          <Field label="País" value={company.country}
            autoCapitalize="characters" autoCorrect="off"
            onChange={(v) => setCompany({ ...company, country: v.toUpperCase() })} />
          <Field label="Divisa base" value={company.base_currency}
            autoCapitalize="characters" autoCorrect="off"
            onChange={(v) => setCompany({ ...company, base_currency: v.toUpperCase() })} />
        </div>
        <Field label="Dirección" value={company.address}
          onChange={(v) => setCompany({ ...company, address: v })} />
        <div className="grid grid-cols-2 gap-3">
          <Field label="Email" type="email" value={company.email ?? ""}
            autoCapitalize="none" autoCorrect="off"
            onChange={(v) => setCompany({ ...company, email: v })} />
          <Field label="Teléfono" type="tel" value={company.phone ?? ""}
            onChange={(v) => setCompany({ ...company, phone: v })} />
        </div>
        <div className="space-y-1">
          <Label>Datos bancarios (factura)</Label>
          <Textarea value={company.bank_details ?? ""}
            placeholder={"Titular: …\nIBAN: …\nBIC: …"}
            onChange={(e) => setCompany({ ...company, bank_details: e.target.value })} />
        </div>
        <div className="space-y-1">
          <Label>Pie de factura</Label>
          <Textarea value={company.invoice_footer}
            onChange={(e) => setCompany({ ...company, invoice_footer: e.target.value })} />
        </div>
        <div className="space-y-1">
          <Label>Color de acento en PDFs</Label>
          <div className="flex items-center gap-2">
            <input
              type="color"
              value={company.pdf_accent_color || "#1a3a6b"}
              onChange={(e) => setCompany({ ...company, pdf_accent_color: e.target.value })}
              className="h-9 w-14 cursor-pointer rounded border"
            />
            <Input className="w-32" value={company.pdf_accent_color || ""}
              onChange={(e) => setCompany({ ...company, pdf_accent_color: e.target.value })} />
          </div>
        </div>
        <Button onClick={save}>Guardar</Button>
      </CardContent>
    </Card>
    <DangerZoneCard />
    </div>
  );
}

/** Delete the active organization: admin-only, type-the-name confirmation. */
function DangerZoneCard() {
  const [me, setMe] = useState<{
    role: string;
    active_organization_id: string | null;
    organizations: { id: string; name: string }[];
  } | null>(null);
  const [open, setOpen] = useState(false);
  const [confirmation, setConfirmation] = useState("");
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    api<typeof me>("/auth/me").then(setMe).catch(console.error);
  }, []);

  if (!me || me.role !== "admin") return null;
  const active = me.organizations.find((o) => o.id === me.active_organization_id);
  if (!active) return null;
  const onlyOrg = me.organizations.length <= 1;

  async function destroy() {
    setDeleting(true);
    try {
      await api(`/orgs/${active!.id}`, { method: "DELETE" });
      toast.success(`Organización «${active!.name}» eliminada`);
      fullNavigate("/");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
      setDeleting(false);
    }
  }

  return (
    <Card className="border-destructive/40">
      <CardHeader>
        <CardTitle className="text-destructive">Zona de peligro</CardTitle>
      </CardHeader>
      <CardContent className="flex items-center justify-between gap-4">
        <p className="text-sm text-muted-foreground">
          Elimina <strong>{active.name}</strong> con todos sus datos: facturas,
          contactos, bancos, contabilidad y usuarios asociados. No se puede deshacer.
        </p>
        <Button
          variant="destructive"
          disabled={onlyOrg}
          title={onlyOrg ? "No puedes eliminar tu única organización" : undefined}
          onClick={() => {
            setConfirmation("");
            setOpen(true);
          }}
        >
          Eliminar organización
        </Button>
      </CardContent>

      {open && (
        <Dialog open onOpenChange={setOpen}>
          <DialogContent className="sm:max-w-md">
            <DialogHeader>
              <DialogTitle>Eliminar «{active.name}»</DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              <p className="text-sm text-muted-foreground">
                Se borrarán permanentemente todos los datos de la organización.
                Escribe <strong>{active.name}</strong> para confirmar.
              </p>
              <Input
                value={confirmation}
                onChange={(e) => setConfirmation(e.target.value)}
                placeholder={active.name}
              />
              <Button
                variant="destructive"
                className="w-full"
                disabled={confirmation !== active.name || deleting}
                onClick={destroy}
              >
                {deleting ? "Eliminando…" : "Eliminar definitivamente"}
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      )}
    </Card>
  );
}

function InvoicesTab() {
  return (
    <div className="max-w-4xl space-y-4">
      <LogoCard />
      <PdfTemplatesCard />
    </div>
  );
}

function LogoCard() {
  // Bump the version to cache-bust the <img> after each upload.
  const [logoVersion, setLogoVersion] = useState(0);
  const [logoMissing, setLogoMissing] = useState(false);
  const [uploading, setUploading] = useState(false);

  async function upload(file: File) {
    const form = new FormData();
    form.append("file", file);
    setUploading(true);
    try {
      await api<{ ok: boolean; document_id: string }>("/settings/company/logo", {
        method: "POST",
        body: form,
      });
      toast.success("Logo actualizado");
      setLogoMissing(false);
      setLogoVersion((v) => v + 1);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setUploading(false);
    }
  }

  return (
    <Card>
      <CardHeader><CardTitle>Logo</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {logoMissing ? (
          <p className="text-sm text-muted-foreground">
            Aún no hay logo. Sube una imagen para mostrarla en las facturas.
          </p>
        ) : (
          // Dynamic same-origin backend asset; next/image adds nothing here.
          // eslint-disable-next-line @next/next/no-img-element
          <img
            key={logoVersion}
            src={`/api/settings/company/logo?v=${logoVersion}`}
            alt="Logo de la empresa"
            className="max-h-24 rounded-lg border bg-white p-2"
            onError={() => setLogoMissing(true)}
          />
        )}
        <div className="max-w-sm space-y-1">
          {/* label htmlFor opens the native picker with zero JS dependencies */}
          <input
            id="company-logo-file"
            type="file"
            accept="image/*"
            className="sr-only"
            disabled={uploading}
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) upload(file);
              e.target.value = ""; // allow re-selecting the same file
            }}
          />
          <Button asChild variant="outline" disabled={uploading}>
            <label htmlFor="company-logo-file" className="cursor-pointer">
              {uploading ? "Subiendo…" : "Subir nuevo logo"}
            </label>
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function PdfTemplatesCard() {
  const [templates, setTemplates] = useState<PdfTemplate[]>([]);
  const [loading, setLoading] = useState(true);
  const [draft, setDraft] = useState<TemplateDraft | null>(null);
  const [saving, setSaving] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  // The rendered preview, kept as a blob URL for the in-app viewer. A new tab
  // is not an option: window.open() after an await is blocked by Safari and
  // does nothing in an installed (standalone) app.
  const [preview, setPreview] = useState<PdfTarget>(null);
  const touch = useTouchViewer();
  const previewUrl = preview?.url;
  // Release the blob when the preview is replaced, closed, or on unmount.
  useEffect(() => {
    if (!previewUrl) return;
    return () => URL.revokeObjectURL(previewUrl);
  }, [previewUrl]);

  const refresh = useCallback(() => {
    api<PdfTemplate[]>("/settings/pdf-templates")
      .then(setTemplates)
      .catch(console.error)
      .finally(() => setLoading(false));
  }, []);
  useEffect(refresh, [refresh]);

  async function openPreview(html: string, css: string, title: string) {
    setPreviewing(true);
    try {
      // Non-JSON responses come back as the raw Response object.
      const res = await post<Response>("/settings/pdf-templates/preview", { html, css });
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      if (!touch) {
        // Desktop: the browser's own viewer in a new tab, as always.
        window.open(url, "_blank");
        // Release the blob once the new tab has had time to load it.
        setTimeout(() => URL.revokeObjectURL(url), 60_000);
        return;
      }
      // A phone cannot open a tab after an await: show it in the viewer.
      setPreview({ url, title });
    } catch (err) {
      // Local dev without WeasyPrint system libs returns 422 — surface it as a toast.
      toast.error(err instanceof ApiError ? err.message : "Error al generar la vista previa");
    } finally {
      setPreviewing(false);
    }
  }

  async function previewActive() {
    // Prefer the default active template; fall back to any active one.
    const active =
      templates.find((t) => t.active && t.is_default) ?? templates.find((t) => t.active);
    if (active) {
      await openPreview(active.html, active.css, `Vista previa · ${active.name}`);
      return;
    }
    // No usable template yet: preview the built-in defaults instead.
    try {
      const defaults = await api<{ html: string; css: string }>("/settings/pdf-templates/defaults");
      await openPreview(defaults.html, defaults.css, "Vista previa · plantilla integrada");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  async function newTemplate() {
    try {
      const defaults = await api<{ html: string; css: string }>("/settings/pdf-templates/defaults");
      setDraft({
        id: null,
        name: "",
        html: defaults.html,
        css: defaults.css,
        is_default: templates.length === 0,
        active: true,
      });
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  async function saveDraft() {
    if (!draft) return;
    const body = {
      name: draft.name,
      html: draft.html,
      css: draft.css,
      is_default: draft.is_default,
      active: draft.active,
    };
    setSaving(true);
    try {
      if (draft.id) await put(`/settings/pdf-templates/${draft.id}`, body);
      else await post("/settings/pdf-templates", body);
      toast.success("Plantilla guardada");
      setDraft(null);
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setSaving(false);
    }
  }

  const columns: Column<PdfTemplate>[] = [
    {
      key: "name",
      label: "Nombre",
      render: (t) => (
        <span className="font-medium">
          <LongText text={t.name} className="max-w-44 lg:max-w-96" />
        </span>
      ),
    },
    { key: "version", label: "Versión", className: "w-24", render: (t) => `v${t.version}` },
    {
      key: "state",
      label: "Estado",
      className: "w-40",
      render: (t) => (
        <div className="flex gap-1">
          {t.is_default && <Badge variant="secondary">defecto</Badge>}
          {t.active ? <Badge>activa</Badge> : <Badge variant="outline">inactiva</Badge>}
        </div>
      ),
    },
  ];

  return (
    <Card>
      <CardHeader>
        <CardTitle>Plantillas PDF</CardTitle>
        <CardAction className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={previewing || loading} onClick={previewActive}>
            Vista previa de la plantilla activa
          </Button>
          <Button size="sm" onClick={newTemplate}>Nueva plantilla</Button>
        </CardAction>
      </CardHeader>
      <CardContent>
        <DataTable
          columns={columns}
          rows={templates}
          loading={loading}
          emptyText="Sin plantillas — se usa la plantilla integrada"
          onRowClick={(t) =>
            setDraft({
              id: t.id, name: t.name, html: t.html, css: t.css,
              is_default: t.is_default, active: t.active,
            })
          }
        />
      </CardContent>

      <Dialog open={draft !== null} onOpenChange={(open) => { if (!open) setDraft(null); }}>
        <DialogContent className="sm:max-w-6xl">
          <DialogHeader>
            <DialogTitle>{draft?.id ? "Editar plantilla" : "Nueva plantilla"}</DialogTitle>
          </DialogHeader>
          {draft && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-end gap-4">
                <div className="flex-1 space-y-1">
                  <Label htmlFor="tpl-name">Nombre</Label>
                  <Input
                    id="tpl-name"
                    value={draft.name}
                    onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                  />
                </div>
                <div className="flex items-center gap-2 pb-2">
                  <Switch
                    id="tpl-default"
                    checked={draft.is_default}
                    onCheckedChange={(checked) => setDraft({ ...draft, is_default: checked })}
                  />
                  <Label htmlFor="tpl-default">Por defecto</Label>
                </div>
                <div className="flex items-center gap-2 pb-2">
                  <Switch
                    id="tpl-active"
                    checked={draft.active}
                    onCheckedChange={(checked) => setDraft({ ...draft, active: checked })}
                  />
                  <Label htmlFor="tpl-active">Activa</Label>
                </div>
              </div>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div className="space-y-1">
                  <Label htmlFor="tpl-html">HTML</Label>
                  <Textarea
                    id="tpl-html"
                    className="h-[30dvh] field-sizing-fixed resize-none font-mono md:h-[55vh]"
                    spellCheck={false}
                    autoCapitalize="none"
                    autoCorrect="off"
                    value={draft.html}
                    onChange={(e) => setDraft({ ...draft, html: e.target.value })}
                  />
                </div>
                <div className="space-y-1">
                  <Label htmlFor="tpl-css">CSS</Label>
                  <Textarea
                    id="tpl-css"
                    className="h-[30dvh] field-sizing-fixed resize-none font-mono md:h-[55vh]"
                    spellCheck={false}
                    autoCapitalize="none"
                    autoCorrect="off"
                    value={draft.css}
                    onChange={(e) => setDraft({ ...draft, css: e.target.value })}
                  />
                </div>
              </div>
            </div>
          )}
          <DialogFooter>
            <Button
              variant="outline"
              disabled={previewing || !draft}
              onClick={() =>
                draft &&
                openPreview(
                  draft.html,
                  draft.css,
                  draft.name.trim() ? `Vista previa · ${draft.name.trim()}` : "Vista previa",
                )}
            >
              Vista previa
            </Button>
            <Button disabled={saving || !draft?.name.trim()} onClick={saveDraft}>
              Guardar
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* After the editor dialog so it stacks on top when opened from it. */}
      <PdfDialog
        target={preview}
        onClose={() => {
          if (preview) URL.revokeObjectURL(preview.url);
          setPreview(null);
        }}
      />
    </Card>
  );
}

function EmailTab() {
  // Single account each: the [0] row (if any) is edited in place. Empty string
  // in the password/secret field means "keep the stored secret" on save.
  const [smtp, setSmtp] = useState<SmtpAccount | null>(null);
  const [imap, setImap] = useState<ImapAccount | null>(null);
  const [smtpForm, setSmtpForm] = useState({
    name: "", host: "", port: "587", username: "", password: "", from_addr: "",
  });
  const [imapForm, setImapForm] = useState({
    name: "", host: "", username: "", secret: "", aliases: "",
  });
  const [smtpBusy, setSmtpBusy] = useState(false);
  const [imapBusy, setImapBusy] = useState(false);

  const refresh = useCallback(() => {
    api<SmtpAccount[]>("/settings/smtp").then((rows) => {
      const row = rows[0] ?? null;
      setSmtp(row);
      // Prepopulate from the stored row; leave the password blank so a save
      // without retyping it preserves the encrypted secret on the backend.
      if (row) {
        setSmtpForm({
          name: row.name, host: row.host, port: String(row.port),
          username: row.username, password: "", from_addr: row.from_addr,
        });
      }
    }).catch(console.error);
    api<ImapAccount[]>("/settings/imap").then((rows) => {
      const row = rows[0] ?? null;
      setImap(row);
      if (row) {
        setImapForm({
          name: row.name, host: row.host, username: row.username, secret: "",
          // Prepopulate so editing doesn't silently wipe the configured aliases.
          aliases: (row.invoice_aliases ?? []).join("\n"),
        });
      }
    }).catch(console.error);
  }, []);
  useEffect(refresh, [refresh]);

  async function testConnection(kind: "smtp" | "imap", id: string) {
    const result = await post<{ ok: boolean; error?: string }>(`/settings/${kind}/${id}/test`);
    if (result.ok) toast.success("Conexión correcta");
    else toast.error(`Fallo: ${result.error}`);
  }

  async function saveSmtp() {
    setSmtpBusy(true);
    try {
      const payload = {
        ...smtpForm, port: Number(smtpForm.port),
        is_default: true, active: true,
        // Omit the password when blank so the backend keeps the stored secret.
        password: smtpForm.password || undefined,
      };
      if (smtp) await put(`/settings/smtp/${smtp.id}`, payload);
      else await post("/settings/smtp", payload);
      toast.success(smtp ? "Cuenta SMTP guardada" : "Cuenta SMTP creada");
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setSmtpBusy(false);
    }
  }

  async function saveImap() {
    setImapBusy(true);
    try {
      const { aliases, ...rest } = imapForm;
      const payload = {
        ...rest,
        secret: imapForm.secret || undefined,
        // Split on newlines/commas; trim and drop empties (backend re-normalizes).
        invoice_aliases: aliases.split(/[\n,]/).map((s) => s.trim()).filter(Boolean),
      };
      if (imap) await put(`/settings/imap/${imap.id}`, payload);
      else await post("/settings/imap", payload);
      toast.success(imap ? "Buzón guardado" : "Buzón añadido");
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setImapBusy(false);
    }
  }

  return (
    <div className="grid max-w-5xl grid-cols-1 gap-4 md:grid-cols-2">
      <Card>
        <CardHeader><CardTitle>SMTP (envío de facturas)</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <div className="space-y-2">
            <Field label="Nombre" value={smtpForm.name}
              onChange={(v) => setSmtpForm({ ...smtpForm, name: v })} />
            <div className="grid grid-cols-3 gap-2">
              <div className="col-span-2">
                <Field label="Host" value={smtpForm.host}
                  inputMode="url" autoCapitalize="none" autoCorrect="off"
                  onChange={(v) => setSmtpForm({ ...smtpForm, host: v })} />
              </div>
              <Field label="Puerto" value={smtpForm.port} inputMode="numeric"
                onChange={(v) => setSmtpForm({ ...smtpForm, port: v })} />
            </div>
            <Field label="Usuario" value={smtpForm.username}
              inputMode="email" autoCapitalize="none" autoCorrect="off"
              onChange={(v) => setSmtpForm({ ...smtpForm, username: v })} />
            <Field
              label={smtp ? "Contraseña (dejar en blanco para no cambiar)" : "Contraseña"}
              type="password" value={smtpForm.password}
              onChange={(v) => setSmtpForm({ ...smtpForm, password: v })} />
            <Field label="From" value={smtpForm.from_addr}
              inputMode="email" autoCapitalize="none" autoCorrect="off"
              onChange={(v) => setSmtpForm({ ...smtpForm, from_addr: v })} />
            <div className="flex gap-2">
              {/* On edit only the host is required; a blank password preserves the secret. */}
              <Button size="sm" disabled={smtpBusy || !smtpForm.host || (!smtp && !smtpForm.password)}
                onClick={saveSmtp}>
                {smtp ? "Guardar" : "Añadir SMTP"}
              </Button>
              {smtp && (
                <Button size="sm" variant="outline" onClick={() => testConnection("smtp", smtp.id)}>
                  Probar
                </Button>
              )}
            </div>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>IMAP (ingesta de facturas)</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <div className="space-y-2">
            <Field label="Nombre" value={imapForm.name}
              onChange={(v) => setImapForm({ ...imapForm, name: v })} />
            <Field label="Host" value={imapForm.host}
              inputMode="url" autoCapitalize="none" autoCorrect="off"
              onChange={(v) => setImapForm({ ...imapForm, host: v })} />
            <Field label="Usuario" value={imapForm.username}
              inputMode="email" autoCapitalize="none" autoCorrect="off"
              onChange={(v) => setImapForm({ ...imapForm, username: v })} />
            <Field
              label={imap
                ? "Contraseña / app password (dejar en blanco para no cambiar)"
                : "Contraseña / app password"}
              type="password" value={imapForm.secret}
              onChange={(v) => setImapForm({ ...imapForm, secret: v })} />
            <div className="space-y-1">
              <Label>Alias de facturación (uno por línea; vacío = todos)</Label>
              <Textarea rows={3} value={imapForm.aliases}
                inputMode="email" autoCapitalize="none" autoCorrect="off" spellCheck={false}
                placeholder="facturas@tuempresa.com"
                onChange={(e) => setImapForm({ ...imapForm, aliases: e.target.value })} />
            </div>
            <div className="flex gap-2">
              <Button size="sm" disabled={imapBusy || !imapForm.host || (!imap && !imapForm.secret)}
                onClick={saveImap}>
                {imap ? "Guardar" : "Añadir buzón"}
              </Button>
              {imap && (
                <Button size="sm" variant="outline" onClick={() => testConnection("imap", imap.id)}>
                  Probar
                </Button>
              )}
            </div>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

function AITab() {
  const [ai, setAI, save] = useSetting<AISettings>("ai");
  const [spend, setSpend] = useState<{ month_spent_eur: number; monthly_budget_eur: number } | null>(null);
  const [models, setModels] = useState<{ id: string; display_name: string }[]>([]);
  useEffect(() => {
    api<{ month_spent_eur: number; monthly_budget_eur: number }>("/ai/spend")
      .then(setSpend).catch(console.error);
    api<{ id: string; display_name: string }[]>("/ai/models")
      .then(setModels).catch(console.error);
  }, []);
  if (!ai) return null;
  // Keep the currently-saved model selectable even if it's not in the fetched list.
  const modelInList = models.some((m) => m.id === ai.model);
  return (
    <Card className="max-w-2xl">
      <CardHeader>
        <CardTitle>
          Inteligencia artificial
          {spend && (
            <span className="ml-3 text-sm font-normal text-muted-foreground">
              {spend.month_spent_eur.toFixed(2)}€ / {spend.monthly_budget_eur.toFixed(0)}€ este mes
            </span>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="space-y-1">
          <Label>Modelo</Label>
          <select
            className={NATIVE_SELECT_CLASS}
            value={ai.model}
            onChange={(e) => setAI({ ...ai, model: e.target.value })}
          >
            {ai.model && !modelInList && <option value={ai.model}>{ai.model}</option>}
            {models.map((m) => (
              <option key={m.id} value={m.id}>{m.display_name}</option>
            ))}
          </select>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Presupuesto mensual (€)" type="number" value={ai.monthly_budget_eur}
            onChange={(v) => setAI({ ...ai, monthly_budget_eur: Number(v) })} />
          <Field label="Umbral de confianza (0-1)" type="number" value={ai.confidence_review_threshold}
            onChange={(v) => setAI({ ...ai, confidence_review_threshold: Number(v) })} />
        </div>
        <div className="space-y-1">
          <Label>Instrucciones extra para la extracción</Label>
          <Textarea placeholder="Contexto de tu empresa que ayude a la IA…"
            value={ai.extra_instructions}
            onChange={(e) => setAI({ ...ai, extra_instructions: e.target.value })} />
        </div>
        <div className="space-y-3 border-t pt-3">
          <div className="flex items-center justify-between gap-4">
            <div className="space-y-0.5">
              <Label>Aprobar automáticamente los documentos escaneados</Label>
              <p className="text-xs text-muted-foreground">
                Cuando la confianza de la IA supere el umbral y no haya avisos de
                revisión, el documento se contabiliza como gasto sin revisión
                humana (crea el proveedor y su asiento). Úsalo con cuidado.
              </p>
            </div>
            <Switch
              checked={ai.auto_approve_enabled}
              onCheckedChange={(checked) => setAI({ ...ai, auto_approve_enabled: checked })}
              aria-label="Aprobar automáticamente los documentos escaneados"
            />
          </div>
          <Field label="Confianza mínima para aprobar (0-1)" type="number"
            value={ai.auto_approve_min_confidence}
            onChange={(v) => setAI({ ...ai, auto_approve_min_confidence: Number(v) })} />
        </div>
        <Button onClick={save}>Guardar</Button>
      </CardContent>
    </Card>
  );
}

function ReconTab() {
  const [cfg, setCfg, save] = useSetting<ReconSettings>("reconciliation");
  if (!cfg) return null;
  const fields: [Exclude<keyof ReconSettings, ReconToggleKey>, string][] = [
    ["date_window_days", "Ventana de fechas (días)"],
    ["amount_tolerance_abs", "Tolerancia importe (€)"],
    ["amount_tolerance_pct", "Tolerancia importe (%)"],
    ["fuzzy_auto_threshold", "Umbral auto-conciliación (score)"],
    ["fuzzy_margin", "Margen sobre 2º candidato"],
    ["suggest_threshold", "Umbral de sugerencia"],
  ];
  const toggles: [ReconToggleKey, string, string][] = [
    ["detect_transfers", "Detectar transferencias entre cuentas propias",
      "Empareja movimientos de importe opuesto entre tus cuentas bancarias"],
    ["group_matching", "Agrupar varios documentos en un pago",
      "Sugiere combinaciones de documentos cuya suma coincide con el movimiento"],
    ["match_settled", "Sugerir documentos ya pagados (histórico)",
      "Ofrece documentos liquidados antes de la migración; aceptarlos no genera asiento"],
  ];
  return (
    <Card className="max-w-2xl">
      <CardHeader><CardTitle>Motor de conciliación</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <div className="grid grid-cols-2 gap-3">
          {fields.map(([key, label]) => (
            <Field key={key} label={label} type="number" value={cfg[key]}
              onChange={(v) => setCfg({ ...cfg, [key]: Number(v) })} />
          ))}
        </div>
        <div className="space-y-3 border-t pt-3">
          {toggles.map(([key, label, description]) => (
            <div key={key} className="flex items-center justify-between gap-4">
              <div className="space-y-0.5">
                <Label>{label}</Label>
                <p className="text-xs text-muted-foreground">{description}</p>
              </div>
              <Switch
                checked={cfg[key]}
                onCheckedChange={(checked) => setCfg({ ...cfg, [key]: checked })}
                aria-label={label}
              />
            </div>
          ))}
        </div>
        <Button onClick={save}>Guardar</Button>
      </CardContent>
    </Card>
  );
}

function AccountantExportTab() {
  const [cfg, setCfg, save] = useSetting<AccountantExport>("accountant_export");
  if (!cfg) return null;
  const toggles: [Extract<keyof AccountantExport, "include_sales" | "include_purchases">, string, string][] = [
    ["include_sales", "Incluir ventas (facturas)",
      "Adjunta el CSV de ingresos del mes"],
    ["include_purchases", "Incluir compras (gastos)",
      "Adjunta el CSV de gastos del mes"],
  ];
  return (
    <Card className="max-w-2xl">
      <CardHeader><CardTitle>Envío mensual a la gestoría</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <div className="flex items-center justify-between gap-4">
          <div className="space-y-0.5">
            <Label>Activar envío automático</Label>
            <p className="text-xs text-muted-foreground">
              Cada mes se envían por email los CSV de ventas y compras del mes
              anterior a la gestoría, usando la cuenta SMTP configurada.
            </p>
          </div>
          <Switch
            checked={cfg.enabled}
            onCheckedChange={(checked) => setCfg({ ...cfg, enabled: checked })}
            aria-label="Activar envío automático"
          />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Día del mes (1-28)" type="number" inputMode="numeric"
            value={cfg.day_of_month}
            onChange={(v) => setCfg({ ...cfg, day_of_month: Number(v) })} />
          <Field label="Hora de envío (0-23)" type="number" inputMode="numeric"
            value={cfg.send_hour}
            onChange={(v) => setCfg({ ...cfg, send_hour: Number(v) })} />
        </div>
        <div className="space-y-1">
          <Label>Destinatarios (uno por línea)</Label>
          <Textarea
            rows={3}
            inputMode="email"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            value={cfg.recipients.join("\n")}
            placeholder={"gestoria@example.com"}
            onChange={(e) =>
              setCfg({
                ...cfg,
                recipients: e.target.value
                  .split("\n")
                  .map((s) => s.trim())
                  .filter(Boolean),
              })}
          />
        </div>
        <div className="space-y-3 border-t pt-3">
          {toggles.map(([key, label, description]) => (
            <div key={key} className="flex items-center justify-between gap-4">
              <div className="space-y-0.5">
                <Label>{label}</Label>
                <p className="text-xs text-muted-foreground">{description}</p>
              </div>
              <Switch
                checked={cfg[key]}
                onCheckedChange={(checked) => setCfg({ ...cfg, [key]: checked })}
                aria-label={label}
              />
            </div>
          ))}
          <div className="space-y-1">
            <Label>Formato de fichero</Label>
            <select
              className={NATIVE_SELECT_CLASS}
              value={cfg.file_format}
              onChange={(e) => setCfg({ ...cfg, file_format: e.target.value })}
            >
              <option value="csv">CSV</option>
              <option value="xlsx">Excel (XLSX)</option>
            </select>
          </div>
        </div>
        <Button onClick={save}>Guardar</Button>
      </CardContent>
    </Card>
  );
}

const FLAG_LABELS: Record<string, string> = {
  email_ingestion: "Ingesta de facturas por email",
  ai_extraction: "Extracción con IA",
  recon_suggestions: "Sugerencias de conciliación",
  reminders: "Recordatorios de cobro",
};

function FlagsTab() {
  const [flags, setFlags] = useState<Flag[]>([]);
  const refresh = useCallback(() => {
    api<Flag[]>("/settings/flags").then(setFlags).catch(console.error);
  }, []);
  useEffect(refresh, [refresh]);

  return (
    <Card className="max-w-xl">
      <CardHeader><CardTitle>Módulos</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {flags.map((flag) => (
          <div key={flag.key} className="flex items-center justify-between">
            <Label>{FLAG_LABELS[flag.key] ?? flag.key}</Label>
            <Switch checked={flag.enabled}
              onCheckedChange={async (checked) => {
                await put(`/settings/flags/${flag.key}?enabled=${checked}`, {});
                refresh();
              }} />
          </div>
        ))}
      </CardContent>
    </Card>
  );
}

// ---- Catalog: taxes, payment methods, number series, categories ----------------

type Tax = {
  id: string; name: string; rate: string; kind: string; is_default: boolean;
};
type PaymentMethod = {
  id: string; name: string; kind: string; instructions: string | null;
  is_default: boolean; active: boolean;
};
type Series = {
  id: string; doc_type: string; prefix: string; format: string;
  next_number: number; year_reset: boolean; is_default: boolean;
};
type Category = {
  id: string; name: string; kind: "income" | "expense"; account_code: string | null;
};

const SERIES_DOC_LABEL: Record<string, string> = {
  invoice: "Facturas", credit_note: "Abonos", quote: "Presupuestos", purchase: "Compras",
};

const PAYMENT_METHOD_KIND_LABEL: Record<string, string> = {
  transfer: "Transferencia",
  card: "Tarjeta",
  direct_debit: "Domiciliación",
  paypal: "PayPal",
  cash: "Efectivo",
  other: "Otro",
};

function CatalogTab() {
  const [taxes, setTaxes] = useState<Tax[]>([]);
  const [paymentMethods, setPaymentMethods] = useState<PaymentMethod[]>([]);
  const [series, setSeries] = useState<Series[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  const [editingTax, setEditingTax] = useState<Partial<Tax> | null>(null);
  const [editingMethod, setEditingMethod] = useState<Partial<PaymentMethod> | null>(null);
  const [editingCategory, setEditingCategory] = useState<Partial<Category> | null>(null);

  const refresh = useCallback(() => {
    api<Tax[]>("/catalog/taxes").then(setTaxes).catch(console.error);
    api<PaymentMethod[]>("/catalog/payment-methods").then(setPaymentMethods).catch(console.error);
    api<Series[]>("/catalog/series").then(setSeries).catch(console.error);
    api<Category[]>("/catalog/categories").then(setCategories).catch(console.error);
  }, []);
  useEffect(refresh, [refresh]);

  async function saveTax() {
    if (!editingTax?.name) return;
    const body = {
      name: editingTax.name, rate: editingTax.rate ?? "0",
      kind: editingTax.kind ?? "igi", is_default: editingTax.is_default ?? false,
    };
    try {
      if (editingTax.id) await put(`/catalog/taxes/${editingTax.id}`, body);
      else await post("/catalog/taxes", body);
      toast.success("Impuesto guardado");
      setEditingTax(null);
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  async function savePaymentMethod() {
    if (!editingMethod?.name) return;
    const body = {
      name: editingMethod.name,
      kind: editingMethod.kind ?? "transfer",
      instructions: editingMethod.instructions || null,
      is_default: editingMethod.is_default ?? false,
    };
    try {
      if (editingMethod.id) await put(`/catalog/payment-methods/${editingMethod.id}`, body);
      else await post("/catalog/payment-methods", body);
      toast.success("Método de pago guardado");
      setEditingMethod(null);
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  async function archivePaymentMethod() {
    if (!editingMethod?.id) return;
    try {
      await post(`/catalog/payment-methods/${editingMethod.id}/archive`);
      toast.success("Método de pago archivado");
      setEditingMethod(null);
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  async function saveCategory() {
    if (!editingCategory?.name) return;
    const body = {
      name: editingCategory.name, kind: editingCategory.kind ?? "expense",
      account_code: editingCategory.account_code || null,
    };
    try {
      if (editingCategory.id) await put(`/catalog/categories/${editingCategory.id}`, body);
      else await post("/catalog/categories", body);
      toast.success("Categoría guardada");
      setEditingCategory(null);
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  return (
    <div className="max-w-4xl space-y-4">
      <Card>
        <CardHeader>
          <CardTitle>Impuestos</CardTitle>
          <CardAction>
            <Button size="sm" onClick={() => setEditingTax({})}>Nuevo impuesto</Button>
          </CardAction>
        </CardHeader>
        <CardContent>
          <DataTable<Tax>
            columns={[
              {
                key: "name", label: "Nombre",
                render: (t) => <LongText text={t.name} className="max-w-40 lg:max-w-96" />,
              },
              { key: "rate", label: "Tipo %", render: (t) => `${Number(t.rate)}%` },
              { key: "kind", label: "Clase" },
              {
                key: "is_default", label: "Por defecto",
                render: (t) => (t.is_default ? <Badge>Sí</Badge> : null),
              },
            ]}
            rows={taxes}
            onRowClick={(t) => setEditingTax(t)}
            emptyText="Sin impuestos"
          />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Métodos de pago</CardTitle>
          <CardAction>
            <Button size="sm" onClick={() => setEditingMethod({})}>Nuevo método</Button>
          </CardAction>
        </CardHeader>
        <CardContent>
          <DataTable<PaymentMethod>
            columns={[
              {
                key: "name", label: "Nombre",
                render: (m) => <LongText text={m.name} className="max-w-52 lg:max-w-96" />,
              },
              {
                key: "kind", label: "Tipo",
                render: (m) => PAYMENT_METHOD_KIND_LABEL[m.kind] ?? m.kind,
              },
              {
                key: "is_default", label: "Por defecto", showFrom: "lg",
                render: (m) => (m.is_default ? <Badge>Sí</Badge> : null),
                // The cell is empty for non-default methods; spell it out.
                tooltip: (m) => (m.is_default ? "Sí" : "No"),
              },
              {
                key: "active", label: "Estado",
                render: (m) =>
                  m.active ? <Badge>activo</Badge> : <Badge variant="outline">archivado</Badge>,
              },
            ]}
            rows={paymentMethods}
            onRowClick={(m) => setEditingMethod(m)}
            emptyText="Sin métodos de pago"
          />
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>Series de numeración</CardTitle></CardHeader>
        <CardContent>
          <DataTable<Series>
            columns={[
              {
                key: "doc_type", label: "Documento",
                render: (row) => SERIES_DOC_LABEL[row.doc_type] ?? row.doc_type,
              },
              { key: "prefix", label: "Prefijo" },
              { key: "format", label: "Formato" },
              { key: "next_number", label: "Próximo nº" },
              {
                key: "year_reset", label: "Reinicio anual", showFrom: "lg",
                render: (row) => (row.year_reset ? "Sí" : "No"),
              },
            ]}
            rows={series}
            emptyText="Sin series"
          />
          <p className="mt-2 text-xs text-muted-foreground">
            El formato admite %YYYY% y %NNNN% (relleno con ceros). El próximo número
            avanza solo al emitir.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Categorías / cuentas</CardTitle>
          <CardAction>
            <Button size="sm" onClick={() => setEditingCategory({})}>Nueva categoría</Button>
          </CardAction>
        </CardHeader>
        <CardContent>
          <DataTable<Category>
            columns={[
              {
                key: "name", label: "Nombre",
                render: (c) => <LongText text={c.name} className="max-w-56 lg:max-w-96" />,
              },
              {
                key: "kind", label: "Tipo",
                render: (c) => (c.kind === "income" ? "Ingreso" : "Gasto"),
              },
              { key: "account_code", label: "Cuenta contable" },
            ]}
            rows={categories}
            onRowClick={(c) => setEditingCategory(c)}
            emptyText="Sin categorías"
          />
        </CardContent>
      </Card>

      {editingTax && (
        <Dialog open onOpenChange={() => setEditingTax(null)}>
          <DialogContent className="sm:max-w-md">
            <DialogHeader>
              <DialogTitle>{editingTax.id ? "Editar impuesto" : "Nuevo impuesto"}</DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              <Field label="Nombre" value={editingTax.name ?? ""}
                onChange={(v) => setEditingTax({ ...editingTax, name: v })} />
              <div className="grid grid-cols-2 gap-3">
                <Field label="Tipo %" type="number" value={editingTax.rate ?? "0"}
                  onChange={(v) => setEditingTax({ ...editingTax, rate: v })} />
                <div className="space-y-1">
                  <Label>Clase</Label>
                  <select
                    className={NATIVE_SELECT_CLASS}
                    value={editingTax.kind ?? "igi"}
                    onChange={(e) => setEditingTax({ ...editingTax, kind: e.target.value })}
                  >
                    <option value="igi">IGI</option>
                    <option value="vat">IVA</option>
                    <option value="withholding">Retención</option>
                    <option value="other">Otro</option>
                  </select>
                </div>
              </div>
              <div className="flex items-center justify-between">
                <Label>Impuesto por defecto</Label>
                <Switch checked={editingTax.is_default ?? false}
                  onCheckedChange={(v) => setEditingTax({ ...editingTax, is_default: v })} />
              </div>
              <Button className="w-full" onClick={saveTax}>Guardar</Button>
            </div>
          </DialogContent>
        </Dialog>
      )}

      {editingMethod && (
        <Dialog open onOpenChange={() => setEditingMethod(null)}>
          <DialogContent className="sm:max-w-md">
            <DialogHeader>
              <DialogTitle>
                {editingMethod.id ? "Editar método de pago" : "Nuevo método de pago"}
              </DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              <Field label="Nombre" value={editingMethod.name ?? ""}
                onChange={(v) => setEditingMethod({ ...editingMethod, name: v })} />
              <div className="space-y-1">
                <Label>Tipo</Label>
                <select
                  className={NATIVE_SELECT_CLASS}
                  value={editingMethod.kind ?? "transfer"}
                  onChange={(e) => setEditingMethod({ ...editingMethod, kind: e.target.value })}
                >
                  {Object.entries(PAYMENT_METHOD_KIND_LABEL).map(([value, label]) => (
                    <option key={value} value={value}>{label}</option>
                  ))}
                </select>
              </div>
              <div className="space-y-1">
                <Label>Instrucciones</Label>
                <Textarea
                  placeholder="Ej. IBAN y concepto — aparecen en el documento"
                  value={editingMethod.instructions ?? ""}
                  onChange={(e) =>
                    setEditingMethod({ ...editingMethod, instructions: e.target.value })}
                />
              </div>
              <div className="flex items-center justify-between">
                <Label>Método por defecto</Label>
                <Switch checked={editingMethod.is_default ?? false}
                  onCheckedChange={(v) => setEditingMethod({ ...editingMethod, is_default: v })} />
              </div>
              <Button className="w-full" onClick={savePaymentMethod}>Guardar</Button>
              {editingMethod.id && editingMethod.active && (
                <Button variant="outline" className="w-full" onClick={archivePaymentMethod}>
                  Archivar
                </Button>
              )}
            </div>
          </DialogContent>
        </Dialog>
      )}

      {editingCategory && (
        <Dialog open onOpenChange={() => setEditingCategory(null)}>
          <DialogContent className="sm:max-w-md">
            <DialogHeader>
              <DialogTitle>
                {editingCategory.id ? "Editar categoría" : "Nueva categoría"}
              </DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              <Field label="Nombre" value={editingCategory.name ?? ""}
                onChange={(v) => setEditingCategory({ ...editingCategory, name: v })} />
              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1">
                  <Label>Tipo</Label>
                  <select
                    className={NATIVE_SELECT_CLASS}
                    value={editingCategory.kind ?? "expense"}
                    onChange={(e) =>
                      setEditingCategory({
                        ...editingCategory,
                        kind: e.target.value as Category["kind"],
                      })}
                  >
                    <option value="expense">Gasto</option>
                    <option value="income">Ingreso</option>
                  </select>
                </div>
                <Field label="Cuenta contable" inputMode="numeric"
                  value={editingCategory.account_code ?? ""}
                  onChange={(v) => setEditingCategory({ ...editingCategory, account_code: v })} />
              </div>
              <Button className="w-full" onClick={saveCategory}>Guardar</Button>
            </div>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}

// ---- Users: organization members and invitations -------------------------------

type Member = { id: string; user_id: string; name: string; email: string; role: string };
type Invitation = { id: string; email: string; role: string };
type InviteResult = {
  id: string; email: string; role: string; token: string;
  invite_url: string; email_sent: boolean;
};

const ROLE_LABELS: Record<string, string> = {
  admin: "Administrador",
  accountant: "Contable",
  readonly: "Solo lectura",
};

function RoleSelect({
  value, onChange, disabled, id,
}: {
  value: string; onChange: (role: string) => void; disabled?: boolean; id?: string;
}) {
  return (
    <Select value={value} onValueChange={onChange} disabled={disabled}>
      <SelectTrigger id={id} size="sm" className="w-40">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {Object.entries(ROLE_LABELS).map(([role, label]) => (
          <SelectItem key={role} value={role}>{label}</SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function UsersTab() {
  const [me, setMe] = useState<{ role: string } | null>(null);
  const [members, setMembers] = useState<Member[]>([]);
  const [invitations, setInvitations] = useState<Invitation[]>([]);
  const [loading, setLoading] = useState(true);
  const [removing, setRemoving] = useState<Member | null>(null);
  const [removeBusy, setRemoveBusy] = useState(false);
  const [resettingTotp, setResettingTotp] = useState<Member | null>(null);
  const [resetBusy, setResetBusy] = useState(false);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState("accountant");
  const [inviteBusy, setInviteBusy] = useState(false);
  const [inviteResult, setInviteResult] = useState<InviteResult | null>(null);
  const touchShare = useTouchShare();

  const isAdmin = me?.role === "admin";

  const refresh = useCallback(() => {
    api<Member[]>("/orgs/current/members")
      .then(setMembers)
      .catch(console.error)
      .finally(() => setLoading(false));
    api<Invitation[]>("/orgs/current/invitations").then(setInvitations).catch(console.error);
  }, []);
  useEffect(() => {
    api<{ role: string }>("/auth/me").then(setMe).catch(console.error);
    refresh();
  }, [refresh]);

  async function changeRole(member: Member, role: string) {
    try {
      await patch(`/orgs/current/members/${member.id}`, { role });
      toast.success("Rol actualizado");
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error al cambiar el rol");
    }
  }

  async function removeMember() {
    if (!removing) return;
    setRemoveBusy(true);
    try {
      await api(`/orgs/current/members/${removing.id}`, { method: "DELETE" });
      toast.success("Miembro quitado de la organización");
      setRemoving(null);
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error al quitar el miembro");
    } finally {
      setRemoveBusy(false);
    }
  }

  async function resetTotp() {
    if (!resettingTotp) return;
    setResetBusy(true);
    try {
      await post(`/users/${resettingTotp.user_id}/reset-totp`);
      toast.success("Verificación en dos pasos restablecida");
      setResettingTotp(null);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "No se pudo restablecer");
    } finally {
      setResetBusy(false);
    }
  }

  async function revokeInvitation(id: string) {
    try {
      await api(`/orgs/current/invitations/${id}`, { method: "DELETE" });
      toast.success("Invitación revocada");
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error al revocar la invitación");
    }
  }

  async function sendInvite() {
    setInviteBusy(true);
    try {
      const result = await post<InviteResult>("/orgs/current/invitations", {
        email: inviteEmail.trim(),
        role: inviteRole,
      });
      setInviteResult(result);
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error al crear la invitación");
    } finally {
      setInviteBusy(false);
    }
  }

  async function copyInviteUrl() {
    if (!inviteResult) return;
    try {
      await navigator.clipboard.writeText(inviteResult.invite_url);
      toast.success("Enlace copiado");
    } catch {
      toast.error("No se pudo copiar el enlace");
    }
  }

  async function shareInviteUrl() {
    if (!inviteResult) return;
    const shared = await shareNative({
      title: "Invitación a CubeBooks",
      url: inviteResult.invite_url,
    });
    if (!shared) await copyInviteUrl();
  }

  const memberColumns: Column<Member>[] = [
    {
      key: "name",
      label: "Nombre",
      render: (m) => (
        <span className="font-medium">
          <LongText text={m.name} className="max-w-40 xl:max-w-56" />
        </span>
      ),
    },
    {
      key: "email",
      label: "Email",
      showFrom: "lg",
      render: (m) => <LongText text={m.email} className="max-w-60 xl:max-w-80" />,
    },
    {
      key: "role",
      label: "Rol",
      className: "w-48",
      render: (m) => (
        <RoleSelect value={m.role} disabled={!isAdmin} onChange={(role) => changeRole(m, role)} />
      ),
    },
    {
      key: "actions",
      label: "",
      className: "w-12 text-right",
      render: (m) => (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon-sm" disabled={!isAdmin}>
              <MoreHorizontal />
              <span className="sr-only">Acciones</span>
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={() => setResettingTotp(m)}>
              Restablecer verificación en dos pasos
            </DropdownMenuItem>
            <DropdownMenuItem variant="destructive" onSelect={() => setRemoving(m)}>
              Quitar de la organización
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      ),
    },
  ];

  const invitationColumns: Column<Invitation>[] = [
    {
      key: "email",
      label: "Email",
      render: (i) => <LongText text={i.email} className="max-w-44 lg:max-w-96" />,
    },
    {
      key: "role",
      label: "Rol",
      className: "w-40",
      render: (i) => ROLE_LABELS[i.role] ?? i.role,
    },
    {
      key: "actions",
      label: "",
      className: "w-24 text-right",
      render: (i) => (
        <Button size="sm" variant="outline" disabled={!isAdmin}
          onClick={() => revokeInvitation(i.id)}>
          Revocar
        </Button>
      ),
    },
  ];

  return (
    <div className="max-w-4xl space-y-4">
      <Card>
        <CardHeader><CardTitle>Miembros</CardTitle></CardHeader>
        <CardContent>
          <DataTable columns={memberColumns} rows={members} loading={loading}
            emptyText="Sin miembros" />
          {!isAdmin && (
            <p className="mt-2 text-xs text-muted-foreground">
              Solo los administradores pueden gestionar miembros e invitaciones.
            </p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Invitaciones pendientes</CardTitle>
          <CardAction>
            <Button size="sm" disabled={!isAdmin}
              onClick={() => {
                setInviteEmail("");
                setInviteRole("accountant");
                setInviteResult(null);
                setInviteOpen(true);
              }}>
              Invitar usuario
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent>
          <DataTable columns={invitationColumns} rows={invitations}
            emptyText="Sin invitaciones pendientes" />
        </CardContent>
      </Card>

      {/* Remove-member confirmation */}
      <Dialog open={removing !== null} onOpenChange={(open) => { if (!open) setRemoving(null); }}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>Quitar miembro</DialogTitle>
            <DialogDescription>
              ¿Seguro que quieres quitar a {removing?.name} ({removing?.email}) de la
              organización? Perderá el acceso inmediatamente.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRemoving(null)}>Cancelar</Button>
            <Button variant="destructive" disabled={removeBusy} onClick={removeMember}>
              Quitar
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Last resort for a member locked out of their own account: they lost
          both the authenticator and every recovery code. */}
      <Dialog open={resettingTotp !== null}
        onOpenChange={(open) => { if (!open) setResettingTotp(null); }}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>Restablecer verificación en dos pasos</DialogTitle>
            <DialogDescription>
              {resettingTotp?.name} ({resettingTotp?.email}) podrá entrar solo con su
              contraseña hasta que vuelva a configurarla. Hazlo únicamente si has
              confirmado su identidad por otra vía.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setResettingTotp(null)}>Cancelar</Button>
            <Button variant="destructive" disabled={resetBusy} onClick={resetTotp}>
              Restablecer
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Invite dialog: form first, then the created invitation inline */}
      <Dialog open={inviteOpen}
        onOpenChange={(open) => { setInviteOpen(open); if (!open) setInviteResult(null); }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Invitar usuario</DialogTitle>
            <DialogDescription>
              La persona invitada recibirá un enlace para unirse a la organización.
            </DialogDescription>
          </DialogHeader>
          {inviteResult ? (
            <div className="space-y-3">
              <p className="text-sm">
                {inviteResult.email_sent
                  ? `Email enviado a ${inviteResult.email}.`
                  : "No se pudo enviar el email — comparte el enlace con la persona invitada."}
              </p>
              <div className="space-y-1">
                <Label htmlFor="invite-url">Enlace de invitación</Label>
                <div className="flex gap-2">
                  <Input id="invite-url" readOnly value={inviteResult.invite_url}
                    onFocus={(e) => e.target.select()} />
                  <Button variant="outline" onClick={copyInviteUrl}>Copiar</Button>
                </div>
                {touchShare && (
                  <Button className="h-11 w-full" onClick={shareInviteUrl}>
                    Compartir enlace
                  </Button>
                )}
              </div>
              <DialogFooter>
                <Button onClick={() => setInviteOpen(false)}>Cerrar</Button>
              </DialogFooter>
            </div>
          ) : (
            <div className="space-y-3">
              <div className="space-y-1">
                <Label htmlFor="invite-email">Email</Label>
                <Input id="invite-email" type="email" autoComplete="off"
                  autoCapitalize="none" autoCorrect="off" value={inviteEmail}
                  onChange={(e) => setInviteEmail(e.target.value)} />
              </div>
              <div className="space-y-1">
                <Label htmlFor="invite-role">Rol</Label>
                <RoleSelect id="invite-role" value={inviteRole} onChange={setInviteRole} />
              </div>
              <DialogFooter>
                <Button variant="outline" onClick={() => setInviteOpen(false)}>Cancelar</Button>
                <Button disabled={inviteBusy || !inviteEmail.trim()} onClick={sendInvite}>
                  {inviteBusy ? "Enviando…" : "Enviar invitación"}
                </Button>
              </DialogFooter>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}

// ---- My account: own password and email verification ---------------------------

function AccountTab() {
  return (
    <div className="max-w-2xl space-y-4">
      <ChangePasswordCard />
      <TwoFactorCard />
      <AccountEmailCard />
    </div>
  );
}

function ChangePasswordCard() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (next.length < 8) {
      toast.error("La nueva contraseña debe tener al menos 8 caracteres");
      return;
    }
    if (next !== repeat) {
      toast.error("Las contraseñas no coinciden");
      return;
    }
    setBusy(true);
    try {
      await post("/auth/change-password", {
        current_password: current,
        new_password: next,
      });
      toast.success("Contraseña actualizada");
      setCurrent("");
      setNext("");
      setRepeat("");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        toast.error("La contraseña actual no es correcta");
      } else {
        toast.error(err instanceof ApiError ? err.message : "Error al cambiar la contraseña");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader><CardTitle>Contraseña</CardTitle></CardHeader>
      <CardContent>
        <form onSubmit={submit} className="max-w-sm space-y-3">
          <div className="space-y-1">
            <Label htmlFor="account-current-password">Contraseña actual</Label>
            <Input
              id="account-current-password"
              type="password"
              autoComplete="current-password"
              value={current}
              required
              onChange={(e) => setCurrent(e.target.value)}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="account-new-password">Nueva contraseña</Label>
            <Input
              id="account-new-password"
              type="password"
              autoComplete="new-password"
              minLength={8}
              value={next}
              required
              onChange={(e) => setNext(e.target.value)}
            />
            <p className="text-xs text-muted-foreground">Mínimo 8 caracteres.</p>
          </div>
          <div className="space-y-1">
            <Label htmlFor="account-repeat-password">Repetir nueva contraseña</Label>
            <Input
              id="account-repeat-password"
              type="password"
              autoComplete="new-password"
              minLength={8}
              value={repeat}
              required
              onChange={(e) => setRepeat(e.target.value)}
            />
          </div>
          <Button type="submit" disabled={busy || !current || !next || !repeat}>
            {busy ? "Guardando…" : "Cambiar contraseña"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

type TotpStatus = { enabled: boolean; recovery_codes_remaining: number };
type TotpSetup = { secret: string; otpauth_uri: string; qr_svg: string };

/** Two-factor authentication: enrol, disable, and manage recovery codes.
 *
 * Enrolment is a two-step commit — /totp/setup only parks a candidate secret
 * server-side, and nothing changes about the account until a live code
 * confirms it, so abandoning this screen halfway is always safe.
 */
function TwoFactorCard() {
  const [status, setStatus] = useState<TotpStatus | null>(null);
  const [setup, setSetup] = useState<TotpSetup | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  // Shown once, right after the backend mints them: they are unrecoverable.
  const [codes, setCodes] = useState<string[] | null>(null);
  const [prompt, setPrompt] = useState<null | "disable" | "regenerate">(null);
  const [password, setPassword] = useState("");

  const reload = useCallback(() => {
    api<TotpStatus>("/auth/totp/status").then(setStatus).catch(console.error);
  }, []);

  useEffect(reload, [reload]);

  async function startSetup(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      setSetup(await post<TotpSetup>("/auth/totp/setup", { password }));
      setPassword("");
      setCode("");
    } catch (err) {
      toast.error(
        err instanceof ApiError && err.status === 401
          ? "La contraseña no es correcta"
          : err instanceof ApiError
            ? err.message
            : "No se pudo iniciar la configuración",
      );
    } finally {
      setBusy(false);
    }
  }

  function copySecret() {
    if (!setup) return;
    navigator.clipboard
      .writeText(setup.secret)
      .then(() => toast.success("Clave copiada"))
      .catch(() => toast.error("No se pudo copiar la clave"));
  }

  async function confirmSetup(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      const res = await post<{ recovery_codes: string[] }>("/auth/totp/enable", { code });
      setSetup(null);
      setCode("");
      setCodes(res.recovery_codes);
      reload();
      toast.success("Verificación en dos pasos activada");
    } catch (err) {
      if (err instanceof ApiError && err.status === 400) {
        toast.error("El código no es correcto — comprueba la hora de tu dispositivo");
      } else {
        // Anything else (typically the 422 for an expired enrolment) means the
        // server no longer holds this secret: tear the dead QR down so the user
        // cannot keep retrying against it forever.
        toast.error(err instanceof ApiError ? err.message : "No se pudo activar");
        setSetup(null);
        setCode("");
      }
    } finally {
      setBusy(false);
    }
  }

  async function submitPassword(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      if (prompt === "disable") {
        await post("/auth/totp/disable", { password });
        toast.success("Verificación en dos pasos desactivada");
      } else {
        const res = await post<{ recovery_codes: string[] }>(
          "/auth/totp/recovery-codes",
          { password },
        );
        setCodes(res.recovery_codes);
        toast.success("Códigos de recuperación regenerados");
      }
      setPrompt(null);
      setPassword("");
      reload();
    } catch (err) {
      toast.error(
        err instanceof ApiError && err.status === 401
          ? "La contraseña no es correcta"
          : err instanceof ApiError
            ? err.message
            : "No se pudo completar la operación",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Verificación en dos pasos</CardTitle>
        {status && (
          <CardAction>
            {status.enabled ? <Badge>Activada</Badge> : <Badge variant="outline">Desactivada</Badge>}
          </CardAction>
        )}
      </CardHeader>
      <CardContent className="space-y-3">
        {!status ? (
          <p className="text-sm text-muted-foreground">Cargando…</p>
        ) : status.enabled ? (
          <>
            <p className="text-sm text-muted-foreground">
              Al entrar te pediremos un código de tu aplicación de autenticación.
              Te quedan {status.recovery_codes_remaining} códigos de recuperación
              sin usar.
            </p>
            {status.recovery_codes_remaining <= 2 && (
              <p className="text-sm text-destructive">
                Te quedan muy pocos códigos de recuperación. Genera unos nuevos para
                no perder el acceso si pierdes el móvil.
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" size="sm" onClick={() => setPrompt("regenerate")}>
                Regenerar códigos de recuperación
              </Button>
              <Button variant="outline" size="sm" onClick={() => setPrompt("disable")}>
                Desactivar
              </Button>
            </div>
          </>
        ) : !setup ? (
          <form onSubmit={startSetup} className="space-y-3">
            <p className="text-sm text-muted-foreground">
              Añade un segundo factor con una aplicación como Google Authenticator,
              1Password o Authy. Además de tu contraseña, al entrar te pediremos un
              código de 6 dígitos.
            </p>
            {/* The password is what stops a stolen session from enrolling its
                own authenticator and locking the real owner out. */}
            <div className="max-w-sm space-y-1">
              <Label htmlFor="totp-setup-password">Confirma tu contraseña</Label>
              <Input
                id="totp-setup-password"
                type="password"
                autoComplete="current-password"
                value={password}
                required
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
            <Button type="submit" size="sm" disabled={busy || !password}>
              {busy ? "Preparando…" : "Activar"}
            </Button>
          </form>
        ) : (
          <form onSubmit={confirmSetup} className="space-y-3">
            {/* Enrolling from the phone itself: the QR cannot be scanned by the
                screen showing it, so offer the otpauth:// link, which iOS hands
                to the authenticator app (Passwords, 1Password, Authy…). */}
            <div className="space-y-2 [@media(pointer:fine)]:hidden">
              <Button asChild className="h-11 w-full sm:w-auto">
                <a href={setup.otpauth_uri}>Abrir en mi app de autenticación</a>
              </Button>
              <p className="text-sm text-muted-foreground">
                Si no se abre ninguna aplicación, copia la clave de más abajo y
                pégala en tu app de autenticación.
              </p>
            </div>
            <p className="text-sm text-muted-foreground">
              <span className="[@media(pointer:fine)]:hidden">
                O escanea este código desde otro dispositivo:
              </span>
              <span className="[@media(pointer:coarse)]:hidden">
                Escanea este código con tu aplicación de autenticación:
              </span>
            </p>
            {/* Rendered as an image rather than inline HTML: the SVG never
                becomes part of the DOM, so it cannot inject markup. */}
            {/* A data: URI generated at runtime; next/image has nothing to optimize. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={`data:image/svg+xml;utf8,${encodeURIComponent(setup.qr_svg)}`}
              alt="Código QR para configurar la verificación en dos pasos"
              className="size-44 rounded border bg-white p-2"
            />
            <p className="text-sm text-muted-foreground">
              ¿No puedes escanearlo? Introduce esta clave a mano:{" "}
              <code className="rounded bg-muted px-1 py-0.5 text-xs break-all">
                {setup.secret}
              </code>
            </p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="[@media(pointer:coarse)]:h-11"
              onClick={copySecret}
            >
              Copiar clave
            </Button>
            <div className="space-y-1">
              <Label htmlFor="totp-confirm">Código de verificación</Label>
              <InputOTP id="totp-confirm" maxLength={6} value={code} onChange={setCode}>
                <InputOTPGroup>
                  {[0, 1, 2, 3, 4, 5].map((slot) => (
                    <InputOTPSlot key={slot} index={slot} className="max-md:size-11 max-md:text-base" />
                  ))}
                </InputOTPGroup>
              </InputOTP>
            </div>
            <div className="flex gap-2">
              <Button type="submit" size="sm" disabled={busy || code.length < 6}>
                {busy ? "Activando…" : "Confirmar y activar"}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => {
                  setSetup(null);
                  setCode("");
                }}
              >
                Cancelar
              </Button>
            </div>
          </form>
        )}
      </CardContent>

      <Dialog
        open={prompt !== null}
        onOpenChange={(open) => {
          if (open) return;
          setPrompt(null);
          setPassword(""); // never leave a password sitting in component state
        }}
      >
        <DialogContent>
          <form onSubmit={submitPassword}>
            <DialogHeader>
              <DialogTitle>
                {prompt === "disable"
                  ? "Desactivar la verificación en dos pasos"
                  : "Regenerar códigos de recuperación"}
              </DialogTitle>
              <DialogDescription>
                {prompt === "disable"
                  ? "Tu cuenta quedará protegida sólo por la contraseña y los códigos de recuperación dejarán de funcionar."
                  : "Los códigos anteriores dejarán de funcionar en cuanto generes los nuevos."}
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-1 py-4">
              <Label htmlFor="totp-password">Confirma tu contraseña</Label>
              <Input
                id="totp-password"
                type="password"
                autoComplete="current-password"
                value={password}
                required
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
            <DialogFooter>
              <Button type="submit" disabled={busy || !password}>
                {busy ? "Guardando…" : prompt === "disable" ? "Desactivar" : "Regenerar"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <RecoveryCodesDialog codes={codes} onClose={() => setCodes(null)} />
    </Card>
  );
}

/** One-time display of freshly minted recovery codes. */
function RecoveryCodesDialog({
  codes, onClose,
}: {
  codes: string[] | null; onClose: () => void;
}) {
  const touchShare = useTouchShare();

  function copy() {
    navigator.clipboard
      .writeText((codes ?? []).join("\n"))
      .then(() => toast.success("Códigos copiados"))
      .catch(() => toast.error("No se pudieron copiar"));
  }

  function download() {
    const blob = new Blob([`${(codes ?? []).join("\n")}\n`], { type: "text/plain" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "cubebooks-codigos-recuperacion.txt";
    // The anchor must be in the document for the click to count in Firefox,
    // and the URL must outlive the click or the download silently yields
    // nothing — which here would destroy codes the user can never see again.
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  }

  // On a phone an <a download> click may do nothing (standalone app), so the
  // share sheet takes its place: Notes, Files, a password manager, AirDrop…
  async function share() {
    const shared = await shareNative({
      title: "Códigos de recuperación de CubeBooks",
      text: (codes ?? []).join("\n"),
    });
    if (!shared) copy();
  }

  return (
    // Not dismissable by Esc or an outside click: closing this dialog destroys
    // the only copy of the plaintext codes, so it takes a deliberate click.
    <Dialog open={codes !== null}>
      <DialogContent
        showCloseButton={false}
        onEscapeKeyDown={(e) => e.preventDefault()}
        onInteractOutside={(e) => e.preventDefault()}
      >
        <DialogHeader>
          <DialogTitle>Códigos de recuperación</DialogTitle>
          <DialogDescription>
            Guárdalos en un sitio seguro. Cada código sirve una sola vez para entrar
            si pierdes el acceso a tu aplicación de autenticación.{" "}
            <strong>No volverán a mostrarse.</strong>
          </DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-2 gap-2 py-2 font-mono text-sm">
          {(codes ?? []).map((c) => (
            <span key={c} className="rounded bg-muted px-2 py-1 text-center">{c}</span>
          ))}
        </div>
        {touchShare ? (
          // Phone: copying is the action that always works, so it leads; the
          // button that destroys the codes is the quiet one, at the bottom.
          <DialogFooter className="max-sm:flex-col">
            <Button className="max-sm:h-11" onClick={copy}>Copiar</Button>
            <Button variant="outline" className="max-sm:h-11" onClick={share}>
              Compartir o guardar
            </Button>
            <Button variant="outline" className="max-sm:h-11" onClick={onClose}>
              Ya los he guardado
            </Button>
          </DialogFooter>
        ) : (
          <DialogFooter>
            <Button variant="outline" onClick={copy}>Copiar</Button>
            <Button variant="outline" onClick={download}>Descargar</Button>
            <Button onClick={onClose}>Ya los he guardado</Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  );
}

function AccountEmailCard() {
  const [me, setMe] = useState<{ email: string; email_verified: boolean } | null>(null);
  const [sending, setSending] = useState(false);

  useEffect(() => {
    api<{ email: string; email_verified: boolean }>("/auth/me")
      .then(setMe)
      .catch(console.error);
  }, []);

  async function sendVerification() {
    setSending(true);
    try {
      await post("/auth/send-verification");
      toast.success("Correo de verificación enviado — revisa tu bandeja de entrada");
    } catch (err) {
      // Typically the backend's 422 "no SMTP configured" message.
      toast.error(err instanceof ApiError ? err.message : "No se pudo enviar el correo");
    } finally {
      setSending(false);
    }
  }

  return (
    <Card>
      <CardHeader><CardTitle>Correo</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {!me ? (
          <p className="text-sm text-muted-foreground">Cargando…</p>
        ) : (
          <>
            <div className="flex items-center gap-2">
              <span className="text-sm font-medium">{me.email}</span>
              {me.email_verified ? (
                <Badge>Verificado</Badge>
              ) : (
                <Badge variant="outline">Sin verificar</Badge>
              )}
            </div>
            {!me.email_verified && (
              <Button variant="outline" size="sm" disabled={sending} onClick={sendVerification}>
                {sending ? "Enviando…" : "Enviar correo de verificación"}
              </Button>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}

