import json
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path
from uuid import uuid4

from .os_image import build_iso, media_kind, require_commands
from .os_profile import copy_profile, export_profile, state_dir, write_json
from .os_verify import verify_image
from .session import boot_id


LOG_BYTES = 16384


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def job_path(job_id: str) -> Path:
    if re.fullmatch(r"[0-9a-f]{32}", job_id) is None:
        raise ValueError("Use the job ID returned when the job was started.")
    path = state_dir() / "jobs" / job_id
    if not (path / "request.json").is_file():
        raise FileNotFoundError(f"System job not found: {job_id}")
    return path


def new_job() -> Path:
    job = state_dir() / "jobs" / uuid4().hex
    job.mkdir(mode=0o700, parents=True)
    return job


def process_start(pid: int) -> str | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    return fields[19] if fields[0] != "Z" else None


def start_job(job: Path, request: dict) -> dict:
    write_json(job / "request.json", request)
    write_json(job / "status.json", {"status": "queued", "updated_at": time.time()})
    try:
        with (job / "job.log").open("wb") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "linux_desktop_mcp.os_jobs", str(job)],
                start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            )
        write_json(job / "worker.json", {"pid": process.pid, "start": process_start(process.pid), "boot": boot_id()})
    except OSError as exc:
        write_json(job / "status.json", {"status": "failed", "error": str(exc), "updated_at": time.time()})
        raise
    return {"job_id": job.name, "status": "queued", "directory": str(job), "log": str(job / "job.log")}


def begin_build(profile_path: str | None, name: str, base_iso: str | None, verify: bool,
                includes: list[str], exclude: list[str]) -> dict:
    export = None
    if profile_path is None:
        export = export_profile(name, includes, exclude)
        profile_path = export["profile"]
        try:
            media_kind(export["source"])
        except ValueError as exc:
            return {"status": "profile_only", "export": export, "reason": str(exc)}
    require_commands("xorriso")
    if verify:
        require_commands("qemu-img", "qemu-system-x86_64")
    job = new_job()
    profile = copy_profile(Path(profile_path).expanduser(), job / "profile")
    media_kind(profile["source"])
    iso = str(Path(base_iso).expanduser().resolve(strict=True)) if base_iso else None
    result = start_job(job, {"kind": "build", "base_iso": iso, "verify": verify})
    if export:
        result["export"] = export
    return result


def begin_verification(build_id: str) -> dict:
    require_commands("xorriso", "qemu-img", "qemu-system-x86_64")
    build = job_path(build_id)
    if not (build / "image.json").is_file():
        raise ValueError("The build job does not have a completed installer image yet.")
    image = read_json(build / "image.json")
    return start_job(new_job(), {"kind": "verify", "image": image})


def status(job_id: str, offset: int | None = None) -> dict:
    job = job_path(job_id)
    result = read_json(job / "status.json")
    worker_file = job / "worker.json"
    if result["status"] in {"queued", "running"} and worker_file.is_file():
        worker = read_json(worker_file)
        alive = worker["boot"] == boot_id() and worker["start"] and worker["start"] == process_start(worker["pid"])
        if not alive:
            result = read_json(job / "status.json")
            if result["status"] in {"queued", "running"}:
                result.update(status="interrupted", error="The background worker exited before finishing.")
    log = job / "job.log"
    result.update(job_id=job.name, log=str(log), directory=str(job))
    if log.is_file():
        with log.open("rb") as stream:
            length = log.stat().st_size
            stream.seek(max(0, length - LOG_BYTES) if offset is None else min(max(0, offset), length))
            result["log_text"] = stream.read(LOG_BYTES).decode("utf-8", errors="replace")
            result["next_log_offset"] = stream.tell()
    for name in ("image.json", "verification.json"):
        if (job / name).is_file():
            result[name.removesuffix(".json")] = read_json(job / name)
    for stage in ("install", "boot"):
        path = job / f"{stage}-console.log"
        if path.is_file():
            result[f"{stage}_log"] = str(path)
    return result


def worker(job: Path):
    request = read_json(job / "request.json")
    state = {"status": "running", "stage": request["kind"]}

    def save():
        write_json(job / "status.json", {**state, "updated_at": time.time()})

    save()
    try:
        if request["kind"] == "build":
            image = build_iso(job, read_json(job / "profile" / "profile.json"), request["base_iso"])
        else:
            image = request["image"]
        if request["kind"] == "verify" or request["verify"]:
            state["stage"] = "verify"
            save()
            verify_image(job, image)
        state.update(status="succeeded", stage="finished")
    except Exception as exc:
        traceback.print_exc()
        state.update(status="failed", error=str(exc))
    save()


if __name__ == "__main__":
    worker(Path(sys.argv[1]))
