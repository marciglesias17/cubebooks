"use client";

// Who is logged in and which organization is active, as the shell loaded it
// from /auth/me. Pages under the (app) shell read it from here instead of
// asking the server again; outside the shell (login, public pages) it is null.

import { createContext, useContext } from "react";
import type { SidebarUser } from "@/components/app/sidebar";

export const SessionContext = createContext<SidebarUser | null>(null);

export function useSession(): SidebarUser | null {
  return useContext(SessionContext);
}
