# Build, run and test the weather agent on kind, or deploy it to AKS behind Azure AI Gateway.
#
#   make azure-up                 Foundry account + project + model, Application Insights (infra/main.bicep)
#   make foundry-register         register the agent in the Foundry project as an external agent (traces)
#   make check                    lint, types, tests
#   make scan                     build the images, then Semgrep and Trivy on code, manifests and images
#   make up                       kind cluster + build + load + deploy (the whole loop)
#   make smoke                    end-to-end test inside the cluster
#   make cleanup [DRY_RUN=true] [RETENTION_DAYS=n] [PENDING_RETENTION_DAYS=n]   run the nightly cleanup now
#   make push REGISTRY=myacr.azurecr.io   push clean, tagged images to ACR
#   make azure-down               delete the Azure resource group (asks first)
#
#   make aks-up                   AKS + ACR + AI Gateway + cert-manager (scripts/aks-up.sh), after azure-up;
#                                 in West Europe (AKS_LOCATION=), Foundry stays in AZURE_LOCATION
#   make aks-deploy               push the committed tree to ACR, deploy, register the MCP server in the gateway
#   make smoke TARGET=aks         the same tests (and stress, chat, cleanup, logs, status) on AKS
#   make aks-ui                   the web UI's URL (https, its own name; no sign-in yet: see web-ingress.yaml)
#   make aks-down                 delete the AKS resource group (asks first)

CLUSTER  ?= weather
AZURE_RG ?= rg-agent-starter-k8s
AZURE_LOCATION ?= swedencentral
AKS_RG   ?= rg-agent-starter-aks
# AKS, ACR and AI Gateway; Foundry stays in AZURE_LOCATION. Sweden Central had no AKS capacity on 2026-12-18.
AKS_LOCATION ?= westeurope
TARGET   ?= kind
# On AKS the registry is the ACR that make aks-up created.
ifeq ($(TARGET),aks)
REGISTRY ?= $(shell sed -n 's/^REGISTRY=//p' infra/aks.env 2>/dev/null)
endif
REGISTRY ?= local
# Computed once per make run, so build, load and deploy always agree on the tag.
ifndef VERSION
VERSION := $(shell scripts/version.sh)
endif
REVISION := $(shell git rev-parse --verify -q HEAD || echo unknown)
OVERLAY  := deploy/k8s/overlays/kind
KUBE_CONTEXT := $(if $(filter aks,$(TARGET)),aks-weather,kind-$(CLUSTER))
KUBECTL  := kubectl --context $(KUBE_CONTEXT)
AKS_KUBECTL := kubectl --context aks-weather
# service folder:image name
SERVICES := agent:weather-agent mcp-weather:weather-mcp bff:weather-bff cli:weather-cli
# The CLI image that matches what runs in the cluster (not the current tree, which may have changed
# since the deploy). Evaluated only by the targets that use it.
DEPLOYED_CLI = $(shell $(KUBECTL) get deploy weather-agent -n weather \
  -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null | sed 's|/weather-agent:|/weather-cli:|')
IMAGES   := $(foreach s,$(SERVICES),$(REGISTRY)/$(word 2,$(subst :, ,$(s))):$(VERSION))

.PHONY: aks-up aks-deploy aks-ui aks-down help azure-up azure-down foundry-register check scan version build kind-up kind-load deploy up require-deploy cleanup smoke stress chat logs status push kind-down

help:
	@grep -E '^#   make' Makefile | sed 's/^#   //'

azure-up:
	scripts/azure-up.sh $(AZURE_RG) $(AZURE_LOCATION)

azure-down:
	@read -p "Delete resource group $(AZURE_RG) and everything in it? [y/N] " ok && [ "$$ok" = y ]
	az group delete --name $(AZURE_RG) --yes --no-wait
	rm -f infra/generated.env
	@echo "Deleting $(AZURE_RG) in the background. The Foundry account stays soft-deleted for a while;" \
	  "purge it with az cognitiveservices account purge to reuse its name."

# Foundry matches traces to the agent on gen_ai.agent.id, which the agent sets to "<config name>-agent".
foundry-register:
	@[ -f infra/generated.env ] || { echo "Run make azure-up first."; exit 1; }
	set -a && . infra/generated.env && set +a && uv run --quiet scripts/foundry-register.py weather-agent \
	  "Looks up current weather and forecasts for any place in the world. Runs on Kubernetes, served over A2A."

check:
	scripts/check.sh

# Security scans of the current tree and its images (scripts/scan.sh says what fails).
scan: build
	scripts/scan.sh $(IMAGES)

version:
	@echo $(VERSION)

