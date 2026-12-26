"""Offline checks. No live DB, Docker or user keys."""

import io
import json
import os
import tarfile
from uuid import uuid4

import pytest

pytest.importorskip("cryptography")
from cryptography.exceptions import InvalidTag  # noqa: E402

from scripts import verify_workbench_files as files  # noqa: E402
from scripts import workbench_backup as backup  # noqa: E402


def test_missing_corrupt_and_mixed_batches(tmp_path):
    master = os.urandom(32)
    batch = uuid4().hex
    cipher, signing = backup.keys(master, batch)
    manifest = {"format": 1, "batch": batch, "sha256": {}}
    for name in backup.FILES:
        payload = backup.seal(cipher, batch, name, b"private")
        (tmp_path / (name + ".enc")).write_bytes(payload)
        manifest["sha256"][name] = backup.digest(payload)
    backup.save_manifest(tmp_path, manifest, signing)
    with pytest.raises(RuntimeError, match="authentication"):
        backup.load_manifest(tmp_path, os.urandom(32))
    meta, cipher = backup.load_manifest(tmp_path, master)
    assert backup.read_part(tmp_path, meta, cipher, name) == b"private"
    with pytest.raises(InvalidTag):
        backup.unseal(cipher, uuid4().hex, name, payload)
    (tmp_path / (name + ".enc")).write_bytes(payload[:-1])
    with pytest.raises(RuntimeError, match="checksum"):
        backup.read_part(tmp_path, meta, cipher, name)
    (tmp_path / (name + ".enc")).unlink()
    with pytest.raises(RuntimeError, match="Missing"):
        backup.read_part(tmp_path, meta, cipher, name)
    (tmp_path / "manifest.json").write_bytes(backup.encode({**meta, "extra": 1}))
    with pytest.raises(RuntimeError, match="authentication"):
        backup.load_manifest(tmp_path, master)


@pytest.mark.parametrize(
    "name,kind",
    [
        ("../out", tarfile.REGTYPE),
        ("/out", tarfile.REGTYPE),
        ("link", tarfile.SYMTYPE),
        ("dev", tarfile.CHRTYPE),
        ("hardlink", tarfile.LNKTYPE),
    ],
)
def test_no_untrusted_archive_entries(name, kind):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        item = tarfile.TarInfo(name)
        item.type = kind
        tar.addfile(item)
    with pytest.raises(RuntimeError, match="Unsafe"):
        backup.archive_index(buf.getvalue())


@pytest.mark.parametrize("failure_at", [0, 1, 4])
def test_resume_only_previously_running_services(monkeypatch, failure_at):
    live = {"api", "worker", "db"}
    services = {n: {"Id": n, "State": {"Running": n in live}} for n in backup.SERVICES}
    commands = []

    def docker(action, *args):
        name = args[-1]
        commands.append((action, name))
        if action == "stop":
            live.remove(name)
        else:
            live.add(name)

    def info(name):
        return {
            "State": {"Running": name in live, "Status": "running" if name in live else "exited"}
        }

    checks = iter(range(5))
    monkeypatch.setattr(backup, "counts", lambda *args: {"jobs": int(next(checks) == failure_at)})
    monkeypatch.setattr(backup, "docker", docker)
    monkeypatch.setattr(backup, "inspect_one", info)
    with pytest.raises(RuntimeError, match="busy|dump"):
        with backup.maintenance(services):
            raise RuntimeError("dump failed")
    assert live == {"api", "worker", "db"}
    assert all(name in ("api", "worker") for _, name in commands)
    assert len(commands) == {0: 0, 1: 2, 4: 4}[failure_at]


def test_credential_aad_and_wrong_key(monkeypatch):
    import base64

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = os.urandom(32)
    nonce = os.urandom(12)
    box = nonce + AESGCM(key).encrypt(nonce, b"fixture-only", b"tenant:member:model:v1")
    item = {"box": base64.b64encode(box).decode(), "version": "v1"}
    monkeypatch.setattr(backup, "sql", lambda *_: json.dumps(["tenant", "member", {"model": item}]))
    assert backup.credentials("temp", key) == 1
    item["version"] = "changed"
    with pytest.raises(InvalidTag):
        backup.credentials("temp", key)


@pytest.mark.parametrize("mode", ["edit_file", "apply_patch", "writeback"])
def test_recovery_copies(tmp_path, mode):
    # Some Windows sandbox temp paths already exceed 180 characters.
    if os.name == "nt" and not str(tmp_path).startswith("\\\\?\\"):
        tmp_path = type(tmp_path)("\\\\?\\" + str(tmp_path))
    folder = tmp_path / str(uuid4())
    folder.mkdir()
    sha = backup.digest(b"old")
    if mode == "writeback":
        record = {"paths": ["new", "edit"], "before": {"new": None, "edit": sha}}
        filename = "1"
    else:
        record = {"tool": mode, "paths": {"new": [None, sha], "edit": [sha, sha]}}
        filename = folder.name + (".2.before" if mode == "apply_patch" else ".before")
    manifest = folder / "manifest.json"
    manifest.write_text(json.dumps(record))
    with pytest.raises(RuntimeError, match="missing"):
        files.recovery_manifest(manifest)
    (folder / filename).write_bytes(b"old")
    assert files.recovery_manifest(manifest) == 1
    (folder / filename).write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="hash"):
        files.recovery_manifest(manifest)


def test_output_requires_matching_receipt(tmp_path):
    tenant, run = str(uuid4()), str(uuid4())
    name = uuid4().hex + ".stdout.txt"
    folder = tmp_path / tenant / run
    if os.name == "nt" and not str(folder).startswith("\\\\?\\"):
        tmp_path = type(tmp_path)("\\\\?\\" + str(tmp_path))
        folder = tmp_path / tenant / run
    folder.mkdir(parents=True)
    output = folder / name
    output.write_bytes(b"saved")
    refs = {
        "history": [],
        "direct": [],
        "writes": [],
        "outputs": [[tenant, run, name, 5, backup.digest(b"saved")]],
    }
    assert files.verify(refs, tmp_path, tmp_path / "recovery")["outputs"] == 1
    output.write_bytes(b"other")
    with pytest.raises(RuntimeError, match="hash mismatch"):
        files.verify(refs, tmp_path, tmp_path / "recovery")


def test_deployment_key_excluded_and_mismatch_rejected(tmp_path, monkeypatch):
    import base64

    master = os.urandom(32)
    raw = base64.b64encode(master)
    monkeypatch.setattr(backup, "ROOT", tmp_path)
    monkeypatch.setattr(backup, "LOCAL", tmp_path)
    (tmp_path / "workbench.compose.env").write_bytes(
        b"SW_WORKBENCH_SETTINGS_KEY=" + raw + b"\r\nPORT=1"
    )
    (tmp_path / ".env").write_bytes(b"FAKE=1")
    (tmp_path / "workbench.members.json").write_bytes(b"[]")
    services = {
        n: {"Config": {"Env": ["SW_WEB_PREFERENCES_KEY=" + raw.decode()]}}
        for n in ("api", "worker")
    }
    key, encoded = backup.configuration(services)
    assert key == master
    config = base64.b64decode(json.loads(encoded)["workbench.compose.env"])
    assert raw not in config and b"PORT=1" in config
    services["worker"]["Config"]["Env"] = []
    with pytest.raises(RuntimeError, match="mismatch"):
        backup.configuration(services)
