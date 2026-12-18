#!/usr/bin/env bash
# Registers the MCP server in AI Gateway as tool server "weather": the gateway calls
# https://<MCP_HOST>/mcp with the server's API key in X-Api-Key, and publishes the tools to the agent
# as weather_<tool> on https://<gateway>/default/toolservers/weather/mcp.
# Run after the MCP server is deployed and its certificate is issued (make aks-deploy does).
# Registering again replaces the source, so a new key or host name takes effect.
#   usage: scripts/aks-gateway-mcp.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck disable=SC1091
source "$ROOT/infra/aks.env"
# shellcheck disable=SC1091
source "$ROOT/deploy/k8s/overlays/aks/generated/weather-mcp.env"
umask 077
ENDPOINTS=$(mktemp)
trap 'rm -f "$ENDPOINTS"' EXIT
cat > "$ENDPOINTS" <<JSON
[{"kind": "mcp", "namespace": "weather", "required": true,
  "mcp": {"url": "https://$MCP_HOST/mcp", "transport": "streamableHttp"},
  "credentials": {"type": "header", "headers": {"X-Api-Key": ["$MCP_API_KEY"]}}}]
JSON
GW=(--gateway-name "$GATEWAY" -g "$AKS_RG" -n weather)
if az aigateway mcp show "${GW[@]}" -o none 2>/dev/null; then
  az aigateway mcp update "${GW[@]}" --endpoints "@$ENDPOINTS" -o none
else
  az aigateway mcp create "${GW[@]}" --display-name "Weather (Open-Meteo)" \
    --description "get_weather: current weather and forecast for a place" --endpoints "@$ENDPOINTS" -o none
fi
echo "MCP server registered: https://$GATEWAY_HOST/default/toolservers/weather/mcp -> https://$MCP_HOST/mcp"
