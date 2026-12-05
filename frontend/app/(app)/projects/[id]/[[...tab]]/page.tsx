"use client";

// Project sheet. Tabs are URL-addressable (/projects/<id>/<slug>) following the
// settings page pattern; the wrapper owns the project so the header does not
// flicker when you switch tabs.

import { use, useCallback, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, ApiError } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { PageHeader } from "@/components/app/page-header";
import { BillingTab } from "../../billing-tab";
import { HoursTab } from "../../hours-tab";
import { OverviewTab } from "../../overview-tab";
import { ProfitabilityTab } from "../../profitability-tab";
import { ProjectTimerButton } from "../../project-timer-button";
import { ProjectSettingsTab } from "../../settings-tab";
import { TasksTab } from "../../tasks-tab";
import {
  BILLING_LABEL,
  STATUS_BADGE,
  STATUS_LABEL,
  type ProjectDetail,
} from "../../shared";

// The first entry is the default rendered at the bare /projects/<id> URL.
const TABS = [
  { slug: "", label: "Resumen", Content: OverviewTab },
  { slug: "tareas", label: "Tareas", Content: TasksTab },
  { slug: "horas", label: "Horas", Content: HoursTab },
  { slug: "facturacion", label: "Facturación", Content: BillingTab },
  { slug: "rentabilidad", label: "Rentabilidad", Content: ProfitabilityTab },
  { slug: "configuracion", label: "Configuración", Content: ProjectSettingsTab },
] as const;

export default function ProjectPage({
  params,
}: {
  params: Promise<{ id: string; tab?: string[] }>;
}) {
  const { id } = use(params);
  const pathname = usePathname();
  const router = useRouter();
  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [missing, setMissing] = useState(false);

  const fetchProject = useCallback(async () => {
    try {
      setProject(await api<ProjectDetail>(`/projects/${id}`));
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setMissing(true);
        return;
      }
      toast.error(err instanceof ApiError ? err.message : "Error cargando el proyecto");
    }
  }, [id]);
  const { reload: refresh } = useLoad(fetchProject);

  // The active tab is whatever follows the project id; an unknown slug falls
  // back to the overview.
  const segment = pathname.replace(new RegExp(`^/projects/${id}/?`), "");
  const active = TABS.some((tab) => tab.slug === segment) ? segment : "";

  if (missing) {
    return <PageHeader title="Proyecto no encontrado" backHref="/projects" />;
  }
  if (!project) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title={project.name}
        description={
          [project.code, project.contact_name ?? "Proyecto interno",
           BILLING_LABEL[project.billing_mode]]
            .filter(Boolean)
            .join(" · ")
        }
        backHref="/projects"
        actions={
          <>
            <Badge variant="outline" className={STATUS_BADGE[project.status]}>
              {STATUS_LABEL[project.status]}
            </Badge>
            <ProjectTimerButton projectId={project.id} onStopped={refresh} />
          </>
        }
      />

      <Tabs
        value={active}
        onValueChange={(slug) =>
          router.push(slug === "" ? `/projects/${id}` : `/projects/${id}/${slug}`)
        }
      >
        <div className="-mx-1 overflow-x-auto px-1">
          <TabsList className="w-max">
            {TABS.map((tab) => (
              <TabsTrigger key={tab.slug || "resumen"} value={tab.slug}>
                {tab.label}
              </TabsTrigger>
            ))}
          </TabsList>
        </div>
        {TABS.map(({ slug, Content }) => (
          <TabsContent key={slug || "resumen"} value={slug}>
            <Content project={project} refresh={refresh} />
          </TabsContent>
        ))}
      </Tabs>
    </div>
  );
}
