"""A minimal client for a local Ollama server, using only the standard library.

It refuses any host that is not this machine, so a column profile can never be sent
over the network by mistake.
"""

import json
import urllib.error
import urllib.request
from urllib.parse import urlparse


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_HOST = "http://127.0.0.1:11434"


class ModelError(RuntimeError):
    """The model could not be reached or returned something unusable."""


def check_local(host: str) -> None:
    parsed = urlparse(host)
    if parsed.scheme != "http" or parsed.hostname not in LOCAL_HOSTS:
        raise ModelError(f"Refusing model host {host!r}: only a local Ollama server (http://127.0.0.1:11434) is allowed.")


def chat(host: str, model: str, system: str, user: str, schema: dict, timeout: float = 900) -> str:
    """Send one chat request and return the model's reply text (JSON, shaped by the schema)."""
    check_local(host)
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "stream": False,
        "format": schema,
        # Temperature 0 and a fixed seed make the draft as repeatable as the model allows.
        "options": {"temperature": 0, "seed": 7},
    }).encode("utf-8")
    request = urllib.request.Request(f"{host.rstrip('/')}/api/chat", data=body,
                                     headers={"Content-Type": "application/json"})
    try:
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected  # check_local() enforces http:// on loopback only
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:300]
        raise ModelError(f"Ollama returned HTTP {error.code}: {detail}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ModelError(f"Cannot reach Ollama at {host}: {error}. Is Ollama running, and is the model pulled "
                         f"(ollama pull {model})?") from error
    except json.JSONDecodeError as error:
        raise ModelError(f"Ollama sent a reply that is not JSON: {error}") from error
    try:
        return payload["message"]["content"]
    except (KeyError, TypeError) as error:
        raise ModelError("Ollama's reply has no message content.") from error
