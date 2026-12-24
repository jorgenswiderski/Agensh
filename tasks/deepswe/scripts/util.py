"""Small helpers every runner module uses."""

from __future__ import annotations

from contextlib import contextmanager
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile

ROOT = Path(__file__).resolve().parents[3]
# Variables of the launching shell that must not reach a stack, a skill runtime or Harbor.
SCRUBBED_PREFIXES = ("COMPOSE_", "COPILOT_", "ANTHROPIC_", "OPENAI_", "LLM_", "DELM_", "UPSTREAM_", "PBENCH_",
                     "AGENSH_", "DEEPSWE_", "VIRTUAL_ENV")


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_hash(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render(template: str, values: dict) -> str:
    def substitute(match):
        name = match[1]
        if name not in values:
            raise ValueError("Missing prompt substitution: " + name)
        return str(values[name])
    # Single pass: placeholder-shaped task text stays verbatim.
    return re.sub(r"\$\{([A-Z_]+)\}", substitute, template)


def ephemeral_port_range() -> tuple[int, int]:
    """The kernel's local ephemeral port range (Linux's default when procfs is unavailable)."""
    try:
        parts = Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split()
        low, high = int(parts[0]), int(parts[1])
        if 0 < low <= high <= 65535:
            return low, high
    except (OSError, ValueError, IndexError):
        pass
    return 32768, 60999


def clean_environment() -> dict:
    return {key: value for key, value in os.environ.items() if not key.startswith(SCRUBBED_PREFIXES)}


def compose_environment() -> dict:
    """What a Compose command gets from this process: only what the Docker CLI itself reads (the list
    is core/scripts/compose.py's). Compose prefers its environment to --env-file, so anything else a
    shell holds could silently replace an attempt's settings."""
    names = load_module("agensh_compose_command", ROOT / "core/scripts/compose.py").DOCKER_ENVIRONMENT
    return {name: os.environ[name] for name in names if name in os.environ}


def git_environment() -> dict:
    """The environment of the runner's own Git commands: the operator's global and system
    configuration (diff.noprefix, commit.gpgsign, credential helpers, attribute rules, ...) must not
    shape a seed or an exported patch."""
    env = {key: value for key, value in clean_environment().items() if not key.startswith("GIT_")}
    # The empty credential.helper resets the list, also for a helper a repository's own configuration
    # names (a task image's /app/.git): none is asked for, or handed, the team's credentials.
    return env | dict(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                      GIT_ATTR_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="2",
                      GIT_CONFIG_KEY_0="credential.helper", GIT_CONFIG_VALUE_0="",
                      # The default is the operator's ~/.config/git/attributes, whatever the configuration says.
                      GIT_CONFIG_KEY_1="core.attributesFile", GIT_CONFIG_VALUE_1=os.devnull)


def chatgpt_plan(config: dict):
    """The ChatGPT sign-in's module (core/scripts/chatgpt_sign_in.py) when the run uses that plan, else None."""
    if config.get("model_auth", "gateway") != "subscription" or config["harness"] != "codex":
        return None
    return load_module("agensh_chatgpt_sign_in", ROOT / "core/scripts/chatgpt_sign_in.py")


@contextmanager
def model_access(config: dict):
    """What the run's model access needs for as long as its stacks run: a ChatGPT plan's access token lasts an hour,
    and is renewed here on time."""
    plan = chatgpt_plan(config)
    if plan is None:
        yield
        return
    with plan.keep_fresh(plan.Session(), log=lambda text: print(text, flush=True)):
        yield


def check_credentials(config: dict) -> None:
    """The credential of the run's `model_auth` (settings.py's CREDENTIAL_FILES), before anything starts."""
    plan = chatgpt_plan(config)
    if plan is not None:
        session = plan.Session().refresh()
        available = plan.models(session)
        if config["model"] not in available:
            raise ValueError(f"the ChatGPT plan has no model {config['model']}; it has " + ", ".join(available))
        # The list does not say whether the account may use the plan here, or whether its limit is reached.
        plan.ask(session, config["model"])
        return
    if config.get("model_auth", "gateway") == "subscription":
        harness_config = load_module("agensh_harness_config", ROOT / "core/agent/harness_config.py")
        harness_config.subscription_token(config["subscription_token_file"])
        return
    path = Path(config["model_env_file"])
    if not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("model_env_file must be an existing private (mode 600) file")
    from dotenv import dotenv_values
    values = dotenv_values(path)
    if not values.get("UPSTREAM") or not values.get("UPSTREAM_AUTH_TOKEN"):
        raise ValueError("model_env_file requires UPSTREAM and UPSTREAM_AUTH_TOKEN")
    if values.get("UPSTREAM_AUTH_STYLE", "bearer") not in ("bearer", "api-key", "x-api-key"):
        raise ValueError("UPSTREAM_AUTH_STYLE must be bearer, api-key, or x-api-key")
