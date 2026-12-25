FROM alpine:latest

RUN apk add --no-cache pgbouncer postgresql-client \
    && adduser -D -u 10001 -s /sbin/nologin pgbouncer

COPY entrypoint.sh /usr/local/bin/pgbouncer-entrypoint.sh
COPY pgbouncer.ini /etc/pgbouncer/pgbouncer.ini.template
RUN chmod 755 /usr/local/bin/pgbouncer-entrypoint.sh \
    && chmod 644 /etc/pgbouncer/pgbouncer.ini.template

USER pgbouncer
EXPOSE 6432
ENTRYPOINT ["/usr/local/bin/pgbouncer-entrypoint.sh"]
