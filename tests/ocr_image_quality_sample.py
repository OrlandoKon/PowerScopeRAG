"""OCR a small, explicitly selected set of image-only standards for review."""

from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.ingest_archive_regulations import init_ocr, recognize_page

STANDARD_IDS = (
    "DLT736-2021",
    "DLT2057-2019",
    "NBT42166-2018",
    "GBZ40680-2021",
    "QGDW10639-2022",
)
IMAGE_ROOT = ROOT / "doc" / "inbox" / "regulations_images_unique"
OUTPUT_ROOT = ROOT / "tests" / "reports" / "ocr_image_sample_20261102"


def main() -> None:
    catalog = json.loads(
        (ROOT / "data" / "regulation_image_dedup_report.json").read_text(
            encoding="utf-8",
        )
    )
    selected = {row["standard_id"]: row for row in catalog["new_standards"]}
    if any(identity not in selected for identity in STANDARD_IDS):
        raise ValueError("Sample ID missing from deduplicated image catalog")

    jobs = {}
    pages_by_standard = {}
    with ProcessPoolExecutor(max_workers=4, initializer=init_ocr) as pool:
        for identity in STANDARD_IDS:
            row = selected[identity]
            relative = Path(row["folder"]).relative_to(
                "pdf/继电保护标准体系(2026版)_75%",
            )
            images = sorted((IMAGE_ROOT / relative).glob("page_*.png"))
            if len(images) != row["pages"]:
                raise RuntimeError(f"Incomplete images for {identity}")
            pages_by_standard[identity] = images
            target_dir = OUTPUT_ROOT / identity
            target_dir.mkdir(parents=True, exist_ok=True)
            for image in images:
                target = target_dir / f"{image.stem}.txt"
                if not target.exists():
                    jobs[pool.submit(recognize_page, image)] = target
        print(f"OCR pages remaining: {len(jobs)}", flush=True)
        for number, future in enumerate(as_completed(jobs), 1):
            target = jobs[future]
            temporary = target.with_suffix(".tmp")
            temporary.write_text(future.result(), encoding="utf-8")
            os.replace(temporary, target)
            if number % 20 == 0 or number == len(jobs):
                print(f"OCR progress: {number}/{len(jobs)}", flush=True)

    results = []
    for identity in STANDARD_IDS:
        row = selected[identity]
        images = pages_by_standard[identity]
        target_dir = OUTPUT_ROOT / identity
        texts = [
            (target_dir / f"{image.stem}.txt").read_text(encoding="utf-8")
            for image in images
        ]
        (target_dir / "full.md").write_text(
            "\n\n".join(
                f"## 第 {number} 页\n\n{text}"
                for number, text in enumerate(texts, 1)
            ),
            encoding="utf-8",
        )
        lengths = [len(re.sub(r"\s+", "", text)) for text in texts]
        results.append({
            "standard_id": identity,
            "folder": row["folder"],
            "pages": len(images),
            "text_chars": sum(lengths),
            "empty_pages": [number for number, length in enumerate(lengths, 1)
                            if length < 10],
            "median_page_chars": sorted(lengths)[len(lengths) // 2],
            "text_file": str(target_dir / "full.md"),
        })
    report = OUTPUT_ROOT / "report.json"
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Complete: {sum(row['pages'] for row in results)} pages; {report}", flush=True)


if __name__ == "__main__":
    main()
