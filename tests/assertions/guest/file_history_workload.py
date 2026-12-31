#!/usr/bin/python3
"""File Time Machine, Nautilus history, and @root system history workload.

Executed inside a disposable acceptance guest to set up real Btrfs snapshot
fixtures and verify user-visible outcomes independently of the GUI driver.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile

STATE_DIR = Path("/usr/local/lib/anduinos-acceptance")
HOME_STATE = STATE_DIR / "file-history.json"
SYSTEM_STATE = STATE_DIR / "system-history.json"
SYSTEM_SENTINEL = Path("/etc/anduinos-acceptance-system-history.conf")
NAUTILUS_EXTENSION = Path(
    "/usr/share/nautilus-python/extensions/"
    "anduinos_btrfs_snapshots_manager_file_history.py"
)

HOME_SNAPSHOT_TITLE = "Acceptance File Time Machine baseline"
SYSTEM_SNAPSHOT_TITLE = "Acceptance System File History baseline"

EDITED_BASELINE = "baseline-v1\n"
EDITED_LIVE = "live-modified-v2\n"
DELETED_BASELINE = "deleted-baseline-payload\n"
KEEP_LIVE = "keep-live-payload\n"
SYSTEM_BASELINE = "system-baseline-v1\n"
SYSTEM_LIVE = "system-live-v2\n"


def run(*args: str) -> str:
    return subprocess.check_output(args, text=True).strip()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def digest(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def root_uuid() -> str:
    return next(
        line.split(":", 1)[1].strip()
        for line in run("btrfs", "subvolume", "show", "/").splitlines()
        if line.strip().startswith("UUID:")
    )


def prepare_home(user: str) -> None:
    require(run("findmnt", "-n", "-o", "FSROOT", "/") == "/@root", "Unsupported root")
    require(run("findmnt", "-n", "-o", "FSROOT", "/home") == "/@home", "Unsupported Home")
    require(
        NAUTILUS_EXTENSION.is_file(),
        f"Nautilus file history extension is missing: {NAUTILUS_EXTENSION}",
    )
    account = pwd.getpwnam(user)
    folder = Path(account.pw_dir) / "anduinos-acceptance-file-history"
    require(
        not folder.exists() and not HOME_STATE.exists(),
        "Refusing to reuse File Time Machine fixture",
    )
    folder.mkdir(mode=0o755)
    os.chown(folder, account.pw_uid, account.pw_gid)

    edited = folder / "edited.txt"
    deleted = folder / "deleted.txt"
    edited.write_text(EDITED_BASELINE, encoding="utf-8")
    deleted.write_text(DELETED_BASELINE, encoding="utf-8")
    os.chown(edited, account.pw_uid, account.pw_gid)
    os.chown(deleted, account.pw_uid, account.pw_gid)

    snapshot = json.loads(
        run(
            "anduinos-btrfs-snapshots-manager-cli",
            "personal-create",
            "--json",
            HOME_SNAPSHOT_TITLE,
            "Acceptance baseline before edit and deletion",
        )
    )
    require(bool(snapshot.get("id")), "Personal snapshot did not return an ID")

    edited.write_text(EDITED_LIVE, encoding="utf-8")
    os.chown(edited, account.pw_uid, account.pw_gid)
    deleted.unlink()
    keep_live = folder / "keep-live.txt"
    keep_live.write_text(KEEP_LIVE, encoding="utf-8")
    os.chown(keep_live, account.pw_uid, account.pw_gid)

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state = {
        "user": user,
        "uid": account.pw_uid,
        "gid": account.pw_gid,
        "folder": str(folder),
        "edited_path": str(edited),
        "deleted_path": str(deleted),
        "keep_live_path": str(keep_live),
        "snapshot_id": snapshot["id"],
        "snapshot_title": HOME_SNAPSHOT_TITLE,
        "root_uuid": root_uuid(),
        "dpkg": digest("/var/lib/dpkg/status"),
    }
    HOME_STATE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(state))


def verify_time_machine() -> None:
    state = json.loads(HOME_STATE.read_text(encoding="utf-8"))
    require(root_uuid() == state["root_uuid"], "File Time Machine altered root subvolume")
    require(digest("/var/lib/dpkg/status") == state["dpkg"], "Package database changed")

    deleted = Path(state["deleted_path"])
    edited = Path(state["edited_path"])
    keep_live = Path(state["keep_live_path"])

    require(deleted.is_file(), "Deleted file was not restored by File Time Machine")
    require(
        deleted.read_text(encoding="utf-8") == DELETED_BASELINE,
        "Restored deleted file content does not match snapshot baseline",
    )
    require(
        (deleted.stat().st_uid, deleted.stat().st_gid) == (state["uid"], state["gid"]),
        "Restored file ownership does not match user",
    )
    require(
        edited.read_text(encoding="utf-8") == EDITED_LIVE,
        "Live edited file was unexpectedly overwritten during deleted-file recovery",
    )
    require(
        keep_live.read_text(encoding="utf-8") == KEEP_LIVE,
        "Unrelated live file was modified during deleted-file recovery",
    )
    print("file-time-machine=verified")


def _verify_nautilus_extension_boundaries(home_file: Path) -> None:
    """Confirm the installed Nautilus extension enforces safe local boundaries."""

    spec = importlib.util.spec_from_file_location(
        "anduinos_file_history_ext_probe",
        str(NAUTILUS_EXTENSION),
    )
    require(spec is not None and spec.loader is not None, "Could not load Nautilus extension")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _FakeLocation:
        def __init__(self, path: str) -> None:
            self._path = path

        def is_native(self) -> bool:
            return True

        def get_uri_scheme(self) -> str:
            return "file"

        def get_path(self) -> str:
            return self._path

        def get_uri(self) -> str:
            return Path(self._path).as_uri()

    class _FakeFileInfo:
        def __init__(self, path: str) -> None:
            self._location = _FakeLocation(path)

        def get_location(self):
            return self._location

    home_dir = str(home_file.parents[1])
    require(
        module._local_home_target(_FakeFileInfo(str(home_file)), home_override=home_dir)
        is not None,
        "Nautilus extension rejected a valid local Home file",
    )
    with tempfile.TemporaryDirectory(prefix="anduinos-ext-boundary-") as tmp:
        tmp_file = Path(tmp) / "ephemeral.txt"
        tmp_file.write_text("tmp\n", encoding="utf-8")
        require(
            module._local_home_target(_FakeFileInfo(str(tmp_file)), home_override=home_dir)
            is None,
            "Nautilus extension accepted a /tmp file as Home history",
        )
        require(
            module._local_system_target(
                _FakeFileInfo(str(tmp_file)),
                allow_system_override=True,
            )
            is None,
            "Nautilus extension accepted an excluded /tmp path as @root history",
        )
    link_path = home_file.parent / ".acceptance-symlink-probe"
    try:
        link_path.symlink_to(home_file)
        require(
            module._local_home_target(_FakeFileInfo(str(link_path)), home_override=home_dir)
            is None,
            "Nautilus extension accepted a symbolic link inside Home",
        )
    finally:
        link_path.unlink(missing_ok=True)

    etc_probe = Path("/etc/hostname")
    if etc_probe.is_file() and not etc_probe.is_symlink():
        require(
            module._local_system_target(
                _FakeFileInfo(str(etc_probe)),
                allow_system_override=True,
            )
            is not None,
            "Nautilus extension rejected /etc/hostname for an administrator",
        )
        require(
            module._local_system_target(
                _FakeFileInfo(str(etc_probe)),
                allow_system_override=False,
            )
            is None,
            "Nautilus extension exposed @root history to a non-admin account",
        )


def verify_nautilus_history() -> None:
    state = json.loads(HOME_STATE.read_text(encoding="utf-8"))
    require(root_uuid() == state["root_uuid"], "Nautilus history altered root subvolume")
    require(digest("/var/lib/dpkg/status") == state["dpkg"], "Package database changed")

    folder = Path(state["folder"])
    edited = Path(state["edited_path"])
    require(
        edited.read_text(encoding="utf-8") == EDITED_LIVE,
        "Live file was overwritten instead of restoring a non-destructive copy",
    )
    restored_copies = [
        candidate
        for candidate in sorted(folder.iterdir())
        if candidate.is_file()
        and candidate != edited
        and candidate.name.startswith("edited")
        and candidate.suffix == ".txt"
        and candidate.read_text(encoding="utf-8") == EDITED_BASELINE
    ]
    require(
        bool(restored_copies),
        f"No non-destructive restored copy of edited.txt found in {folder}",
    )
    for copy_path in restored_copies:
        require(
            (copy_path.stat().st_uid, copy_path.stat().st_gid)
            == (state["uid"], state["gid"]),
            f"Restored copy ownership changed: {copy_path}",
        )
    _verify_nautilus_extension_boundaries(edited)
    print(f"restored-copy={restored_copies[0].name}")
    print("nautilus-file-history=verified")


def prepare_system() -> None:
    require(run("findmnt", "-n", "-o", "FSROOT", "/") == "/@root", "Unsupported root")
    require(
        not SYSTEM_SENTINEL.exists() and not SYSTEM_STATE.exists(),
        "Refusing to reuse @root system file history fixture",
    )
    SYSTEM_SENTINEL.write_text(SYSTEM_BASELINE, encoding="utf-8")
    SYSTEM_SENTINEL.chmod(0o644)

    deployment = json.loads(
        run(
            "anduinos-btrfs-snapshots-manager-cli",
            "create",
            "--json",
            SYSTEM_SNAPSHOT_TITLE,
            "Acceptance baseline before editing /etc sentinel",
        )
    )
    deployment_id = str(deployment.get("id") or deployment.get("deployment_id") or "")
    require(bool(deployment_id), "System snapshot did not return a deployment ID")

    SYSTEM_SENTINEL.write_text(SYSTEM_LIVE, encoding="utf-8")
    SYSTEM_SENTINEL.chmod(0o644)

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state = {
        "system_file": str(SYSTEM_SENTINEL),
        "system_live_sha256": digest(SYSTEM_SENTINEL),
        "snapshot_id": deployment_id,
        "snapshot_title": SYSTEM_SNAPSHOT_TITLE,
        "root_uuid": root_uuid(),
        "dpkg": digest("/var/lib/dpkg/status"),
    }
    SYSTEM_STATE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(state))


def verify_system_history() -> None:
    state = json.loads(SYSTEM_STATE.read_text(encoding="utf-8"))
    require(root_uuid() == state["root_uuid"], "System file history altered root subvolume")
    require(digest("/var/lib/dpkg/status") == state["dpkg"], "Package database changed")
    target = Path(state["system_file"])
    require(target.is_file(), "Live @root sentinel file disappeared")
    require(
        target.read_text(encoding="utf-8") == SYSTEM_LIVE
        and digest(target) == state["system_live_sha256"],
        "Live @root file was mutated during read-only System File History inspection",
    )
    print("system-file-history=verified")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "prepare-home":
        prepare_home(sys.argv[2])
    elif sys.argv[1:] == ["verify-time-machine"]:
        verify_time_machine()
    elif sys.argv[1:] == ["verify-nautilus-history"]:
        verify_nautilus_history()
    elif sys.argv[1:] == ["prepare-system"]:
        prepare_system()
    elif sys.argv[1:] == ["verify-system-history"]:
        verify_system_history()
    else:
        raise SystemExit(
            "Expected prepare-home USER | verify-time-machine | "
            "verify-nautilus-history | prepare-system | verify-system-history"
        )
