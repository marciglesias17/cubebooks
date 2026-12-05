// Server entry of the panel layout; the shell itself (auth guard, sidebar)
// is a client component in ./app-shell.
//
// The panel is rendered on request, not prerendered at build time, because
// list filters live in the query string (lib/use-url-filters). With a
// prerendered page the Next.js 16.2 client router records the page with the
// query string of the URL the browser first loaded, and from then on every
// link to that page (the sidebar entry, router.push with other filters) lands
// on those first filters again until a full reload. Rendering on request
// makes the router key each page by the query string it was really asked for.
import { connection } from "next/server";
import { AppShell } from "./app-shell";

export default async function AppLayout({ children }: { children: React.ReactNode }) {
  await connection();
  return <AppShell>{children}</AppShell>;
}
