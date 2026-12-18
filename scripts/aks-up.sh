#!/usr/bin/env bash
# Creates (or completes) everything the AKS deployment needs, in its own resource group, and writes
# infra/aks.env for scripts/aks-config.sh. Safe to run again: it only creates what is missing.
#
#   AKS (Free tier, one node): Azure CNI Overlay with Cilium, Advanced Container Networking Services
#       (for FQDN network policies), workload identity, managed Gateway API + application routing (Istio)
#   ACR (Basic), attached to the cluster
#   a user-assigned identity for the agent, federated with its Kubernetes service account
#   AI Gateway (Microsoft.ApiManagement/aigateways): the Foundry deployments from `make azure-up` as
#       models, called with the gateway's own identity; the agent's identity may call the gateway
#   cert-manager (Let's Encrypt for the MCP server's TLS name)
#
# The MCP server is registered in the gateway by scripts/aks-gateway-mcp.sh, after it is deployed.
#   usage: scripts/aks-up.sh <resource group> <location> <Foundry resource group>
set -euo pipefail
RG=${1:?resource group}
LOCATION=${2:?location}
FOUNDRY_RG=${3:?resource group of the Foundry account (make azure-up)}
DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$DIR/infra/aks.env"
CERT_MANAGER_VERSION=v1.22.0
NODE_SIZE=${NODE_SIZE:-Standard_B4ms}   # 4 vCPU, 16 GiB, burstable: enough for one node of this demo

az account show --query name -o tsv >/dev/null || { echo "Sign in first: az login" >&2; exit 1; }
SUB=$(az account show --query id -o tsv)
SUFFIX=$(printf '%s/%s' "$SUB" "$RG" | sha1sum | head -c 8)
AKS=aks-weather
ACR=acrweather$SUFFIX
GATEWAY=aigw-weather-$SUFFIX
AGENT_ID=id-weather-agent
DNS_LABEL=weather-mcp-$SUFFIX
WEB_DNS_LABEL=weather-$SUFFIX
exists() { "$@" -o none 2>/dev/null; }
step() { echo "== $*"; }

step "resource group $RG"
az group create --name "$RG" --location "$LOCATION" --tags project=agent-starter-k8s -o none

step "container registry $ACR"
exists az acr show -n "$ACR" -g "$RG" || az acr create -n "$ACR" -g "$RG" --sku Basic -o none

step "AKS cluster $AKS (takes about ten minutes the first time)"
exists az aks show -n "$AKS" -g "$RG" || az aks create -n "$AKS" -g "$RG" --location "$LOCATION" \
  --tier free --node-count 1 --node-vm-size "$NODE_SIZE" --os-sku AzureLinux \
  --network-plugin azure --network-plugin-mode overlay --network-dataplane cilium \
  --enable-acns --disable-acns-observability \
  --enable-oidc-issuer --enable-workload-identity \
  --enable-gateway-api --enable-app-routing-istio \
  --attach-acr "$ACR" --no-ssh-key -o none
az aks get-credentials -n "$AKS" -g "$RG" --context "$AKS" --overwrite-existing -o none

step "agent identity $AGENT_ID (workload identity for service account weather/weather-agent)"
exists az identity show -n "$AGENT_ID" -g "$RG" || az identity create -n "$AGENT_ID" -g "$RG" -o none
ISSUER=$(az aks show -n "$AKS" -g "$RG" --query oidcIssuerProfile.issuerUrl -o tsv)
exists az identity federated-credential show -n weather-agent --identity-name "$AGENT_ID" -g "$RG" ||
  az identity federated-credential create -n weather-agent --identity-name "$AGENT_ID" -g "$RG" \
    --issuer "$ISSUER" --subject system:serviceaccount:weather:weather-agent \
    --audiences api://AzureADTokenExchange -o none
AGENT_CLIENT_ID=$(az identity show -n "$AGENT_ID" -g "$RG" --query clientId -o tsv)
AGENT_PRINCIPAL=$(az identity show -n "$AGENT_ID" -g "$RG" --query principalId -o tsv)

