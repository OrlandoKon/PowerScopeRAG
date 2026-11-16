import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from pipeline import ingest_image_regulations as ingest


class ImageRegulationImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lexical = self.root / "chunks.jsonl"
        self.original = json.dumps({"source": "existing.md"}) + "\n"
        self.lexical.write_text(self.original, encoding="utf-8")
        self.chunks = [{
            "source": "new.md", "chunk_idx": 0,
            "content": "Searchable body", "doc_type": "regulation",
        }]
        for name, value in (
            ("CHUNKS_FILE", self.lexical),
            ("OCR_ROOT", self.root / "ocr"),
        ):
            mock = patch.object(ingest, name, value)
            mock.start()
            self.addCleanup(mock.stop)

    @patch.object(ingest.subprocess, "run")
    def test_commits_lexical_only_after_both_isolated_indexers_succeed(self, run):
        ingest.commit_batch(self.chunks)
        self.assertEqual(2, run.call_count)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertNotIn("--structured", commands[0])
        self.assertIn("--structured", commands[1])
        self.assertIn(ingest.COLLECTION_NAME, commands[0])
        self.assertIn(ingest.STRUCTURED_COLLECTION_NAME, commands[1])
        rows = [json.loads(line) for line in self.lexical.read_text().splitlines()]
        self.assertEqual(["existing.md", "new.md"], [r["source"] for r in rows])
        self.assertFalse((self.root / "regulation_image_pending_chunks.jsonl").exists())

    @patch.object(ingest.time, "sleep")
    @patch.object(ingest.subprocess, "run")
    def test_indexer_failure_retains_batch_without_advancing_lexical_checkpoint(self, run, sleep):
        failure = subprocess.CalledProcessError(-11, ["indexer"])
        run.side_effect = [None, failure, failure, failure]
        with self.assertRaises(subprocess.CalledProcessError):
            ingest.commit_batch(self.chunks)
        self.assertEqual(self.original, self.lexical.read_text())
        pending = self.root / "regulation_image_pending_chunks.jsonl"
        self.assertEqual(self.chunks, [json.loads(line) for line in pending.read_text().splitlines()])
        self.assertEqual(2, sleep.call_count)

    @patch.object(ingest.time, "sleep")
    @patch.object(ingest.subprocess, "run")
    def test_transient_indexer_failure_is_retried(self, run, sleep):
        run.side_effect = [subprocess.CalledProcessError(-11, ["indexer"]), None, None]
        ingest.commit_batch(self.chunks)
        self.assertEqual(3, run.call_count)
        sleep.assert_called_once_with(5)

    def test_ocr_reuses_page_checkpoints_and_sample_text(self):
        images = [Path("page_001.png"), Path("page_002.png")]
        cache = self.root / "ocr" / "DLT1-2020"
        sample = self.root / "samples" / "DLT1-2020"
        cache.mkdir(parents=True)
        sample.mkdir(parents=True)
        (cache / "page_001.txt").write_text("cached page", encoding="utf-8")
        (sample / "page_002.txt").write_text("sample page", encoding="utf-8")
        with patch.object(ingest, "SAMPLE_ROOT", self.root / "samples"):
            texts = ingest.ocr_pages({"standard_id": "DLT1-2020"}, images, None)
        self.assertEqual(["cached page", "sample page"], texts)
        self.assertEqual("sample page", (cache / "page_002.txt").read_text())


if __name__ == "__main__":
    unittest.main()
