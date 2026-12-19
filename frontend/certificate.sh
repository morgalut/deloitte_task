#!/bin/sh
# Runs before nginx starts. Makes a certificate of our own for https, which browsers require for the microphone.
# It is kept in a volume, so a phone has to accept it only once. A new one is made a month before it expires.
set -e
cd /certs
if [ ! -s key.pem ] || ! openssl x509 -checkend 2592000 -noout -in cert.pem >/dev/null 2>&1; then
    umask 077
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 365 \
        -subj "/CN=Airport intelligence" -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" \
        -keyout key.pem -out cert.pem 2>/dev/null
    echo "certificate.sh: made a new certificate"
fi
