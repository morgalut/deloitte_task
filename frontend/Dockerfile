# Builds the page, then serves the finished files with nginx. Node is not in the final image.
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

# Runs without root, so it listens on 8080 (http) and 8443 (https).
FROM nginxinc/nginx-unprivileged:stable-alpine
USER root
RUN apk add --no-cache openssl && install -d -o nginx -m 700 /certs
USER nginx
COPY certificate.sh /docker-entrypoint.d/40-certificate.sh
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
