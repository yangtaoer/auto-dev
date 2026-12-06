from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class LocalKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sessions = self.root / "sessions"
        self.archive = self.root / "archived_sessions"
        self.sessions.mkdir()
        self.archive.mkdir()

    @staticmethod
    def append(path, item):
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")

    def test_incremental_search_reads_active_and_archived_messages_only(self):
        from app.services.qa_history import CodexHistory

        for name, folder in [("active", self.sessions), ("history", self.archive)]:
            path = folder / f"{name}.jsonl"
            self.append(path, {"type": "session_meta", "payload": {"id": name, "cwd": str(self.root)}})
            self.append(self.root / "session_index.jsonl", {"id": name, "thread_name": name})
            self.append(path, {"type": "response_item", "payload": {
                "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "回执验收蓝图 " + name}],
            }})
            self.append(path, {"type": "response_item", "payload": {
                "type": "function_call_output", "output": "隐藏执行记录",
            }})
        search = CodexHistory(self.root, self.root / "index.sqlite")
        self.assertEqual({item["title"] for item in search.search(["回执验收蓝图"], limit=6)}, {"active", "history"})
        self.assertEqual(search.search(["隐藏执行记录"], limit=6), [])
        self.append(self.sessions / "active.jsonl", {"type": "event_msg",
                    "payload": {"type": "user_message", "message": "新增异常说明"}})
        self.assertEqual(search.search(["新增异常说明"], limit=6)[0]["title"], "active")
        self.assertEqual(search.workspaces(), [self.root])

    def test_local_file_lookup_keeps_line_evidence_and_private_boundaries(self):
        from app.services.qa_files import read_file, search_files

        workspace = self.root / "workspace"
        workspace.mkdir()
        valid = workspace / "logic.py"
        valid.write_text("# QA 回执流程\nvalue = '异常记录'\n", encoding="utf-8")
        hidden = workspace / ".env.backend"
        hidden.write_text("KEY=仅测试占位\n", encoding="utf-8")
        source = read_file(str(valid), [workspace], [], start=2)
        self.assertIn("第 2 行", source["locator"])
        self.assertIn("异常记录", source["body"])
        with self.assertRaises(ValueError):
            read_file(str(hidden), [workspace], [])
        with self.assertRaises(ValueError):
            read_file(str(self.root / "outside.py"), [workspace], [])
        self.assertEqual(search_files(["异常记录"], [workspace], limit=1)[0]["title"], valid.name)
        self.assertFalse(search_files(["仅测试占位"], [workspace], limit=1))

    def test_dm7_proxy_forwards_bounded_read_calls_and_scrubs_column_values(self):
        from app.services.qa_research import Dm7Read

        dm7 = Dm7Read()
        dm7.process = object()
        payload = {
            "content": [{"type": "text", "text": json.dumps({
                "columns": [{"name": "STATE"}, {"name": "PASSWORD"}],
                "rows": [["done", "private-fixture"]],
            })}],
        }
        with patch.object(dm7, "_exchange", return_value=payload) as exchange:
            with self.assertRaises(ValueError):
                dm7.call("dm7_execute", {"sql": "DROP TABLE t"})
            result = dm7.call("dm7_query", {"sql": "SELECT STATE FROM t", "maxRows": 100000})
        request = exchange.call_args.args[1]
        self.assertEqual(request["arguments"]["maxRows"], 80)
        self.assertIn("done", result)
        self.assertNotIn("private-fixture", result)
