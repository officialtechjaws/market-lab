"""Start a sandbox worker for one job and return its JSON result.

The worker gets: an EMPTY environment (none of our secrets), a throw-away working directory, a wall-clock timeout,
the job on stdin. In Docker the whole sandbox service additionally runs with `network_mode: none`, a read-only
filesystem and no secrets mounted (see docker-compose.yml)."""
from __future__ import annotations

import json
import math
import pickle
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

WORKER = Path(__file__).with_name("worker.py")


class SandboxError(Exception):
    pass


def _clean(o: Any) -> Any:
    if isinstance(o, float):
        return None if math.isnan(o) or math.isinf(o) else o
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    return o


def run_job(job: dict[str, Any], timeout: float = 120.0, mem_mb: int = 2048) -> dict[str, Any]:
    job = {**job, "cpu_seconds": int(timeout), "mem_mb": mem_mb}
    payload = pickle.dumps(job, protocol=pickle.HIGHEST_PROTOCOL)
    with tempfile.TemporaryDirectory(prefix="strategy-") as tmp:
        try:
            p = subprocess.run([sys.executable, "-I", str(WORKER)], input=payload, capture_output=True,
                               timeout=timeout + 15, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, cwd=tmp, check=False)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"the strategy did not finish within {int(timeout)} s and was stopped"}
    if p.returncode != 0 or not p.stdout:
        err = p.stderr.decode(errors="replace")[-1500:]
        if p.returncode in (-9, -24, 137, 152) or "MemoryError" in err:
            msg = "the strategy ran out of time or memory and was stopped"
        else:
            msg = "the sandbox stopped unexpectedly"
        return {"ok": False, "error": msg, "detail": err}
    try:
        return _clean(json.loads(p.stdout))
    except json.JSONDecodeError as e:
        raise SandboxError(f"unreadable sandbox output: {e}") from e
