"""OCR and index the standards selected by the image archive dedup report.

The job is resumable at page and indexing-batch boundaries. The image archive
remains the source of truth; extracted text is only a searchable derivative.
"""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import CHUNKS_FILE, CLEAN_DIR, COLLECTION_NAME, DOC_DIR, STRUCTURED_COLLECTION_NAME
from pipeline.chunk import chunk_document
from pipeline.clean import clean_common, clean_regulation
from pipeline.ingest_archive_regulations import init_ocr, recognize_page

IMAGE_ROOT = DOC_DIR / "inbox" / "regulations_images_unique"
ARCHIVE_PREFIX = Path("pdf/继电保护标准体系(2026版)_75%")
OCR_ROOT = ROOT / "data" / "regulation_image_ocr_pages"
SAMPLE_ROOT = ROOT / "tests" / "reports" / "ocr_image_sample_20261102"
REPORT = ROOT / "data" / "regulation_image_import_report.json"


def atomic_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(value, encoding="utf-8")
    os.replace(temporary, path)


def images_for(row: dict) -> tuple[Path, list[Path]]:
    folder = IMAGE_ROOT / Path(row["folder"]).relative_to(ARCHIVE_PREFIX)
    images = sorted(folder.glob("page_*.png"))
    if len(images) != row["pages"]:
        raise RuntimeError(f"Incomplete image folder: {folder} ({len(images)}/{row['pages']})")
    return folder, images


def ocr_pages(row: dict, images: list[Path], pool: ProcessPoolExecutor) -> list[str]:
    folder = OCR_ROOT / row["standard_id"]
    folder.mkdir(parents=True, exist_ok=True)
    sample = SAMPLE_ROOT / row["standard_id"]
    jobs = {}
    for image in images:
        target = folder / f"{image.stem}.txt"
        if target.exists():
            continue
        sample_text = sample / target.name
        if sample_text.exists():
            shutil.copyfile(sample_text, target)
        else:
            jobs[pool.submit(recognize_page, image)] = target
    for future in as_completed(jobs):
        target = jobs[future]
        atomic_text(target, future.result())
    return [(folder / f"{image.stem}.txt").read_text(encoding="utf-8") for image in images]


def prepare_document(row: dict, images: list[Path], pool: ProcessPoolExecutor) -> list[dict]:
    source = Path(row["folder"]).name + ".md"
    raw = "\n\n".join(ocr_pages(row, images, pool))
    atomic_text(DOC_DIR / "regulations" / source, raw)
    cleaned = clean_common(clean_regulation(raw))
    if len(cleaned) < 500:
        raise ValueError(f"Insufficient OCR body: {source} ({len(cleaned)} chars)")
    chunks = chunk_document(cleaned, source, "regulation")
    if not chunks:
        raise ValueError(f"No searchable chunks: {source}")
    atomic_text(CLEAN_DIR / "regulations" / source, cleaned)
    relative_images = str(Path(row["folder"]).relative_to(ARCHIVE_PREFIX))
    for chunk in chunks:
        chunk["extraction_method"] = "rapidocr_image"
        chunk["source_image_dir"] = relative_images
    return chunks


def existing_sources() -> set[str]:
    if not CHUNKS_FILE.exists():
        return set()
    with CHUNKS_FILE.open(encoding="utf-8") as handle:
        return {json.loads(line)["source"] for line in handle if line.strip()}


