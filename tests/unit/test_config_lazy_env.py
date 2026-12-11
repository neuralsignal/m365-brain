"""A command needs only the env vars of the config sections it reads."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from m365_brain.cli import main
from m365_brain.commands._context import EXIT_CONFIG, EXIT_OK
from m365_brain.config import ConfigError, load_config

MSAL_VARS = ("MSAL_CLIENT_ID", "MSAL_TENANT_ID", "MSAL_FILEWRITER_CLIENT_ID")


@pytest.fixture()
def config_file(runtime_config, tmp_path, monkeypatch) -> Path:
    """`runtime_config` with every auth id a `${MSAL_*}` ref, as Brain writes it, and none set."""
    for name in MSAL_VARS:
        monkeypatch.delenv(name, raising=False)
    payload = runtime_config.model_dump(mode="json")
    payload["auth"].update(client_id="${MSAL_CLIENT_ID}", tenant_id="${MSAL_TENANT_ID}")
    payload["auth"]["profiles"] = {
        "files": {
            "client_id": "${MSAL_FILEWRITER_CLIENT_ID}",
            "tenant_id": "${MSAL_TENANT_ID}",
            "scopes": ["Files.ReadWrite.All"],
            "token_cache_path": str(tmp_path / "files.json"),
            "client_secret": None,
        }
    }
    (tmp_path / "vault").mkdir(exist_ok=True)
    path = tmp_path / "m365-brain.yaml"
    path.write_text(yaml.safe_dump(payload, sort_keys=True), encoding="utf-8")
    return path


def test_load_succeeds_and_auth_fails_on_read(config_file):
    config = load_config(str(config_file))
    assert config.index is not None
    with pytest.raises(ConfigError, match="section 'auth'.*MSAL_CLIENT_ID"):
        _ = config.auth


def test_auth_resolves_once_the_vars_are_set(config_file, monkeypatch):
    for name in MSAL_VARS:
        monkeypatch.setenv(name, f"value-of-{name}")
    config = load_config(str(config_file))
    assert config.auth.profiles["files"].client_id == "value-of-MSAL_FILEWRITER_CLIENT_ID"


def test_index_search_runs_without_msal_vars(config_file):
    runner = CliRunner()
    sync = runner.invoke(main, ["--config", str(config_file), "index", "sync"])
    assert sync.exit_code == EXIT_OK, sync.output
    search = runner.invoke(main, ["--config", str(config_file), "index", "search", "anything"])
    assert search.exit_code == EXIT_OK, search.output


@pytest.mark.parametrize("args", [["auth", "status"], ["config", "validate"], ["config", "show"]])
def test_auth_reading_command_fails_naming_the_var(config_file, args):
    result = CliRunner().invoke(main, ["--config", str(config_file), *args])
    assert result.exit_code == EXIT_CONFIG
    assert "section 'auth'" in result.output
    assert "MSAL_CLIENT_ID" in result.output


def test_run_once_exits_three_naming_the_var(config_file):
    result = CliRunner().invoke(main, ["--config", str(config_file), "run", "--once", "--only", "calendar"])
    assert result.exit_code == EXIT_CONFIG
    assert "MSAL_CLIENT_ID" in result.output


def test_a_cycle_raises_rather_than_recording_a_unit_failure(config_file):
    """The CLI reads `auth` up front; this is the backstop for a section first read inside `run_one`."""
    from m365_brain.commands._context import build_runtime
    from m365_brain.cycle import Selection, run_once

    runtime = build_runtime(load_config(str(config_file)))
    with pytest.raises(ConfigError, match="MSAL_CLIENT_ID"):
        run_once(runtime, Selection(names=["calendar"], resync=False, ignore_schedule=True))


# One plain-string field per section a job reads. `graph` holds only numbers, and
# an unset `${VAR}` in a number fails validation at load, so it needs no case here.
STRING_FIELDS = {
    "auth": ("auth", "tenant_id"),
    "storage": ("storage", "local", "base_path"),
    "extractors": ("extractors", "email", "mailboxes", 0, "address"),
    "converters": ("converters", "backends", "pdf"),
    "index": ("index", "sqlite", "path"),
    "vault": ("vault", "root"),
}


@pytest.mark.parametrize("section", sorted(STRING_FIELDS))
def test_worker_refuses_to_start(config_file, monkeypatch, section):
    """Every section a job reads, not only `auth`."""
    from m365_brain.worker import _require_worker_config

    for name in MSAL_VARS:
        monkeypatch.setenv(name, f"value-of-{name}")
    monkeypatch.delenv("UNSET_SECTION_VAR", raising=False)
    payload = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    *parents, leaf = STRING_FIELDS[section]
    node = payload
    for key in parents:
        node = node[key]
    node[leaf] = "${UNSET_SECTION_VAR}"
    config_file.write_text(yaml.safe_dump(payload), encoding="utf-8")
    with pytest.raises(ConfigError, match=f"section '{section}'.*UNSET_SECTION_VAR"):
        _require_worker_config(load_config(str(config_file)))


def test_run_once_stops_before_any_unit_runs(config_file, monkeypatch):
    """The startup read in `run` on its own, not the cycle backstop."""
    calls: list[object] = []
    monkeypatch.setattr("m365_brain.cli.build_runtime", lambda *a: calls.append(a))
    monkeypatch.setattr("m365_brain.cli.run_once", lambda *a: calls.append(a))
    result = CliRunner().invoke(main, ["--config", str(config_file), "run", "--once", "--only", "calendar"])
    assert result.exit_code == EXIT_CONFIG
    assert "MSAL_CLIENT_ID" in result.output
    assert calls == []
