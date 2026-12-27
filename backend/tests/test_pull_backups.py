"""deploy/pull-backups.sh pulls every file, with stand-ins for ssh and age."""

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "pull-backups.sh"

# Like the real one: without -n it reads all of its standard input.
SSH = """#!/bin/bash
stdin=1
while [[ $1 == -* ]]; do [[ $1 == -n ]] && stdin=0; shift; done
shift
bash -c "$*" </dev/null
[[ $stdin == 0 ]] || cat >/dev/null
"""
AGE = """#!/bin/bash
cat > "$4"
"""


def test_every_backup_file_is_pulled(tmp_path: Path) -> None:
    commands, remote, laptop = (tmp_path / name for name in ("bin", "remote", "laptop"))
    commands.mkdir()
    remote.mkdir()
    for name, body in (("ssh", SSH), ("age", AGE)):
        (commands / name).write_text(body)
        (commands / name).chmod(0o755)
    names = ["db-1.dump", "gpx-1.tar.gz", "manifest-1.json"]
    for name in names:
        (remote / name).write_text(name)

    subprocess.run(
        ["bash", str(SCRIPT)],
        check=True,
        env={
            **os.environ,
            "PATH": f"{commands}:{os.environ['PATH']}",
            "BACKUP_SSH_TARGET": "backup@host",
            "BACKUP_REMOTE_DIR": str(remote),
            "LAPTOP_BACKUP_DIR": str(laptop),
            "BACKUP_AGE_RECIPIENT": "age1test",
        },
        capture_output=True,
        timeout=30,
    )

    assert {path.name: path.read_text() for path in laptop.iterdir()} == {
        f"{name}.age": name for name in names
    }
