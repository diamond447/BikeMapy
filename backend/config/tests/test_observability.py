import json
import logging
import os
import signal
import subprocess
import sys
from pathlib import Path

from config.observability import JsonFormatter


def test_json_logs_redact_secrets_and_ip_addresses() -> None:
    record = logging.LogRecord(
        "test",
        logging.ERROR,
        __file__,
        1,
        "request from %s token=%s",
        ("192.0.2.4", "secret"),
        None,
    )
    payload = json.loads(JsonFormatter().format(record))
    assert payload["message"] == "request from [REDACTED_IP] token=[REDACTED]"
    assert payload["level"] == "ERROR"


def test_json_logs_redact_compressed_ipv6_and_bearer_token() -> None:
    record = logging.LogRecord(
        "test",
        logging.WARNING,
        __file__,
        1,
        "peer=%s Authorization: Bearer %s",
        ("2001:db8::1", "super-secret-token"),
        None,
    )
    payload = json.loads(JsonFormatter().format(record))
    assert "2001:db8::1" not in payload["message"]
    assert "super-secret-token" not in payload["message"]
    assert "[REDACTED_IP]" in payload["message"]
    assert "Authorization: [REDACTED]" in payload["message"]


def test_json_logs_name_the_line_of_an_exception_but_not_its_message() -> None:
    try:
        raise ValueError("reporter@example.test")
    except ValueError:
        record = logging.LogRecord("test", logging.ERROR, __file__, 1, "failed", (), sys.exc_info())
    line = JsonFormatter().format(record)
    payload = json.loads(line)
    assert payload["exception"] == "ValueError"
    assert payload["trace"][-1].startswith(__file__)
    assert payload["trace"][-1].endswith(
        "test_json_logs_name_the_line_of_an_exception_but_not_its_message"
    )
    assert "reporter@example.test" not in line


def test_nginx_diagnostic_adapter_redacts_native_error_details(tmp_path: Path) -> None:
    fake_nginx = tmp_path / "nginx"
    fake_nginx.write_text(
        "#!/bin/sh\n"
        "echo '2026/01/01 client: 172.20.0.1/2001:db8::1, request: "
        '"GET /api/test?token=raw-secret '
        'HTTP/1.1", upstream: "http://backend:8000/api/test?token=upstream-secret"\' >&2\n'
        "exit 1\n"
    )
    fake_nginx.chmod(0o755)
    adapter = Path(__file__).parents[3] / "deploy" / "nginx-json-entrypoint.sh"
    environment = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    result = subprocess.run([str(adapter)], capture_output=True, text=True, env=environment)
    assert result.returncode == 1
    assert "172.20.0.1" not in result.stdout
    assert "2001:db8::1" not in result.stdout
    assert "raw-secret" not in result.stdout
    assert "upstream-secret" not in result.stdout
    assert "?token" not in result.stdout


def test_nginx_adapter_passes_on_the_stop_signal_of_the_image(tmp_path: Path) -> None:
    # SIGQUIT is the STOPSIGNAL of the nginx image; nginx then finishes its requests.
    fake_nginx = tmp_path / "nginx"
    fake_nginx.write_text(
        f"#!{sys.executable}\n"
        "import signal, sys\n"
        "signal.signal(signal.SIGQUIT, lambda *_: sys.exit('finished'))\n"
        "print('ready', flush=True)\n"
        "signal.pause()\n"
    )
    fake_nginx.chmod(0o755)
    adapter = Path(__file__).parents[3] / "deploy" / "nginx-json-entrypoint.sh"
    environment = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    with subprocess.Popen(
        [str(adapter)], stdout=subprocess.PIPE, text=True, env=environment
    ) as run:
        try:
            assert run.stdout is not None
            assert run.stdout.readline() == "ready\n"
            run.send_signal(signal.SIGQUIT)
            assert run.wait(timeout=5) == 1
            assert "finished" in run.stdout.read()
        finally:
            run.kill()
