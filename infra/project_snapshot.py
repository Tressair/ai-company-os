"""Create a verified encrypted Windows project snapshot without plaintext staging."""

import hashlib
import io
import json
import logging
import os
import stat
import subprocess
import sys
import threading
import zipfile
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
LOCAL = Path.home() / "AI Company OS encrypted backups"
# Machine-specific settings live in infra/backup.local.json (git-ignored), for example:
#   {"drive_folder": "<synced folder for the encrypted copy>",
#    "extra_project_folders": ["Documents/<other project>"]}
# extra_project_folders are relative to the home folder; this project's own folder is always included.
LOCAL_CONFIG = ROOT / "infra" / "backup.local.json"


def local_config(path=LOCAL_CONFIG):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


CONFIG = local_config()
DRIVE = Path(CONFIG["drive_folder"]) if CONFIG.get("drive_folder") else None
def claude_project_name(path):
    """Claude Code names a project's history folder after its path, with ':', '\\', '/' and ' ' as '-'."""
    return "".join("-" if character in ':\\/ ' else character for character in str(path))


PROJECT_PREFIXES = (claude_project_name(ROOT),) + tuple(
    claude_project_name(Path.home() / folder) for folder in CONFIG.get("extra_project_folders", [])
)
SOURCE_EXTENSIONS = {
    ".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".py", ".ts",
    ".tsx", ".js", ".css", ".ps1", ".cmd", ".sql", ".patch", ".canvas", ".base", ".zip",
}
SKIP = {".git", ".trash", ".venv", "node_modules", "__pycache__", "cache", "credentials", "session-env"}
MAX_INPUT_BYTES = 640 * 1024 * 1024
MAX_ZIP_BYTES = 512 * 1024 * 1024
CHUNK = 1024 * 1024
GIT_TIMEOUT_S = 180


def trusted_file(path):
    attributes = path.lstat().st_file_attributes
    return not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT


def git(directory, *args):
    return subprocess.check_output(
        ["git", "-C", str(directory), *args], stderr=subprocess.DEVNULL, timeout=180,
    )


def allowed(name):
    name = name.lower()
    return not name.startswith((".env", ".tmp", ".credentials", "credentials.")) and not any(
        word in name for word in ("secret", "token", "password")
    )


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def build_zip():
    """Return the plaintext ZIP as a read-only view of its in-memory buffer (no copy), and the manifest.

    The plaintext never touches the disk. Files and the git bundle are streamed into the ZIP in 1 MiB chunks
    and hashed on the way, so no member is held whole next to the archive (on 12 Dec 2026 the snapshot ran the
    PC out of memory and PostgreSQL stopped answering for 25 minutes).
    """
    stream = io.BytesIO()
    manifest = {}
    total = 0
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        def stream_in(name, reader):
            nonlocal total
            digest = hashlib.sha256()
            with archive.open(name, "w") as member:
                while chunk := reader.read(CHUNK):
                    total += len(chunk)
                    if total > MAX_INPUT_BYTES:
                        raise ValueError("Snapshot input limit exceeded")
                    digest.update(chunk)
                    member.write(chunk)
            manifest[name] = digest.hexdigest()

        def include(name, data):
            stream_in(name, io.BytesIO(data))

        def add(source, name):
            if source.is_file() and trusted_file(source):
                if source.stat().st_size > MAX_INPUT_BYTES - total:
                    raise ValueError("Snapshot input limit exceeded")
                with source.open("rb") as reader:
                    stream_in(name, reader)

        def include_git_output(name, directory, *args, timeout=GIT_TIMEOUT_S):
            process = subprocess.Popen(["git", "-C", str(directory), *args], stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL)
            # The deadline covers the streaming too: killing git ends its stdout, so a stalled read returns.
            deadline = threading.Timer(timeout, process.kill)
            deadline.start()
            try:
                stream_in(name, process.stdout)
                code = process.wait(timeout=timeout)
                if deadline.finished.is_set():  # the timer fired (it is cancelled only below)
                    raise subprocess.TimeoutExpired(args, timeout)
                if code:
                    raise subprocess.CalledProcessError(code, args)
            finally:
                deadline.cancel()
                process.stdout.close()
                if process.poll() is None:
                    process.kill()
                    process.wait()

        def tree(source, prefix, extensions=SOURCE_EXTENSIONS):
            if not source.is_dir() or not trusted_file(source):
                return
            for parent, directories, files in os.walk(source):
                folder = Path(parent)
                directories[:] = [
                    name for name in sorted(directories)
                    if name.lower() not in SKIP and allowed(name) and trusted_file(folder / name)
                ]
                for name in sorted(files):
                    path = folder / name
                    if allowed(name) and path.suffix.lower() in extensions:
                        add(path, f"{prefix}/{path.relative_to(source).as_posix()}")

        claude_root = Path.home() / ".claude"
        for project in sorted((claude_root / "projects").iterdir()):
            if project.name.startswith(PROJECT_PREFIXES):
                tree(project, f"claude/projects/{project.name}", {".jsonl", ".md"})
        for directory in ("scheduled-tasks", "skills", "agents", "agent-memory"):
            tree(claude_root / directory, f"claude/{directory}")
        add(claude_root / "CLAUDE.md", "claude/CLAUDE.md")
        for name in ("CLAUDE.md", "AGENTS.md", "CLAUDE_CODE_CONTEXT.md", "docker-compose.yml"):
            add(ROOT / name, f"project/config/{name}")
        for directory in ("Company-Brain", "infra"):
            tree(ROOT / directory, f"project/{directory}")
        worktrees = git(ROOT, "worktree", "list", "--porcelain").decode().splitlines()
        for index, line in enumerate(line for line in worktrees if line.startswith("worktree ")):
            checkout = Path(line[9:])
            if checkout.drive.upper() != "C:" or not checkout.is_dir():
                continue
            prefix = f"project/worktrees/{index:02}"
            include(f"{prefix}/base.txt", str(checkout).encode() + b"\n" + git(checkout, "rev-parse", "HEAD"))
            for name, options in (("staged", ("--cached",)), ("unstaged", ())):
                patch = git(checkout, "diff", "--binary", *options)
                if patch:
                    include(f"{prefix}/{name}.patch", patch)
            untracked = git(checkout, "ls-files", "-z", "--others", "--exclude-standard")
            for name in filter(None, untracked.decode().split("\0")):
                relative = Path(name)
                if relative.suffix.lower() in SOURCE_EXTENSIONS and all(map(allowed, relative.parts)):
                    add(checkout / relative, f"{prefix}/untracked/{relative.as_posix()}")
        include_git_output("project/repository.bundle", ROOT, "bundle", "create", "-", "--all")
        if not any(name.startswith("claude/projects/") for name in manifest):
            raise ValueError("Snapshot contains no Claude project history")
        archive.writestr("manifest-sha256.json", json.dumps(manifest, sort_keys=True))
    if stream.tell() > MAX_ZIP_BYTES:
        raise ValueError("Snapshot ZIP limit exceeded")
    return stream.getbuffer().toreadonly(), manifest


