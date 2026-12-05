# AGENTS.md (frontend)

See the [root `AGENTS.md`](../AGENTS.md) for the project as a whole.

## This is NOT the Next.js you know

This is Next.js 16, which has breaking changes: APIs, conventions and file
structure may differ from what you know. Read the relevant guide in
`node_modules/next/dist/docs/` before writing code, and heed deprecation
warnings.

Gotchas that already affect this app:

- Page `params` are Promises. Resolve them (`use()` in client components) in
  the dynamic `[id]` / `[token]` routes.
- `next.config.ts` uses `output: "standalone"`, and the `/api/:path*` rewrite to
  `API_URL` is baked in at build time (it is an `ARG` in `frontend/Dockerfile`).
  Changing `API_URL` means rebuilding the image.
- Runtime settings the browser needs (for example the Turnstile site key) come
  from the API (`GET /api/auth/config`), not from build-time env vars.
- `agentRules` and `experimental.agentUpgrade` are off in `next.config.ts`, so
  Next does not overwrite this file. Keep it hand-written.

## UI conventions

- All UI copy is Spanish.
- Components live in `components/ui` (shadcn primitives) and `components/app`
  (app-specific).
- Table cells in `components/ui/table.tsx` are `whitespace-nowrap`; a `max-w-*`
  on the `<td>` does nothing. Wrap long text in `components/app/long-text.tsx`.

## Checks

```bash
npm ci
npx tsc --noEmit
npm run lint
npm run build
```
