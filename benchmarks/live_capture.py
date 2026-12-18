import argparse
import hashlib
import json
import os
import platform

from dataclasses import asdict
from getpass import getpass
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import httpx

from google import genai
from google.genai import types

from backend.app.schemas.extraction import EventCandidate
from backend.app.services.extraction_service import (
    SYSTEM_INSTRUCTION,
)

from benchmarks.controller import (
    PROJECT_ROOT,
    validate_output_root,
    verify_repository,
)

from benchmarks.formal_gate import (
    verify_frozen_protocol,
    hardware_metadata,
)

from benchmarks.live_fixtures import (
    LIVE_FIXTURES,
    live_dataset_fingerprint,
)

from benchmarks.result_store import (
    FROZEN_APPLICATION_COMMIT,
    canonical_json,
    synchronize_directory,
    utc_timestamp,
    write_new_file,
)


MODEL = "gemini-3.5-flash-lite"

SDK_VERSION = "3.9.0"

MAX_OUTPUT_TOKENS = 1024

MAX_ATTEMPTS = 12

TIMEOUT_MS = 30_000

API_VERSION = "v1beta"

EXPECTED_DATASET_SHA256 = (
    "86951cc74d991ccc4d49a0d209d7250a3db4691c9d6dc85ab9c26dacc4444506"
)

EXPECTED_PROMPT_SHA256 = (
    "db85e1d66bd35efdfa9b7b6ded8c3117bd678f41c7b4799eab5171786961a82f"
)

EXPECTED_SCHEMA_SHA256 = (
    "4482099c0507aa60fdd37bac23a7152980fffcb3c8beac00a77058781d3f6c05"
)

PROTOCOL_PATH = (
    PROJECT_ROOT / "benchmarks" / "LIVE_PROTOCOL.md"
)

FREEZE_PATH = (
    PROJECT_ROOT / "benchmarks" / "LIVE_FREEZE.json"
)

DEFAULT_ROOT = (
    Path.home()
    / ".local"
    / "share"
    / "nexuspilot-ax"
    / "live-runs"
)


class LiveCaptureError(RuntimeError):
    pass


def sha256_text(value):

    return hashlib.sha256(
        value.encode("utf-8")
    ).hexdigest()


def save_json(path, payload):

    write_new_file(
        path,
        canonical_json(payload) + "\n",
    )


def read_json(path):

    return json.loads(
        path.read_text(encoding="utf-8")
    )


def verified_configuration():

    configuration = {
        "model": MODEL,
        "sdk_version": version("google-genai"),
        "api_version": API_VERSION,
        "dataset_sha256": live_dataset_fingerprint(),
        "prompt_sha256": sha256_text(
            SYSTEM_INSTRUCTION
        ),
        "schema_sha256": sha256_text(
            canonical_json(
                EventCandidate.model_json_schema()
            )
        ),
        "response_mime_type": "application/json",
        "temperature": "provider_default",
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "attempts_per_document": 1,
        "maximum_attempts": MAX_ATTEMPTS,
        "timeout_ms": TIMEOUT_MS,
    }

    expected = {
        "sdk_version": SDK_VERSION,
        "dataset_sha256": EXPECTED_DATASET_SHA256,
        "prompt_sha256": EXPECTED_PROMPT_SHA256,
        "schema_sha256": EXPECTED_SCHEMA_SHA256,
    }

    for name, value in expected.items():

        if configuration[name] != value:

            raise LiveCaptureError(
                f"Configuration mismatch: {name}"
            )

    if len(LIVE_FIXTURES) != MAX_ATTEMPTS:

        raise LiveCaptureError(
            "Unexpected live dataset size."
        )

    return configuration


class SingleRequestGuard:

    def __init__(self, directory, fixture_id):

        self.path = (
            directory
            / f"{fixture_id}-http-attempt.json"
        )

        self.attempts = 0
        self.blocked = False

    def __call__(self, request):

        if self.attempts != 0:

            self.blocked = True

            raise LiveCaptureError(
                "Repeated HTTP request refused."
            )

        if (
            request.method != "POST"
            or request.url.scheme != "https"
            or request.url.host
            != "generativelanguage.googleapis.com"
            or not request.url.path.endswith(
                f"/models/{MODEL}:generateContent"
            )
        ):

            self.blocked = True

            raise LiveCaptureError(
                "Unexpected HTTP destination refused."
            )

        # Persist the attempt before transmission.
        # Never store request headers or query parameters.

        save_json(
            self.path,
            {
                "attempt": 1,
                "started_at_utc": utc_timestamp(),
            },
        )

        self.attempts = 1


