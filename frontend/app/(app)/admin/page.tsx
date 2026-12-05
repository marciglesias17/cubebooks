"use client";

// Platform administration (superadmin only): cross-organization management of
// users and organizations on top of /api/admin/*. Non-superadmins get an
// empty state — the backend rejects them with 403 anyway.

import { useCallback, useEffect, useState } from "react";
import { Copy, MoreHorizontal, Plus, TriangleAlert } from "lucide-react";
import { toast } from "sonner";
import { api, patch, post, ApiError } from "@/lib/api";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { DataTable, type Column } from "@/components/app/data-table";
import { EmptyState } from "@/components/app/empty-state";
import { LongText } from "@/components/app/long-text";
import { OrgKindCards } from "@/components/app/onboarding-gate";
import type { OrgKind } from "@/components/app/org-switcher";
import { PageHeader } from "@/components/app/page-header";

// --- Types (mirror backend/app/modules/admin/router.py schemas) ----------------

type AdminUserOrg = { id: string; name: string; role: string };

type AdminUser = {
  id: string;
  email: string;
  name: string;
  is_active: boolean;
  is_superadmin: boolean;
  email_verified: boolean;
  created_at: string;
  organizations: AdminUserOrg[];
};

// POST /admin/users only: generated_password is set when the password was
// generated server-side and is shown exactly once.
type AdminUserCreated = AdminUser & { generated_password: string | null };

type AdminOrg = {
  id: string;
  name: string;
  kind: OrgKind;
  created_at: string;
  members: number;
};

// --- Helpers -------------------------------------------------------------------

const ACTIVE_BADGE = "border-emerald-200 bg-emerald-100 text-emerald-700";
const INACTIVE_BADGE = "border-zinc-300 bg-zinc-200 text-zinc-600";

/** Render an ISO datetime as DD/MM/YYYY (date part only). */
function formatDate(iso: string): string {
  const [year, month, day] = iso.slice(0, 10).split("-");
  return `${day}/${month}/${year}`;
}

// --- Page ----------------------------------------------------------------------

