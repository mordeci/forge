#!/usr/bin/env python3
"""Back up what the forge playbooks cannot recreate: application configs, PKI keys, Proxmox settings.

Run it from WSL (it uses the root SSH access of the control node), typically before an upgrade:

    python3 scripts/backup_homelab.py --check   # nothing is stopped nor copied
    python3 scripts/backup_homelab.py

Each target is streamed over SSH into <dest>/<date>/<target>.tar.gz. Its service is stopped during the copy, so
that the SQLite databases are consistent, then started again even if the copy fails.
The archives contain secrets (API keys, private keys): never commit or share them.
"""

import argparse
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

DEFAULT_DEST = Path("/mnt/e/backups/homelab")

# Addresses rather than names: the local DNS runs on the infrastructure being backed up
MACHIKIFLIX = "192.168.1.204"
PKI = "192.168.1.203"
PROXMOX = "192.168.1.70"


@dataclass(frozen=True)
class Target:
    name: str
    host: str
    paths: tuple[str, ...]
    # systemd unit stopped during the copy, None to copy live
    unit: str | None = None
    # paths are vzdump folders: only copy the most recent archive of each VM or container
    latest_dumps: bool = False


TARGETS = (
    # The most important one: the keys of the certificate authority exist nowhere else
    Target("pki", PKI, ("/root/.step", "/etc/step-ca"), "step-ca.service"),
    # Sonarr, Radarr, Prowlarr, Bazarr, Seerr, Pinchflat
    Target("servarr", MACHIKIFLIX, ("/opt/arr", "/opt/pinchflat"), "servarr.service"),
    Target("torrent", MACHIKIFLIX, ("/opt/torrent/config",), "torrent.service"),
    Target("jellyfin", MACHIKIFLIX, ("/opt/media_server/config",), "media-server.service"),
    # Uptime Kuma and Beszel: history, and the key of the Beszel hub that the agents accept
    Target("monitoring", MACHIKIFLIX, ("/opt/monitoring",), "monitoring.service"),
    # /etc/pve holds the definition of the VMs and containers, not their disks
    Target("proxmox", PROXMOX, ("/etc", "/srv/backups/savegames")),
    # Nightly backups of the containers, see docs/proxmox-vzdump.md
    Target("vzdump", PROXMOX, ("/srv/vzdump/dump",), latest_dumps=True),
)

SSH = (
    "ssh",
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=yes",
    "-o", "ConnectTimeout=10",
    "-o", "ServerAliveInterval=15",
    "-o", "ServerAliveCountMax=4",
)  # fmt: skip

# PIPE and HUP are ignored: if the connection drops, tar fails and the service is still started again
REMOTE_BACKUP = """
unit={unit}
was_active=0
finish() {{
  rc=$?
  trap - EXIT
  if [ "$was_active" = 1 ]; then systemctl start "$unit" >&2 || exit 20; fi
  exit "$rc"
}}
trap '' PIPE HUP
trap finish EXIT
trap 'exit 143' INT TERM
if [ -n "$unit" ] && systemctl is-active --quiet "$unit"; then
  was_active=1
  systemctl stop "$unit" >&2 || exit 21
fi
tar --create --gzip --numeric-owner --directory=/ {paths}
"""


class BackupError(Exception):
    pass


def ssh_command(host: str, script: str) -> list[str]:
    return [*SSH, f"root@{host}", f"bash -c {shlex.quote(script)}"]


