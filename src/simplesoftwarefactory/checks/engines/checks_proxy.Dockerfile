# The checks' allowlisting proxy (checks.py): tinyproxy, the only way out of the internal
# simplesf-checks Docker network. Its config and filter come from the platform's state directory,
# mounted read-only at /etc/simplesf-proxy; the platform rewrites the filter while a check runs and
# tells tinyproxy to reload it (SIGUSR1). Built and run by the simplesf-checks-proxy unit
# (commands/install_services.py).

FROM alpine:3.22
RUN apk add --no-cache tinyproxy
USER nobody
ENTRYPOINT ["tinyproxy", "-d", "-c", "/etc/simplesf-proxy/tinyproxy.conf"]
