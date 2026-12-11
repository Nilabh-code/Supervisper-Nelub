#!/usr/bin/env python3
"""Check for and install signed Superwhisper Linux releases."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import platform
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from typing import NoReturn
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen


BETA_MANIFEST = "https://tux.superwhisper.com/beta.json"
STABLE_MANIFEST = "https://tux.superwhisper.com/stable.json"
# Release archives are published per CPU architecture, under uname's name.
ARCH = {"arm64": "aarch64"}.get(platform.machine(), platform.machine())
SEMVER = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
SHA256 = re.compile(r"^[0-9a-f]{64}$")


class UpdateError(Exception):
    pass


def parse_version(value: str) -> tuple[int, int, int, tuple[tuple[int, object], ...] | None]:
    match = SEMVER.fullmatch(value.strip())
    if not match:
        raise UpdateError(f"invalid semantic version: {value!r}")
    prerelease = match.group(4)
    identifiers = None
    if prerelease is not None:
        parsed: list[tuple[int, object]] = []
        for identifier in prerelease.split("."):
            if identifier.isdigit():
                if len(identifier) > 1 and identifier.startswith("0"):
                    raise UpdateError(f"invalid semantic version: {value!r}")
                parsed.append((0, int(identifier)))
            else:
                parsed.append((1, identifier))
        identifiers = tuple(parsed)
    return int(match.group(1)), int(match.group(2)), int(match.group(3)), identifiers


def compare_versions(left: str, right: str) -> int:
    a, b = parse_version(left), parse_version(right)
    for left_number, right_number in zip(a[:3], b[:3]):
        if left_number != right_number:
            return -1 if left_number < right_number else 1
    left_pre, right_pre = a[3], b[3]
    if left_pre is None or right_pre is None:
        if left_pre == right_pre:
            return 0
        return 1 if left_pre is None else -1
    for left_id, right_id in zip(left_pre, right_pre):
        if left_id == right_id:
            continue
        if left_id[0] != right_id[0]:
            return -1 if left_id[0] < right_id[0] else 1
        return -1 if left_id[1] < right_id[1] else 1
    return (len(left_pre) > len(right_pre)) - (len(left_pre) < len(right_pre))


def app_dir() -> Path:
    value = os.environ.get("SUPERWHISPER_APP_DIR")
    if value:
        return Path(value).resolve()
    return Path(__file__).resolve().parents[1]


def installed_version(root: Path) -> str:
    version_file = root / "VERSION"
    try:
        value = version_file.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise UpdateError(f"cannot read installed version at {version_file}: {error}") from error
    parse_version(value)
    return value


def channel_for(version: str) -> str:
    return "beta" if parse_version(version)[3] is not None else "stable"


def is_test_build(version: str) -> bool:
    """True for 0.0.0 and the Native workflow's 0.0.0-native.N bundles."""
    major, minor, patch, pre = parse_version(version)
    return (major, minor, patch) == (0, 0, 0) or (pre is not None and pre[0] == (1, "native"))


def allow_insecure() -> bool:
    return os.environ.get("SUPERWHISPER_UPDATE_ALLOW_INSECURE") == "1"


def validate_url(url: str, purpose: str) -> None:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme == "https":
        host = (parsed.hostname or "").lower()
        trusted = (
            host == "tux.superwhisper.com"
            or host == "github.com"
            or host.endswith(".github.com")
            or host == "githubusercontent.com"
            or host.endswith(".githubusercontent.com")
        )
        if not trusted and not allow_insecure():
            raise UpdateError(f"{purpose} URL uses an untrusted release host")
        return
    if allow_insecure() and scheme in {"file", "http"}:
        return
    raise UpdateError(f"{purpose} URL must use HTTPS")


