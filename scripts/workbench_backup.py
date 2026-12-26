"""Local G5 backup and offline restore check. No imports from the Agent runtime."""

import argparse
import base64
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import subprocess
import sys
import tarfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".stellarweaver"
CONFIG = ("workbench.compose.env", ".env", "workbench.members.json")
FILES = ("database.dump", "workbench-state.tar.gz", "writeback-recovery.tar.gz", "deployment.json")
LIMIT = 512 * 1024**2
TABLES = """approvals audit browser_sessions checkpoints events local_projects memberships
messages model_usage operations run_inputs run_jobs runs sessions tenants workspace_grants workspaces""".split()
ALL = [*TABLES, "local_accounts"]
ADMIN = "stellarweaver_admin"
# Dedicated local Compose deployment. Permissions are derived from actual container mounts.
SERVICES = ("db", "api", "worker", "writer", "executor")
BUSY = {
    "active": "runs WHERE status='active'",
    "jobs": "run_jobs WHERE state IN ('queued','running')",
    "approvals": "approvals WHERE state='pending' AND expires_at>now()",
    "writes": "runs WHERE writeback->>'status' IN ('queued','applying')",
    "direct": "operations WHERE direct_request->>'status' IN ('pending','claimed','applying')",
    # "requested" is historical evidence of a steer already sent to the model.
    "inputs": "run_inputs WHERE state='pending'",
}
NO_NET = ["--pull=never", "--network=none", "--security-opt=no-new-privileges"]


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def command(argv, data=None, timeout=180):
    # Keep Docker diagnostics, environment and PostgreSQL rows out of logs.
    proc = subprocess.run(argv, input=data, capture_output=True, timeout=timeout, cwd=ROOT)
    if proc.returncode:
        raise RuntimeError(f"{argv[0]} {argv[1]} failed (exit {proc.returncode})")
    return proc.stdout


def docker(*args, **kwargs):
    return command(["docker", *args], **kwargs)


def inspect_one(cid):
    info = json.loads(docker("inspect", "--type=container", cid))[0]
    require(re.fullmatch("[0-9a-f]{64}", info["Id"]), "Invalid container ID")
    return info


def sql(cid, query, user=ADMIN):
    return (
        docker(
            "exec",
            "-i",
            cid,
            "psql",
            "-XqAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            user,
            "-d",
            "stellarweaver",
            data=query.encode(),
        )
        .decode()
        .strip()
    )


def counts(cid, mapping):
    pairs = ",".join(f"'{k}',(SELECT count(*) FROM sw.{v})" for k, v in mapping.items())
    return json.loads(sql(cid, f"SELECT json_build_object({pairs})"))


def idle(cid):
    active = counts(cid, BUSY)
    require(not any(active.values()), f"Workbench busy, no backup: {active}")


def inventory(cid):
    revision = sql(cid, "SELECT version_num FROM public.alembic_version")
    require(revision == "g19_direct", "Unsupported migration, review the restore checks")
    tables = sql(cid, "SELECT tablename FROM pg_tables WHERE schemaname='sw'").splitlines()
    require(sorted(tables) == sorted(ALL), "Unexpected business tables")
    return {"migration": revision, "tables": counts(cid, {t: t for t in ALL})}


