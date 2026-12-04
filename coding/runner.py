"""Bounded, server-configured Judge0 transport. Never executes code locally."""

import base64
import hashlib
import json
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.core.cache import cache
from rest_framework.exceptions import APIException


class SandboxUnavailable(APIException):
    status_code = 503
    default_detail = "The isolated execution service is unavailable."


def configured():
    url = urlsplit(settings.CODING_SANDBOX_URL)
    return bool(
        settings.CODING_SANDBOX_ISOLATION_CONFIRMED
        and url.scheme == "https"
        and url.hostname
        and not url.username
        and not url.password
        and not url.query
        and not url.fragment
        and settings.CODING_LANGUAGE_IDS
    )


def request(method, path, *, payload=None, base_url=None):
    if not configured() or (base_url and base_url != settings.CODING_SANDBOX_URL):
        raise SandboxUnavailable(
            "Configure a trusted HTTPS sandbox and confirm its isolation before execution."
        )
    response = None
    try:
        response = requests.request(
            method,
            settings.CODING_SANDBOX_URL + path,
            headers={"X-Auth-Token": settings.CODING_SANDBOX_TOKEN}
            if settings.CODING_SANDBOX_TOKEN
            else {},
            json=payload,
            timeout=(3, 10),
            stream=True,
            allow_redirects=False,
        )
        if not 200 <= response.status_code < 300:
            raise SandboxUnavailable()
        body = bytearray()
        for block in response.iter_content(8192):
            body.extend(block)
            if len(body) > 1_000_000:
                raise SandboxUnavailable("Sandbox response exceeds the response limit.")
        value = json.loads(body)
        return value
    except (requests.RequestException, ValueError, TypeError):
        raise SandboxUnavailable() from None
    finally:
        if response is not None:
            response.close()


def runtimes():
    if not configured():
        raise SandboxUnavailable("An isolated sandbox has not been configured.")
    signature = hashlib.sha256(
        (
            settings.CODING_SANDBOX_URL
            + settings.CODING_SANDBOX_TOKEN
            + str(settings.CODING_LANGUAGE_IDS)
        ).encode()
    ).hexdigest()
    key = "coding-runtime:" + signature
    saved = cache.get(key)
    if saved is not None:
        return saved
    config = request("GET", "/config_info")
    if (
        not isinstance(config, dict)
        or config.get("enable_network") is not False
        or config.get("allow_enable_network") is not False
    ):
        raise SandboxUnavailable(
            "The sandbox must enforce disabled program networking."
        )
    languages = request("GET", "/languages")
    try:
        allowed = {int(value) for value in settings.CODING_LANGUAGE_IDS}
    except (TypeError, ValueError):
        raise SandboxUnavailable("Invalid sandbox language allowlist.") from None
    if not isinstance(languages, list):
        raise SandboxUnavailable("Invalid sandbox runtime response.")
    selected = [
        {"id": row["id"], "name": row["name"]}
        for row in languages
        if isinstance(row, dict)
        and type(row.get("id")) is int
        and row["id"] in allowed
        and isinstance(row.get("name"), str)
        and len(row["name"]) <= 200
    ]
    if len(selected) != len(allowed):
        raise SandboxUnavailable("One or more configured runtimes are unavailable.")
    cache.set(key, selected, 30)
    return selected


def encode(value):
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def create(execution, stdin):
    value = request(
        "POST",
        "/submissions?base64_encoded=true&wait=false",
        base_url=execution.provider_url,
        payload={
            "source_code": encode(execution.source_code),
            "stdin": encode(stdin),
            "language_id": execution.language_id,
            "cpu_time_limit": settings.CODING_CPU_SECONDS,
            "wall_time_limit": settings.CODING_WALL_SECONDS,
            "memory_limit": settings.CODING_MEMORY_KB,
            "stack_limit": 16384,
            "max_file_size": 64,
            "max_processes_and_or_threads": 32,
            "number_of_runs": 1,
            "enable_network": False,
            "enable_per_process_and_thread_time_limit": False,
            "enable_per_process_and_thread_memory_limit": False,
        },
    )
    import uuid

    try:
        return str(uuid.UUID(value["token"]))
    except (ValueError, KeyError, TypeError):
        raise SandboxUnavailable(
            "Invalid sandbox submission acknowledgement."
        ) from None


def poll(execution, token):
    # Tokens are generated and validated by the server, never supplied by a client.
    value = request(
        "GET",
        f"/submissions/{token}?base64_encoded=true&fields=status,stdout,stderr,compile_output,time,memory",
        base_url=execution.provider_url,
    )
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("status"), dict)
        or type(value["status"].get("id")) is not int
    ):
        raise SandboxUnavailable("Invalid sandbox status response.")
    state = value["status"]["id"]
    if state in (1, 2):
        return None
    if state not in range(3, 15) or state == 13:
        raise SandboxUnavailable("Sandbox internal execution failure.")
    result = {
        "status_id": state,
        "status": str(value["status"].get("description", "Finished"))[:100],
        "time": str(value.get("time") or "")[:40],
        "memory_kb": value.get("memory") if type(value.get("memory")) is int else None,
    }
    truncated = False
    for field in ["stdout", "stderr", "compile_output"]:
        try:
            raw = base64.b64decode(value.get(field) or "", validate=True)
        except (ValueError, TypeError):
            raise SandboxUnavailable("Invalid sandbox output encoding.") from None
        truncated |= len(raw) > settings.CODING_OUTPUT_MAX_BYTES
        result[field] = raw[: settings.CODING_OUTPUT_MAX_BYTES].decode(
            "utf-8", errors="replace"
        )
    result["output_truncated"] = truncated
    return result
