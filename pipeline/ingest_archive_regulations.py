"""Resume the 2026-10 archive regulation import from an explicit manifest.

The archive contains short preview PDFs and, for some standards, complete page
images. Rebuild those PDFs, OCR the page images with checkpoints, then add only
validated new documents to the existing lexical and vector indexes.
"""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import fitz

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import CHUNKS_FILE, CLEAN_DIR, DOC_DIR
from pipeline.chunk import chunk_document
from pipeline.clean import clean_common, clean_regulation
from config import COLLECTION_NAME, STRUCTURED_COLLECTION_NAME


def standard_id(name: str) -> str:
    compact = re.sub(r"[\s_+]", "", name)
    match = re.match(r"((?:DLT|GBT|GBZ|GB|NBT|QGDW|JBT)\d+(?:\.\d+)*-\d{4})", compact)
    return match.group(1) if match else ""


_engine = None


def init_ocr() -> None:
    global _engine
    from rapidocr_onnxruntime import RapidOCR

    _engine = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)


def recognize_page(image: Path) -> str:
    result, _ = _engine(str(image))
    return "\n".join(item[1] for item in result or [])


def rebuild_pdf(pdf: Path, images: list[Path]) -> None:
    backup = pdf.parent / "previews" / pdf.name
    if backup.exists():
        return
    output = pdf.with_suffix(".rebuild.tmp.pdf")
    document = fitz.open()
    try:
        for image in images:
            page = document.new_page(width=595, height=842)
            page.insert_image(page.rect, filename=str(image), keep_proportion=True)
        document.save(output, garbage=3, deflate=True)
    finally:
        document.close()
    with fitz.open(output) as check:
        if len(check) != len(images):
            raise RuntimeError(f"Incomplete rebuilt PDF: {pdf}")
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pdf, backup)
    os.replace(output, pdf)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    names = json.loads(args.manifest.read_text(encoding="utf-8"))
    if len(names) != 56 or len(set(names)) != 56:
        raise ValueError("Expected exactly 56 distinct PDF names in the manifest")

    image_dirs = {
        standard_id(path.name): path
        for path in args.images.glob("*/*") if path.is_dir()
    }
    inbox = DOC_DIR / "inbox" / "regulations"
    recovered: dict[str, list[Path]] = {}
    cached_recovered = 0
    incomplete: list[str] = []
    for name in names:
        pdf = inbox / name
        if not pdf.is_file():
            raise FileNotFoundError(pdf)
        image_dir = image_dirs.get(standard_id(name))
        images = sorted(image_dir.glob("page_*.png")) if image_dir else []
        with fitz.open(pdf) as document:
            pages = len(document)
        backup = pdf.parent / "previews" / name
        if backup.exists() and not images:
            source = DOC_DIR / "regulations" / (pdf.stem + ".md")
            if not source.is_file() or source.stat().st_size < 500:
                raise RuntimeError(f"Recovery images and converted text missing: {name}")
            cached_recovered += 1
            continue
        should_recover = backup.exists() or (
            len(images) > pages and
            (pages <= 6 or len(images) >= max(pages + 3, int(pages * 1.25)))
        )
        if should_recover:
            if not images:
                raise RuntimeError(f"Missing recovery images: {name}")
            rebuild_pdf(pdf, images)
            recovered[pdf.stem + ".md"] = images
        elif pages <= 6:
            incomplete.append(name)

    print(f"PDFs: {len(names)}; recovered from full-page images: "
          f"{len(recovered) + cached_recovered}; "
          f"preview-only without full text: {len(incomplete)}", flush=True)

    checkpoints = ROOT / "data" / "archive_regulation_ocr_pages"
    jobs = {}
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_ocr) as pool:
        for source, images in recovered.items():
            folder = checkpoints / Path(source).stem
            folder.mkdir(parents=True, exist_ok=True)
            for number, image in enumerate(images, 1):
                target = folder / f"{number:04d}.txt"
                if not target.exists():
                    jobs[pool.submit(recognize_page, image)] = target
        print(f"OCR pages remaining: {len(jobs)}", flush=True)
        for number, future in enumerate(as_completed(jobs), 1):
            target = jobs[future]
            value = future.result()
            temp = target.with_suffix(".tmp")
            temp.write_text(value, encoding="utf-8")
            os.replace(temp, target)
            if number % 25 == 0 or number == len(jobs):
                print(f"OCR progress: {number}/{len(jobs)}", flush=True)

    for source, images in recovered.items():
        folder = checkpoints / Path(source).stem
        pages = [(folder / f"{number:04d}.txt").read_text(encoding="utf-8")
                 for number in range(1, len(images) + 1)]
        (DOC_DIR / "regulations" / source).write_text(
            "\n\n".join(pages), encoding="utf-8",
        )

    existing = {json.loads(line)["source"] for line in CHUNKS_FILE.open(encoding="utf-8")}
    new_chunks = []
    ready = []
    for name in names:
        if name in incomplete:
            continue
        source = Path(name).stem + ".md"
        if source in existing:
            continue
        raw = (DOC_DIR / "regulations" / source).read_text(encoding="utf-8")
        cleaned = clean_common(clean_regulation(raw))
        if len(cleaned) < 500:
            incomplete.append(name)
            print(f"Skipping insufficient body: {name} ({len(cleaned)} chars)", flush=True)
            continue
        destination = CLEAN_DIR / "regulations" / source
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(cleaned, encoding="utf-8")
        chunks = chunk_document(cleaned, source, "regulation")
        if not chunks:
            incomplete.append(name)
            continue
        new_chunks.extend(chunks)
        ready.append(source)
    print(f"Validated new sources: {len(ready)}; chunks: {len(new_chunks)}", flush=True)

    if new_chunks:
        from pipeline.embed import build_collection

        for collection, structured in (
            (COLLECTION_NAME, False), (STRUCTURED_COLLECTION_NAME, True),
        ):
            build_collection(new_chunks, collection_name=collection, structured=structured)
            print(f"Indexed {collection}", flush=True)
        temp = CHUNKS_FILE.with_suffix(".jsonl.tmp")
        with CHUNKS_FILE.open("rb") as source_file, temp.open("wb") as target:
            shutil.copyfileobj(source_file, target)
            for chunk in new_chunks:
                target.write((json.dumps(chunk, ensure_ascii=False) + "\n").encode("utf-8"))
        os.replace(temp, CHUNKS_FILE)

    report = ROOT / "data" / "archive_regulation_import_report.json"
    report.write_text(json.dumps({
        "requested": len(names), "indexed_sources": ready,
        "incomplete": incomplete, "new_chunks": len(new_chunks),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    subprocess.run(["systemctl", "restart", "powerscoperag.service"], check=True)
    print(f"DONE: {len(ready)} new sources, {len(new_chunks)} chunks; "
          f"{len(incomplete)} incomplete PDFs. Report: {report}", flush=True)


if __name__ == "__main__":
    main()
