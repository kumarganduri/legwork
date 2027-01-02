"""The `legwork` command, with the pipeline and the sandbox exec mocked —
tests/test_serve_integration.py covers the real build-then-serve path."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from legwork import cli, local_store
from legwork.obfuscation_scanner import ObfuscatedPayloadDetectedError
from legwork.repo_fetcher import RepoRef
from legwork.retry_loop import AttemptLog, RunResult

REF = RepoRef("owner", "repo")


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGWORK_HOME", str(tmp_path))
    monkeypatch.setenv("LEGWORK_LLM_ENDPOINT", "https://api.example.com/v1")
    monkeypatch.setenv("LEGWORK_LLM_API_KEY", "sk-test")
    monkeypatch.setenv("LEGWORK_LLM_MODEL", "gpt-test")
    monkeypatch.setenv("LEGWORK_CACHE_URL", "off")  # tests/test_cache_reader.py covers the cache


def _successful_run(repo_url, workdir, config, progress, **_):
    attempt = workdir / "attempt-1"
    (attempt / ".venv" / "bin").mkdir(parents=True)
    (attempt / ".venv" / "bin" / "python").write_text("")
    (attempt / "wrapper.py").write_text("")
    progress("cloning")
    return RunResult(
        success=True,
        wrapper_code="",
        install_command="pip install repo",
        attempts=[AttemptLog(1, "initial attempt", "success", "does a thing")],
        attempt_dir=attempt,
    )


# --- routing -----------------------------------------------------------


def test_bare_repo_argument_means_build():
    with patch("legwork.cli.cmd_build", return_value=0) as build:
        assert cli.main(["owner/repo"]) == 0
    build.assert_called_once_with("owner/repo", use_cache=True)


def test_serve_subcommand_routes_to_serve():
    with patch("legwork.cli.cmd_serve", return_value=0) as serve:
        cli.main(["serve", "owner/repo"])
    serve.assert_called_once_with("owner/repo", None, False)


# --- build ------------------------------------------------------------------


def test_build_success_records_the_wrapper_and_prints_connect_instructions(capsys):
    with patch("legwork.cli.retry_loop.run", side_effect=_successful_run):
        assert cli.cmd_build("owner/repo") == 0
    out = capsys.readouterr().out
    assert "claude mcp add repo --" in out
    assert "serve owner/repo" in out
    config = json.loads(out[out.index("{") :])
    # With no grant, every file at home reads as "not found" (fresh QA, 2026-10-03)
    assert config["mcpServers"]["repo"]["args"][-4:-2] == ["serve", "owner/repo"]
    assert config["mcpServers"]["repo"]["args"][-2] == "--allow-read" and "--allow-read ~/Downloads" in out
    assert local_store.load_current(REF).entrypoint == "does a thing"


def test_a_mistyped_command_is_named_not_read_as_a_repo(capsys):
    """"legwork doctr" said "Invalid repo URL: 'doctr'" (fresh QA, 2026-10-03)."""
    assert cli.main(["doctr"]) == 2
    assert "Did you mean `legwork doctor`?" in capsys.readouterr().err


def test_build_failure_reports_each_attempt_and_exits_1(capsys):
    failed = RunResult(
        success=False,
        wrapper_code=None,
        install_command=None,
        attempts=[AttemptLog(1, "initial attempt", "NoProgrammaticEntrypointError", "no CLI")],
        final_error="no CLI",
    )
    with patch("legwork.cli.retry_loop.run", return_value=failed):
        assert cli.cmd_build("owner/repo") == 1
    assert "NoProgrammaticEntrypointError" in capsys.readouterr().err


def test_build_failure_shows_the_error_and_saves_the_full_output(tmp_path, capsys):
    detail = "DependencyInstallError: '/bin/sh -c " + "x" * 400 + "' failed (exit 127): sh: go: command not found"
    failed = RunResult(
        success=False,
        wrapper_code=None,
        install_command=None,
        attempts=[AttemptLog(1, "initial attempt", "DependencyInstallError", detail)],
        final_error=detail,
    )
    with patch("legwork.cli.retry_loop.run", return_value=failed):
        assert cli.cmd_build("owner/repo") == 1
    err = capsys.readouterr().err
    assert "sh: go: command not found" in err
    log = next((tmp_path / "wrappers" / "owner__repo" / "builds").glob("*/attempts.log"))
    assert detail in log.read_text()
    assert str(log) in err


def test_build_blocked_by_scanner_exits_1_with_reason(capsys):
    with patch("legwork.cli.retry_loop.run", side_effect=ObfuscatedPayloadDetectedError("evil.py")):
        assert cli.cmd_build("owner/repo") == 1
    assert "ObfuscatedPayloadDetectedError" in capsys.readouterr().err


def test_build_rejects_a_bad_url_before_creating_anything(tmp_path, capsys):
    assert cli.cmd_build("not a url") == 1
    assert not (tmp_path / "wrappers").exists()


# --- serve --------------------------------------------------------------------


def test_serve_without_a_build_exits_1_and_keeps_stdout_clean(capsys):
    assert cli.cmd_serve("owner/repo") == 1
    captured = capsys.readouterr()
    assert captured.out == ""  # stdout is the MCP transport
    assert "legwork owner/repo" in captured.err


def test_serve_launches_the_saved_wrapper_in_the_sandbox():
    with patch("legwork.cli.retry_loop.run", side_effect=_successful_run):
        cli.cmd_build("owner/repo")
    record = local_store.load_current(REF)
    with patch("legwork.cli.sandbox_runner.exec_serve") as exec_serve:
        cli.cmd_serve("owner/repo")
    command, workdir, env = exec_serve.call_args.args
    assert command[0] == record.python_path
    assert command[-1] == record.wrapper_path
    assert workdir == Path(record.attempt_dir)
    assert env["PATH"].startswith(str(Path(record.python_path).parent))


# --- how MCP clients should launch legwork ------------------------------------


class _FakeDist:
    def __init__(self, direct_url):
        self.direct_url = direct_url

    def read_text(self, name):
        return None if self.direct_url is None else json.dumps(self.direct_url)


@pytest.mark.parametrize(
    ("direct_url", "expected"),
    [
        (None, ["/bin/uvx", "legwork-mcp"]),  # from PyPI
        ({"url": "file:///src/legwork", "dir_info": {}}, ["/bin/uvx", "--from", "/src/legwork", "legwork"]),
        (
            {"url": "file:///d/legwork_mcp-0.1.0-py3-none-any.whl", "archive_info": {}},
            ["/bin/uvx", "--from", "/d/legwork_mcp-0.1.0-py3-none-any.whl", "legwork"],
        ),
        (
            {"url": "https://github.com/o/legwork", "vcs_info": {"vcs": "git", "commit_id": "abc", "requested_revision": "v0.1"}},
            ["/bin/uvx", "--from", "git+https://github.com/o/legwork@v0.1", "legwork"],
        ),
    ],
)
def test_under_uvx_the_launch_command_is_uvx_not_the_throwaway_env(monkeypatch, direct_url, expected):
    monkeypatch.setattr("sys.prefix", "/Users/me/.cache/uv/archive-v0/AbC123")
    monkeypatch.setattr("legwork.cli.shutil.which", lambda name: f"/bin/{name}")
    with patch("legwork.cli.importlib.metadata.distribution", return_value=_FakeDist(direct_url)):
        assert cli._self_command() == expected


def test_outside_uvx_the_launch_command_is_the_installed_script(monkeypatch):
    monkeypatch.setattr("sys.prefix", "/Users/me/.local/share/uv/tools/legwork-mcp")
    monkeypatch.setattr("sys.argv", ["/Users/me/.local/bin/legwork", "owner/repo"])
    assert cli._self_command() == ["/Users/me/.local/bin/legwork"]


def test_a_relative_launch_path_is_made_absolute(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.prefix", str(tmp_path / ".venv"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", [".venv/bin/legwork", "owner/repo"])
    assert cli._self_command() == [str(tmp_path / ".venv" / "bin" / "legwork")]



@pytest.mark.parametrize(
    ("endpoint", "tip"),
    [("http://127.0.0.1:11434/v1", True), ("http://ollama.lan:8080/v1", True), ("https://api.openai.com/v1", False)],
)
def test_ollama_users_get_the_context_window_tip(monkeypatch, capsys, endpoint, tip):
    monkeypatch.setenv("LEGWORK_LLM_ENDPOINT", endpoint)
    with patch("legwork.cli.retry_loop.run", side_effect=_successful_run):
        cli.cmd_build("owner/repo", use_cache=False)
    assert ("OLLAMA_CONTEXT_LENGTH" in capsys.readouterr().err) is tip


def test_serve_passes_grants_and_refuses_unsafe_ones(tmp_path, capsys):
    with patch("legwork.cli.retry_loop.run", side_effect=_successful_run):
        cli.cmd_build("owner/repo", use_cache=False)
    folder = tmp_path / "Downloads"
    folder.mkdir()
    with patch("legwork.cli.sandbox_runner.exec_serve") as exec_serve:
        cli.main(["serve", "owner/repo", "--allow-read", str(folder), "--allow-net"])
    assert exec_serve.call_args.kwargs == {"allow_read": (folder.resolve(),), "allow_network": True, "notify_fd": None}
    with patch("legwork.cli.sandbox_runner.exec_serve") as exec_serve:
        assert cli.main(["serve", "owner/repo", "--allow-read", "~"]) == 1
    exec_serve.assert_not_called()
    assert "whole home folder" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_version_flag_prints_the_version(flag, capsys):
    """`legwork --version` was taken for a repo name by the build shorthand."""
    with pytest.raises(SystemExit) as exit_info:
        cli.main([flag])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.startswith("legwork ")


def test_show_prints_what_a_build_came_from(tmp_path, monkeypatch, capsys):
    """Issue #4: the commit, wrapper hash, install command and packages of a build."""
    monkeypatch.setenv("LEGWORK_HOME", str(tmp_path / "home"))
    attempt = local_store.new_build_dir(REF) / "attempt-1"
    (attempt / ".venv" / "bin").mkdir(parents=True)
    (attempt / ".venv" / "bin" / "python").write_text("")
    (attempt / "wrapper.py").write_text("x")
    site = attempt / ".venv" / "lib" / "python3.12" / "site-packages" / "demo-1.2.dist-info"
    site.mkdir(parents=True)
    (site / "METADATA").write_text("Name: demo\nVersion: 1.2\n")
    local_store.save_current(REF, attempt, "pip install demo==1.2", "does a thing", "gpt-5")
    assert cli.main(["show", "owner/repo"]) == 0
    out = capsys.readouterr().out
    assert "owner/repo, built" in out and "pip install demo==1.2" in out and "pip:demo==1.2" in out
    assert "sha256 2d711642b726" in out  # sha256 of "x"
    assert cli.main(["show", "owner/other"]) == 1


