"""The administration's view of deploy/publish-static-catalogue.sh, and the script itself."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings

from apps.catalogue.publishing import publication, request_publication

SCRIPT = Path(__file__).parents[4] / "deploy" / "publish-static-catalogue.sh"


@pytest.fixture
def directory(tmp_path: Path, settings: Any) -> Path:
    settings.CATALOGUE_PUBLISH_DIR = tmp_path / "publish"
    settings.CATALOGUE_PUBLISH_DIR.mkdir()
    return Path(settings.CATALOGUE_PUBLISH_DIR)


def _status(directory: Path, **values: Any) -> None:
    (directory / "status.json").write_text(json.dumps(values))


def test_state_of_the_last_run(directory: Path) -> None:
    assert publication() is None
    (directory / "status.json").write_text("{")
    assert publication() is None

    def state(**values: Any) -> Any:
        _status(directory, **values)
        result = publication()
        assert result is not None
        return result["state"], result["failed"]

    assert state(state="running", started_at=20, published_at=10) == (
        "running, takes a minute or two",
        False,
    )
    assert state(state="running", started_at=20, published_at=30)[0].startswith("online")
    assert state(state="done", started_at=20) == ("done", False)
    assert state(state="failed", started_at=20) == ("failed", True)
    request_publication()
    assert state(state="done", started_at=20)[0].startswith("requested")


@pytest.mark.django_db
def test_owner_asks_for_a_run_on_the_first_page(directory: Path) -> None:
    client = Client()
    assert client.post("/admin/publish/").status_code == 302
    assert not (directory / "request").exists()

    user = get_user_model().objects.create_user(username="owner", password="test-password")
    client.force_login(user)
    with override_settings(GITHUB_OWNER_IDS=frozenset({"12345"})):
        assert client.post("/admin/publish/").status_code == 403
        assert not (directory / "request").exists()
        _allow(client, user)
        assert "Publish now" not in client.get("/admin/").content.decode()
        _status(
            directory,
            state="failed",
            finished_at=1_700_000_000,
            published_at=1_600_000_000,
            routes=1892,
            gpx=1890,
            message="Only 3 routes <to> publish",
        )
        page = client.get("/admin/").content.decode()
        assert "2020-09-13" in page and "1892 routes and 1890 GPX files" in page
        assert "Only 3 routes &lt;to&gt; publish" in page
        assert client.get("/admin/publish/").status_code == 405
        response = client.post("/admin/publish/", follow=True)
        assert "Publishing starts" in response.content.decode()
        assert (directory / "request").exists()
        (directory / "request").unlink()
        directory.rename(directory.with_name("gone"))
        response = client.post("/admin/publish/", follow=True)
        assert "The host cannot be asked" in response.content.decode()


def _allow(client: Client, user: Any) -> None:
    from allauth.socialaccount.models import SocialAccount

    SocialAccount.objects.create(user=user, provider="github", uid="12345")
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "socialaccount", "provider": "github", "uid": "12345"}
    ]
    session.save()


@pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in ("rclone", "jq")), reason="needs rclone and jq"
)
def test_script_publishes_reports_its_state_and_refuses_a_loss(tmp_path: Path) -> None:
    export, bucket, publish = (tmp_path / name for name in ("export", "bucket", "publish"))
    bucket.mkdir()
    publish.mkdir()

    def catalogue(version: str, routes: int) -> None:
        shutil.rmtree(export, ignore_errors=True)
        for name in ("r", "index", "snapshot"):
            (export / name).mkdir(parents=True)
        for number in range(routes):
            (export / "r" / f"{number}.{version}.json").write_text(version)
        (export / "index" / f"{version}.json").write_text(version)
        for name in ("snapshot/current.json", "pages.json", "current.json"):
            (export / name).write_text(json.dumps({"version": version}))

    # Stands for the backend: `run ... --volume <directory>:/catalogue ...` exports.
    compose = tmp_path / "compose.sh"
    compose.write_text(
        "#!/usr/bin/env bash\n"
        '[[ "$1" == ps ]] && { echo abc123; exit; }\n'
        'while [[ "$1" != --volume ]]; do shift; done\n'
        'target="${2%:/catalogue}"\n'
        f'find "$target" -mindepth 1 -not -name .published -delete; cp -r "{export}/." "$target"\n'
    )
    compose.chmod(0o755)

    def run(**env: str) -> tuple[int, dict[str, Any]]:
        (publish / "request").touch()
        result = subprocess.run(
            ["bash", str(SCRIPT), str(tmp_path / "catalogue"), str(bucket)],
            env=os.environ
            | {"COMPOSE": str(compose), "PUBLISH_DIR": str(publish), "GRACE_SECONDS": "0"}
            | env,
            check=False,
            capture_output=True,
            text=True,
        )
        assert not (publish / "request").exists()
        return result.returncode, json.loads((publish / "status.json").read_text())

    def online() -> set[str]:
        return {path.name for path in (bucket / "r").iterdir()}

    catalogue("a", 20)
    code, first = run()
    assert (code, first["state"], first["routes"], first["gpx"]) == (0, "done", 20, 0)
    assert first["started_at"] <= first["published_at"] <= first["finished_at"]
    assert len(online()) == 20

    code, same = run()
    assert (code, same["state"], same["published_at"]) == (0, "done", first["published_at"])

    catalogue("b", 3)
    code, refused = run()
    assert (code, refused["state"], refused["routes"]) == (2, "failed", 20)
    assert refused["message"].startswith("Only 3 routes")
    assert len(online()) == 20

    code, allowed = run(ALLOW_FEWER="1")
    assert (code, allowed["state"], allowed["routes"], allowed["message"]) == (0, "done", 3, "")
    assert online() == {"0.b.json", "1.b.json", "2.b.json"}

    compose.write_text('#!/usr/bin/env bash\n[[ "$1" == ps ]] && echo abc123 || exit 1\n')
    code, failed = run()
    assert (code, failed["state"], failed["routes"]) == (1, "failed", 3)
    assert "log" in failed["message"]