def deployment():
    dc = [
        "compose",
        "--env-file",
        ".env",
        "--env-file",
        ".stellarweaver/workbench.compose.env",
        "-p",
        "stellarweaver",
    ]
    for name in ("compose", "compose.workbench", "compose.g5", "compose.g5-local"):
        dc.extend(["-f", f"deploy/{name}.yaml"])
    cfg = json.loads(docker(*dc, "config", "--format", "json"))
    services = {}
    for name in SERVICES:
        ids = (
            docker(
                "ps",
                "-aq",
                "--no-trunc",
                "--filter",
                "label=com.docker.compose.project=stellarweaver",
                "--filter",
                f"label=com.docker.compose.service={name}",
            )
            .decode()
            .split()
        )
        require(len(ids) == 1, f"Expected one Compose {name}")
        info = inspect_one(ids[0])
        state = info["State"]
        require(
            state["Status"] in {"exited", "running"} and (state["Running"] or name != "db"),
            f"Unexpected state: {name}",
        )
        if state["Running"]:
            require(
                state.get("Health", {}).get("Status", "healthy") == "healthy", f"Unhealthy {name}"
            )
        services[name] = info
    volumes = {}
    for service, dest, logical in [
        ("db", "/var/lib/postgresql/data", "postgres_data"),
        ("worker", "/state", "workbench_state"),
        ("writer", "/recovery", "writeback_recovery"),
    ]:
        volume = cfg["volumes"][logical]["name"]
        require(
            any(
                m["Type"] == "volume" and m.get("Name") == volume and m["Destination"] == dest
                for m in services[service]["Mounts"]
            ),
            f"Unexpected {logical} mount",
        )
        volumes[logical] = volume
        consumers = (
            docker("ps", "-q", "--no-trunc", "--filter", f"volume={volume}").decode().split()
        )
        require(
            set(consumers) <= {s["Id"] for s in services.values()}, "Extra live volume consumer"
        )
    require(len(set(volumes.values())) == 3, "Volumes must be distinct")
    return services, volumes


def configuration(services):
    cfg = {name: ((ROOT if name == ".env" else LOCAL) / name).read_bytes() for name in CONFIG}
    pattern = rb"(?m)^SW_WORKBENCH_SETTINGS_KEY=([A-Za-z0-9+/]{43}=)\r?$"
    matches = re.findall(pattern, cfg[CONFIG[0]])
    require(len(matches) == 1, "Expected one local SW_WORKBENCH_SETTINGS_KEY assignment")
    raw = matches[0]
    for name in ("api", "worker"):
        env = dict(entry.split("=", 1) for entry in services[name]["Config"]["Env"] if "=" in entry)
        require(
            env.get("SW_WEB_PREFERENCES_KEY", "").encode() == raw, "Deployed settings key mismatch"
        )
    cfg[CONFIG[0]] = re.sub(
        pattern, b"# supply SW_WORKBENCH_SETTINGS_KEY separately", cfg[CONFIG[0]]
    )
    require(
        all(raw not in content for content in cfg.values()),
        "Duplicate settings key in configuration",
    )
    return base64.b64decode(raw, validate=True), encode(
        {k: base64.b64encode(v).decode() for k, v in cfg.items()}
    )


def escrow_path(batch):
    return Path(os.environ["LOCALAPPDATA"]) / "StellarWeaver" / "backup-keys" / (batch + ".dpapi")


def dpapi(key, protect):
    # CurrentUser protection. Never pass key bytes on the command line.
    op = "Protect" if protect else "Unprotect"
    script = (
        "$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Security;"
        "$inputBytes=[Convert]::FromBase64String([Console]::ReadLine());"
        f"$result=[Security.Cryptography.ProtectedData]::{op}($inputBytes,$null,'CurrentUser');"
        "[Console]::Write([Convert]::ToBase64String($result))"
    )
    result = command(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        base64.b64encode(key) + b"\n",
    )
    return base64.b64decode(result, validate=True)


def store_key(root, batch, key):
    path = escrow_path(batch)
    require(
        not path.resolve().is_relative_to(root.resolve()), "Key must be outside backup directory"
    )
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("xb") as out:
        out.write(dpapi(key, True))
    require(dpapi(path.read_bytes(), False) == key, "CurrentUser key protection failed")
    return path


def keys(master, batch):
    require(len(master) == 32 and re.fullmatch("[a-f0-9]{32}", batch), "Invalid key or batch")
    k = HKDF(
        algorithm=hashes.SHA256(),
        length=64,
        salt=bytes.fromhex(batch),
        info=b"stellarweaver/g19/backup/v1",
    ).derive(master)
    return AESGCM(k[:32]), k[32:]


def seal(cipher, batch, name, content):
    nonce = os.urandom(12)
    return nonce + cipher.encrypt(nonce, content, (batch + "/" + name).encode())


