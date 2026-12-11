FROM grafana/grafana:12.3.0
ENV GF_AUTH_ANONYMOUS_ENABLED=true \
    GF_AUTH_ANONYMOUS_ORG_ROLE=Viewer \
    GF_SECURITY_ADMIN_PASSWORD__FILE=/run/grafana-admin \
    KV_PROMETHEUS_URL=http://localhost:9090
COPY provisioning /etc/grafana/provisioning
COPY dashboards /var/lib/grafana/dashboards
