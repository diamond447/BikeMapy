import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from scripts.rehearse_launch import runtime_env


@pytest.mark.parametrize("public_host", ["api.example.invalid", "staging.example.invalid"])
def test_production_compose_readiness_and_proxy_survive_public_host_change(
    tmp_path: Path, public_host: str
) -> None:
    """Render production Compose without pulling images or starting services."""
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker is required to render the production Compose model")

    root = Path(__file__).parents[3]
    compose_file = root / "deploy" / "compose.production.yml"
    example_file = root / "deploy" / ".env.production.example"
    assert example_file.is_file(), "tracked production environment example is required"
    env_file = tmp_path / ".env.production"
    example = example_file.read_text()
    env_file.write_text(
        f"BIKEMAPY_ENV_FILE={env_file}\n{example.replace('api.example.invalid', public_host)}"
    )

    result = subprocess.run(
        [
            docker,
            "compose",
            "--project-directory",
            str(root),
            "--env-file",
            str(env_file),
            "-f",
            str(compose_file),
            "config",
            "--format",
            "json",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    model = json.loads(result.stdout)
    services = model["services"]
    backend = services["backend"]
    proxy = services["proxy"]

    long_running = {"db", "redis", "backend", "worker", "beat", "proxy"}
    assert long_running <= services.keys()
    assert all(services[name]["restart"] == "unless-stopped" for name in long_running)
    for name in ("backend", "worker", "beat"):
        assert all(
            dependency["restart"] is True for dependency in services[name]["depends_on"].values()
        )
    assert services["proxy"]["depends_on"]["backend"]["restart"] is True

    # Only the proxy has a fixed address (the trusted proxy CIDR); a fixed backend
    # address would make `run --rm backend` fail while the backend is up.
    assert services["proxy"]["networks"]["proxy"]["ipv4_address"] == "172.30.0.2"
    assert not (backend["networks"]["proxy"] or {}).get("ipv4_address")
    (pool,) = model["networks"]["proxy"]["ipam"]["config"]
    assert pool == {
        "subnet": "172.30.0.0/24",
        "gateway": "172.30.0.1",
        "ip_range": "172.30.0.128/25",
    }
    assert backend["environment"]["DJANGO_DEBUG"] == "false"
    assert backend["environment"]["DJANGO_ALLOWED_HOSTS"] == f"{public_host},backend"
    assert "http://backend:8000/health/ready/" in backend["healthcheck"]["test"][-1]
    assert proxy["depends_on"]["backend"]["condition"] == "service_healthy"


def test_production_compose_requires_explicit_debug_false(tmp_path: Path) -> None:
    """Do not allow production Compose to fall back to local DEBUG defaults."""
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker is required to render the production Compose model")

    root = Path(__file__).parents[3]
    compose_file = root / "deploy" / "compose.production.yml"
    example_file = root / "deploy" / ".env.production.example"
    assert example_file.is_file(), "tracked production environment example is required"
    env_file = tmp_path / ".env.production"
    example = example_file.read_text()
    env_file.write_text(
        f"BIKEMAPY_ENV_FILE={env_file}\n{example.replace('DJANGO_DEBUG=false\n', '')}"
    )

    environment = os.environ.copy()
    environment.pop("DJANGO_DEBUG", None)
    result = subprocess.run(
        [
            docker,
            "compose",
            "--project-directory",
            str(root),
            "--env-file",
            str(env_file),
            "-f",
            str(compose_file),
            "config",
            "--format",
            "json",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )
    assert result.returncode != 0
    assert "DJANGO_DEBUG" in result.stderr


def test_lean_compose_override_runs_only_database_api_and_proxy(tmp_path: Path) -> None:
    """The lean override keeps background services behind the `jobs` profile."""
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker is required to render the production Compose model")

    root = Path(__file__).parents[3]
    env_file = tmp_path / ".env.production"
    example = (root / "deploy" / ".env.production.example").read_text()
    env_file.write_text(f"BIKEMAPY_ENV_FILE={env_file}\n{example}")
    environment = {key: value for key, value in os.environ.items() if key != "COMPOSE_PROFILES"}

    result = subprocess.run(
        [
            docker,
            "compose",
            "--project-directory",
            str(root),
            "--env-file",
            str(env_file),
            "-f",
            str(root / "deploy" / "compose.production.yml"),
            "-f",
            str(root / "deploy" / "compose.lean.yml"),
            "config",
            "--format",
            "json",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    assert services.keys() == {"db", "backend", "proxy"}
    backend = services["backend"]
    assert backend["environment"]["BACKGROUND_JOBS_ENABLED"] == "false"
    assert backend["depends_on"].keys() == {"db"}
    assert backend["depends_on"]["db"]["restart"] is True


def test_launch_rehearsal_runtime_env_disables_debug(tmp_path: Path) -> None:
    env_file = tmp_path / "runtime.env"
    runtime_env(env_file, "bikemapy-rehearsal:test")

    values = dict(line.split("=", 1) for line in env_file.read_text().splitlines())
    assert values["DJANGO_DEBUG"] == "false"
    assert values["BIKEFORUM_ALLOWED_ORIGINS"] == "http://localhost:1"


def test_launch_rehearsal_runtime_env_points_the_crawler_at_the_synthetic_forum(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "runtime.env"
    runtime_env(env_file, "bikemapy-rehearsal:test", forum_port=43123)

    values = dict(line.split("=", 1) for line in env_file.read_text().splitlines())
    assert values["BIKEFORUM_ALLOWED_ORIGINS"] == "http://host.docker.internal:43123"


@pytest.mark.parametrize(
    ("flag", "lean", "api_rs", "routes"),
    [
        ("true", True, False, False),
        ("false", False, False, False),
        (None, False, False, False),
        (None, False, True, False),
        ("true", True, True, True),
    ],
)
def test_compose_wrapper_adds_the_lean_override_only_when_enabled(
    tmp_path: Path, flag: str | None, lean: bool, api_rs: bool, routes: bool
) -> None:
    root = Path(__file__).parents[3]
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    fake_docker.chmod(0o755)
    env_file = tmp_path / ".env.production"
    env_file.write_text(
        "POSTGRES_DB=bikemapy\n"
        + (f"BIKEMAPY_LEAN={flag}\n" if flag else "")
        + ("BIKEMAPY_API_RS=true\n" if api_rs else "")
        + ("BIKEMAPY_API_RS_ROUTES=true\n" if routes else "")
    )

    result = subprocess.run(
        [str(root / "deploy" / "compose.sh"), "config", "--services"],
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "BIKEMAPY_COMPOSE_ENV_FILE": str(env_file),
        },
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    args = result.stdout.splitlines()
    assert args[:3] == ["compose", "--env-file", str(env_file)]
    assert args[-2:] == ["config", "--services"]
    assert any(arg.endswith("compose.production.yml") for arg in args)
    assert any(arg.endswith("compose.lean.yml") for arg in args) is lean
    assert any(arg.endswith("compose.api-rs.yml") for arg in args) is api_rs
    assert any(arg.endswith("compose.api-rs-routes.yml") for arg in args) is routes
    files = [args[index + 1] for index, arg in enumerate(args) if arg == "-f"]
    assert files[0].endswith("compose.production.yml"), "overlays must follow the base file"


@pytest.mark.parametrize(("lean", "reader"), [(False, True), (True, True), (False, False)])
def test_api_rs_overlay_adds_a_locked_down_read_only_service(
    tmp_path: Path, lean: bool, reader: bool
) -> None:
    """api-rs needs only the database, publishes on loopback, runs without privileges
    and connects as the read-only role, never as the owner."""
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker is required to render the production Compose model")

    root = Path(__file__).parents[3]
    env_file = tmp_path / ".env.production"
    example = (root / "deploy" / ".env.production.example").read_text()
    assert "API_RS_POSTGRES_USER=bikemapy_reader\n" in example
    if not reader:
        example = example.replace("API_RS_POSTGRES_PASSWORD=", "API_RS_POSTGRES_PASSWORD_UNSET=")
    env_file.write_text(f"BIKEMAPY_ENV_FILE={env_file}\n{example}")
    # Compose takes these from the shell before the env file; keep the test's own out.
    overlay = (root / "deploy" / "compose.api-rs.yml").read_text()
    environment = {
        key: value
        for key, value in os.environ.items()
        if key != "COMPOSE_PROFILES" and f" {key}:" not in overlay and f"${{{key}" not in overlay
    }
    overlays = ["compose.lean.yml", "compose.api-rs.yml"] if lean else ["compose.api-rs.yml"]
    files = [
        arg
        for name in ["compose.production.yml", *overlays]
        for arg in ("-f", str(root / "deploy" / name))
    ]

    result = subprocess.run(
        [docker, "compose", "--project-directory", str(root), "--env-file", str(env_file)]
        + files
        + ["config", "--format", "json"],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )
    if not reader:
        assert result.returncode != 0
        assert "run deploy/create-api-rs-reader.sh" in result.stderr
        return
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    if lean:
        assert services.keys() == {"db", "backend", "proxy", "api-rs"}
    api_rs = services["api-rs"]
    assert api_rs["image"].startswith("ghcr.io/diamond447/bikemapy-api-rs@sha256:")
    assert api_rs["restart"] == "unless-stopped"
    assert api_rs["read_only"] is True
    assert api_rs["cap_drop"] == ["ALL"]
    assert api_rs["security_opt"] == ["no-new-privileges:true"]
    assert (api_rs["mem_limit"], api_rs["pids_limit"]) == ("536870912", 256)
    assert api_rs["depends_on"].keys() == {"db"}
    env = api_rs["environment"]
    assert env["API_RS_BIND"] == "0.0.0.0:8001"
    # Only what api-rs reads: none of Django's secrets reach it.
    assert "env_file" not in api_rs
    assert not {name for name in env if "SECRET" in name or "OAUTH" in name}
    assert "DJANGO_DATABASE_ENGINE" not in env and "CELERY_BROKER_URL" not in env
    assert (env["POSTGRES_HOST"], env["POSTGRES_PORT"], env["POSTGRES_DB"]) == (
        "db",
        "5432",
        "bikemapy",
    )
    assert (env["POSTGRES_USER"], env["POSTGRES_PASSWORD"]) == (
        "bikemapy_reader",
        "replace-with-another-random-password",
    )
    # Passed as the env file has them, so api-rs reads what Django reads.
    assert env["DJANGO_DEBUG"] == "false"
    assert env["DJANGO_ALLOWED_HOSTS"] == "api.example.invalid,backend"
    assert env["USE_X_FORWARDED_HOST"] == "true"
    assert env["GPX_INTERNAL_REDIRECT"] == "true"
    assert env["READ_ONLY_PREVIEW_ORIGIN_REGEX"] == (
        r"\Ahttps://([a-z0-9-]+\.)+bikemapy\.pages\.dev\Z"
    )
    # Left out of the env file, so left unset: api-rs then uses Django's default.
    assert env["SPATIAL_HTTP_MAX_AGE"] is None
    [volume] = api_rs["volumes"]
    assert (volume["source"], volume["target"], volume["read_only"]) == (
        "gpx_data",
        "/app/storage",
        True,
    )
    assert api_rs["healthcheck"]["test"] == [
        "CMD",
        "/usr/local/bin/bikemapy-api",
        "healthcheck",
    ]
    [port] = api_rs["ports"]
    assert (port["host_ip"], port["target"], str(port["published"])) == ("127.0.0.1", 8001, "8081")


@pytest.mark.parametrize(
    ("bind", "expected"), [(None, "127.0.0.1"), ("10.10.0.107", "10.10.0.107")]
)
def test_production_compose_binds_proxy_and_bounds_worker_concurrency(
    tmp_path: Path, bind: str | None, expected: str
) -> None:
    """Nginx stays on loopback unless PROXY_BIND names an address; the worker never
    forks one process per host CPU."""
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker is required to render the production Compose model")

    root = Path(__file__).parents[3]
    example = (root / "deploy" / ".env.production.example").read_text()
    example = example.replace("PROXY_BIND=127.0.0.1\n", f"PROXY_BIND={bind}\n" if bind else "")
    env_file = tmp_path / ".env.production"
    env_file.write_text(f"BIKEMAPY_ENV_FILE={env_file}\n{example}")
    environment = {key: value for key, value in os.environ.items() if key != "PROXY_BIND"}

    result = subprocess.run(
        [
            docker,
            "compose",
            "--project-directory",
            str(root),
            "--env-file",
            str(env_file),
            "-f",
            str(root / "deploy" / "compose.production.yml"),
            "config",
            "--format",
            "json",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    (port,) = services["proxy"]["ports"]
    assert port["host_ip"] == expected
    assert port["published"] == "8080"
    assert "--concurrency 2" in services["worker"]["command"][-1]
    assert "--timeout 110" in services["backend"]["command"][-1]
    assert services["db"]["mem_limit"] == str(768 * 1024 * 1024)


def test_production_compose_pins_third_party_images_and_bounds_memory() -> None:
    """A release pulls first: a new build of a tag must not restart a service, and
    no service may take the whole host's memory."""

    root = Path(__file__).parents[3]
    services = yaml.safe_load((root / "deploy" / "compose.production.yml").read_text())["services"]
    for name, service in services.items():
        image = service["image"]
        assert image.startswith("${BIKEMAPY_BACKEND_IMAGE:?") or "@sha256:" in image, name
        assert service.get("mem_limit"), name


def test_the_route_snapshot_volume_is_written_by_django_and_read_by_nginx() -> None:
    """Outside gpx_data, so backups (which archive that volume) leave it out."""

    root = Path(__file__).parents[3]
    compose = yaml.safe_load((root / "deploy" / "compose.production.yml").read_text())
    services = compose["services"]
    assert "route_snapshot" in compose["volumes"]
    # BASE_DIR is /app in the image, so the default directory is the volume.
    default = subprocess.run(
        [
            sys.executable,
            "-c",
            "from config import settings; "
            "print(settings.ROUTE_SNAPSHOT_DIR.relative_to(settings.BASE_DIR))",
        ],
        env={key: value for key, value in os.environ.items() if key != "ROUTE_SNAPSHOT_DIR"}
        | {"PYTHONPATH": str(root / "backend")},
        check=True,
        capture_output=True,
        text=True,
    )
    assert default.stdout.strip() == "snapshot"
    for name in ("backend", "worker"):
        assert "route_snapshot:/app/snapshot" in services[name]["volumes"], name
    assert "route_snapshot:/app/snapshot:ro" in services["proxy"]["volumes"]
    assert "alias /app/snapshot/" in (root / "deploy" / "nginx.conf").read_text()


@pytest.mark.parametrize(
    ("before", "build", "after", "code", "output"),
    [
        ("down", 0, "down", 0, "backend is not running; skipped"),
        ("up", 0, "up", 0, "built"),
        # A backup stopped the backend mid-build: the next run builds.
        ("up", 137, "down", 0, "backend stopped during the build; skipped"),
        ("up", 1, "up", 1, "built"),
    ],
)
def test_route_snapshot_script_skips_a_stopped_backend(
    tmp_path: Path, before: str, build: int, after: str, code: int, output: str
) -> None:
    root = Path(__file__).parents[3]
    shutil.copy(root / "deploy" / "build-route-snapshot.sh", tmp_path)
    state = tmp_path / "state"
    state.write_text(before)
    fake = tmp_path / "compose.sh"
    fake.write_text(
        "#!/usr/bin/env sh\n"
        f'state="{state}"\n'
        'case "$1" in\n'
        '  ps) [ "$(cat "$state")" = up ] && echo abc123; exit 0 ;;\n'
        f'  exec) echo built; echo {after} > "$state"; exit {build} ;;\n'
        "esac\n"
        "exit 2\n"
    )
    fake.chmod(0o755)
    result = subprocess.run(
        ["sh", str(tmp_path / "build-route-snapshot.sh")],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == code, result.stderr
    assert output in result.stdout


def test_api_rs_routes_overlay_only_adds_the_nginx_routes_file(tmp_path: Path) -> None:
    """The routes overlay mounts deploy/nginx-api-rs.conf where nginx.conf includes it."""
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker is required to render the production Compose model")

    root = Path(__file__).parents[3]
    env_file = tmp_path / ".env.production"
    example = (root / "deploy" / ".env.production.example").read_text()
    env_file.write_text(f"BIKEMAPY_ENV_FILE={env_file}\n{example}")

    def proxy(*overlays: str) -> dict[str, Any]:
        files = [
            arg
            for name in ["compose.production.yml", *overlays]
            for arg in ("-f", str(root / "deploy" / name))
        ]
        result = subprocess.run(
            [docker, "compose", "--project-directory", str(root), "--env-file", str(env_file)]
            + files
            + ["config", "--format", "json"],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return cast(dict[str, Any], json.loads(result.stdout)["services"]["proxy"])

    plain, routed = proxy(), proxy("compose.api-rs-routes.yml")
    added = [volume for volume in routed["volumes"] if volume not in plain["volumes"]]
    assert [(volume["target"], volume["read_only"]) for volume in added] == [
        ("/etc/nginx/bikemapy.d/api-rs.conf", True)
    ]
    # Relative to the same directory as the base file's nginx.conf mount.
    [base] = [v["source"] for v in plain["volumes"] if v["target"] == "/etc/nginx/nginx.conf"]
    assert Path(added[0]["source"]) == Path(base).with_name("nginx-api-rs.conf")
    assert "include /etc/nginx/bikemapy.d/*.conf;" in (root / "deploy" / "nginx.conf").read_text()
    # Nginx resolves api-rs per request, so the proxy never waits for it.
    assert routed["depends_on"].keys() == plain["depends_on"].keys()
