"""Run an Agensh team that makes a film of a trip.

    uv run --project tasks/deepswe python -m tasks.trip_montage.scripts.montage {plan,prepare,run,all} CONFIG

`plan` freezes the inputs and renders the prompts, `prepare` builds the images, `run` starts the team; `all`
does the three. The stack, the clock and the teardown are DeepSWE's (tasks/deepswe/scripts/attempt.py); what is
here is what a film needs instead of a benchmark task.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import threading

from tasks.deepswe.scripts import settings
from tasks.deepswe.scripts.attempt import egress_network, host_lock, stop_on_signals
from tasks.deepswe.scripts.images import (Commands, build, build_worker, image_record, prepare_shared, read_prepared,
                                          shared_context_hashes)
from tasks.deepswe.scripts.networks import allocate_subnets, occupied_subnets
from tasks.deepswe.scripts.runner import Attempt
from tasks.deepswe.scripts.util import ROOT, canonical_hash, check_credentials, render, sha256, write_json

TASK = ROOT / "tasks/trip_montage"
PROMPTS = TASK / "prompts"
SKILL_CONFIG = "tasks/trip_montage/skill_pack.py"
NAME = "film"
FOLDERS = ("index_dir", "music_dir", "shared_dir")
# `tasks_dir` is the trip's own folder: the shared reader keeps the run's state and the credential out of it.
DEFAULTS = dict(model="claude-opus-5-6", provider="anthropic", wire_model="", harness="claude",
                harness_version="latest", copilot_version="", reasoning_effort="medium", max_prompt_tokens=400000,
                max_output_tokens=64000, model_auth="subscription", workers=[8], max_active_workers=16,
                port_base=62000, docker=["docker"], harbor=["none"], images={}, deadline_seconds=5400,
                worker_memory_mb=4096, worker_cpus=4, subnet_pool="10.240.0.0/12", title="", about="",
                **dict.fromkeys(FOLDERS, ""))
SOURCES = ("tasks/trip_montage/*.py", "tasks/trip_montage/scripts/montage.py", "tasks/trip_montage/prompts/**/*",
           "tasks/trip_montage/docker/*", "tasks/trip_montage/seed/*",
           "tasks/deepswe/scripts/*.py", "tasks/deepswe/docker/*")


class Film(Attempt):
    BENCHMARK = "trip_montage"
    ORG = "montage"
    CHANNEL_TITLE = "The film"
    CHANNEL_TYPE = "O"
    DEFAULT_SKILL_CONFIG = SKILL_CONFIG

    def task_variables(self):
        return super().task_variables() | dict(
            MONTAGE_MEDIA=self.config["tasks_dir"], MONTAGE_INDEX=self.config["index_dir"],
            MONTAGE_MUSIC=self.config["music_dir"], MONTAGE_SHARED=self.config["shared_dir"])


def read_config(path: Path) -> dict:
    value = settings.read_run_config(path, DEFAULTS, default_suite=path, default_skill_config=SKILL_CONFIG,
                                     prompt_dirs=[PROMPTS], minimum_deadline=300)
    if len(value["workers"]) != 1:
        raise ValueError("workers must hold one team size")
    base = path.expanduser().resolve().parent
    for key in FOLDERS:
        if not value[key]:
            raise ValueError(f"Configuration requires {key}")
        value[key] = str((base / Path(value[key]).expanduser()).resolve())
        if ":" in value[key]:
            raise ValueError(f"{key} cannot have a colon in its path, which Docker's mounts do not take: {value[key]}")
    trip = Path(value["tasks_dir"])
    if ":" in str(trip):
        raise ValueError(f"tasks_dir cannot have a colon in its path, which Docker's mounts do not take: {trip}")
    if not trip.is_dir() or not (Path(value["index_dir"]) / "index.json").is_file():
        raise ValueError("tasks_dir must be the trip's folder, and index_dir what index_media.py made of it")
    if not Path(value["music_dir"]).is_dir():
        raise ValueError("music_dir must be a folder")
    # The workers are another user to these files.
    for key in ("tasks_dir", "index_dir", "music_dir"):
        for item in (Path(value[key]), *Path(value[key]).rglob("*")):
            if item.is_symlink():
                raise ValueError(f"The workers could not follow the link {item}: copy what it leads to (cp -L)")
            if (need := 0o005 if item.is_dir() else 0o004) & item.stat().st_mode != need:
                raise ValueError(f"The team could not read {item}: give it a copy anyone can read (see the README)")
    # The team may write in shared_dir alone: nothing that is the owner's may be inside it.
    shared = Path(value["shared_dir"])
    if any(Path(value[key]).is_relative_to(shared) for key in ("tasks_dir", "index_dir", "music_dir", "run_dir")):
        raise ValueError("shared_dir must not contain the trip, its index, the music or the run")
    if shared.is_relative_to(trip):
        raise ValueError("shared_dir must be outside the trip's folder")
    if shared.exists() and any(shared.iterdir()):
        raise ValueError(f"shared_dir already holds a film: {shared}")
    return value


def available_gb() -> int:
    memory = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    return int(memory["MemAvailable"].split()[0]) // 2**20


def plan(path: Path) -> dict:
    config = read_config(path)
    run_dir, workers = Path(config["run_dir"]), config["workers"][0]
    if run_dir.exists():
        raise ValueError("Refusing to reuse run state: " + str(run_dir))
    attempt = dict(task=NAME, workers=workers, repeat=1, directory=f"{NAME}/n{workers}",
                   project="agensh-montage-" + sha256(str(run_dir).encode())[:12], budget=config["deadline_seconds"],
                   http_port=config["port_base"], mm_port=config["port_base"] + 1)
    settings.check_ports(config, [attempt])
    values = dict(TITLE=config["title"] or Path(config["tasks_dir"]).name, ABOUT=config["about"],
                  BUDGET=f"{round(config['deadline_seconds'] / 60)} minutes", MEDIA=config["tasks_dir"],
                  INDEX=config["index_dir"], MUSIC=config["music_dir"], SHARED=config["shared_dir"])
    skills = settings.attempt_skills(config["skills"], config["skill_params"], skill_config=config["skill_config"],
                                     prompt_dirs=[PROMPTS], disabled=config["skill_disable"])[2]
    directory = run_dir / attempt["directory"]
    prompts, worker = directory / "prompts", directory / "worker"
    prompts.mkdir(parents=True)
    run_dir.chmod(0o700)
    values["TASK_BRIEF"] = render((PROMPTS / "task_brief.txt").read_text(), values)
    (prompts / "task_brief.txt").write_text(values["TASK_BRIEF"])
    (prompts / "benchmark_brief.txt").write_text(render((PROMPTS / "benchmark_brief.txt").read_text(), values))
    skills.export_prompts(worker)
    for name in ("benchmark_brief.txt", "task_brief.txt"):
        (worker / "prompts" / name).unlink(missing_ok=True)
    # The role's own variables are filled in by each worker's entrypoint; these two are the run's.
    role = worker / "prompts/agents.md"
    text, free = role.read_text(), available_gb()
    for name, part in dict(SHARED=config["shared_dir"], MEMORY_GB=f"{config['worker_memory_mb'] / 1024:g} GB",
                           CORES=os.cpu_count(), FREE_GB=f"{free} GB").items():
        text = text.replace("${" + name + "}", str(part))
    role.write_text(text)
    if workers * config["worker_memory_mb"] / 1024 > free:
        print(f"Note: {workers} workers may use {config['worker_memory_mb'] / 1024:g} GB each, and {free} GB is free.",
              flush=True)
    kickoff = worker / "prompts/kickoff.txt"
    kickoff.write_text(f"New task: make the film your role describes. The deadline is in {values['BUDGET']}.\n")
    attempt["prompt_hashes"] = {str(file.relative_to(directory)): sha256(file.read_bytes())
                                for file in sorted((*prompts.rglob("*"), *worker.rglob("*"))) if file.is_file()}
    task = dict(name=NAME, path=str(TASK / "seed"), repository="", budget=config["deadline_seconds"],
                cpus=config["worker_cpus"], memory_mb=config["worker_memory_mb"], environment={})
    return settings.seal_plan(run_dir, dict(
        schema_version=1, source_revision=settings.source_revision(), source_hashes=settings.source_hashes(SOURCES),
        config=config, tasks=[task], attempts=[attempt]))


def load_plan(run_dir: Path) -> dict:
    value = settings.read_plan(run_dir)
    if value["source_hashes"] != settings.source_hashes(SOURCES):
        raise ValueError("The checkout changed after planning; make a fresh plan")
    settings.verify_prompts(run_dir, value)
    return value


def prepare(run_dir: Path) -> None:
    value = load_plan(run_dir)
    config, commands = value["config"], Commands(value["config"]["docker"])
    logs = run_dir / "build-logs"
    logs.mkdir(exist_ok=True)
    # The images do not hold the prompts, so a new brief does not rebuild them.
    sources = {name: digest for name, digest in value["source_hashes"].items()
               if name.startswith(("core/", "tasks/deepswe/docker/", ".dockerignore"))}
    fingerprint = canonical_hash(dict(source=sources, services=shared_context_hashes(),
                                     harness_version=config["harness_version"]))
    result = dict(plan_sha256=value["plan_sha256"], build_sha256=fingerprint,
                  **prepare_shared(commands, config, fingerprint, logs), tasks={})
    inputs = canonical_hash({str(file.relative_to(TASK)): sha256(file.read_bytes()) for file in
                             sorted((TASK / "docker/Dockerfile.base", *(TASK / "seed").rglob("*"))) if file.is_file()})
    base = build(commands, "agensh-montage-base:" + inputs[:16], TASK / "docker/Dockerfile.base", TASK,
                 logs / "base.log", inputs)
    commit = commands.docker_capture("run", "--rm", "--network", "none", "--entrypoint", "git", base["Id"],
                                     "-C", "/app", "rev-parse", "HEAD")
    tag = canonical_hash(dict(build=fingerprint, base=base["Id"]))[:20]
    worker, harness = build_worker(commands, config, "trip-montage", tag, base["Id"],
                                   result["shared"]["agent_base"]["id"], ROOT / "tasks/deepswe/docker/Dockerfile", logs)
    result["tasks"][NAME] = dict(base=image_record(base), worker=image_record(worker), base_commit=commit, **harness)
    result["prepared_sha256"] = canonical_hash(result)
    write_json(run_dir / "prepared.json", result)


def run(run_dir: Path) -> None:
    value = load_plan(run_dir)
    prepared, config = read_prepared(run_dir, value), value["config"]
    check_credentials(config)
    attempt, commands, stop = value["attempts"][0], Commands(config["docker"]), threading.Event()
    shared = Path(config["shared_dir"])
    with stop_on_signals(stop), host_lock("agensh-montage", "Another film is being made"), \
            egress_network(commands, run_dir, value["plan_sha256"]) as network:
        subnets = allocate_subnets([attempt["directory"]], occupied_subnets(commands), config["subnet_pool"])
        # Before anything in it is opened to the workers: what an earlier team left there may be links to elsewhere.
        if (run_dir / attempt["directory"] / "status.json").exists() or shared.is_symlink() or (
                shared.exists() and any(shared.iterdir())):
            raise ValueError(f"This film was already started: plan one with a new run_dir, and a new or empty {shared}")
        (shared / "final").mkdir(parents=True, exist_ok=True)
        (shared / "render.lock").touch()
        # The workers are user 10000 in their containers. The run's folder above it stays the owner's alone.
        for path, mode in ((shared, 0o777), (shared / "final", 0o777), (shared / "render.lock", 0o666)):
            path.chmod(mode)
        print(f"Watch the team: Gitea http://localhost:{attempt['http_port']}/{Film.ORG}/main, "
              f"Mattermost http://localhost:{attempt['mm_port']} (user mmadmin; the password is "
              f"MATTERMOST_ADMIN_PASSWORD in {run_dir / attempt['directory'] / 'compose.env'}).", flush=True)
        try:
            Film(value, prepared, attempt, stop=stop, egress_network=network,
                 network_subnets=subnets[attempt["directory"]]).run()
        finally:
            # However the run ended, what the team made becomes the owner's.
            commands.docker_run("run", "--rm", "--network", "none", "--user", "0:0", "--volume", f"{shared}:/film",
                                "--entrypoint", "chown", prepared["infra"]["proxy"]["id"],
                                "-hR", f"{os.getuid()}:{os.getgid()}", "/film")
            film = shared / "final/film.mp4"
            print(f"The film: {film}" if film.is_file() else f"The team left no film in {film.parent}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run an Agensh team that makes a film of a trip.")
    parser.add_argument("command", choices=("plan", "prepare", "run", "all"))
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    # Accounting needs it after the run, which is too late to find out.
    if importlib.util.find_spec("litellm") is None:
        parser.error("start it as the README says: uv run --project tasks/deepswe python -m ...")
    run_dir = (args.config.expanduser().resolve().parent / Path(
        json.loads(args.config.read_text())["run_dir"]).expanduser()).resolve()
    if args.command in ("plan", "all"):
        plan(args.config)
        print("Planned", run_dir, flush=True)
    if args.command in ("prepare", "all"):
        prepare(run_dir)
        print("Images ready", flush=True)
    if args.command in ("run", "all"):
        run(run_dir)


if __name__ == "__main__":
    main()