build:
	@for s in $(SERVICES); do dir=$${s%%:*}; name=$${s##*:}; \
	  echo "== $(REGISTRY)/$$name:$(VERSION)"; \
	  docker build -q -f Dockerfile --build-arg SERVICE=$$dir --build-arg VERSION=$(VERSION) \
	    --build-arg "REVISION=$(REVISION)" -t $(REGISTRY)/$$name:$(VERSION) . || exit 1; \
	done

kind-up:
	@kind get clusters | grep -qx $(CLUSTER) || kind create cluster --name $(CLUSTER) --config deploy/kind/cluster.yaml

kind-load:
	kind load docker-image --name $(CLUSTER) $(IMAGES)

deploy:
	scripts/kind-config.sh $(REGISTRY) $(VERSION)
	$(KUBECTL) delete job db-setup -n postgres --ignore-not-found --wait=true
	$(KUBECTL) apply -k $(OVERLAY)
	$(KUBECTL) wait --for=condition=complete job/db-setup -n postgres --timeout=180s
	$(KUBECTL) rollout status deploy -n weather --timeout=300s

up: kind-up build kind-load deploy
	@echo "Web UI: http://localhost:8346"

require-deploy:
	@[ -n "$(DEPLOYED_CLI)" ] || { echo "Nothing deployed in kind-$(CLUSTER); run make up first."; exit 1; }

smoke: require-deploy
	$(KUBECTL) delete pod smoke -n weather --ignore-not-found --wait=true
	$(KUBECTL) run smoke -n weather --rm -i --restart=Never --image=$(DEPLOYED_CLI) \
	  --command -- python smoke.py http://weather-agent:8000 2
	@echo "== turns per agent replica"
	@$(KUBECTL) logs -n weather -l app=weather-agent --prefix --tail=-1 | grep " turn context=" | cut -d' ' -f1 | sort | uniq -c

stress: require-deploy
	$(KUBECTL) run stress -n weather --rm -i --restart=Never --image=$(DEPLOYED_CLI) \
	  --command -- python stress.py http://weather-agent:8000 $(or $(CONCURRENCY),5) $(or $(CONVERSATIONS),10)

chat: require-deploy
	$(KUBECTL) run chat -n weather --rm -it --restart=Never --image=$(DEPLOYED_CLI) \
	  --command -- python chat.py http://weather-agent:8000

# The nightly cleanup, now: the BFF's chats first (through the agent), then the agent's own pass.
CLEANUP_ENV = $(foreach v,DRY_RUN RETENTION_DAYS PENDING_RETENTION_DAYS,$(if $($(v)),$(v)=$($(v))))
cleanup: require-deploy
	scripts/run-job.sh $(KUBE_CONTEXT) weather weather-bff-cleanup $(CLEANUP_ENV)
	scripts/run-job.sh $(KUBE_CONTEXT) weather weather-agent-cleanup $(CLEANUP_ENV)

logs:
	$(KUBECTL) logs -n weather -l app=weather-agent --prefix -f --tail=50

status:
	$(KUBECTL) get pods -n postgres -o wide
	$(KUBECTL) get pods -n weather -o wide

# Push to a container registry (e.g. ACR). Refuses dirty trees: a pushed tag must name a commit,
# and images that fail the security scans.
push:
	@case "$(VERSION)" in *dirty*) echo "Refusing to push $(VERSION): commit first."; exit 1;; esac
	@[ "$(REGISTRY)" != local ] || { echo "Set REGISTRY, e.g. make push REGISTRY=myacr.azurecr.io"; exit 1; }
	@case "$(REGISTRY)" in *.azurecr.io) az acr login --name $(REGISTRY:.azurecr.io=);; esac
	$(MAKE) scan REGISTRY=$(REGISTRY) VERSION=$(VERSION)
	@for image in $(IMAGES); do docker push $$image || exit 1; done

kind-down:
	kind delete cluster --name $(CLUSTER)

# --- AKS ----------------------------------------------------------------------------------------------
aks-up:
	scripts/aks-up.sh $(AKS_RG) $(AKS_LOCATION) $(AZURE_RG)

# The agent reads its tools once at startup, and the gateway can only list them once the MCP server is
# registered, which needs its certificate: so MCP and the ingress first, then the registration, then the agent.
aks-deploy:
	@[ -f infra/aks.env ] || { echo "Run make aks-up first."; exit 1; }
	$(MAKE) push TARGET=aks VERSION=$(VERSION)
	scripts/aks-config.sh $(VERSION)
	$(AKS_KUBECTL) delete job db-setup -n postgres --ignore-not-found --wait=true
	$(AKS_KUBECTL) apply -k deploy/k8s/overlays/aks
	$(AKS_KUBECTL) wait --for=condition=complete job/db-setup -n postgres --timeout=300s
	$(AKS_KUBECTL) rollout status deploy/weather-mcp deploy/weather-bff -n weather --timeout=300s
	$(AKS_KUBECTL) wait --for=condition=Ready certificate/mcp-tls -n mcp-ingress --timeout=600s
	$(AKS_KUBECTL) wait --for=condition=Ready certificate/web-tls -n web-ingress --timeout=600s
	scripts/aks-gateway-mcp.sh
	$(AKS_KUBECTL) rollout restart deploy/weather-agent -n weather
	$(AKS_KUBECTL) rollout status deploy/weather-agent -n weather --timeout=300s

	@$(MAKE) --no-print-directory aks-ui

aks-ui:
	@echo "Web UI: https://$$(sed -n 's/^WEB_HOST=//p' infra/aks.env)"

aks-down:
	@read -p "Delete resource group $(AKS_RG) (AKS, ACR, AI Gateway) and everything in it? [y/N] " ok && [ "$$ok" = y ]
	az group delete --name $(AKS_RG) --yes --no-wait
	rm -f infra/aks.env
	rm -rf deploy/k8s/overlays/aks/generated
	@echo "Deleting $(AKS_RG) in the background."
