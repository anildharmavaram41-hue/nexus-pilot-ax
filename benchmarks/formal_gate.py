import hashlib
import os
import platform

from pathlib import Path

from benchmarks.result_store import dataset_fingerprint


FROZEN_PROTOCOL_VERSION = "1.0"

FROZEN_PROTOCOL_SHA256 = (
    "1686f7d8e074e2ccdfba30b7df611ae163981269f1c2139aade5913ad5eff199"
)

FROZEN_DATASET_SHA256 = (
    "62d330560a7955e7ac00dfda209b0f4ee3ea31e8e8ea48eacb78c3d91ed0b3ce"
)


class FormalExecutionError(RuntimeError):
    """Frozen experimental requirements were not satisfied."""


def verify_frozen_protocol(protocol: bytes) -> None:

    if hashlib.sha256(protocol).hexdigest() != (
        FROZEN_PROTOCOL_SHA256
    ):

        raise FormalExecutionError(
            "Frozen protocol fingerprint mismatch."
        )

    if dataset_fingerprint() != FROZEN_DATASET_SHA256:

        raise FormalExecutionError(
            "Frozen dataset fingerprint mismatch."
        )


def hardware_metadata() -> dict:

    cpu_model = platform.processor() or None

    memory_total_kib = None

    cpuinfo = Path("/proc/cpuinfo")

    if cpuinfo.is_file():

        for line in cpuinfo.read_text().splitlines():

            if line.startswith("model name"):

                cpu_model = line.split(
                    ":", 1
                )[1].strip()

                break

    meminfo = Path("/proc/meminfo")

    if meminfo.is_file():

        for line in meminfo.read_text().splitlines():

            if line.startswith("MemTotal:"):

                memory_total_kib = int(
                    line.split()[1]
                )

                break

    return {
        "cpu_model": cpu_model,
        "logical_cpu_count": os.cpu_count(),
        "environment_memory_total_kib": memory_total_kib,
        "machine_architecture": platform.machine(),
        "kernel_release": platform.release(),
    }