step "AI Gateway $GATEWAY"
exists az aigateway show -n "$GATEWAY" -g "$RG" ||
  az aigateway create -n "$GATEWAY" -g "$RG" --location "$LOCATION" --sku Standard --system-assigned true -o none
GATEWAY_ID=$(az aigateway show -n "$GATEWAY" -g "$RG" --query id -o tsv)
GATEWAY_HOST=$(az aigateway show -n "$GATEWAY" -g "$RG" --query properties.frontend.defaultHostname -o tsv)

# The gateway calls Foundry with its own identity (Foundry User, granted by the import).
FOUNDRY=$(az cognitiveservices account list -g "$FOUNDRY_RG" --query "[?kind=='AIServices'].name | [0]" -o tsv)
[ -n "$FOUNDRY" ] || { echo "No Foundry account in $FOUNDRY_RG; run make azure-up first." >&2; exit 1; }
FOUNDRY_ID=$(az cognitiveservices account show -n "$FOUNDRY" -g "$FOUNDRY_RG" --query id -o tsv)
step "models: Foundry account $FOUNDRY"
exists az aigateway model-provider show --gateway-name "$GATEWAY" -g "$RG" -n "$FOUNDRY" ||
  az aigateway model-provider create --gateway-name "$GATEWAY" -g "$RG" -n "$FOUNDRY" \
    --foundry-resource-id "$FOUNDRY_ID" --import-models true -o none

# What the agent asks for: a callable alias, so the deployment behind it can change without the agent knowing.
DEPLOYMENT=$(sed -n 's/^MODEL=openai://p' "$DIR/infra/generated.env")
step "model alias weather-chat -> $DEPLOYMENT"
exists az aigateway model-alias show --gateway-name "$GATEWAY" -g "$RG" -n weather-chat ||
  az aigateway model-alias create --gateway-name "$GATEWAY" -g "$RG" -n weather-chat --routing-name weather-chat \
    --backend-model resource-id="$FOUNDRY/models/$DEPLOYMENT" -o none

# Only the agent's identity may call the gateway: models and tools.
step "role AI Gateway User for the agent on the gateway"
[ -n "$(az role assignment list --assignee "$AGENT_PRINCIPAL" --scope "$GATEWAY_ID" --role "AI Gateway User" --query '[0].id' -o tsv)" ] ||
  az role assignment create --assignee-object-id "$AGENT_PRINCIPAL" --assignee-principal-type ServicePrincipal \
    --role "AI Gateway User" --scope "$GATEWAY_ID" -o none

# Gateway telemetry (model calls, tokens, cost, tool calls, policies) for the gateway's Monitoring page, in the
# same Application Insights as the services. Not the "ApplicationInsights" exporter kind with a connection string:
# that is the legacy one and no longer feeds the dashboard. Instead, as the AI Gateway docs do:
#   1. OTLP ingestion on the Application Insights component (Azure adds a data collection rule and an Azure
#      Monitor workspace in a managed resource group; the services keep sending as before);
#   2. Monitoring Metrics Publisher for the gateway's identity on that data collection rule;
#   3. an OpenTelemetry exporter for metrics, logs and traces (all three: the dashboard needs them),
#      signed in with the gateway's managed identity.
# Payload capture matches TELEMETRY_RECORD_CONTENT=true in the services: prompts and answers end up in
# Application Insights; think twice in production.
step "telemetry: OTLP ingestion on Application Insights"
APPI_ID=$(az monitor app-insights component show -g "$FOUNDRY_RG" --query "[0].id" -o tsv)
appi() { az resource show --ids "$APPI_ID" --query "properties.$1" -o tsv; }
[ "$(appi AzureMonitorWorkspaceIngestionMode)" = Enabled ] ||
  az resource update --ids "$APPI_ID" --set properties.AzureMonitorWorkspaceIngestionMode=Enabled -o none
