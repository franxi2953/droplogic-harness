#!/usr/bin/env bash
# Run directly from fish, Bash or zsh: ./scripts/test_dgx.sh
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
    cat <<'HELP'
Uso: test_dgx.sh [mensaje] [none|low|medium|high] [summary|full|hidden]

Ejemplos:
  ./scripts/test_dgx.sh
  ./scripts/test_dgx.sh 'Explica qué es un gateway.' high summary
  ./scripts/test_dgx.sh 'Di exactamente: RESPONSES_OK' low hidden

La API key se lee de DGX_GATEWAY_API_KEY o se pide sin mostrarla.
Define DGX_GATEWAY_URL con la URL base de tu gateway (sin /v1).
HELP
    exit 0
fi

if (( $# > 3 )); then
    echo 'Demasiados argumentos. Usa --help.' >&2
    exit 2
fi

prompt="${1:-Di exactamente: RESPONSES_OK}"
effort="${2:-low}"
visibility="${3:-summary}"
base_url="${DGX_GATEWAY_URL:?Define DGX_GATEWAY_URL antes de continuar}"

case "$effort" in
    none|low|medium|high) ;;
    *) echo 'Nivel inválido: usa none, low, medium o high.' >&2; exit 2 ;;
esac
case "$visibility" in
    summary|full|hidden) ;;
    *) echo 'Visibilidad inválida: usa summary, full o hidden.' >&2; exit 2 ;;
esac

for dependency in curl python3; do
    if ! command -v "$dependency" >/dev/null 2>&1; then
        echo "Falta instalar $dependency." >&2
        exit 1
    fi
done

api_key="${DGX_GATEWAY_API_KEY:-}"
if [[ -z "$api_key" ]]; then
    read -r -s -p 'DGX API key: ' api_key
    printf '\n' >&2
fi
if [[ -z "$api_key" ]]; then
    echo 'La API key no puede estar vacía.' >&2
    exit 2
fi

temp_dir="$(mktemp -d)"
trap 'rm -rf "$temp_dir"' EXIT
python3 - "$prompt" "$effort" "$visibility" > "$temp_dir/request.json" <<'PY'
import json
import sys

print(json.dumps({
    "model": "dgx-auto",
    "instructions": "Responde brevemente.",
    "input": sys.argv[1],
    "reasoning": {"effort": sys.argv[2]},
    "x_dgx_reasoning_visibility": sys.argv[3],
    "parallel_tool_calls": False,
    "tool_choice": "auto",
}))
PY

printf 'Consultando DGX · nivel=%s · visibilidad=%s…\n' "$effort" "$visibility" >&2
http_status="$(curl --max-time 900 --silent --show-error \
    -H "Authorization: Bearer $api_key" \
    -H 'Content-Type: application/json' \
    --data-binary "@$temp_dir/request.json" \
    --output "$temp_dir/response.json" \
    --write-out '%{http_code}' \
    "${base_url%/}/v1/responses")"

# Python formats the result, so jq is optional.
python3 - "$temp_dir/response.json" "$http_status" <<'PY'
import json
import sys
from pathlib import Path

raw = Path(sys.argv[1]).read_text(encoding="utf-8")
status = int(sys.argv[2])
try:
    data = json.loads(raw)
except ValueError:
    print(f"HTTP {status}: respuesta no JSON\n{raw}", file=sys.stderr)
    sys.exit(1)
if not isinstance(data, dict):
    print(f"HTTP {status}: formato de respuesta inesperado\n{raw}", file=sys.stderr)
    sys.exit(1)
if status >= 400 or data.get("error"):
    print(f"HTTP {status}", file=sys.stderr)
    print(json.dumps(data, ensure_ascii=False, indent=2), file=sys.stderr)
    sys.exit(1)

routing = data.get("dgx_routing") or {}
result = {
    "output_text": data.get("output_text"),
    "output": data.get("output", []),
    "routing": {key: routing[key] for key in (
        "request_id", "reasoner", "tool_caller", "reasoning_effort",
        "reasoning_visibility", "reasoner_attempts", "executor_attempts",
        "reasoner_tools_received", "tool_caller_tools_received", "context_limits",
    ) if key in routing},
}
print(json.dumps(result, ensure_ascii=False, indent=2))
PY