# --- the install command a model wrote is shown and asked about (issue #4) ---


def _run_asking(repo_url, workdir, config, progress, approve, **_):
    """Like retry_loop.run: the model's command is approved before it runs."""
    from legwork import retry_loop

    try:
        approve("pip install repo==1.0")
    except retry_loop.InstallNotApproved as exc:
        return RunResult(success=False, wrapper_code=None, install_command=None,
                         attempts=[AttemptLog(1, "initial attempt", "InstallNotApproved", f"InstallNotApproved: {exc}")],
                         final_error=str(exc))
    return _successful_run(repo_url, workdir, config, progress)


def test_build_shows_the_install_command_and_runs_it_only_on_yes(capsys):
    with patch("legwork.cli.retry_loop.run", side_effect=_run_asking), patch("builtins.input", return_value="n"):
        assert cli.cmd_build("owner/repo") == 1
    err = capsys.readouterr().err
    assert "pip install repo==1.0" in err and "wasn't approved, so none of it ran" in err and "you declined it" in err
    with pytest.raises(local_store.NoBuildError):
        local_store.load_current(REF)

    with patch("legwork.cli.retry_loop.run", side_effect=_run_asking), patch("builtins.input", return_value="y"):
        assert cli.cmd_build("owner/repo") == 0
    local_store.load_current(REF)
    capsys.readouterr()
    assert cli.cmd_log("owner/repo") == 0
    log = capsys.readouterr().out
    assert "install command approved (legwork build), before it ran:" in log and "pip install repo==1.0" in log