def fetch_bytes(url: str, limit: int) -> bytes:
    validate_url(url, "download")
    timeout = float(os.environ.get("SUPERWHISPER_UPDATE_TIMEOUT", "30"))
    request = Request(url, headers={"User-Agent": "superwhisper-linux-updater/1"})
    try:
        with urlopen(request, timeout=timeout) as response:
            validate_url(response.geturl(), "redirected download")
            chunks, total = [], 0
            while chunk := response.read(min(1024 * 1024, limit + 1 - total)):
                total += len(chunk)
                if total > limit:
                    raise UpdateError(f"download exceeds allowed size ({limit} bytes)")
                chunks.append(chunk)
            return b"".join(chunks)
    except UpdateError:
        raise
    except Exception as error:
        raise UpdateError(f"download failed for {url}: {error}") from error


def read_manifest(url: str, expected_channel: str) -> dict:
    raw = fetch_bytes(url, 1024 * 1024)
    try:
        manifest = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise UpdateError(f"invalid update manifest JSON: {error}") from error
    if not isinstance(manifest, dict):
        raise UpdateError("update manifest must be an object")
    if manifest.get("schema") != 1:
        raise UpdateError("unsupported update manifest schema")
    if manifest.get("channel") != expected_channel:
        raise UpdateError(f"manifest channel must be {expected_channel!r}")
    version = manifest.get("version")
    if not isinstance(version, str):
        raise UpdateError("manifest version must be a string")
    parse_version(version)
    artifacts = manifest.get("artifacts")
    artifact = artifacts.get(ARCH) if isinstance(artifacts, dict) else None
    if not isinstance(artifact, dict):
        raise UpdateError(f"manifest has no {ARCH} artifact")
    required = {"url", "signature", "sha256", "size"}
    if not required.issubset(artifact):
        raise UpdateError(f"{ARCH} artifact is missing required fields")
    if not isinstance(artifact["url"], str) or not isinstance(artifact["signature"], str):
        raise UpdateError("artifact URLs must be strings")
    if not isinstance(artifact["sha256"], str) or not SHA256.fullmatch(artifact["sha256"]):
        raise UpdateError("artifact sha256 must be 64 lowercase hexadecimal characters")
    if isinstance(artifact["size"], bool) or not isinstance(artifact["size"], int) or artifact["size"] <= 0:
        raise UpdateError("artifact size must be a positive integer")
    maximum = int(os.environ.get("SUPERWHISPER_UPDATE_MAX_BYTES", str(4 * 1024**3)))
    if artifact["size"] > maximum:
        raise UpdateError(f"artifact exceeds maximum allowed size ({maximum} bytes)")
    # Relative asset URLs make a static manifest portable between release hosts.
    artifact["url"] = urljoin(url, artifact["url"])
    artifact["signature"] = urljoin(url, artifact["signature"])
    validate_url(artifact["url"], "artifact")
    validate_url(artifact["signature"], "signature")
    return manifest


def release_info(root: Path) -> tuple[str, str, str, dict]:
    current = installed_version(root)
    channel = channel_for(current)
    default_url = BETA_MANIFEST if channel == "beta" else STABLE_MANIFEST
    manifest_url = os.environ.get("SUPERWHISPER_UPDATE_MANIFEST_URL", default_url)
    validate_url(manifest_url, "manifest")
    manifest = read_manifest(manifest_url, channel)
    return current, channel, manifest_url, manifest


def status_result(root: Path) -> tuple[dict, dict]:
    version = installed_version(root)
    # Set by the Nix package, whose store path is read-only.
    if os.environ.get("SUPERWHISPER_UPDATE_DISABLED") == "1":
        print("update skipped: updates are disabled", file=sys.stderr)
        return {"ok": True, "mode": "check", "channel": channel_for(version), "currentVersion": version,
                "updateAvailable": False, "skipped": "disabled"}, {}
    if is_test_build(version):
        print(f"update skipped: {version} is a test build", file=sys.stderr)
        return {"ok": True, "mode": "check", "channel": channel_for(version), "currentVersion": version,
                "updateAvailable": False, "skipped": "test-build"}, {}
    current, channel, manifest_url, manifest = release_info(root)
    available = compare_versions(current, manifest["version"]) < 0
    result = {
        "ok": True,
        "mode": "check",
        "channel": channel,
        "currentVersion": current,
        "latestVersion": manifest["version"],
        "updateAvailable": available,
        "manifestUrl": manifest_url,
    }
    if isinstance(manifest.get("notesUrl"), str):
        result["notesUrl"] = manifest["notesUrl"]
    return result, manifest


