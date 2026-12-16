import math

import httpx

# Inner text is the HighP99 alert expression verbatim (tests/test_autoscaler_main.py checks it).
P99_QUERY = (
    "max(histogram_quantile(0.99, sum by (op, le) (rate(kv_request_duration_seconds_bucket[1m]))))"
)
MS_PER_S = 1000.0


def p99_ms(prom: httpx.Client) -> float | None:
    """Worst p99 over ops in ms; None when there is no traffic to measure."""
    r = prom.get("/api/v1/query", params={"query": P99_QUERY})
    r.raise_for_status()
    result = r.json()["data"]["result"]
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if math.isnan(value) else value * MS_PER_S