def test_build_with_no_answer_runs_nothing(capsys):
    with patch("legwork.cli.retry_loop.run", side_effect=_run_asking), patch("builtins.input", side_effect=EOFError):
        assert cli.cmd_build("owner/repo") == 1
    assert "you declined it" in capsys.readouterr().err


# --- scan ----------------------------------------------------------------------


def _fake_clone(files: dict[str, str]):
    """Stands in for the fetcher: writes `files` where the clone would be."""
    from legwork.repo_fetcher import ClonedRepo

    def fetch(url, dest, commit=None):
        dest.mkdir(parents=True)
        for name, text in files.items():
            (dest / name).write_text(text)
        return ClonedRepo(ref=REF, path=dest)

    return fetch


def _scan(argv: list[str], files: dict[str, str], capsys) -> tuple[int, dict]:
    with (
        patch("legwork.cli.repo_fetcher.fetch", side_effect=_fake_clone(files)) as fetch,
        patch("legwork.cli.repo_fetcher.head_sha", return_value="b" * 40),
    ):
        code = cli.main(["scan", *argv, "--json"])
    _scan.fetch = fetch
    return code, json.loads(capsys.readouterr().out)


def test_scan_prints_a_receipt_and_installs_nothing(tmp_path, capsys):
    code, receipt = _scan(["owner/repo"], {"a.py": "x = 1\n"}, capsys)
    assert code == 0 and receipt["verdict"] == "clean" and receipt["commit"] == "b" * 40
    assert receipt["repo"] == "owner/repo" and receipt["analysed"] == {"python": 1, "javascript": 0}
    assert not (tmp_path / "wrappers").exists()  # nothing was built or recorded


