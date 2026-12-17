import json
import stat

from typer.testing import CliRunner

from koine.cli import app

runner = CliRunner()


def test_cli_init_whoami_contact_stats(tmp_path):
    home, other = tmp_path / "n", tmp_path / "m"
    r = runner.invoke(app, ["--home", str(home), "init", "--name", "Will", "--tz", "UTC",
                            "--embedder", "hash"])  # fmt: skip
    assert r.exit_code == 0, r.output
    assert stat.S_IMODE((home / "node.key").stat().st_mode) == 0o600
    runner.invoke(app, ["--home", str(other), "init", "--name", "Ann", "--embedder", "hash"])
    did = runner.invoke(app, ["--home", str(other), "whoami"]).output.strip()
    assert did.startswith("did:key:z6Mk")
    wk = json.loads(runner.invoke(app, ["--home", str(home), "whoami", "--json"]).output)
    assert wk["emb_ids"] == [900]
    r = runner.invoke(app, ["--home", str(home), "contact", "add", did, "http://127.0.0.1:9",
                            "--trust", "--name", "Ann"])  # fmt: skip
    assert r.exit_code == 0 and "trusted" in r.output
    assert "Ann" in runner.invoke(app, ["--home", str(home), "contact", "list"]).output
    r = runner.invoke(app, ["--home", str(home), "send", "Ann", "hello"])
    assert r.exit_code == 2 and "failed" in r.output  # nobody listening; recorded as failed
    r = runner.invoke(app, ["--home", str(home), "stats", "--json"])
    assert json.loads(r.output)["packets"] == 1


def test_cli_requires_init(tmp_path):
    r = runner.invoke(app, ["--home", str(tmp_path / "none"), "inbox"])
    assert r.exit_code == 1


def test_cli_mail_setup_and_peers(tmp_path):
    home = tmp_path / "n"
    runner.invoke(app, ["--home", str(home), "init", "--name", "Will", "--embedder", "hash"])
    r = runner.invoke(app, ["--home", str(home), "mail", "setup", "--address", "w@gmail.com"],
                      input="app-pass\n")  # fmt: skip
    assert r.exit_code == 0, r.output
    cfg = home / "mail.json"
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    data = json.loads(cfg.read_text())
    assert data["smtp_host"] == "smtp.gmail.com" and data["password"] == "app-pass"
    assert "app-pass" not in r.output
    r = runner.invoke(app, ["--home", str(home), "mail", "setup", "--address", "x@y.z",
                            "--provider", "custom", "--no-store-password"])  # fmt: skip
    assert r.exit_code == 1 and "--smtp-host" in r.output
    assert runner.invoke(app, ["--home", str(home), "mail", "peers"]).exit_code == 0


def test_cli_send_email_without_mailbox(tmp_path):
    home = tmp_path / "n"
    runner.invoke(app, ["--home", str(home), "init", "--name", "Will", "--embedder", "hash"])
    r = runner.invoke(app, ["--home", str(home), "send", "bob@example.com", "hi"])
    assert r.exit_code == 2 and "koine mail setup" in r.output
