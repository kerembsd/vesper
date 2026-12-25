"""Build and smoke-test a clean Vesper release archive (stdlib only).

Usage:
  python3 -B scripts/build_release.py
  python3 -B scripts/build_release.py --smoke-test
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
TOP_LEVEL_FILES = (
    "install.py",
    "VERSION",
    "LICENSE",
    "README.md",
    "README.tr.md",
    "INSTALL.md",
    "CHANGELOG.md",
)
FORBIDDEN_PARTS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".vscode",
    ".idea",
    "tests",
    "benchmarks",
    "dist",
    "release",
    ".venv",
    "venv",
}
FORBIDDEN_SUFFIXES = (".pyc", ".pyo", ".sqlite", ".sqlite3", ".db", ".log", ".env")


def collect_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for name in TOP_LEVEL_FILES:
        p = root / name
        if not p.is_file():
            raise FileNotFoundError(f"Required release file missing: {name}")
        files.append(p)
    for subdir, pattern in (
        ("vesper", "*.py"),
        ("search", "*.py"),
        ("skills", "*.md"),
        ("docs", "*.md"),
    ):
        base = root / subdir
        if not base.is_dir():
            raise FileNotFoundError(f"Required release directory missing: {subdir}")
        for p in sorted(base.rglob(pattern)):
            if not p.is_file():
                continue
            rel = p.relative_to(root)
            if any(part in FORBIDDEN_PARTS for part in rel.parts):
                continue
            files.append(p)
    # Deduplicate and sort deterministically.
    unique = sorted(set(files), key=lambda p: p.relative_to(root).as_posix())
    for p in unique:
        rel = p.relative_to(root)
        if any(part in FORBIDDEN_PARTS for part in rel.parts):
            raise RuntimeError(f"Forbidden path in release: {rel}")
        if p.name.endswith(FORBIDDEN_SUFFIXES) or p.name.startswith(".env"):
            raise RuntimeError(f"Forbidden file in release: {rel}")
    return unique


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_release(version: str, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"vesper-{version}.zip"
    zip_path = out_dir / zip_name
    sums_path = out_dir / "SHA256SUMS.txt"
    prefix = f"vesper-{version}"
    files = collect_files(REPO_ROOT)

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p in files:
            rel = p.relative_to(REPO_ROOT).as_posix()
            arcname = f"{prefix}/{rel}"
            info = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, p.read_bytes())

    digest = sha256_file(zip_path)
    sums_path.write_text(f"{digest}  {zip_name}\n", encoding="utf-8")
    return zip_path, sums_path


def verify_checksum(zip_path: Path, sums_path: Path) -> None:
    lines = [ln.strip() for ln in sums_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if len(lines) != 1:
        raise RuntimeError(f"Expected 1 checksum line, found {len(lines)}")
    expected_hash, expected_name = lines[0].split(None, 1)
    if expected_name != zip_path.name:
        raise RuntimeError(f"Checksum filename mismatch: {expected_name} != {zip_path.name}")
    actual_hash = sha256_file(zip_path)
    if actual_hash != expected_hash:
        raise RuntimeError(f"SHA-256 mismatch: expected {expected_hash}, got {actual_hash}")


def smoke_test(zip_path: Path, sums_path: Path, version: str) -> None:
    verify_checksum(zip_path, sums_path)
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        if not names:
            raise RuntimeError("Release ZIP is empty")
        for name in names:
            if name.startswith("/") or ".." in Path(name).parts:
                raise RuntimeError(f"Unsafe path in ZIP: {name}")
            if any(part in FORBIDDEN_PARTS for part in Path(name).parts):
                raise RuntimeError(f"Forbidden path in ZIP: {name}")
            if name.endswith(FORBIDDEN_SUFFIXES):
                raise RuntimeError(f"Forbidden file in ZIP: {name}")

    with tempfile.TemporaryDirectory(prefix="vesper-release-smoke-") as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        extract_dir = root / "extract"
        vault = root / "vault"
        state = root / "state"
        home.mkdir()
        vault.mkdir()
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(extract_dir)
        pkg_dir = extract_dir / f"vesper-{version}"
        installer = pkg_dir / "install.py"
        if not installer.is_file():
            raise RuntimeError(f"Installer missing from extracted archive: {installer}")

        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("VESPER_", "CLAUDE_", "CODEX_", "ANTIGRAVITY_", "GEMINI_", "BEYIN_"))
        }
        env.update(
            HOME=str(home),
            USERPROFILE=str(home),
            XDG_STATE_HOME=str(home / "xdg"),
            PYTHONUTF8="1",
            PYTHONDONTWRITEBYTECODE="1",
            NO_COLOR="1",
        )

        def run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                cmd,
                cwd=str(cwd),
                env=env,
                text=True,
                capture_output=True,
                check=True,
                timeout=60,
            )

        # 1. Plan preview
        run([sys.executable, "-B", str(installer), "--vault", str(vault), "--state", str(state), "--plan"], pkg_dir)
        if (vault / "vesper.py").exists():
            raise RuntimeError("--plan wrote files to vault")

        # 2. Clean install
        run([sys.executable, "-B", str(installer), "--vault", str(vault), "--state", str(state)], pkg_dir)

        # 3. User note + sync --passages
        note_path = vault / "notes" / "smoke.md"
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_text = "---\ntitle: Smoke Note\n---\n# Smoke Note\n\nRelease verification canary token zebra-orbit-42.\n"
        note_path.write_text(note_text, encoding="utf-8")
        run([sys.executable, "-B", "vesper.py", "sync", "--passages"], vault)

        # 4. Doctor check
        doc = json.loads(run([sys.executable, "-B", "vesper.py", "doctor", "--json"], vault).stdout)
        if not isinstance(doc, dict):
            raise RuntimeError("Unexpected doctor JSON output")

        # 5. Search verification
        srch = json.loads(run([sys.executable, "-B", "vesper.py", "search", "--json", "zebra-orbit-42"], vault).stdout)
        records = srch.get("records", [])
        if not any(r.get("source") == "notes/smoke.md" for r in records):
            raise RuntimeError(f"Smoke note not found in search results: {srch}")

        # 6. Uninstall preserves user note
        run([sys.executable, "-B", str(installer), "--uninstall", "--vault", str(vault), "--state", str(state)], pkg_dir)
        if not note_path.is_file() or note_path.read_text(encoding="utf-8") != note_text:
            raise RuntimeError("Uninstall modified or removed user note")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and verify a clean Vesper release ZIP.")
    parser.add_argument("--version", default=None, help="Release version (defaults to VERSION file)")
    parser.add_argument("--out-dir", default="dist", help="Output directory (default: dist)")
    parser.add_argument("--smoke-test", action="store_true", help="Verify checksum and run zero-install smoke test")
    args = parser.parse_args()

    version = (args.version or (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()).lstrip("v")
    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = REPO_ROOT / out_dir

    zip_path, sums_path = build_release(version, out_dir)
    print(f"Built {zip_path.relative_to(REPO_ROOT)} ({zip_path.stat().st_size} bytes)")
    print(f"Checksums: {sums_path.read_text(encoding='utf-8').strip()}")
    if args.smoke_test:
        smoke_test(zip_path, sums_path, version)
        print("Release smoke test: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
