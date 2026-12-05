"use client";

// Organization switcher rendered in the sidebar header, under the company
// logo: a dropdown listing the user's organizations (click to switch) plus
// a dialog to create a new organization. Both actions end in a full page
// load of the home page so every view refetches under the newly active
// organization (the current route may not exist there: a record of the old
// organization, or a business-only module on a personal one).

import { useState } from "react";
import { Building2, Check, ChevronsUpDown, Plus, User } from "lucide-react";
import { toast } from "sonner";
import { post, ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";
import { fullNavigate } from "@/lib/navigate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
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
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";

export type OrgKind = "business" | "personal";
export type OrgSummary = { id: string; name: string; role: string; kind: OrgKind };

/** Options for the organization-kind cards in the create dialog. */
const KIND_OPTIONS: { value: OrgKind; label: string; description: string; icon: typeof Building2 }[] = [
  {
    value: "business",
    label: "Empresa",
    description: "Facturación, contabilidad y nóminas",
    icon: Building2,
  },
  {
    value: "personal",
    label: "Personal",
    description: "Control de gastos personales",
    icon: User,
  },
];

export function OrgSwitcher({
  organizations,
  activeOrganizationId,
}: {
  organizations: OrgSummary[];
  activeOrganizationId: string | null;
}) {
  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState("");
  const [kind, setKind] = useState<OrgKind>("business");
  const [busy, setBusy] = useState(false);

  const active =
    organizations.find((org) => org.id === activeOrganizationId) ?? organizations[0];

  async function switchTo(org: OrgSummary) {
    if (org.id === active?.id) return;
    try {
      await post(`/orgs/${org.id}/switch`);
      fullNavigate("/");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error al cambiar de organización");
    }
  }

  async function createOrg() {
    setBusy(true);
    try {
      // The backend switches to the new organization on creation.
      await post("/orgs", { name: name.trim(), kind });
      toast.success("Organización creada");
      fullNavigate("/");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error al crear la organización");
      setBusy(false);
    }
  }

  return (
    <SidebarMenu>
      <SidebarMenuItem>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <SidebarMenuButton>
              <Building2 />
              <span className="flex-1 truncate font-medium">
                {active?.name ?? "Organización"}
              </span>
              <ChevronsUpDown className="ml-auto size-4 opacity-60" />
            </SidebarMenuButton>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="w-60">
            <DropdownMenuLabel className="text-xs text-muted-foreground">
              Organizaciones
            </DropdownMenuLabel>
            {organizations.map((org) => (
              <DropdownMenuItem
                key={org.id}
                className="max-md:min-h-11"
                onSelect={() => switchTo(org)}
              >
                <span className="flex-1 truncate">{org.name}</span>
                {org.kind === "personal" && (
                  <Badge variant="secondary" className="px-1.5 text-[10px]">
                    Personal
                  </Badge>
                )}
                {org.id === active?.id && <Check className="size-4" />}
              </DropdownMenuItem>
            ))}
            <DropdownMenuSeparator />
            <DropdownMenuItem
              className="max-md:min-h-11"
              onSelect={() => {
                setName("");
                setKind("business");
                setCreateOpen(true);
              }}
            >
              <Plus className="size-4" />
              Crear organización
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SidebarMenuItem>

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>Crear organización</DialogTitle>
            <DialogDescription>
              Se creará una organización nueva y pasará a ser la activa.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div className="space-y-1">
              <Label>Tipo</Label>
              <div className="grid grid-cols-2 gap-2">
                {KIND_OPTIONS.map((option) => (
                  <button
                    key={option.value}
                    type="button"
                    aria-pressed={kind === option.value}
                    onClick={() => setKind(option.value)}
                    className={cn(
                      "rounded-md border p-3 text-left transition-colors",
                      kind === option.value
                        ? "border-primary bg-primary/5"
                        : "hover:bg-muted/50",
                    )}
                  >
                    <div className="flex items-center gap-1.5 text-sm font-medium">
                      <option.icon className="size-4" />
                      {option.label}
                    </div>
                    <p className="mt-1 text-xs text-muted-foreground">{option.description}</p>
                  </button>
                ))}
              </div>
            </div>
            <div className="space-y-1">
              <Label htmlFor="org-name">Nombre</Label>
              <Input
                id="org-name"
                autoFocus
                value={name}
                onChange={(e) => setName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && name.trim() && !busy) createOrg();
                }}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              Cancelar
            </Button>
            <Button disabled={busy || !name.trim()} onClick={createOrg}>
              {busy ? "Creando…" : "Crear"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </SidebarMenu>
  );
}
