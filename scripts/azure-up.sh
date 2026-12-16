#!/usr/bin/env bash
# Creates (or updates) the Azure resources in infra/main.bicep and writes infra/generated.env: the model
# endpoint and key, the Foundry project endpoint and the Application Insights connection string.
# scripts/kind-config.sh reads that file. It holds secrets: git-ignored, readable by you only.
#   usage: scripts/azure-up.sh <resource group> <location>
set -euo pipefail
RG=${1:?resource group}
LOCATION=${2:?location}
DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$DIR/infra/generated.env"

az account show --query name -o tsv >/dev/null || { echo "Sign in first: az login" >&2; exit 1; }
USER_ID=$(az ad signed-in-user show --query id -o tsv)

az group create --name "$RG" --location "$LOCATION" --tags project=agent-starter-k8s -o none
out() { az deployment group show -g "$RG" -n weather --query "properties.outputs.$1.value" -o tsv; }
az deployment group create -g "$RG" -n weather -f "$DIR/infra/main.bicep" \
  -p userObjectId="$USER_ID" -o none

FOUNDRY=$(out foundryName)
KEY=$(az cognitiveservices account keys list -g "$RG" -n "$FOUNDRY" --query key1 -o tsv)
APPI=$(az monitor app-insights component show -g "$RG" -a "$(out appInsightsName)" --query connectionString -o tsv)

umask 077
cat > "$OUT" <<ENV
# Written by scripts/azure-up.sh from resource group $RG; do not edit, do not commit.
MODEL=openai:$(out modelDeployment)
MODEL_BASE_URL=$(out modelBaseUrl)
MODEL_API_KEY=$KEY
FOUNDRY_PROJECT_ENDPOINT=$(out projectEndpoint)
APPLICATIONINSIGHTS_CONNECTION_STRING=$APPI
ENV
echo "Azure ready: $FOUNDRY in $RG; settings in infra/generated.env"