def run_remote(host: str, script: str) -> str:
    result = subprocess.run(ssh_command(host, script), stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if result.returncode != 0:
        message = result.stderr.strip() or f"code {result.returncode}"
        if "Host key verification failed" in message:
            message = f"clé SSH inconnue, à accepter une fois avec : ssh root@{host} hostname"
        raise BackupError(message)
    return result.stdout


def find_latest_dumps(target: Target) -> Target:
    """Replace the vzdump folders of the target with the most recent archive of each VM or container."""
    script = f"find {shlex.join(target.paths)} -maxdepth 1 -type f -name 'vzdump-*.zst'"
    latest: dict[str, str] = {}
    # vzdump-lxc-100-2026_12_31-03_30_00.tar.zst: the date sorts like the name
    for path in sorted(run_remote(target.host, script).splitlines()):
        kind, vmid = Path(path).name.split("-")[1:3]
        latest[f"{kind}-{vmid}"] = path
    if not latest:
        raise BackupError(f"aucune sauvegarde dans {', '.join(target.paths)}")
    return replace(target, paths=tuple(latest.values()))


def check(target: Target) -> tuple[int, bool]:
    """Return the size of the target in bytes and whether its service is running."""
    script = f"set -e\nfor p in {shlex.join(target.paths)}; do [ -e \"$p\" ] || {{ echo \"$p absent\" >&2; exit 1; }}; done\n"
    if target.unit:
        unit = shlex.quote(target.unit)
        script += f"systemctl cat {unit} >/dev/null\nsystemctl is-active {unit} || true\n"
    else:
        script += "echo none\n"
    script += f"du --summarize --total --block-size=1 {shlex.join(target.paths)} | tail -n 1 | cut -f 1\n"
    state, size = run_remote(target.host, script).split()
    return int(size), state == "active"


def verify(archive: Path, target: Target) -> tuple[int, int]:
    """Read the whole archive and check its SQLite databases. Return the number of files and databases."""
    files = 0
    missing = {path.strip("/") for path in target.paths}
    databases = []
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(archive, "r:gz") as tar:
        extracted: dict[str, Path] = {}
        for member in tar:
            missing.discard(member.name)
            if not member.isfile():
                continue
            files += 1
            base = member.name.removesuffix("-wal")
            if not base.endswith((".db", ".sqlite", ".sqlite3")):
                continue
            # A database and its write-ahead log must stay side by side
            local = extracted.setdefault(base, Path(tmp) / f"{len(extracted)}.db")
            if member.name != base:
                local = local.with_name(local.name + "-wal")
            with tar.extractfile(member) as source, local.open("wb") as copy:
                shutil.copyfileobj(source, copy)
        if missing:
            raise BackupError(f"absent de l'archive : {', '.join(sorted(missing))}")
        for name, local in extracted.items():
            if not local.exists():
                continue
            with local.open("rb") as database:
                if database.read(16) != b"SQLite format 3\0":
                    continue
            try:
                with closing(sqlite3.connect(local)) as connection:
                    result = connection.execute("PRAGMA quick_check(1)").fetchone()[0]
            except sqlite3.Error as error:
                result = str(error)
            if result != "ok":
                raise BackupError(f"base /{name} illisible : {result}")
            databases.append(name)
    return files, len(databases)


def backup(target: Target, folder: Path, was_active: bool) -> str:
    script = REMOTE_BACKUP.format(
        unit=shlex.quote(target.unit or ""),
        paths=shlex.join(path.lstrip("/") for path in target.paths),
    )
    partial = folder / f"{target.name}.tar.gz.partial"
    start = time.monotonic()
    finished = False
    try:
        with partial.open("wb") as output:
            code = subprocess.run(ssh_command(target.host, script), stdin=subprocess.DEVNULL, stdout=output).returncode
        finished = code in (0, 1, 2)
    finally:
        # Connection lost, Ctrl+C, failed start...: make sure the service is running again
        if not finished and target.unit and was_active:
            print(f"  relance de {target.unit}", flush=True)
            try:
                run_remote(target.host, f"systemctl start {shlex.quote(target.unit)}")
            except BackupError as error:
                print(f"  ATTENTION : {target.unit} est à relancer à la main sur {target.host} ({error})", flush=True)
    # tar returns 1 when a file changed while being read, which is expected on a target copied live
    if code != 0 and not (code == 1 and target.unit is None):
        raise BackupError(f"copie interrompue (code {code})")
    elapsed = time.monotonic() - start

    files, databases = verify(partial, target)
    archive = partial.with_suffix("")
    partial.rename(archive)
    summary = f"{human(archive.stat().st_size)}, {files} fichiers, {elapsed:.0f} s"
    return f"{summary}, {databases} bases SQLite vérifiées" if databases else summary


def human(size: float) -> str:
    for unit in ("o", "Ko", "Mo"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} Go"


def main() -> int:
    names = [target.name for target in TARGETS]
    parser = argparse.ArgumentParser(description="Sauvegarde les configurations du homelab avant une mise à jour.")
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST, help="dossier de destination (défaut : %(default)s)")
    parser.add_argument("--only", nargs="+", choices=names, metavar="CIBLE", help=f"cibles parmi : {', '.join(names)}")
    parser.add_argument("--check", action="store_true", help="vérifie les accès et les tailles, sans rien arrêter ni copier")
    args = parser.parse_args()

    failed = []
    ready = []
    total = 0
    print("Vérification des accès")
    for target in TARGETS:
        if args.only and target.name not in args.only:
            continue
        try:
            if target.latest_dumps:
                target = find_latest_dumps(target)
            size, active = check(target)
        except BackupError as error:
            print(f"  {target.name:<9} ÉCHEC : {error}")
            failed.append(target.name)
            continue
        total += size
        ready.append((target, active))
        note = ""
        if target.unit:
            note = f", {target.unit} sera arrêté pendant la copie" if active else f", {target.unit} déjà arrêté"
        print(f"  {target.name:<9} {human(size)}{note}")

    if ready and not args.check:
        # A missing drive must not end up as a folder on the WSL disk
        mount = Path(*args.dest.parts[:3])
        if args.dest.is_relative_to("/mnt") and not mount.is_mount():
            print(f"{mount} n'est pas monté : le disque est-il branché ?", file=sys.stderr)
            return 1
        os.umask(0o077)
        folder = args.dest / datetime.now().strftime("%Y-%m-%d_%H%M%S")
        folder.mkdir(parents=True)
        # Uncompressed size: the archives are always smaller
        if shutil.disk_usage(folder).free < total:
            folder.rmdir()
            print(f"Pas assez de place dans {args.dest} : {human(total)} nécessaires", file=sys.stderr)
            return 1
        print(f"Sauvegarde vers {folder}")
        for target, active in ready:
            print(f"  {target.name}...", flush=True)
            try:
                print(f"  {target.name:<9} OK : {backup(target, folder, active)}")
            except (BackupError, OSError, EOFError, tarfile.TarError) as error:
                print(f"  {target.name:<9} ÉCHEC : {error}")
                failed.append(target.name)

    if failed:
        print(f"INCOMPLET, à corriger : {', '.join(failed)}", file=sys.stderr)
        return 1
    print("Accès OK" if args.check else "Sauvegarde complète")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Interrompu")