def create_client(api_key, http_client):

    return genai.Client(
        api_key=api_key,
        vertexai=False,
        http_options=types.HttpOptions(
            api_version=API_VERSION,
            timeout=TIMEOUT_MS,
            retry_options=types.HttpRetryOptions(
                attempts=1,
            ),
            httpx_client=http_client,
        ),
    )


def capture_document(
    *,
    directory,
    fixture,
    api_key,
    transport=None,
):

    fixture_id = fixture.fixture_id

    save_json(
        directory / f"{fixture_id}-start.json",
        {
            "fixture_id": fixture_id,
            "source_sha256": sha256_text(
                fixture.source_content
            ),
            "started_at_utc": utc_timestamp(),
        },
    )

    guard = SingleRequestGuard(
        directory,
        fixture_id,
    )

    if transport is None:

        transport = httpx.HTTPTransport(
            retries=0,
        )

    response = None
    failure = None

    with httpx.Client(
        transport=transport,
        follow_redirects=False,
        event_hooks={"request": [guard]},
    ) as http_client:

        client = create_client(
            api_key,
            http_client,
        )

        try:

            response = client.models.generate_content(
                model=MODEL,
                contents=fixture.source_content,
                config={
                    "system_instruction": (
                        SYSTEM_INSTRUCTION
                    ),
                    "response_mime_type": (
                        "application/json"
                    ),
                    "response_json_schema": (
                        EventCandidate.model_json_schema()
                    ),
                    "max_output_tokens": (
                        MAX_OUTPUT_TOKENS
                    ),
                },
            )

        except Exception as exc:

            status_code = getattr(
                exc,
                "code",
                None,
            )

            failure = {
                "error_type": type(exc).__name__,
                "status_code": (
                    status_code
                    if type(status_code) is int
                    else None
                ),
            }

        finally:

            client.close()

    record = {
        "fixture_id": fixture_id,
        "model": MODEL,
        "http_attempts_started": guard.attempts,
        "guard_blocked": guard.blocked,
        "finished_at_utc": utc_timestamp(),
    }

    if failure is not None:

        record.update(
            {
                "record_type": "request_error",
                **failure,
            }
        )

    else:

        # Preserve the SDK response before any
        # extraction validation or interpretation.

        original_response = response.model_dump(
            mode="json",
            exclude_none=True,
        )

        raw_text = None
        text_error = None

        try:

            raw_text = response.text

        except Exception as exc:

            text_error = type(exc).__name__

        record.update(
            {
                "record_type": (
                    "response"
                    if raw_text and raw_text.strip()
                    else "empty_response"
                ),
                "raw_text": raw_text,
                "text_error_type": text_error,
                "response": original_response,
            }
        )

    save_json(
        directory / f"{fixture_id}-terminal.json",
        record,
    )

    if guard.blocked or guard.attempts != 1:

        raise LiveCaptureError(
            "HTTP attempt verification failed. "
            "Remaining requests refused."
        )

    return record


def verify_live_freeze():

    configuration = verified_configuration()

    if not FREEZE_PATH.is_file():

        raise LiveCaptureError(
            "Live protocol is not frozen. "
            "Paid requests are disabled."
        )

    freeze = read_json(FREEZE_PATH)

    protocol_hash = hashlib.sha256(
        PROTOCOL_PATH.read_bytes()
    ).hexdigest()

    if (
        freeze.get("configuration") != configuration
        or freeze.get("protocol_sha256") != protocol_hash
        or freeze.get("approved_max_attempts") != MAX_ATTEMPTS
    ):

        raise LiveCaptureError(
            "Frozen live configuration mismatch."
        )

    verify_frozen_protocol(
        (
            PROJECT_ROOT
            / "benchmarks"
            / "PROTOCOL.md"
        ).read_bytes()
    )

    return configuration


