"""Plugin system: providers and environments are drop-in directories.

providers/<name>/provider.json     - manifest (wire format, defaults, auth)
providers/<name>/adapter.py        - optional custom transport (non-OpenAI
                                     wire formats, e.g. Bedrock SigV4)
environments live INSIDE an agent's folder (agents/<name>/environment/):
environment.json + tools.py with a register(env) function.

Adding a provider = creating a new directory. No framework code changes:
the runner looks providers up by name here, never with if/elif branches.

provider.json example (all values declarative; secrets NEVER live in
JSON - each auth scheme only names the ENV VAR holding the token):

    {
      "name": "my-provider",
      "wire": "openai-chat",
      "defaults": {
        "endpoint": "https://<resource>.openai.azure.com/openai/deployments/<dep>/chat/completions?api-version=2024-10-21",
        "model": "gpt-4o",
        "temperature": 0.0
      },
      "auth": {
        "default": "api_key",
        "schemes": {
          "api_key":  {"env": "MY_PROVIDER_API_KEY", "headers": {"api-key": "{token}"}},
          "bearer":   {"env": "MY_PROVIDER_TOKEN",    "headers": {"Authorization": "Bearer {token}"}},
          "rbac":     {"env": "MY_PROVIDER_RBAC_TOKEN", "headers": {"Authorization": "Bearer {token}"}}
        }
      }
    }

Auth is a scheme name + env var + header templates, so API-key agents,
bearer-token agents and RBAC agents are all just config. Tokens are read
from environment variables at call time, never from JSON.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

from .environment import ToolEnvironment


# ---------------------------------------------------------------- providers
def discover_providers(providers_dir: Path | None) -> dict[str, dict]:
    """Scan providers/*/provider.json -> {name: manifest}."""
    if providers_dir is None or not providers_dir.is_dir():
        return {}
    providers: dict[str, dict] = {}
    for manifest_path in sorted(providers_dir.glob("*/provider.json")):
        manifest = json.loads(manifest_path.read_text())
        name = manifest.get("name") or manifest_path.parent.name
        manifest["name"] = name
        manifest["_dir"] = str(manifest_path.parent)
        providers[name] = manifest
    return providers


def _load_adapter_module(provider_dir: Path):
    """Load a provider's optional adapter.py as a module."""
    adapter_path = provider_dir / "adapter.py"
    if not adapter_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(
        f"agent_e2e_provider_adapter_{provider_dir.name}", adapter_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_live_llm(manifest: dict, env: ToolEnvironment, cfg: dict,
                    schemas: dict[str, dict] | None = None):
    """Build the live LLM for a provider from its manifest.

    cfg = manifest defaults merged with the scenario's `live` block
    (scenario wins). Wire format "openai-chat" needs no code; exotic
    providers ship adapter.py with a build(env, cfg, schemas) function.
    """
    from .wire import OpenAIChatLLM

    wire = manifest.get("wire", "openai-chat")
    if wire == "openai-chat":
        return OpenAIChatLLM(env, manifest=manifest, cfg=cfg,
                             schemas=schemas or {})
    adapter = _load_adapter_module(Path(manifest["_dir"]))
    if adapter is None or not hasattr(adapter, "build"):
        raise ValueError(
            f"provider '{manifest['name']}' uses wire '{wire}' but has no "
            f"adapter.py with a build(env, cfg, schemas) function")
    return adapter.build(env, cfg=cfg, schemas=schemas or {})


def register_env_tools(env: ToolEnvironment, manifest: dict) -> None:
    """Load a environment plugin's tools.py and let it register its tools
    on the (otherwise empty) ToolEnvironment."""
    tools_path = Path(manifest["_dir"]) / "tools.py"
    if not tools_path.is_file():
        raise FileNotFoundError(
            f"environment plugin '{manifest['name']}' has no tools.py")
    spec = importlib.util.spec_from_file_location(
        f"agent_e2e_env_tools_{manifest['name']}", tools_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "register"):
        raise ValueError(
            f"environment plugin '{manifest['name']}' tools.py must "
            f"define register(env)")
    module.register(env)


def auth_headers(manifest: dict, scheme: str | None = None) -> dict[str, str]:
    """Resolve auth headers for a provider. The token comes from the env
    var named in the manifest scheme - never from JSON, never hardcoded."""
    auth = manifest.get("auth", {})
    scheme = scheme or auth.get("default") or "none"
    if scheme == "none":
        return {}
    schemes = auth.get("schemes", {})
    if scheme not in schemes:
        raise ValueError(
            f"auth scheme '{scheme}' not declared by provider "
            f"'{manifest['name']}'; available: {sorted(schemes) or 'none'}")
    spec = schemes[scheme]
    token = os.environ.get(spec.get("env", ""), "")
    headers = {}
    for name, template in spec.get("headers", {}).items():
        headers[name] = template.replace("{token}", token)
    return headers