def commit_batch(chunks: list[dict]) -> None:
    batch_file = OCR_ROOT.parent / "regulation_image_pending_chunks.jsonl"
    atomic_text(batch_file, "".join(
        json.dumps(chunk, ensure_ascii=False) + "\n" for chunk in chunks
    ))
    # Isolate native CUDA/model initialization between the two collections.
    # A failed child leaves the batch and page checkpoints ready for a retry.
    for collection, structured in (
        (COLLECTION_NAME, False),
        (STRUCTURED_COLLECTION_NAME, True),
    ):
        command = [
            sys.executable, "-u", str(ROOT / "pipeline" / "embed.py"),
            "--chunks", str(batch_file), "--collection", collection,
        ]
        if structured:
            command.append("--structured")
        for attempt in range(3):
            try:
                subprocess.run(command, cwd=ROOT, check=True)
                break
            except subprocess.CalledProcessError:
                if attempt == 2:
                    raise
                print(f"Retrying {collection}: {attempt + 1}/2", flush=True)
                time.sleep(5)
        print(f"Indexed {collection}: {len(chunks)} chunks", flush=True)
    temporary = CHUNKS_FILE.with_name(CHUNKS_FILE.name + ".tmp")
    with CHUNKS_FILE.open("rb") as source, temporary.open("wb") as target:
        shutil.copyfileobj(source, target)
        for chunk in chunks:
            target.write((json.dumps(chunk, ensure_ascii=False) + "\n").encode("utf-8"))
    os.replace(temporary, CHUNKS_FILE)
    batch_file.unlink()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--catalog", type=Path,
        default=ROOT / "data" / "regulation_image_dedup_report.json",
    )
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--batch-docs", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.workers < 1 or args.batch_docs < 1:
        parser.error("--workers and --batch-docs must be positive")

    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    rows = catalog["new_standards"]
    if len({row["standard_id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate standard IDs in dedup catalog")
    selected = [(row, images_for(row)[1]) for row in rows]
    print(f"Selected: {len(selected)} standards, "
          f"{sum(len(images) for _, images in selected)} pages", flush=True)
    if args.dry_run:
        return

    existing = existing_sources()
    completed = []
    failed = []
    pending = []
    pending_sources = []
    new_chunks = 0

    def write_report(status: str) -> None:
        indexed = sum(Path(row["folder"]).name + ".md" in existing for row in rows)
        atomic_text(REPORT, json.dumps({
            "status": status,
            "selected_standards": len(rows),
            "indexed_this_run": completed,
            "failed": failed,
            "new_chunks_this_run": new_chunks,
            "already_indexed": indexed,
            "remaining_standards": len(rows) - indexed - len(failed),
        }, ensure_ascii=False, indent=2))

    def flush() -> None:
        nonlocal new_chunks
        if not pending:
            return
        commit_batch(pending)
        new_chunks += len(pending)
        completed.extend(pending_sources)
        existing.update(pending_sources)
        pending.clear()
        pending_sources.clear()
        write_report("running")
        print(f"Committed: {len(completed)} new standards, "
              f"{new_chunks} chunks; {len(failed)} skipped", flush=True)

    write_report("running")
    try:
        with ProcessPoolExecutor(max_workers=args.workers, initializer=init_ocr) as pool:
            for number, (row, images) in enumerate(selected, 1):
                source = Path(row["folder"]).name + ".md"
                if source in existing:
                    continue
                try:
                    chunks = prepare_document(row, images, pool)
                except ValueError as exc:
                    failed.append({"standard_id": row["standard_id"], "reason": str(exc)})
                    write_report("running")
                    print(f"[{number}/{len(rows)}] SKIP {exc}", flush=True)
                    continue
                pending.extend(chunks)
                pending_sources.append(source)
                print(f"[{number}/{len(rows)}] OCR {source}: "
                      f"{len(images)} pages, {len(chunks)} chunks", flush=True)
                if len(pending_sources) >= args.batch_docs:
                    flush()
            flush()
    except Exception:
        write_report("failed")
        raise

    subprocess.run(["systemctl", "restart", "powerscoperag.service"], check=True)
    write_report("completed_with_skips" if failed else "completed")
    print(f"DONE: {len(completed)} new standards, {new_chunks} chunks; "
          f"{len(failed)} skipped. Report: {REPORT}", flush=True)


if __name__ == "__main__":
    main()