def capture_run(*, root, api_key):

    configuration = verify_live_freeze()

    benchmark_commit = verify_repository()

    root = validate_output_root(root)

    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    # Refuse accidental repeat experiments.
    # Any replacement run requires explicit review.

    if any(root.iterdir()):

        raise LiveCaptureError(
            "Existing live experiment records found. "
            "Automatic replacement runs are refused."
        )

    reservation = root / "capture-reservation.json"

    save_json(
        reservation,
        {
            "reserved_at_utc": utc_timestamp(),
            "maximum_attempts": MAX_ATTEMPTS,
        },
    )

    directory = root / str(uuid4())

    directory.mkdir(
        mode=0o700,
        exist_ok=False,
    )

    synchronize_directory(root)

    save_json(
        directory / "manifest.json",
        {
            "run_id": directory.name,
            "run_type": "live_extraction",
            "application_commit": (
                FROZEN_APPLICATION_COMMIT
            ),
            "benchmark_commit": benchmark_commit,
            "configuration": configuration,
            "planned_documents": 12,
            "planned_architecture_trials": 24,
            "python_version": platform.python_version(),
            "hardware": hardware_metadata(),
            "created_at_utc": utc_timestamp(),
        },
    )

    save_json(
        directory / "dataset.json",
        [asdict(fixture) for fixture in LIVE_FIXTURES],
    )

    write_new_file(
        directory / "protocol.md",
        PROTOCOL_PATH.read_text(encoding="utf-8"),
    )

    save_json(
        directory / "freeze.json",
        read_json(FREEZE_PATH),
    )

    print(
        "Live experiment directory:",
        directory,
        flush=True,
    )

    records = []

    for index, fixture in enumerate(
        LIVE_FIXTURES,
        start=1,
    ):

        record = capture_document(
            directory=directory,
            fixture=fixture,
            api_key=api_key,
        )

        records.append(record)

        print(
            f"[{index}/12] "
            f"{fixture.fixture_id}: "
            f"{record['record_type']}",
            flush=True,
        )

        # Stop on credential, billing, quota or
        # invalid-request errors. Preserve all records.

        if record.get("status_code") in (
            400, 401, 402, 403, 429,
        ):

            raise LiveCaptureError(
                "Provider configuration or quota error. "
                "Remaining requests refused."
            )

    save_json(
        directory / "closed.json",
        {
            "run_id": directory.name,
            "terminal_documents": len(records),
            "http_attempts_started": sum(
                record["http_attempts_started"]
                for record in records
            ),
            "response_count": sum(
                record["record_type"] == "response"
                for record in records
            ),
            "empty_response_count": sum(
                record["record_type"] == "empty_response"
                for record in records
            ),
            "request_error_count": sum(
                record["record_type"] == "request_error"
                for record in records
            ),
            "closed_at_utc": utc_timestamp(),
        },
    )

    print("LIVE EXTRACTION CAPTURE COMPLETED")

    return directory


def main():

    parser = argparse.ArgumentParser()

    modes = parser.add_mutually_exclusive_group(
        required=True,
    )

    modes.add_argument(
        "--check",
        action="store_true",
    )

    modes.add_argument(
        "--capture",
        action="store_true",
    )

    args = parser.parse_args()

    try:

        if args.check:

            print(
                json.dumps(
                    verified_configuration(),
                    indent=2,
                )
            )

            print(
                "Live protocol freeze exists:",
                FREEZE_PATH.is_file(),
            )

            print("Live API requests executed: 0")
            print("LIVE CAPTURE CONFIGURATION VERIFIED")

            return

        # Check the freeze before requesting credentials.

        verify_live_freeze()
        verify_repository()

        api_key = (
            os.getenv("GEMINI_API_KEY", "").strip()
            or getpass("Enter existing Gemini API key: ").strip()
        )

        if not api_key:

            raise LiveCaptureError(
                "Explicit Gemini credentials required."
            )

        capture_run(
            root=DEFAULT_ROOT,
            api_key=api_key,
        )

    except LiveCaptureError as exc:

        parser.exit(
            1,
            f"LIVE CAPTURE ERROR: {exc}\n",
        )

    except Exception as exc:

        parser.exit(
            1,
            f"LIVE CAPTURE ERROR: {type(exc).__name__}\n",
        )


if __name__ == "__main__":

    main()
