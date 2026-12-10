# The checks' allowlisting proxy (checks.py): tinyproxy, the only way out of the internal
# ssf-checks Docker network. Its config and filter come from the platform's state directory,
# mounted read-only at /etc/ssf-proxy; the platform rewrites the filter while a check runs and
# tells tinyproxy to reload it (SIGUSR1). Built and run by the ssf-checks-proxy unit
# (scripts/install_services.py).

FROM alpine:3.22
RUN apk add --no-cache tinyproxy
USER nobody
ENTRYPOINT ["tinyproxy", "-d", "-c", "/etc/ssf-proxy/tinyproxy.conf"]