export default function AdminPage() {
  // null = /auth/me still loading; false = not a superadmin.
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [tab, setTab] = useState("users");
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [orgs, setOrgs] = useState<AdminOrg[] | null>(null);

  // Create-user dialog.
  const [userDialogOpen, setUserDialogOpen] = useState(false);
  const [userEmail, setUserEmail] = useState("");
  const [userName, setUserName] = useState("");
  const [userPassword, setUserPassword] = useState("");
  const [userBusy, setUserBusy] = useState(false);
  // When set, the dialog switches to the show-once generated-password view.
  const [generatedPassword, setGeneratedPassword] = useState<string | null>(null);

  // Reset-password dialog (open while a user is selected).
  const [resetUser, setResetUser] = useState<AdminUser | null>(null);
  const [newPassword, setNewPassword] = useState("");
  const [resetBusy, setResetBusy] = useState(false);

  // Create-organization dialog.
  const [orgDialogOpen, setOrgDialogOpen] = useState(false);
  const [orgName, setOrgName] = useState("");
  const [orgKind, setOrgKind] = useState<OrgKind>("business");
  const [orgOwnerId, setOrgOwnerId] = useState("");
  const [orgBusy, setOrgBusy] = useState(false);

  useEffect(() => {
    api<{ is_superadmin: boolean }>("/auth/me")
      .then((me) => setAllowed(me.is_superadmin))
      .catch(() => setAllowed(false));
  }, []);

  const refreshUsers = useCallback(() => {
    api<AdminUser[]>("/admin/users").then(setUsers).catch(console.error);
  }, []);

  const refreshOrgs = useCallback(() => {
    api<AdminOrg[]>("/admin/organizations").then(setOrgs).catch(console.error);
  }, []);

  useEffect(() => {
    if (allowed) {
      refreshUsers();
      refreshOrgs();
    }
  }, [allowed, refreshUsers, refreshOrgs]);

  // --- Users actions ---

  function openUserDialog() {
    setUserEmail("");
    setUserName("");
    setUserPassword("");
    setGeneratedPassword(null);
    setUserDialogOpen(true);
  }

  function closeUserDialog() {
    // After showing a generated password the list is stale (new row missing).
    if (generatedPassword) refreshUsers();
    setUserDialogOpen(false);
    setGeneratedPassword(null);
  }

  async function createUser() {
    setUserBusy(true);
    try {
      const created = await post<AdminUserCreated>("/admin/users", {
        email: userEmail.trim(),
        name: userName.trim(),
        ...(userPassword ? { password: userPassword } : {}),
      });
      if (created.generated_password) {
        // Keep the dialog open: the password is shown exactly once.
        setGeneratedPassword(created.generated_password);
      } else {
        toast.success("Usuario creado");
        setUserDialogOpen(false);
        refreshUsers();
      }
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error al crear el usuario");
    } finally {
      setUserBusy(false);
    }
  }

  async function copyGeneratedPassword() {
    if (!generatedPassword) return;
    try {
      await navigator.clipboard.writeText(generatedPassword);
      toast.success("Contraseña copiada");
    } catch {
      toast.error("No se pudo copiar la contraseña");
    }
  }

  async function toggleActive(user: AdminUser) {
    try {
      await patch(`/admin/users/${user.id}`, { is_active: !user.is_active });
      toast.success(user.is_active ? "Usuario desactivado" : "Usuario activado");
      refreshUsers();
    } catch (err) {
      // Surfaces the backend detail, e.g. self-deactivation (422).
      toast.error(err instanceof ApiError ? err.message : "Error al actualizar el usuario");
    }
  }

  async function toggleSuperadmin(user: AdminUser) {
    try {
      await patch(`/admin/users/${user.id}`, { is_superadmin: !user.is_superadmin });
      toast.success(
        user.is_superadmin
          ? "Rol de superadministrador retirado"
          : `${user.email} ahora es superadministrador`,
      );
      refreshUsers();
    } catch (err) {
      // Surfaces the backend detail, e.g. self-demotion (422).
      toast.error(err instanceof ApiError ? err.message : "Error al actualizar el usuario");
    }
  }

  function openResetDialog(user: AdminUser) {
    setNewPassword("");
    setResetUser(user);
  }

  async function resetPassword() {
    if (!resetUser) return;
    setResetBusy(true);
    try {
      await patch(`/admin/users/${resetUser.id}`, { password: newPassword });
      toast.success("Contraseña actualizada");
      setResetUser(null);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error al cambiar la contraseña");
    } finally {
      setResetBusy(false);
    }
  }

  // --- Organizations actions ---

  function openOrgDialog() {
    setOrgName("");
    setOrgKind("business");
    setOrgOwnerId("");
    setOrgDialogOpen(true);
  }

  async function createOrg() {
    setOrgBusy(true);
    try {
      await post("/admin/organizations", {
        name: orgName.trim(),
        kind: orgKind,
        owner_user_id: orgOwnerId,
      });
      toast.success("Organización creada");
      setOrgDialogOpen(false);
      refreshOrgs();
      // The owner gained a membership, so the users list changed too.
      refreshUsers();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error al crear la organización");
    } finally {
      setOrgBusy(false);
    }
  }

  // --- Columns ---

  // Narrow screens keep email, status, role and actions; the rest steps aside into
  // the row's info tooltip (showFrom) until there is room for it.
  const userColumns: Column<AdminUser>[] = [
    {
      key: "email",
      label: "Email",
      render: (user) => (
        <span className="font-medium">
          <LongText text={user.email} className="max-w-52 lg:max-w-56 2xl:max-w-72" />
        </span>
      ),
    },
    {
      key: "name",
      label: "Nombre",
      showFrom: "lg",
      render: (user) => <LongText text={user.name} className="max-w-40 2xl:max-w-56" />,
    },
    {
      key: "organizations",
      label: "Organizaciones",
      showFrom: "xl",
      render: (user) =>
        user.organizations.length > 0 ? (
          <div className="flex flex-wrap gap-1">
            {user.organizations.map((org) => (
              // Long names are clipped; the role always stays readable.
              <Badge
                key={org.id}
                variant="secondary"
                className="max-w-40 2xl:max-w-64"
                title={`${org.name} · ${org.role}`}
              >
                <span className="truncate">{org.name}</span>
                <span className="shrink-0">· {org.role}</span>
              </Badge>
            ))}
          </div>
        ) : (
          "—"
        ),
      tooltip: (user) =>
        user.organizations.length > 0 ? (
          <ul>
            {user.organizations.map((org) => (
              <li key={org.id}>
                {org.name} · {org.role}
              </li>
            ))}
          </ul>
        ) : (
          "—"
        ),
    },
    {
      key: "is_active",
      label: "Estado",
      className: "w-24",
      render: (user) => (
        <Badge variant="outline" className={user.is_active ? ACTIVE_BADGE : INACTIVE_BADGE}>
          {user.is_active ? "Activo" : "Inactivo"}
        </Badge>
      ),
    },
    {
      key: "email_verified",
      label: "Verificado",
      className: "w-24",
      showFrom: "2xl",
      render: (user) => (
        <Badge variant={user.email_verified ? "secondary" : "outline"}>
          {user.email_verified ? "Sí" : "No"}
        </Badge>
      ),
      tooltip: (user) => (user.email_verified ? "Sí" : "No"),
    },
    {
      key: "is_superadmin",
      label: "Superadmin",
      className: "w-28",
      render: (user) => (user.is_superadmin ? <Badge>Superadmin</Badge> : null),
    },
    {
      key: "created_at",
      label: "Creado",
      className: "w-28",
      showFrom: "xl",
      render: (user) => <span className="tabular-nums">{formatDate(user.created_at)}</span>,
    },
    {
      key: "actions",
      label: "",
      className: "w-10 text-right",
      render: (user) => (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon-sm" aria-label="Acciones">
              <MoreHorizontal className="size-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={() => openResetDialog(user)}>
              Restablecer contraseña
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => toggleSuperadmin(user)}>
              {user.is_superadmin ? "Quitar superadmin" : "Hacer superadmin"}
            </DropdownMenuItem>
            {user.is_active ? (
              <DropdownMenuItem variant="destructive" onSelect={() => toggleActive(user)}>
                Desactivar
              </DropdownMenuItem>
            ) : (
              <DropdownMenuItem onSelect={() => toggleActive(user)}>Activar</DropdownMenuItem>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      ),
    },
  ];

  const orgColumns: Column<AdminOrg>[] = [
    {
      key: "name",
      label: "Nombre",
      render: (org) => (
        <span className="font-medium">
          <LongText text={org.name} className="max-w-48 lg:max-w-80 xl:max-w-lg" />
        </span>
      ),
    },
    {
      key: "kind",
      label: "Tipo",
      className: "w-28",
      render: (org) => (
        <Badge variant={org.kind === "personal" ? "secondary" : "outline"}>
          {org.kind === "personal" ? "Personal" : "Empresa"}
        </Badge>
      ),
    },
    { key: "members", label: "Miembros", className: "w-24" },
    {
      key: "created_at",
      label: "Creada",
      className: "w-28",
      render: (org) => <span className="tabular-nums">{formatDate(org.created_at)}</span>,
    },
  ];

  // --- Render ---

  if (allowed === null) {
    return (
      <div className="flex h-full items-center justify-center text-muted-foreground">
        Cargando…
      </div>
    );
  }

  if (!allowed) {
    return (
      <EmptyState
        title="Solo superadministradores"
        description="No tienes permisos para acceder a la administración de la plataforma."
      />
    );
  }

  return (
    <div>
      <PageHeader
        title="Administración"
        description="Usuarios y organizaciones de toda la plataforma"
        actions={
          tab === "users" ? (
            <Button onClick={openUserDialog}>
              <Plus className="size-4" />
              Crear usuario
            </Button>
          ) : (
            <Button onClick={openOrgDialog}>
              <Plus className="size-4" />
              Crear organización
            </Button>
          )
        }
      />

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList>
          <TabsTrigger value="users">Usuarios</TabsTrigger>
          <TabsTrigger value="orgs">Organizaciones</TabsTrigger>
        </TabsList>

        <TabsContent value="users">
          <DataTable
            columns={userColumns}
            rows={users ?? []}
            loading={users === null}
            emptyText="Sin usuarios"
          />
        </TabsContent>

        <TabsContent value="orgs">
          <DataTable
            columns={orgColumns}
            rows={orgs ?? []}
            loading={orgs === null}
            emptyText="Sin organizaciones"
          />
        </TabsContent>
      </Tabs>

      {/* Create user: form view, then the show-once generated password view. */}
      <Dialog
        open={userDialogOpen}
        onOpenChange={(open) => {
          if (!open) closeUserDialog();
        }}
      >
        <DialogContent className="sm:max-w-sm">
          {generatedPassword ? (
            <>
              <DialogHeader>
                <DialogTitle>Usuario creado</DialogTitle>
                <DialogDescription>{userEmail.trim()}</DialogDescription>
              </DialogHeader>
              <div className="space-y-4">
                <Alert variant="destructive">
                  <TriangleAlert />
                  <AlertTitle>Guárdala ahora — no se volverá a mostrar</AlertTitle>
                  <AlertDescription>
                    Comparte la contraseña con el usuario por un canal seguro.
                  </AlertDescription>
                </Alert>
                <div className="space-y-1">
                  <Label htmlFor="admin-generated-password">Contraseña generada</Label>
                  <div className="flex gap-2">
                    <Input
                      id="admin-generated-password"
                      readOnly
                      value={generatedPassword}
                      className="font-mono"
                      onFocus={(e) => e.currentTarget.select()}
                    />
                    <Button variant="outline" onClick={copyGeneratedPassword}>
                      <Copy className="size-4" />
                      Copiar
                    </Button>
                  </div>
                </div>
              </div>
              <DialogFooter>
                <Button onClick={closeUserDialog}>Cerrar</Button>
              </DialogFooter>
            </>
          ) : (
            <>
              <DialogHeader>
                <DialogTitle>Crear usuario</DialogTitle>
                <DialogDescription>
                  La cuenta se crea sin organización; podrá crear una o ser invitada.
                </DialogDescription>
              </DialogHeader>
              <div className="space-y-4">
                <div className="space-y-1">
                  <Label htmlFor="admin-user-email">Email</Label>
                  <Input
                    id="admin-user-email"
                    type="email"
                    autoFocus
                    value={userEmail}
                    onChange={(e) => setUserEmail(e.target.value)}
                  />
                </div>
                <div className="space-y-1">
                  <Label htmlFor="admin-user-name">Nombre</Label>
                  <Input
                    id="admin-user-name"
                    value={userName}
                    onChange={(e) => setUserName(e.target.value)}
                  />
                </div>
                <div className="space-y-1">
                  <Label htmlFor="admin-user-password">Contraseña</Label>
                  <Input
                    id="admin-user-password"
                    type="text"
                    value={userPassword}
                    onChange={(e) => setUserPassword(e.target.value)}
                  />
                  <p className="text-xs text-muted-foreground">
                    Se generará una si la dejas vacía.
                  </p>
                </div>
              </div>
              <DialogFooter>
                <Button variant="outline" onClick={closeUserDialog}>
                  Cancelar
                </Button>
                <Button
                  disabled={
                    userBusy ||
                    !userEmail.trim() ||
                    !userName.trim() ||
                    (userPassword.length > 0 && userPassword.length < 8)
                  }
                  onClick={createUser}
                >
                  {userBusy ? "Creando…" : "Crear"}
                </Button>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>

      {/* Reset password: the backend PATCH requires a typed password (min 8),
          it never generates one — only POST /admin/users does. */}
      <Dialog
        open={resetUser !== null}
        onOpenChange={(open) => {
          if (!open) setResetUser(null);
        }}
      >
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>Restablecer contraseña</DialogTitle>
            <DialogDescription>{resetUser?.email}</DialogDescription>
          </DialogHeader>
          <div className="space-y-1">
            <Label htmlFor="admin-new-password">Nueva contraseña</Label>
            <Input
              id="admin-new-password"
              type="text"
              autoFocus
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && newPassword.length >= 8 && !resetBusy) resetPassword();
              }}
            />
            <p className="text-xs text-muted-foreground">Mínimo 8 caracteres.</p>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setResetUser(null)}>
              Cancelar
            </Button>
            <Button disabled={resetBusy || newPassword.length < 8} onClick={resetPassword}>
              {resetBusy ? "Guardando…" : "Guardar"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Create organization for an existing user (owner gets admin role). */}
      <Dialog open={orgDialogOpen} onOpenChange={setOrgDialogOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>Crear organización</DialogTitle>
            <DialogDescription>
              El propietario se añade como administrador de la organización.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div className="space-y-1">
              <Label>Tipo</Label>
              <OrgKindCards value={orgKind} onChange={setOrgKind} />
            </div>
            <div className="space-y-1">
              <Label htmlFor="admin-org-name">Nombre</Label>
              <Input
                id="admin-org-name"
                value={orgName}
                onChange={(e) => setOrgName(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="admin-org-owner">Propietario</Label>
              <Select value={orgOwnerId} onValueChange={setOrgOwnerId}>
                <SelectTrigger id="admin-org-owner" className="w-full">
                  <SelectValue placeholder="Selecciona un usuario" />
                </SelectTrigger>
                <SelectContent>
                  {(users ?? []).map((user) => (
                    <SelectItem key={user.id} value={user.id}>
                      {user.email} — {user.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOrgDialogOpen(false)}>
              Cancelar
            </Button>
            <Button disabled={orgBusy || !orgName.trim() || !orgOwnerId} onClick={createOrg}>
              {orgBusy ? "Creando…" : "Crear"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
