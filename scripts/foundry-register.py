# /// script
# requires-python = ">=3.13"
# dependencies = ["azure-ai-projects==2.12.0", "azure-identity==1.27.1"]
# ///
"""Registers the agent in the Foundry project as an external agent (idempotent).

Foundry doesn't host, proxy or call an external agent: it only keeps this record and matches the
agent's traces in Application Insights to it on gen_ai.agent.id. So the name below must equal the
agent id the agent puts in its traces (agent/telemetry.py: "<config name>-agent").

  usage: uv run scripts/foundry-register.py <agent name> <description>
  needs: FOUNDRY_PROJECT_ENDPOINT (infra/generated.env) and `az login` with Foundry User on the project
"""

import os
import sys

from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import ExternalAgentDefinition
from azure.core.exceptions import ResourceNotFoundError
from azure.identity import DefaultAzureCredential


def main(name: str, description: str) -> None:
    project = AIProjectClient(endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"], credential=DefaultAzureCredential())
    try:
        existing = project.agents.get(agent_name=name)
        definition = existing.versions.latest.definition
        if getattr(definition, "otel_agent_id", None) == name:
            print(f"external agent {name} already registered")
            return
    except ResourceNotFoundError:
        pass
    agent = project.agents.create_version(
        agent_name=name, description=description, definition=ExternalAgentDefinition(otel_agent_id=name)
    )
    print(f"registered external agent {agent.name} (otel_agent_id={name})")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
