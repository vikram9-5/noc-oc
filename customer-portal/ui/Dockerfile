FROM node:20-alpine AS builder
WORKDIR /app
COPY package.json .
RUN npm install
COPY . .
RUN npm run build

FROM nginx:stable-alpine
# Official nginx image (newest nginx), patched OS packages, and run as the unprivileged
# nginx user (uid 101): pid file in /tmp, no 'user' directive, port 8080 (see nginx.conf).
RUN apk upgrade --no-cache \
 && sed -i -e '/^user /d' -e 's#^pid .*#pid /tmp/nginx.pid;#' /etc/nginx/nginx.conf \
 && chown -R 101:101 /var/cache/nginx /etc/nginx/conf.d /usr/share/nginx/html
COPY --from=builder /app/dist /usr/share/nginx/html/portal
COPY nginx.conf /etc/nginx/conf.d/default.conf
USER 101
EXPOSE 8080