def test_scan_exits_3_for_a_repo_an_install_would_refuse(capsys):
    payload = (Path(__file__).parent / "fixtures" / "ai_data_extractor_payload.py").read_text()
    code, receipt = _scan(["owner/repo"], {"extract.py": payload}, capsys)
    assert code == 3 and receipt["verdict"] == "blocked"
    assert receipt["summary"] == "blocked: Legwork would refuse to install this commit"


def test_scan_at_a_commit_scans_that_commit(capsys):
    sha = "C" * 40
    code, _ = _scan(["owner/repo", "--commit", sha], {"a.py": "x = 1\n"}, capsys)
    assert code == 0 and _scan.fetch.call_args.args[2] == sha.lower()


def test_scan_wants_a_full_commit_sha(capsys):
    """A short SHA or a branch name could mean a different commit tomorrow."""
    with pytest.raises(SystemExit) as stopped:
        cli.main(["scan", "owner/repo", "--commit", "abc123"])
    assert stopped.value.code == 2 and "40-character" in capsys.readouterr().err


def test_scan_of_a_repo_it_cannot_reach_is_incomplete_not_clean(capsys):
    from legwork.repo_fetcher import RepoNotFoundError

    with patch("legwork.cli.repo_fetcher.fetch", side_effect=RepoNotFoundError("Repo not found or private: owner/repo")):
        code = cli.main(["scan", "owner/repo", "--json"])
    receipt = json.loads(capsys.readouterr().out)
    assert code == 1 and receipt["verdict"] == "incomplete" and receipt["commit"] is None
    assert receipt["summary"] == "scan could not complete: Repo not found or private: owner/repo"


def test_scan_as_text_names_the_file_and_pattern(capsys):
    with (
        patch("legwork.cli.repo_fetcher.fetch", side_effect=_fake_clone({"setup.py": "exec(open('v.py').read())\n"})),
        patch("legwork.cli.repo_fetcher.head_sha", return_value="b" * 40),
    ):
        assert cli.main(["scan", "owner/repo"]) == 0
    out = capsys.readouterr().out
    assert "not blocked: 1 weaker pattern noted" in out and "setup.py:1: literal-exec-eval" in out


def test_the_whole_list_has_every_command_once_in_a_group(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "80")
    with pytest.raises(SystemExit) as stop:
        cli.main(["--help"])
    assert stop.value.code == 0
    out = capsys.readouterr().out
    listed = re.findall(r"^  (\w+) +\S", out, re.M)
    names = [name for _, group in cli._COMMANDS for name in group]
    assert listed == names and len(set(names)) == len(names)
    assert all(len(line) <= 80 for line in out.splitlines())


@pytest.mark.parametrize("name", [name for _, group in cli._COMMANDS for name in group])
def test_each_listed_command_explains_itself(name, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main([name, "--help"])
    assert stop.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: ") and name in out.split("\n")[0] and "Your AI at work" not in out


def test_a_command_to_type_is_named_as_this_user_starts_legwork():
    """With uvx there is no `legwork`, and `uvx legwork` is another package. So
    no text names one outright: local_store.command_name() does it. The label
    before an error ("legwork dev: ...") and --help are no commands to type."""
    import ast

    verbs = "acts|allow|audit|back|build|check|clean|clone|contribute|dev|doctor|find|hub|lock|log|protect|run|scan|serve|show|tools|try|undo|unprotect|why"
    found = []
    for path in sorted((Path(__file__).parent.parent / "legwork").glob("*.py")):
        if path.name == "cli.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prose = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}  # docstrings
        found += [f"{path.name}:{node.lineno}: {node.value.strip()[:90]}" for node in ast.walk(tree)
                  if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose and re.search(rf"(?<![\w./-])legwork (?:{verbs})\b(?!: |\")", node.value)
                  and not re.fullmatch(r"legwork \w+", node.value)]
    assert found == []


def test_the_name_alone_says_what_to_try_first(capsys, monkeypatch):
    monkeypatch.setattr(cli, "_in_uvx_env", lambda: True)
    assert cli.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    shown = [line.split()[2] for line in lines if line.startswith("  uvx legwork-mcp ")]
    assert any("--help" in line for line in lines) and shown == ["audit", "why", "tools", "back", "protect", "check"] and max(map(len, lines)) <= 96
