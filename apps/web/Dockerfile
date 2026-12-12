# Build the static bundle, then serve it with nginx, which also reverse-proxies the
# platform API and the AI service so the browser sees one origin (ADR-0018).
FROM node:22.23-bookworm-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginx:1.29-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY proxy_common.conf /etc/nginx/proxy_common.conf
# Unprivileged: writable temp/pid paths for the nginx user.
RUN sed -i 's#^pid .*#pid /tmp/nginx.pid;#' /etc/nginx/nginx.conf \
 && mkdir -p /var/cache/nginx && chown -R nginx:nginx /var/cache/nginx /usr/share/nginx/html
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
USER nginx
