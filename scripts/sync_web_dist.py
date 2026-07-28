from __future__ import annotations

import argparse
import hashlib
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "web" / "dist"
TARGET = ROOT / "src" / "semigrate" / "web_dist"


def tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail when packaged assets differ from the latest Vite build.",
    )
    args = parser.parse_args()
    if not SOURCE.is_dir():
        raise SystemExit("web/dist is missing; run `npm run build` in web/")
    if args.check:
        if not TARGET.is_dir() or tree_hash(SOURCE) != tree_hash(TARGET):
            raise SystemExit("Packaged web assets are stale; run scripts/sync_web_dist.py")
        print(f"web assets synced: {tree_hash(TARGET)}")
        return 0
    temporary = TARGET.with_name(f".{TARGET.name}.tmp")
    if temporary.exists():
        shutil.rmtree(temporary)
    shutil.copytree(SOURCE, temporary)
    if TARGET.exists():
        shutil.rmtree(TARGET)
    temporary.replace(TARGET)
    print(f"packaged web assets: {tree_hash(TARGET)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