for _ in $(seq 1 40); do [ -n "$(appi DataCollectionRuleResourceId)" ] && [ -n "$(appi OTLPTracesEndpoint)" ] && break; sleep 15; done
DCR=$(appi DataCollectionRuleResourceId)
[ -n "$DCR" ] || { echo "OTLP ingestion on $APPI_ID did not finish; run make aks-up again." >&2; exit 1; }
GATEWAY_PRINCIPAL=$(az aigateway show -n "$GATEWAY" -g "$RG" --query identity.principalId -o tsv)
[ -n "$(az role assignment list --assignee "$GATEWAY_PRINCIPAL" --scope "$DCR" --role "Monitoring Metrics Publisher" --query '[0].id' -o tsv)" ] ||
  az role assignment create --assignee-object-id "$GATEWAY_PRINCIPAL" --assignee-principal-type ServicePrincipal \
    --role "Monitoring Metrics Publisher" --scope "$DCR" -o none
step "telemetry: OpenTelemetry exporter (metrics, logs, traces)"
EXPORTER=$(az aigateway telemetry-exporter show --gateway-name "$GATEWAY" -g "$RG" -n appinsights \
  --query properties.telemetryExporterType -o tsv 2>/dev/null || true)
if [ "$EXPORTER" != OpenTelemetry ]; then
  [ -z "$EXPORTER" ] || az aigateway telemetry-exporter delete --gateway-name "$GATEWAY" -g "$RG" -n appinsights --yes -o none
  OTEL=$(printf '{"metricsEndpoint":"%s","logsEndpoint":"%s","tracesEndpoint":"%s","credentials":{"managedIdentity":{"resource":"https://monitor.azure.com"}}}' \
    "$(appi OTLPMetricsEndpoint)" "$(appi OTLPLogsEndpoint)" "$(appi OTLPTracesEndpoint)")
  az aigateway telemetry-exporter create --gateway-name "$GATEWAY" -g "$RG" -n appinsights \
    --kind OpenTelemetry --open-telemetry "$OTEL" --payload-capture true -o none
fi
# Who called: these token claims (tenant, object id, app) on the gateway's telemetry, for the dashboard's
# caller identities. update replaces the whole list, so running it again changes nothing.
az aigateway telemetry-exporter update --gateway-name "$GATEWAY" -g "$RG" -n appinsights -o none --telemetry \
  '{"attributes":[{"source":{"kind":"claims","value":"tid"},"signals":["logs","traces","metrics"]},{"source":{"kind":"claims","value":"oid"},"signals":["logs","traces","metrics"]},{"source":{"kind":"claims","value":"appid"},"signals":["logs","traces"]},{"source":{"kind":"claims","value":"azp"},"signals":["logs","traces"]}]}'

step "cert-manager $CERT_MANAGER_VERSION (with Gateway API support)"
helm upgrade --install cert-manager oci://quay.io/jetstack/charts/cert-manager --version "$CERT_MANAGER_VERSION" \
  --kube-context "$AKS" --namespace cert-manager --create-namespace --wait \
  --set crds.enabled=true \
  --set config.apiVersion=controller.config.cert-manager.io/v1alpha1 \
  --set config.kind=ControllerConfiguration --set config.enableGatewayAPI=true

umask 077
cat > "$OUT" <<ENV
# Written by scripts/aks-up.sh from resource group $RG; do not edit, do not commit.
AKS_RG=$RG
AKS_CONTEXT=$AKS
REGISTRY=$ACR.azurecr.io
AGENT_CLIENT_ID=$AGENT_CLIENT_ID
GATEWAY=$GATEWAY
GATEWAY_HOST=$GATEWAY_HOST
MCP_HOST=$DNS_LABEL.$LOCATION.cloudapp.azure.com
MCP_DNS_LABEL=$DNS_LABEL
WEB_HOST=$WEB_DNS_LABEL.$LOCATION.cloudapp.azure.com
WEB_DNS_LABEL=$WEB_DNS_LABEL
ENV
echo "AKS ready: $AKS, registry $ACR.azurecr.io, gateway https://$GATEWAY_HOST; settings in infra/aks.env"
