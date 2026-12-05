"use client";

// Authenticated shell: auth guard + shadcn Sidebar (dark) + content inset.
// On mobile the fixed bottom tab bar replaces the old SidebarTrigger row;
// the full sidebar sheet stays reachable through the "Más" tab.

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { WifiOff } from "lucide-react";
import {
  api,
  ApiError,
  redirectToLogin,
  refreshSession,
  sessionRefreshAge,
} from "@/lib/api";
import { fullNavigate } from "@/lib/navigate";
import { CommandPalette } from "@/components/app/command-palette";
import { MobileTabbar } from "@/components/app/mobile-tabbar";
import { OnboardingGate } from "@/components/app/onboarding-gate";
import { SessionContext } from "@/components/app/session-context";
import { AppSidebar, type SidebarUser } from "@/components/app/sidebar";
import { TimerWidget } from "@/components/app/timer-widget";
import { Button } from "@/components/ui/button";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";

/** Dispatched on window when the app returns to the foreground, after the
 *  session has been renewed if it needed to be. */
export const FOREGROUND_EVENT = "cb:foreground";

// The access token lasts 15 minutes. Renew it when the app comes back after
// longer than this, before anything on screen is touched.
const FOREGROUND_REFRESH_MS = 10 * 60_000;

export function AppShell({ children }: { children: React.ReactNode }) {
  const [me, setMe] = useState<SidebarUser | null>(null);
  // Set when /auth/me failed for a reason other than "no session".
  const [loadFailed, setLoadFailed] = useState(false);

  // The identity on screen, for the foreground check below.
  const meRef = useRef<SidebarUser | null>(null);
  useEffect(() => {
    meRef.current = me;
  }, [me]);

  const loadMe = useCallback(() => {
    api<SidebarUser>("/auth/me")
      .then((user) => {
        setMe(user);
        setLoadFailed(false);
      })
      .catch((err) => {
        // Only a real 401 means "log in again". No coverage, a proxy error
        // during a deploy and the like must not look like a closed session.
        if (err instanceof ApiError && err.status === 401) redirectToLogin();
        else setLoadFailed(true);
      });
  }, []);

  useEffect(() => {
    loadMe();
  }, [loadMe]);

  // Retry on our own as soon as the connection is back.
  useEffect(() => {
    if (!loadFailed) return;
    window.addEventListener("online", loadMe);
    return () => window.removeEventListener("online", loadMe);
  }, [loadFailed, loadMe]);

  // Back in the foreground (app switcher, unlocked phone, tab shown again,
  // page restored from the back/forward cache): renew the session if it has
  // been a while. Requests made through api() would renew it anyway, but
  // plain URLs under /api — PDFs in an <img>, iframe or new window — would
  // just get a 401.
  useEffect(() => {
    let running = false;
    async function onForeground() {
      if (document.visibilityState !== "visible" || running) return;
      running = true;
      try {
        if (sessionRefreshAge() > FOREGROUND_REFRESH_MS) {
          if ((await refreshSession()) === "expired") {
            redirectToLogin();
            return;
          }
        }
        // Another tab may have switched organization, or logged in as someone
        // else, while this one was hidden: the active organization lives on
        // the server, so everything on screen would belong to the wrong one.
        // Start over from the home page, like the organization switcher does.
        const shown = meRef.current;
        if (shown) {
          const now = await api<SidebarUser>("/auth/me");
          if (
            now.id !== shown.id ||
            now.active_organization_id !== shown.active_organization_id
          ) {
            fullNavigate("/");
            return;
          }
        }
        window.dispatchEvent(new Event(FOREGROUND_EVENT));
      } catch {
        // Offline or the server is restarting: stay put, the next request
        // reports it.
      } finally {
        running = false;
      }
    }
    // pageshow also fires on a normal load; only a restore from the
    // back/forward cache counts as coming back.
    function onPageShow(event: PageTransitionEvent) {
      if (event.persisted) onForeground();
    }
    document.addEventListener("visibilitychange", onForeground);
    window.addEventListener("pageshow", onPageShow);
    return () => {
      document.removeEventListener("visibilitychange", onForeground);
      window.removeEventListener("pageshow", onPageShow);
    };
  }, []);

  if (!me) {
    if (loadFailed) {
      return (
        <div className="flex min-h-dvh flex-col items-center justify-center gap-4 bg-background p-6 text-center">
          <WifiOff className="size-10 text-muted-foreground" />
          <div className="space-y-1">
            <h1 className="text-lg font-semibold">Sin conexión</h1>
            <p className="text-sm text-muted-foreground">
              No se ha podido conectar con CubeBooks. Comprueba la conexión e
              inténtalo de nuevo.
            </p>
          </div>
          <Button
            className="h-11 px-6"
            onClick={() => {
              setLoadFailed(false);
              loadMe();
            }}
          >
            Reintentar
          </Button>
        </div>
      );
    }
    // Same picture as the iOS startup image (public/splash): white screen,
    // wordmark in the middle, 200 CSS px wide.
    return (
      <div
        className="flex min-h-dvh items-center justify-center bg-background"
        role="status"
        aria-label="Cargando"
      >
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src="/cubebooks-logo.png?v=2" alt="" width={200} height={72} className="h-auto w-[200px]" />
      </div>
    );
  }

  return (
    <SessionContext.Provider value={me}>
    <OnboardingGate me={me}>
      <SidebarProvider>
        <AppSidebar user={me} />
        {/* min-w-0: as a flex item the inset would otherwise grow to its
            content's min-content width, so one wide table pushed the whole
            page past the viewport instead of scrolling inside its own box. */}
        <SidebarInset className="min-w-0 bg-muted/30">
          {/* Bottom padding below md keeps content clear of the fixed tab bar
              (5rem + the iOS home-indicator safe-area inset). The top inset
              is 0 with the default status bar; it only matters if the page is
              ever drawn under the status bar or the notch. */}
          <main className="flex-1 overflow-y-auto p-6 max-md:pt-[calc(1.5rem_+_env(safe-area-inset-top))] max-md:pb-[calc(5rem_+_env(safe-area-inset-bottom))]">
            {/* Pages that keep their filters in the URL read it with
                useSearchParams (lib/use-url-filters); this boundary covers
                every panel page, so none of them needs its own. */}
            <Suspense fallback={null}>{children}</Suspense>
          </main>
        </SidebarInset>
        <MobileTabbar kind={me.active_organization_kind} />
        <CommandPalette />
        <TimerWidget />
      </SidebarProvider>
    </OnboardingGate>
    </SessionContext.Provider>
  );
}