def download_file(url: str, destination: Path, expected_size: int) -> None:
    validate_url(url, "artifact")
    timeout = float(os.environ.get("SUPERWHISPER_UPDATE_TIMEOUT", "30"))
    request = Request(url, headers={"User-Agent": "superwhisper-linux-updater/1"})
    total = 0
    try:
        with urlopen(request, timeout=timeout) as response, destination.open("xb") as output:
            validate_url(response.geturl(), "redirected artifact")
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > expected_size:
                    raise UpdateError("artifact is larger than its declared size")
                output.write(chunk)
    except UpdateError:
        raise
    except Exception as error:
        raise UpdateError(f"artifact download failed: {error}") from error
    if total != expected_size:
        raise UpdateError(f"artifact size mismatch: expected {expected_size}, received {total}")


def verify_digest(path: Path, expected: str) -> None:
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != expected:
        raise UpdateError(f"artifact sha256 mismatch: expected {expected}, received {digest}")


def verify_signature(root: Path, archive: Path, signature: Path) -> None:
    public_key = root / "assets" / "linux-release.pub"
    if not public_key.is_file():
        raise UpdateError(f"release public key is missing: {public_key}")
    executable = os.environ.get("SUPERWHISPER_UPDATE_MINISIGN", "minisign")
    try:
        result = subprocess.run(
            [executable, "-Vm", str(archive), "-x", str(signature), "-p", str(public_key)],
            capture_output=True,
            text=True,
            timeout=float(os.environ.get("SUPERWHISPER_UPDATE_VERIFY_TIMEOUT", "30")),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise UpdateError(f"could not verify release signature: {error}") from error
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise UpdateError("release signature verification failed" + (f": {detail}" if detail else ""))


def decompressed_tar(archive: Path, destination: Path) -> None:
    executable = os.environ.get("SUPERWHISPER_UPDATE_ZSTD", "zstd")
    try:
        with destination.open("xb") as output:
            result = subprocess.run(
                [executable, "-d", "--quiet", "--stdout", str(archive)],
                stdout=output,
                stderr=subprocess.PIPE,
                timeout=float(os.environ.get("SUPERWHISPER_UPDATE_EXTRACT_TIMEOUT", "300")),
            )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise UpdateError(f"could not decompress release archive: {error}") from error
    if result.returncode:
        raise UpdateError(f"could not decompress release archive: {result.stderr.decode(errors='replace').strip()}")


def member_path(member: tarfile.TarInfo) -> PurePosixPath:
    if "\\" in member.name or "\x00" in member.name:
        raise UpdateError(f"unsafe archive path: {member.name!r}")
    path = PurePosixPath(member.name)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise UpdateError(f"unsafe archive path: {member.name!r}")
    return path


def inspect_members(tar: tarfile.TarFile, expected_version: str) -> tuple[str, list[tarfile.TarInfo]]:
    members = tar.getmembers()
    if not members:
        raise UpdateError("release archive is empty")
    paths: dict[PurePosixPath, tarfile.TarInfo] = {}
    symlinks: set[PurePosixPath] = set()
    roots: set[str] = set()
    for member in members:
        path = member_path(member)
        roots.add(path.parts[0])
        if path in paths:
            raise UpdateError(f"duplicate archive entry: {path}")
        paths[path] = member
        if not (member.isdir() or member.isfile() or member.issym()):
            raise UpdateError(f"unsupported archive entry type: {path}")
        if member.issym():
            target = PurePosixPath(member.linkname)
            if target.is_absolute() or any(part == ".." for part in target.parts):
                raise UpdateError(f"unsafe archive symlink: {path} -> {member.linkname}")
            symlinks.add(path)
    if len(roots) != 1:
        raise UpdateError("release archive must contain one top-level directory")
    root_name = next(iter(roots))
    for path in paths:
        for parent in path.parents:
            if parent in symlinks:
                raise UpdateError(f"archive entry is nested beneath a symlink: {path}")
    required = {
        PurePosixPath(root_name, "install.sh"),
        PurePosixPath(root_name, "VERSION"),
        PurePosixPath(root_name, "MANIFEST.sha256"),
    }
    if any(path not in paths or not paths[path].isfile() for path in required):
        raise UpdateError("release archive is missing installer metadata")
    version_member = paths[PurePosixPath(root_name, "VERSION")]
    stream = tar.extractfile(version_member)
    try:
        archived_version = stream.read(1024).decode("utf-8").strip() if stream else ""
    except UnicodeDecodeError as error:
        raise UpdateError("archive VERSION is not UTF-8") from error
    if archived_version != expected_version:
        raise UpdateError("archive VERSION does not match the update manifest")
    return root_name, members


def extract_release(tar_path: Path, destination: Path, expected_version: str) -> Path:
    try:
        with tarfile.open(tar_path, "r:") as tar:
            root_name, members = inspect_members(tar, expected_version)
            # Python's data filter applies a second, standard-library traversal and
            # link-target check. It also strips dangerous permission bits.
            tar.extractall(destination, members=members, filter="data")
    except UpdateError:
        raise
    except (OSError, tarfile.TarError) as error:
        raise UpdateError(f"invalid release archive: {error}") from error
    bundle = destination / root_name
    if not (bundle / "install.sh").is_file():
        raise UpdateError("release installer was not extracted")
    return bundle


def active_phase(root: Path) -> str | None:
    """Return a dictation phase, or None when no running service can be queried."""
    launcher = root / "run.sh"
    if not launcher.is_file():
        return None
    try:
        status = subprocess.run(
            [str(launcher), "status"], capture_output=True, text=True, timeout=5
        )
        if status.returncode:
            return None
        value = json.loads(status.stdout)
        phase = value.get("phase") if isinstance(value, dict) else None
        return phase if isinstance(phase, str) else None
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None


def apply_update(root: Path) -> dict:
    result, manifest = status_result(root)
    result["mode"] = "apply"
    if not result["updateAvailable"]:
        result["applied"] = False
        return result
    phase = active_phase(root)
    if phase in {"recording", "stopping", "transcribing", "vocabulary", "cleaning", "delivering"}:
        result.update({"applied": False, "deferred": True, "reason": "dictation-active", "phase": phase})
        return result
    artifact = manifest["artifacts"][ARCH]
    lock_path = root.parent / ".update.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise UpdateError("another update is already running") from error
        with tempfile.TemporaryDirectory(prefix="superwhisper-update-") as temporary:
            work = Path(temporary)
            archive = work / "release.tar.zst"
            signature = work / "release.tar.zst.minisig"
            download_file(artifact["url"], archive, artifact["size"])
            verify_digest(archive, artifact["sha256"])
            signature.write_bytes(fetch_bytes(artifact["signature"], 1024 * 1024))
            verify_signature(root, archive, signature)
            raw_tar = work / "release.tar"
            decompressed_tar(archive, raw_tar)
            bundle = extract_release(raw_tar, work / "extracted", manifest["version"])
            try:
                installed = subprocess.run(
                    ["bash", str(bundle / "install.sh")],
                    cwd=bundle,
                    capture_output=True,
                    text=True,
                    timeout=float(os.environ.get("SUPERWHISPER_UPDATE_INSTALL_TIMEOUT", "900")),
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                raise UpdateError(f"release installer failed: {error}") from error
            if installed.returncode:
                detail = (installed.stderr or installed.stdout).strip()
                raise UpdateError("release installer failed" + (f": {detail}" if detail else ""))
            result["applied"] = True
            result["installedVersion"] = manifest["version"]
            return result


def fail(error: Exception, mode: str) -> NoReturn:
    print(json.dumps({"ok": False, "mode": mode, "error": str(error)}, sort_keys=True))
    raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "apply"))
    args = parser.parse_args()
    try:
        root = app_dir()
        result = status_result(root)[0] if args.mode == "check" else apply_update(root)
        print(json.dumps(result, sort_keys=True))
    except (UpdateError, OSError, ValueError) as error:
        fail(error, args.mode)


if __name__ == "__main__":
    main()
