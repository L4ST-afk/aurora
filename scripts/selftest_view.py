#!/usr/bin/env python3
"""天明渡只读 GUI 的显示逻辑回归；不启动浏览器、不改真实仓库。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import aurora_view


class ViewLogicTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aurora-view-test-")
        self.repo = Path(self.tmp.name)
        self.directory = self.repo / ".aurora" / "tasks" / "demo"
        self.evidence = self.directory / "evidence"
        self.evidence.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_elapsed_counts_all_external_ledger_stages(self):
        (self.evidence / "loop.jsonl").write_text(
            json.dumps({"elapsed": {"step": 5}}) + "\n",
            encoding="utf-8",
        )
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo"}]}), encoding="utf-8",
        )
        (self.directory / "task.json").write_text(
            json.dumps({"id": "demo", "state": "ready_to_commit"}), encoding="utf-8",
        )
        rows = [
            {"stage": "implement", "elapsed_seconds": 5},
            {"stage": "review", "elapsed_seconds": 7},
            {"stage": "goal", "elapsed_seconds": 2},
        ]
        (self.evidence / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8",
        )
        result = aurora_view.collect_state(self.repo)["tasks"][0]
        self.assertEqual(result["elapsed"], 14.0)

    def test_bad_receipt_is_reported_not_rendered_as_empty(self):
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo"}]}), encoding="utf-8",
        )
        (self.evidence / "receipt.json").write_text("{broken", encoding="utf-8")
        result = aurora_view.collect_state(self.repo)["tasks"][0]
        self.assertTrue(any("receipt.json" in item for item in result["read_errors"]))

    def test_font_is_internal(self):
        self.assertEqual(aurora_view.DEFAULT_FONT.parent.parent, aurora_view.SKILL_ROOT / "assets")
        self.assertTrue(aurora_view.DEFAULT_FONT.is_file())
        self.assertGreater(aurora_view.DEFAULT_FONT.stat().st_size, 100000)
    def test_pending_card_marks_previous_receipt_as_history(self):
        (self.repo / ".aurora" / "tasks.json").write_text(
            json.dumps({"tasks": [{"id": "demo"}]}), encoding="utf-8",
        )
        (self.directory / "task.json").write_text(
            json.dumps({"id": "demo", "state": "pending"}), encoding="utf-8",
        )
        (self.evidence / "receipt.json").write_text(
            json.dumps({"state": "ready_to_commit", "attempts_used": 2, "cost_measured": 0.3}),
            encoding="utf-8",
        )
        result = aurora_view.collect_state(self.repo)["tasks"][0]
        self.assertTrue(result["evidence_stale"])
        self.assertEqual(result["receipt_state"], "ready_to_commit")

    def test_auto_open_reuses_repo_and_opens_once(self):
        with patch.object(aurora_view, "_probe_view", return_value={"repo": str(self.repo)}), \
                patch.object(aurora_view.webbrowser, "open", return_value=True) as opened:
            url = aurora_view.ensure_view(self.repo, "demo")
        self.assertEqual(url, "http://127.0.0.1:8765/?task=demo")
        opened.assert_called_once_with(url, new=2)

    def test_explicit_disable_does_not_open_or_start(self):
        with patch.dict(os.environ, {"AURORA_VIEW": "0"}), \
                patch.object(aurora_view.webbrowser, "open") as opened, \
                patch.object(aurora_view.subprocess, "Popen") as spawned:
            self.assertIsNone(aurora_view.ensure_view(self.repo, "demo"))
        opened.assert_not_called()
        spawned.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
