FROM node:24-alpine AS build
WORKDIR /site
RUN npm install --global pnpm@11.19.0
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY index.html tsconfig.json vite.config.ts ./
COPY src ./src
COPY public ./public
RUN pnpm run build

FROM node:24-alpine
LABEL org.opencontainers.image.title="AutoDev Website" org.opencontainers.image.version="1.0-Alpha.41"
ENV NODE_ENV=production HOST=0.0.0.0 PORT=4173 SITE_DATA_DIR=/site/data
WORKDIR /site
COPY --from=build /site/dist ./dist
COPY server.mjs ./server.mjs
RUN mkdir -p /site/data && chown -R node:node /site
USER node
EXPOSE 4173
HEALTHCHECK --interval=30s --timeout=3s CMD node -e "fetch('http://127.0.0.1:4173/healthz').then(r=>{if(!r.ok)process.exit(1)}).catch(()=>process.exit(1))"
CMD ["node", "server.mjs"]
