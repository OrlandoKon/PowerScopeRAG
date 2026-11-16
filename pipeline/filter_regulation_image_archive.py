"""Keep image-only standards absent from the current regulation corpus."""

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unicodedata

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import DOC_DIR

ARCHIVE_IMAGE_ROOT = "pdf/继电保护标准体系(2026版)_75%"
_PAGE_NAME = re.compile(r"page_\d+\.png$", re.IGNORECASE)
_STANDARD_ID = re.compile(
    r"^((?:IECIEEE|IEC|QGDW|DLT|GBT|GBZ|GB|NBT|JBT|YDT|DB\d+T)"
    r"\d+(?:[.-]\d+)*-\d{4})"
)
_BARE_GBT = re.compile(r"^(\d+(?:\.\d+)*-\d{4})-GBT-E-\d+", re.IGNORECASE)


def standard_id(name: str) -> str | None:
    name = re.sub(r"\.(?:pdf|md)$", "", name, flags=re.IGNORECASE)
    name = unicodedata.normalize("NFKC", name.upper())
    name = name.replace("—", "-").replace("－", "-")
    name = re.sub(r"[\s_+/]", "", name)
    match = _STANDARD_ID.match(name)
    if match:
        return match.group(1)
    match = _BARE_GBT.match(name)
    return "GBT" + match.group(1) if match else None


def archive_folders(archive: Path) -> Counter[str]:
    listing = subprocess.run(
        ["7z", "l", "-slt", str(archive)],
        check=True, capture_output=True, text=True,
    ).stdout
    folders: Counter[str] = Counter()
    prefix = ARCHIVE_IMAGE_ROOT + "/"
    for line in listing.splitlines():
        if not line.startswith("Path = "):
            continue
        path = line[7:]
        if path.startswith(prefix) and _PAGE_NAME.fullmatch(path.rsplit("/", 1)[-1]):
            folders[path.rsplit("/", 1)[0]] += 1
    return folders


def select_new_folders(
    folders: Counter[str], existing_ids: set[str],
) -> tuple[list[dict], list[dict], list[dict], list[str]]:
    grouped: dict[str, list[tuple[str, int]]] = defaultdict(list)
    unparsed = []
    for folder, page_count in folders.items():
        identity = standard_id(folder.rsplit("/", 1)[-1])
        if identity is None:
            unparsed.append(folder)
        else:
            grouped[identity].append((folder, page_count))

    selected, existing, internal_duplicates = [], [], []
    for identity, candidates in sorted(grouped.items()):
        candidates.sort(key=lambda item: (-item[1], item[0]))
        chosen = candidates[0]
        row = {"standard_id": identity, "folder": chosen[0], "pages": chosen[1]}
        if identity in existing_ids:
            existing.append(row)
        else:
            selected.append(row)
        if len(candidates) > 1:
            internal_duplicates.append({
                "standard_id": identity,
                "kept": chosen[0],
                "excluded": [folder for folder, _ in candidates[1:]],
            })
    return selected, existing, internal_duplicates, sorted(unparsed)


def copy_selected(selected: list[dict], extracted: Path, output: Path) -> None:
    for number, row in enumerate(selected, 1):
        relative = Path(row["folder"]).relative_to(ARCHIVE_IMAGE_ROOT)
        source = extracted / row["folder"]
        destination = output / relative
        if not source.is_dir():
            raise FileNotFoundError(source)
        if destination.exists():
            actual = sum(1 for _ in destination.glob("page_*.png"))
            if actual != row["pages"]:
                raise RuntimeError(f"Existing folder is incomplete: {destination}")
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        stage = destination.with_name(destination.name + ".copying")
        shutil.copytree(source, stage, dirs_exist_ok=True)
        actual = sum(1 for _ in stage.glob("page_*.png"))
        if actual != row["pages"]:
            raise RuntimeError(f"Copied only {actual}/{row['pages']} pages: {stage}")
        os.rename(stage, destination)
        if number % 25 == 0 or number == len(selected):
            print(f"Copied standards: {number}/{len(selected)}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, default=ROOT / "pdf.7z")
    parser.add_argument(
        "--output", type=Path,
        default=DOC_DIR / "inbox" / "regulations_images_unique",
    )
    parser.add_argument(
        "--report", type=Path,
        default=ROOT / "data" / "regulation_image_dedup_report.json",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    folders = archive_folders(args.archive)
    existing_files = list((DOC_DIR / "inbox" / "regulations").glob("*.pdf"))
    existing_files += list((DOC_DIR / "regulations").glob("*.md"))
    existing_ids = {identity for path in existing_files
                    if (identity := standard_id(path.name)) is not None}
    selected, existing, duplicates, unparsed = select_new_folders(
        folders, existing_ids,
    )
    print(
        f"Image folders: {len(folders)}; existing standards: {len(existing)}; "
        f"internal duplicate folders: {sum(len(group['excluded']) for group in duplicates)}; "
        f"new standards: {len(selected)}; unparsed: {len(unparsed)}",
        flush=True,
    )
    if unparsed:
        raise RuntimeError("Unparsed standard folders must be reviewed before extraction")
    if args.dry_run:
        return

    extracted = Path("/tmp/powerscope_regulation_image_dedup")
    subprocess.run(
        ["7z", "x", "-y", f"-o{extracted}", str(args.archive),
         ARCHIVE_IMAGE_ROOT + "/*"],
        check=True, stdout=subprocess.DEVNULL,
    )
    copy_selected(selected, extracted, args.output)

    report = {
        "archive": str(args.archive),
        "output": str(args.output),
        "image_folders": len(folders),
        "existing_standard_count": len(existing),
        "internal_duplicate_folder_count": sum(
            len(group["excluded"]) for group in duplicates
        ),
        "new_standard_count": len(selected),
        "new_standards": selected,
        "excluded_existing": existing,
        "excluded_internal_duplicates": duplicates,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.report.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, args.report)
    print(f"Done. Unique standards: {len(selected)}; report: {args.report}", flush=True)


if __name__ == "__main__":
    main()