def unseal(cipher, batch, name, data):
    return cipher.decrypt(data[:12], data[12:], (batch + "/" + name).encode())


def checksums(manifest):
    return "".join(
        f"{sha}  {name}.enc\n" for name, sha in sorted(manifest["sha256"].items())
    ).encode()


def save_manifest(folder, manifest, signing):
    payload = encode(manifest)
    (folder / "manifest.json").write_bytes(payload)
    (folder / "manifest.hmac").write_text(
        hmac.digest(signing, payload, "sha256").hex(), encoding="ascii"
    )
    (folder / "SHA256SUMS").write_bytes(checksums(manifest))


def load_manifest(folder, master):
    raw = (folder / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    cipher, signing = keys(master, manifest["batch"])
    require(
        hmac.compare_digest(
            (folder / "manifest.hmac").read_text(encoding="ascii"),
            hmac.digest(signing, raw, "sha256").hex(),
        ),
        "Manifest authentication failed",
    )
    require(
        manifest["format"] == 1 and set(manifest["sha256"]) == set(FILES), "Invalid backup format"
    )
    require((folder / "SHA256SUMS").read_bytes() == checksums(manifest), "Invalid checksum list")
    return manifest, cipher


def read_part(folder, manifest, cipher, name):
    path = folder / (name + ".enc")
    require(path.is_file() and path.stat().st_size <= LIMIT + 28, "Missing or oversized " + name)
    data = path.read_bytes()
    require(digest(data) == manifest["sha256"][name], "Backup checksum mismatch: " + name)
    return unseal(cipher, manifest["batch"], name, data)


def archive_index(data):
    # No host extraction. Reject links, devices, traversal and duplicate names.
    index = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for item in archive:
            path = PurePosixPath(item.name)
            require(
                not path.is_absolute()
                and ".." not in path.parts
                and (item.isfile() or item.isdir())
                and str(path) not in index,
                "Unsafe volume entry",
            )
            total += item.size
            require(total <= 4 * 1024**3 and len(index) < 200000, "Volume exceeds restore limits")
            sha = (
                hashlib.file_digest(archive.extractfile(item), "sha256").hexdigest()
                if item.isfile()
                else None
            )
            index[str(path)] = [item.mode & 0o777, sha]
    require(index.get(".", [0, 1])[1] is None, "Missing root directory")
    return index


def healthy(cid):
    state = inspect_one(cid)["State"]
    return (
        state["Status"] == "running"
        and state.get("Health", {}).get("Status", "healthy") == "healthy"
    )


@contextmanager
def maintenance(services):
    db = services["db"]["Id"]
    stopped = []
    idle(db)
    try:
        for name in ("api", "worker", "writer"):
            service = services[name]
            if service["State"]["Running"]:
                print("Stopping", name, flush=True)
                stopped.append(name)
                docker("stop", "-t", "60", service["Id"])
            idle(db)
        require(
            all(
                inspect_one(services[n]["Id"])["State"]["Status"] == "exited"
                for n in ("api", "worker", "writer")
            ),
            "Services still running",
        )
        yield
    finally:
        # Attempt every restart even when one fails.
        failed = []
        for name in reversed(stopped):
            cid = services[name]["Id"]
            try:
                if not inspect_one(cid)["State"]["Running"]:
                    docker("start", cid)
            except Exception:
                failed.append(name)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            pending = [n for n in stopped if not healthy(services[n]["Id"])]
            if not pending:
                print("Original services resumed:", ", ".join(stopped), flush=True)
                break
            time.sleep(1)
        else:
            raise RuntimeError(f"Check services immediately: {pending}, start errors: {failed}")


def capture(name, db, image, volumes):
    if name == FILES[0]:
        args = [
            "exec",
            db,
            "pg_dump",
            "-U",
            ADMIN,
            "-Fc",
            "--lock-wait-timeout=10s",
            "-d",
            "stellarweaver",
        ]
    else:
        volume = volumes["workbench_state" if name == FILES[1] else "writeback_recovery"]
        args = [
            "run",
            "--rm",
            *NO_NET,
            "--read-only",
            "--cap-drop=ALL",
            "--mount",
            f"type=volume,src={volume},dst=/data,readonly,volume-nocopy",
            "--entrypoint",
            "tar",
            image,
            "--hard-dereference",
            "-czf",
            "-",
            "-C",
            "/data",
            ".",
        ]
    raw = docker(*args, timeout=360)
    require(0 < len(raw) <= LIMIT, "Backup component exceeds 512 MiB or empty")
    if name == FILES[0]:
        require(raw.startswith(b"PGDMP"), "Invalid database dump")
    else:
        archive_index(raw)
    return raw


@contextmanager
def backup_lock():
    import msvcrt

    # A process crash releases the byte-range lock; never delete another process's lock.
    with (LOCAL / ".backup.lock").open("a+b") as stream:
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        yield


def backup(destination, check_only):
    services, volumes = deployment()
    ids = {n: info["Image"] for n, info in services.items()}
    db = services["db"]["Id"]
    master, config = configuration(services)
    idle(db)
    print("Idle; preflight:", inventory(db), volumes, flush=True)
    if check_only:
        return
    batch = uuid4().hex
    now = datetime.now(UTC)
    folder = destination / (now.strftime("%Y%m%dT%H%M%SZ") + "-" + batch)
    folder.mkdir(parents=True, exist_ok=False)
    key_path = store_key(destination, batch, master)
    cipher, signing = keys(master, batch)
    manifest = {
        "format": 1,
        "batch": batch,
        "created_utc": now.isoformat(),
        "volumes": volumes,
        "images": ids,
        "git": command(["git", "rev-parse", "HEAD"]).decode().strip(),
        "sha256": {},
    }
    print("Backup directory:", folder, flush=True)

    def write(name, data):
        encrypted = seal(cipher, batch, name, data)
        with (folder / (name + ".enc")).open("xb") as stream:
            stream.write(encrypted)
            stream.flush()
            os.fsync(stream.fileno())
        manifest["sha256"][name] = digest(encrypted)

    write(FILES[-1], config)
    with maintenance(services):
        manifest["database"] = inventory(db)
        for name in FILES[:3]:
            print("Capturing", name, flush=True)
            write(name, capture(name, db, ids["worker"], volumes))
        idle(db)
        require(inventory(db) == manifest["database"], "DB changed during backup")
        require(
            configuration(services) == (master, config), "Deployment config changed during backup"
        )
    for name in FILES:
        read_part(folder, manifest, cipher, name)
    save_manifest(folder, manifest, signing)
    (folder / "backup-report.md").write_text(
        f"# Workbench backup\n\nBatch {batch} at {now.isoformat()}\n\n"
        f"Migration {manifest['database']['migration']}. Four encrypted parts verified on disk. "
        "Run verify_workbench_backup.ps1 separately before relying on this copy.\n",
        encoding="utf-8",
    )
    print("Protected recovery key:", key_path)
    print("Backup complete:", folder)


@contextmanager
def temporary(image, kind):
    # Docker allocates anonymous volumes. Never accept a restore target path, DSN or volume name.
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", image), "Expected a local image ID")
    label = "stellarweaver.restore=" + uuid4().hex
    options = ["run", "-d", "--rm", *NO_NET, "--label", label]
    if kind == "db":
        options += [
            "-e",
            "POSTGRES_USER=" + ADMIN,
            "-e",
            "POSTGRES_DB=stellarweaver",
            "-e",
            "POSTGRES_PASSWORD=" + secrets.token_hex(24),
            "-v",
            "/var/lib/postgresql/data",
            image,
            "-c",
            "listen_addresses=",
        ]
    else:
        options += [
            "--read-only",
            "--cap-drop=ALL",
            "-v",
            "/state",
            "-v",
            "/recovery",
            "--entrypoint",
            "python",
            image,
            "-c",
            "import time;time.sleep(1200)",
        ]
    cid = docker(*options).decode().strip()
    require(re.fullmatch("[0-9a-f]{64}", cid), "Invalid temporary container ID")
    try:
        info = inspect_one(cid)
        require(
            info["HostConfig"]["NetworkMode"] == "none"
            and all(m["Type"] == "volume" for m in info["Mounts"]),
            "Unexpected restore mounts",
        )
        if kind == "db":
            deadline = time.monotonic() + 60
            while True:
                # The entrypoint uses a short-lived bootstrap server before exec postgres.
                try:
                    if (
                        docker("exec", cid, "cat", "/proc/1/comm").strip() == b"postgres"
                        and sql(cid, "SELECT 1") == "1"
                    ):
                        break
                except RuntimeError:
                    pass
                require(time.monotonic() < deadline, "Restore DB did not start")
                time.sleep(1)
        yield cid
    finally:
        docker("rm", "-f", "-v", cid)


def rls(db):
    secured = sql(
        db,
        """SELECT DISTINCT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_policy p ON p.polrelid=c.oid AND p.polname='tenant_scope'
        WHERE n.nspname='sw' AND c.relrowsecurity AND c.relforcerowsecurity""",
    ).splitlines()
    require(sorted(secured) == sorted(TABLES), "RLS policy mismatch")
    role = "stellarweaver_app"
    require(
        sql(
            db,
            "SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname=current_user",
            role,
        )
        == "t",
        "Unexpected app privileges",
    )
    queries = " UNION ALL ".join(f"SELECT count(*) n FROM sw.{t}" for t in TABLES)
    require(
        sql(db, f"SET sw.tenant_id='{uuid4()}'; SELECT sum(n) FROM ({queries}) s", role) == "0",
        "Cross-tenant rows visible",
    )
    return len(secured)


def credentials(db, master):
    cipher = AESGCM(master)
    rows = sql(db, "SELECT json_build_array(tenant_id,id,web_secrets) FROM sw.memberships")
    checked = 0
    for line in rows.splitlines():
        tenant, member, items = json.loads(line)
        for service, item in items.items():
            box = base64.b64decode(item["box"], validate=True)
            aad = f"{tenant}:{member}:{service}:{item['version']}".encode()
            require(cipher.decrypt(box[:12], box[12:], aad), "Empty saved credential")
            checked += 1
    return checked


def references(db):
    # No user prompts, tool output or credentials go to the file verification container.
    query = """
    SELECT json_build_object(
      'history',(SELECT json_agg(json_build_array(r.tenant_id,r.id,r.session_id,
               workspace_snapshot->>'archive_sha256',workspace_snapshot->>'archive_bytes'))
        FROM sw.runs r JOIN sw.sessions s ON s.id=r.session_id AND s.tenant_id=r.tenant_id
        WHERE s.purged_at IS NULL AND workspace_snapshot IS NOT NULL),
      'outputs',(SELECT json_agg(DISTINCT jsonb_build_array(o.tenant_id,o.run_id,a->>'artifact_id',
                                          a->>'saved_bytes',a->>'sha256'))
        FROM (SELECT tenant_id, run_id, result->'data'->'artifacts' AS artifacts FROM sw.operations
              UNION ALL SELECT tenant_id, run_id, event->'payload'->'output_archive'->'artifacts' FROM sw.events) o
        JOIN sw.runs r ON r.id=o.run_id AND r.tenant_id=o.tenant_id
        JOIN sw.sessions s ON s.id=r.session_id AND s.tenant_id=r.tenant_id
        CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(o.artifacts)='array'
                                      THEN o.artifacts ELSE '[]'::jsonb END) a
        WHERE s.purged_at IS NULL AND a->>'artifact_id' ~ '^[0-9a-f]{32}[.](stdout|stderr)[.]txt$'),
      'direct',(SELECT json_agg(json_build_array(run_id,id)) FROM sw.operations
           WHERE direct_request->>'status'='done' AND tool_name IN ('create_file','edit_file','apply_patch')),
      'writes',(SELECT json_agg(coalesce(writeback->>'recovery_id',id::text)) FROM sw.runs
           WHERE writeback->>'status'='applied')
    )"""
    return {k: v or [] for k, v in json.loads(sql(db, query)).items()}


def verify(folder, key_file):
    batch = json.loads((folder / "manifest.json").read_bytes())["batch"]
    require(re.fullmatch("[0-9a-f]{32}", batch), "Invalid batch ID")
    path = key_file or escrow_path(batch)
    master = (
        dpapi(path.read_bytes(), False)
        if path.suffix == ".dpapi"
        else base64.b64decode(path.read_bytes().strip(), validate=True)
    )
    manifest, cipher = load_manifest(folder, master)

    def part(name):
        return read_part(folder, manifest, cipher, name)

    cfg = json.loads(part(FILES[3]))
    require(
        set(cfg) == set(CONFIG) and all(base64.b64decode(v, validate=True) for v in cfg.values()),
        "Invalid deployment files",
    )
    json.loads(base64.b64decode(cfg[CONFIG[2]]))
    for name in FILES[:3]:
        part(name)
    print("Authenticated all encrypted components. Starting isolated verification.", flush=True)
    with temporary(manifest["images"]["db"], "db") as db:
        sql(
            db,
            "CREATE ROLE stellarweaver_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS",
        )
        docker(
            "exec",
            "-i",
            db,
            "pg_restore",
            "--exit-on-error",
            "--single-transaction",
            "-U",
            ADMIN,
            "-d",
            "stellarweaver",
            data=part(FILES[0]),
            timeout=360,
        )
        restored = inventory(db)
        require(restored == manifest["database"], "Schema or table counts mismatch")
        idle(db)
        checks = {"rls_tables": rls(db), "saved_credentials": credentials(db, master)}
        refs = references(db)
        print("Isolated database validated:", checks, flush=True)
        with temporary(manifest["images"]["worker"], "files") as files:
            for name, root in zip(FILES[1:3], ("/state", "/recovery"), strict=True):
                raw = part(name)
                index = archive_index(raw)
                docker(
                    "exec",
                    "-i",
                    files,
                    "tar",
                    "-xzpf",
                    "-",
                    "--no-same-owner",
                    "-C",
                    root,
                    data=raw,
                )
                copy = docker("exec", files, "tar", "-czf", "-", "-C", root, ".")
                require(archive_index(copy) == index, "Restored volume content mismatch: " + root)
                checks[root + "_files"] = sum(v[1] is not None for v in index.values())
            probe = (
                Path(__file__).with_name("verify_workbench_files.py").read_text(encoding="utf-8")
            )
            result = docker(
                "exec", "-i", files, "python", "-I", "-B", "-c", probe, data=encode(refs)
            )
            outcome = json.loads(result)
            require("error" not in outcome, "File verification failed: " + outcome.get("error", ""))
            checks.update(outcome)
    report = {
        "batch": batch,
        "checked_utc": datetime.now(UTC).isoformat(),
        "database": restored,
        "checks": checks,
        "passed": True,
    }
    with (folder / ("verified-" + uuid4().hex[:12] + ".json")).open("xb") as stream:
        stream.write(encode(report))
    print("Isolated verification passed:", report)


def main():
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    save = actions.add_parser("backup")
    save.add_argument("--destination", type=Path, default=LOCAL / "workbench-backups")
    save.add_argument("--check-only", action="store_true")
    test = actions.add_parser("verify")
    test.add_argument("--backup", type=Path, required=True)
    test.add_argument("--key-file", type=Path)
    args = parser.parse_args()
    if args.action == "backup":
        if args.check_only:
            backup(args.destination.resolve(), True)
        else:
            with backup_lock():
                backup(args.destination.resolve(), False)
    else:
        verify(args.backup.resolve(), args.key_file)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never print subprocess input, Docker inspect, secret-bearing rows or file contents.
        sys.exit(
            str(exc) if type(exc) is RuntimeError else f"Operation failed: {type(exc).__name__}"
        )