class BufferReader(io.RawIOBase):
    """Read-only, seekable file over a buffer without copying it (io.BytesIO copies a bytearray)."""

    def __init__(self, buffer):
        self.view = memoryview(buffer).cast("B")
        self.position = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=io.SEEK_SET):
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.position, io.SEEK_END: len(self.view)}[whence]
        self.position = max(0, base + offset)
        return self.position

    def readinto(self, target):
        chunk = self.view[self.position:self.position + len(target)]
        target[:len(chunk)] = chunk
        self.position += len(chunk)
        return len(chunk)

    def close(self):
        self.view.release()
        super().close()


def verify_zip(plain, manifest):
    with zipfile.ZipFile(BufferReader(plain)) as archive:
        names = archive.namelist()
        if len(names) != len(manifest) + 1 or set(names) != set(manifest) | {"manifest-sha256.json"}:
            raise ValueError("Manifest member list mismatch")
        if json.loads(archive.read("manifest-sha256.json")) != manifest:
            raise ValueError("Manifest content mismatch")
        for name, digest in manifest.items():
            with archive.open(name) as member:
                if hashlib.file_digest(member, "sha256").hexdigest() != digest:
                    raise ValueError("Snapshot member digest mismatch")


def publish(folder, name, encrypted, digest):
    target = folder / name
    staging = folder / (name + ".partial")
    with staging.open("xb") as file:
        try:
            file.write(encrypted)
        except Exception:
            file.close()
            staging.unlink()
            raise
    try:
        with staging.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                raise ValueError("Staged ciphertext digest mismatch")
        # On Windows rename fails if the destination already exists.
        staging.rename(target)
    finally:
        staging.unlink(missing_ok=True)
    with target.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != digest:
            raise ValueError("Published ciphertext digest mismatch")


def main():
    LOCAL.mkdir(exist_ok=True)
    # Keep the file. The OS releases its lock on close, even after a forced stop.
    with (LOCAL / "snapshot.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            print(f"Snapshot lock unavailable ({type(error).__name__})", file=sys.stderr)
            return 2
        return run_snapshot()


def run_snapshot():
    handler = RotatingFileHandler(LOCAL / "snapshot.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    logging.basicConfig(handlers=[handler, logging.StreamHandler()], level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.info("BEGIN stage=configuration")
    stage = "configuration"
    try:
        if os.name != "nt" or DRIVE is None or not DRIVE.is_dir():
            raise OSError("Business snapshot destination unavailable")
        sys.path.insert(0, str(ROOT / "services" / "api"))
        from app.config import settings
        from app.offsite import decrypt, encrypt

        key = settings.offsite_key.get_secret_value()
        name = f"aico-project-claude-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.zip.enc"
        logging.info("START name=%s", name)
        stage = "capture"
        plain, manifest = build_zip()
        stage = "authenticate and verify"
        encrypted = encrypt(plain, key, name)
        plain.release()
        del plain
        verify_zip(decrypt(encrypted, key, name), manifest)
        digest = sha256(encrypted)
        stage = "local publication"
        publish(LOCAL, name, encrypted, digest)
        stage = "business Drive publication"
        publish(DRIVE, name, encrypted, digest)
        logging.info("VERIFIED name=%s sha256=%s bytes=%s members=%s", name, digest, len(encrypted), len(manifest))
        return 0
    except Exception as error:
        logging.error("FAILED stage=%s error_type=%s", stage, type(error).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
