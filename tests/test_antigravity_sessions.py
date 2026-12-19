import contextlib
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/live-board/scripts"))

from adapters import antigravity_projects, session_project_path
from server import Board, create_server, project_configs


ABSOLUTE_ROOT = "C:/" if os.name == "nt" else "/"


def workspace_uri(path_value):
    normalized = path_value.replace("\\", "/")
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    return "file://" + normalized.replace(":", "%3A")


class AntigravitySessionsTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "tmp").mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "antigravity"
        self.source.mkdir()
        self.db_path = self.source / "conversation_summaries.db"
        self.project = {
            "id": "antigravity",
            "name": "Antigravity",
            "adapter": "antigravity-sessions",
            "source": str(self.source),
        }
        self.now = datetime.now(timezone.utc)
        self._init_db()

    def _init_db(self):
        with contextlib.closing(sqlite3.connect(self.db_path)) as con, con:
            con.execute(
                """
                CREATE TABLE conversation_summaries (
                    conversation_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT "",
                    preview TEXT NOT NULL DEFAULT "",
                    step_count INTEGER NOT NULL DEFAULT 0,
                    last_modified_time TEXT NOT NULL,
                    workspace_uris TEXT NOT NULL DEFAULT "",
                    status TEXT NOT NULL DEFAULT "",
                    source TEXT NOT NULL DEFAULT "",
                    project_id TEXT NOT NULL DEFAULT "",
                    agent_name TEXT NOT NULL DEFAULT "",
                    parent_conversation_id TEXT NOT NULL DEFAULT "",
                    nesting_depth INTEGER NOT NULL DEFAULT 0,
                    battle_id TEXT NOT NULL DEFAULT "",
                    winning_conversation_id TEXT NOT NULL DEFAULT "",
                    not_fully_idle INTEGER NOT NULL DEFAULT 0,
                    killed INTEGER NOT NULL DEFAULT 0,
                    last_user_input_time TEXT NOT NULL DEFAULT ""
                )
                """
            )

    def insert_conversation(self, cid, **fields):
        row = {
            "conversation_id": cid,
            "title": "",
            "preview": "",
            "step_count": 10,
            "last_modified_time": self.now.strftime("%Y-%m-%d %H:%M:%S.%f") + "0+00:00",
            "workspace_uris": "",
            "status": "CASCADE_RUN_STATUS_IDLE",
            "source": "",
            "project_id": "",
            "agent_name": "",
            "parent_conversation_id": "",
            "nesting_depth": 0,
            "not_fully_idle": 0,
            "killed": 0,
            "last_user_input_time": self.now.isoformat(),
            **fields,
        }
        with contextlib.closing(sqlite3.connect(self.db_path)) as con, con:
            con.execute(
                """
                INSERT OR REPLACE INTO conversation_summaries (
                    conversation_id, title, preview, step_count, last_modified_time,
                    workspace_uris, status, source, project_id, agent_name,
                    parent_conversation_id, nesting_depth, not_fully_idle, killed,
                    last_user_input_time
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["conversation_id"], row["title"], row["preview"], row["step_count"],
                    row["last_modified_time"], row["workspace_uris"], row["status"], row["source"],
                    row["project_id"], row["agent_name"], row["parent_conversation_id"],
                    row["nesting_depth"], row["not_fully_idle"], row["killed"],
                    row["last_user_input_time"],
                ),
            )

    def write_transcript(self, cid, entries):
        logs_dir = self.source / "brain" / cid / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        payload = "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries) + "\n"
        (logs_dir / "transcript.jsonl").write_text(payload, encoding="utf-8", newline="\n")

    def write_bg_task(self, cid, task_name="task-101.log", text="running\n"):
        tasks_dir = self.source / "brain" / cid / ".system_generated" / "tasks"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        path = tasks_dir / task_name
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def write_undelivered(self, cid, count=1):
        folder = self.source / "brain" / cid / ".system_generated" / "messages" / "undelivered"
        folder.mkdir(parents=True, exist_ok=True)
        for index in range(count):
            (folder / f"msg-{index}.json").write_text("{}", encoding="utf-8", newline="\n")

    def test_parent_gm_children_subagent_and_background_task_grouping(self):
        gm_id = "aaaa1111-0000-4000-8000-000000000001"
        child1 = "bbbb2222-0000-4000-8000-000000000002"
        child2 = "cccc3333-0000-4000-8000-000000000003"
        sub1 = "dddd4444-0000-4000-8000-000000000004"
        other1 = "eeee5555-0000-4000-8000-000000000005"
        other2 = "ffff6666-0000-4000-8000-000000000006"

        self.insert_conversation(
            gm_id,
            title="【ops-hub】全体統括（3子運用）",
            status="CASCADE_RUN_STATUS_IDLE",
            not_fully_idle=1,
            step_count=420,
        )
        self.insert_conversation(
            child1,
            title="【ops-hub/子】実装担当（親: aaaa1111）",
            status="CASCADE_RUN_STATUS_RUNNING",
            not_fully_idle=1,
            step_count=55,
        )
        self.insert_conversation(
            child2,
            title="【ops-hub/子】調査担当（親: aaaa1111）",
            status="CASCADE_RUN_STATUS_IDLE",
            not_fully_idle=0,
            step_count=18,
        )
        self.insert_conversation(
            sub1,
            title="",
            agent_name="verifier",
            parent_conversation_id=child1,
            nesting_depth=1,
            status="CASCADE_RUN_STATUS_RUNNING",
            not_fully_idle=1,
            step_count=7,
        )
        self.insert_conversation(other1, title="Untagged patrol one")
        self.insert_conversation(other2, title="Untagged patrol two")
        self.write_transcript(child1, [
            {"type": "USER_INPUT", "content": "<USER_REQUEST>\n実装タスク\n</USER_REQUEST>"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-hydrogen",
                "created_at": self.now.isoformat(),
                "tool_calls": [{"name": "run_command", "args": {"toolSummary": "\"Unit test execution\""}}],
            },
            {"type": "GENERIC", "content": f"Tool is running as a background task with task id: {child1}/task-101"},
        ])
        self.write_bg_task(child1, "task-101.log")
        self.write_transcript(child2, [
            {
                "type": "PLANNER_RESPONSE",
                "created_at": self.now.isoformat(),
                "tool_calls": [{"name": "ask_question", "args": {"questions": []}}],
            }
        ])
        self.write_transcript(sub1, [
            {"type": "USER_INPUT", "content": "Verify implementation details"}
        ])
        self.write_undelivered(gm_id, count=2)

        board = Board({"projects": [self.project]})
        self.assertEqual(len(board.projects), 2)
        by_name = {project.config["name"]: project for project in board.projects.values()}
        self.assertEqual(set(by_name), {"ops-hub", "antigravity（その他）"})
        state = by_name["ops-hub"]
        snapshot = state.snapshot()
        good = snapshot["last_good"]
        tasks = {task["id"]: task for task in good["rows"]["tasks"]}
        self.assertEqual(set(tasks), {"aaaa1111", "bbbb2222", "cccc3333", "dddd4444"})
        self.assertEqual((tasks["aaaa1111"]["phase"], tasks["aaaa1111"]["status"], tasks["aaaa1111"]["label"]),
                         ("親GM", "blocked", "子稼働中"))
        self.assertIn("未配信 2件", tasks["aaaa1111"]["note"])
        self.assertEqual((tasks["bbbb2222"]["phase"], tasks["bbbb2222"]["status"]), ("子セッション", "doing"))
        self.assertIn("親:aaaa1111", tasks["bbbb2222"]["note"])
        self.assertEqual((tasks["cccc3333"]["phase"], tasks["cccc3333"]["status"], tasks["cccc3333"]["label"]),
                         ("子セッション", "blocked", "質問待ち"))
        self.assertEqual((tasks["dddd4444"]["phase"], tasks["dddd4444"]["status"], tasks["dddd4444"]["title"]),
                         ("サブエージェント", "doing", "[verifier] Verify implementation details"))

        activities = {item["card"]: item for item in snapshot["activity"]["items"]}
        self.assertEqual(activities["bbbb2222"]["step"], "BGタスク task-101")
        self.assertEqual(activities["dddd4444"]["step"], "推論・実行中")
        self.assertEqual(state.summary()["owner_wait"], 1)
        self.assertTrue(state.summary()["session_active"])
        self.assertEqual(by_name["antigravity（その他）"].summary()["total"], 2)

    def test_same_folder_merges_claude_and_antigravity_sessions(self):
        ws_alpha = ABSOLUTE_ROOT + "work/alpha"
        claude_dir = self.root / "claude-sessions"
        claude_dir.mkdir()
        claude_record = {
            "schema": 1, "session_id": "claude-abc", "cwd": ws_alpha, "project": ws_alpha,
            "started_at": self.now.isoformat(), "updated_at": (self.now - timedelta(hours=1)).isoformat(),
            "ended_at": None, "waiting_for_user": False, "last_prompt": "Claude作業",
            "tasks": [{"id": "1", "text": "Claude側の実装", "status": "in_progress"}],
        }
        (claude_dir / "claude-abc.json").write_text(json.dumps(claude_record), encoding="utf-8", newline="\n")
        self.insert_conversation(
            "77777777-0000-4000-8000-000000000007",
            title="【alpha/子】Antigravity側の調査",
            status="CASCADE_RUN_STATUS_RUNNING",
            not_fully_idle=1,
        )
        claude_cfg = {"id": "claude", "name": "Claude", "adapter": "claude-sessions", "source": str(claude_dir)}
        board = Board({"projects": [claude_cfg, self.project]})
        self.assertEqual(len(board.projects), 1)
        merged = next(iter(board.projects.values()))
        self.assertEqual(merged.config["name"], "alpha")
        tasks = {t["id"]: t for t in merged.snapshot()["last_good"]["rows"]["tasks"]}
        self.assertEqual(set(tasks), {"claude-abc:1", "77777777"})
        self.assertTrue(merged.summary()["session_active"])

    def test_workspace_grouping_hidden_killed_and_secret_redaction(self):
        ws_alpha = ABSOLUTE_ROOT + "work/alpha"
        ws_beta = ABSOLUTE_ROOT + "work/beta"
        secret_token = "ghp_" + "A" * 24
        self.insert_conversation(
            "11111111-0000-4000-8000-000000000001",
            title="",
            workspace_uris=json.dumps([workspace_uri(ws_alpha)]),
            status="CASCADE_RUN_STATUS_RUNNING",
            not_fully_idle=1,
        )
        self.write_transcript("11111111-0000-4000-8000-000000000001", [
            {"type": "USER_INPUT", "content": f"Check token {secret_token} now"}
        ])
        self.insert_conversation(
            "22222222-0000-4000-8000-000000000002",
            title="Hidden workspace task",
            workspace_uris=json.dumps([workspace_uri(ws_beta)]),
        )
        self.insert_conversation(
            "33333333-0000-4000-8000-000000000003",
            title="Killed session",
            workspace_uris=json.dumps([workspace_uri(ws_alpha)]),
            killed=1,
        )
        self.insert_conversation(
            "44444444-0000-4000-8000-000000000004",
            title="Old idle session",
            last_modified_time=(self.now - timedelta(hours=72)).isoformat(),
        )
        cfg = {**self.project, "hidden": [session_project_path(ws_beta)]}
        self.assertEqual(project_configs({"projects": [cfg]}), [cfg])
        projects, _ = antigravity_projects(cfg)
        self.assertEqual(len(projects), 1)
        group_cfg, result = projects[0]
        self.assertEqual(group_cfg["name"], "alpha")
        self.assertEqual(len(result["rows"]["tasks"]), 1)
        title = result["rows"]["tasks"][0]["title"]
        self.assertNotIn(secret_token, title)
        self.assertIn("[redacted]", title)

    def test_missing_db_is_empty_and_live_db_update_emits_sse(self):
        self.db_path.unlink()
        self.assertEqual(antigravity_projects(self.project), ([], set()))
        self._init_db()
        self.insert_conversation("55555555-0000-4000-8000-000000000005", title="【proj-a】Initial task")
        httpd = create_server({"projects": [self.project]}, port=0)
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
            try:
                conn.request("GET", "/events")
                resp = conn.getresponse()
                self.assertEqual(resp.readline(), b": connected\n")
                self.assertEqual(resp.readline(), b"\n")
                self.insert_conversation(
                    "66666666-0000-4000-8000-000000000006",
                    title="【proj-b】Child task（親: 55555555）",
                    status="CASCADE_RUN_STATUS_RUNNING",
                    not_fully_idle=1,
                )
                self.assertEqual(resp.readline(), b"event: projects\n")
                resp.close()
            finally:
                conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    def test_completed_canceled_and_unstarted_session_classification(self):
        parent_id = "10101010-0000-4000-8000-000000000001"
        done_sub = "20202020-0000-4000-8000-000000000002"
        canceled_sub = "30303030-0000-4000-8000-000000000003"
        done_auto = "40404040-0000-4000-8000-000000000004"
        queued = "50505050-0000-4000-8000-000000000005"
        awaiting_reply = "60606060-0000-4000-8000-000000000006"
        interrupted_tool = "70707070-0000-4000-8000-000000000007"
        answered_question = "80808080-0000-4000-8000-000000000008"

        self.insert_conversation(parent_id, title="【proj-s】GM Parent", status="CASCADE_RUN_STATUS_RUNNING", not_fully_idle=1, step_count=100)
        self.insert_conversation(done_sub, title="", agent_name="research", parent_conversation_id=parent_id, nesting_depth=1, status="CASCADE_RUN_STATUS_IDLE", not_fully_idle=0, step_count=22)
        self.insert_conversation(canceled_sub, title="", agent_name="browser", parent_conversation_id=parent_id, nesting_depth=1, status="CASCADE_RUN_STATUS_IDLE", not_fully_idle=0, step_count=49)
        self.insert_conversation(done_auto, title="【proj-s】Hourly Check Automation", status="CASCADE_RUN_STATUS_IDLE", not_fully_idle=0, step_count=20)
        self.insert_conversation(queued, title="【proj-s】Queued empty session", status="CASCADE_RUN_STATUS_IDLE", not_fully_idle=0, step_count=0)
        self.insert_conversation(awaiting_reply, title="【proj-s】Prompt sent awaiting start", status="CASCADE_RUN_STATUS_IDLE", not_fully_idle=0, step_count=1)
        self.insert_conversation(interrupted_tool, title="【proj-s】Interrupted mid-tool", status="CASCADE_RUN_STATUS_IDLE", not_fully_idle=0, step_count=12)
        self.insert_conversation(answered_question, title="【proj-s】Question already answered", status="CASCADE_RUN_STATUS_IDLE", not_fully_idle=0, step_count=14)

        self.write_transcript(done_sub, [
            {"type": "USER_INPUT", "content": "Investigate docs"},
            {"type": "PLANNER_RESPONSE", "status": "DONE", "content": "Done investigating"},
        ])
        self.write_transcript(canceled_sub, [
            {"type": "USER_INPUT", "content": "Check UI"},
            {"type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [{"name": "webview_browser"}]},
            {"type": "GENERIC", "status": "CANCELED", "content": "Stopped"},
        ])
        self.write_transcript(done_auto, [
            {"type": "USER_INPUT", "content": "Run hourly check"},
            {"type": "PLANNER_RESPONSE", "status": "DONE", "content": "No updates"},
        ])
        self.write_transcript(awaiting_reply, [
            {"type": "USER_INPUT", "content": "Start working on patch"},
        ])
        self.write_transcript(interrupted_tool, [
            {"type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [{"name": "run_command"}]},
        ])
        self.write_transcript(answered_question, [
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "ask_question"}]},
            {"type": "USER_INPUT", "content": "Yes, proceed"},
            {"type": "PLANNER_RESPONSE", "status": "DONE", "content": "Applied"},
        ])

        projects, _ = antigravity_projects(self.project)
        self.assertEqual(len(projects), 1)
        _, result = projects[0]
        tasks = {task["id"]: task for task in result["rows"]["tasks"]}
        self.assertEqual((tasks["10101010"]["status"], tasks["10101010"]["label"]), ("doing", ""))
        self.assertEqual((tasks["20202020"]["status"], tasks["20202020"]["raw_status"], tasks["20202020"]["label"]), ("done", "p-done", "完了"))
        self.assertEqual((tasks["30303030"]["status"], tasks["30303030"]["raw_status"], tasks["30303030"]["label"]), ("done", "p-done", "停止済み"))
        self.assertEqual((tasks["40404040"]["status"], tasks["40404040"]["raw_status"], tasks["40404040"]["label"]), ("done", "p-done", "完了"))
        self.assertEqual((tasks["50505050"]["status"], tasks["50505050"]["raw_status"], tasks["50505050"]["label"]), ("todo", "p-hold", "待機中"))
        self.assertEqual((tasks["60606060"]["status"], tasks["60606060"]["raw_status"], tasks["60606060"]["label"]), ("todo", "p-hold", "待機中"))
        self.assertEqual((tasks["70707070"]["status"], tasks["70707070"]["raw_status"], tasks["70707070"]["label"]), ("todo", "p-hold", "待機中"))
        self.assertEqual((tasks["80808080"]["status"], tasks["80808080"]["raw_status"], tasks["80808080"]["label"]), ("done", "p-done", "完了"))


if __name__ == "__main__":
    unittest.main()
