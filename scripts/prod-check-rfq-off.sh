#!/bin/sh
# Read-only prod check for the price-list-only mode (SUPPLIER_RFQ_ENABLED=false).
# Only GET requests: nothing is triggered, published, or written.
#
# Usage (all values come from the environment; nothing is stored):
#   PUBLIC_BACKEND_URL=https://... \
#   HEALTH_DETAILS_TOKEN=...   \
#   METRICS_TOKEN=...          \
#   sh scripts/prod-check-rfq-off.sh
#
# HEALTH_DETAILS_TOKEN falls back to WEBHOOK_SECRET when empty (per backend config).
set -u

base="${PUBLIC_BACKEND_URL:-}"
if [ -z "$base" ]; then
  echo "PUBLIC_BACKEND_URL is required (e.g. https://<app>.sslip.io)" >&2
  exit 2
fi
base="${base%/}"

details_token="${HEALTH_DETAILS_TOKEN:-${WEBHOOK_SECRET:-}}"
metrics_token="${METRICS_TOKEN:-}"

fail=0

get() {
  # get <path> [extra curl args...]
  path="$1"; shift
  curl -fsS --max-time 15 -H "User-Agent: prod-check-rfq-off" "$@" "${base}${path}" 2>/dev/null
}

code() {
  curl -sS -o /dev/null --max-time 15 -w '%{http_code}' "$@" "${base}$1" 2>/dev/null
}

echo "== prod-check-rfq-off against ${base} (read-only) =="

# 1. /health — liveness + DB.
health=$(get /health)
case "$health" in
  *'"db":"ok"'*) echo "PASS /health: ${health}" ;;
  "")            echo "FAIL /health: unreachable"; fail=1 ;;
  *)             echo "FAIL /health: ${health}"; fail=1 ;;
esac

# 2. /ready — schema + required heartbeats.
ready_code=$(code /ready)
ready_body=$(get /ready)
case "$ready_code" in
  200) echo "PASS /ready: ${ready_body}" ;;
  503) echo "FAIL /ready 503: ${ready_body}"; fail=1 ;;
  "")  echo "FAIL /ready: unreachable"; fail=1 ;;
  *)   echo "FAIL /ready http ${ready_code}: ${ready_body}"; fail=1 ;;
esac

# 3. /health/details — worker heartbeat and pending queues.
if [ -n "$details_token" ]; then
  details=$(get /health/details -H "X-Internal-Token: ${details_token}")
  case "$details" in
    "") echo "WARN /health/details: unreachable or 401 (check HEALTH_DETAILS_TOKEN/WEBHOOK_SECRET)" ;;
    *)  echo "PASS /health/details: ${details}" ;;
  esac
else
  echo "WARN /health/details: no HEALTH_DETAILS_TOKEN/WEBHOOK_SECRET in env — skipped"
fi

# 4. /metrics — outbox and inbox depth.
if [ -n "$metrics_token" ]; then
  metrics=$(get /metrics -H "X-Metrics-Token: ${metrics_token}")
  case "$metrics" in
    "") echo "WARN /metrics: unreachable or 401 (check METRICS_TOKEN)" ;;
    *)
      echo "PASS /metrics:"
      echo "$metrics" | grep -E "zakupki_(outbox_pending|webhook_inbox|price_lookup_miss|jev_)" \
        || echo "  (no zakupki_* counters found)"
      ;;
  esac
else
  echo "WARN /metrics: no METRICS_TOKEN in env — skipped"
fi

# 5. Manual SQL for stuck client prices (printed, not executed).
echo
echo "Manual SQL (run in Supabase when /health/details shows pending prices):"
echo "  SELECT id, request_id, status, attempts, last_error, created_at"
echo "  FROM telegram_outbox WHERE kind='client_price' AND status IN ('pending','processing','dead')"

if [ "$fail" -ne 0 ]; then
  echo "RESULT: FAIL"
  exit 1
fi
echo "RESULT: PASS (read-only checks done; no POST performed)"
