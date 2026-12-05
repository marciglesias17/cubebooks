# Frontend image: Next.js standalone build.
FROM node:26-alpine AS builder
WORKDIR /srv
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# Next standalone bakes next.config (and its env reads) at build time, so the
# /api rewrite destination must be fixed here, not at runtime.
ARG API_URL=http://api:8000
ENV API_URL=$API_URL
# One id per build for Next's version-skew protection (next.config
# deploymentId). Pass the commit with --build-arg DEPLOYMENT_ID=$(git rev-parse
# --short HEAD); without it the build time is used, which is just as unique.
ARG DEPLOYMENT_ID=
RUN DEPLOYMENT_ID="${DEPLOYMENT_ID:-$(date +%s)}" npm run build

FROM node:26-alpine
WORKDIR /srv
ENV NODE_ENV=production
COPY --from=builder /srv/.next/standalone ./
COPY --from=builder /srv/.next/static ./.next/static
COPY --from=builder /srv/public ./public
EXPOSE 3000
CMD ["node", "server.js"]
