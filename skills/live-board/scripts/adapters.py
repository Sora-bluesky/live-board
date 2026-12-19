import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
from html.parser import HTMLParser
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import unicodedata
from urllib.parse import unquote, urlsplit

from pr_status import pr_numbers
from tools.session_hook import sanitize_text


TITLE_MAX_CHARS = 40
LABEL_MAX_CHARS = 12
WBS_CARD_KEYS = frozenset({"code", "section", "text", "note", "status", "label", "ball", "progress"})
WBS_TOP_LEVEL_KEYS = frozenset({"schema", "lane", "repo", "handoff", "generated_at", "done_hidden", "cards"})


def quote_file_value(value):
    text = "".join(char for char in str(value)
                   if unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"})
    if len(text) > 40:
        text = text[:39] + "…"
    return f"「{text}」"


def title_warning(code, title):
    if len(title) > TITLE_MAX_CHARS:
        return f"課題 {quote_file_value(code)}: 題が{len(title)}字です。題は作業の名前だけを{TITLE_MAX_CHARS}字以内で書き、経緯・数値・PR は note に移してください。"
    return None


def unknown_key_warnings(data, allowed, subject):
    return [f"{subject}: 不明なキー{quote_file_value(key)}はボードに表示されません。内容は note に移してください。"
            for key in sorted(data.keys() - allowed)]


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain_text(markup):
    parser = PlainText()
    parser.feed(markup)
    parser.close()
    return "".join(parser.parts)


def winsmux_backlog(project):
    import yaml

    build_path = Path(project["build_py"])
    spec = importlib.util.spec_from_file_location("live_board_backlog", build_path)
    if spec is None or spec.loader is None:
        raise ValueError("build_py をPythonモジュールとして読み込めません。")
    module = importlib.util.module_from_spec(spec)
    # Import by path without writing bytecode beside the read-only reference.
    source = spec.loader.get_source(spec.name)
    exec(compile(source, str(build_path), "exec"), module.__dict__)
    try:
        with open(project["source"], encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        location = f"（行{mark.line + 1}、列{mark.column + 1}）" if mark else ""
        raise ValueError(f"YAMLの構文が正しくありません{location}。") from None
    errors = module.validate(data)
    if errors:
        raise ValueError("検証に失敗しました: " + "; ".join(errors))
    meta = {key: str(data["meta"][key]) for key in ("product", "updated", "current_phase")}
    # dashboard_rows intentionally drops extra YAML keys; task ids are the join key.
    linked = {task["id"]: pr_numbers(task["pr"], task["id"])
              for task in data["tasks"] if "pr" in task}
    rows = module.dashboard_rows(data)
    style_warnings = []
    for task in rows["tasks"]:
        if warning := title_warning(task["id"], task["title"]):
            style_warnings.append(warning)
        task["pr"] = linked.get(task["id"], [])
        task["source_fields"] = {key: task.get(key, "") for key in
                                 ("title", "status", "phase", "version", "deps", "blocked_by", "pr", "label")}
    return {"rows": rows, "meta": meta, "warnings": [], "style_warnings": style_warnings}


def wbs_cards(project):
    try:
        with open(project["source"], encoding="utf-8") as stream:
            data = json.load(stream)
    except json.JSONDecodeError as error:
        raise ValueError(f"JSONの構文が正しくありません（行{error.lineno}、列{error.colno}）。") from None
    if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
        raise ValueError("wbs-cards は schema 1 のJSONを指定してください。")
    if any(not isinstance(data.get(key), str) for key in ("lane", "repo", "handoff", "generated_at")):
        raise ValueError("lane・repo・handoff・generated_at は文字列にしてください。")
    hidden = data.get("done_hidden")
    if type(hidden) is not int or hidden < 0:
        raise ValueError("done_hidden は0以上の整数にしてください。")
    if not isinstance(data.get("cards"), list):
        raise ValueError("cards は配列にしてください。")
    mapping = {"p-run": "doing", "p-hold": "todo", "p-wait": "blocked", "p-owner": "blocked", "p-sora": "blocked"}
    tasks, phases = [], {}
    warnings = []
    style_warnings = unknown_key_warnings(data, WBS_TOP_LEVEL_KEYS, "最上位")
    seen = set()
    for index, card in enumerate(data["cards"], 1):
        if not isinstance(card, dict) or any(
            not isinstance(card.get(key), str)
            for key in ("code", "section", "text", "note", "status", "label")
        ) or type(card.get("ball", False)) is not bool:
            raise ValueError(f"cards の{index}件目の形式が正しくありません。")
        code = card["code"]
        if not code.strip() or code in seen or not card["text"].strip():
            raise ValueError(f"cards の{index}件目には重複しないcodeと空でないtextが必要です。")
        seen.add(code)
        style_warnings.extend(unknown_key_warnings(card, WBS_CARD_KEYS, f"課題 {quote_file_value(code)}"))
        if warning := title_warning(code, card["text"]):
            style_warnings.append(warning)
        if len(card["label"]) > LABEL_MAX_CHARS:
            style_warnings.append(f"課題 {quote_file_value(code)}: label が{len(card['label'])}字です。label は{LABEL_MAX_CHARS}字以内の短いバッジです。文章は note に移してください。")
        raw_status = card["status"]
        ball = card.get("ball", False)
        if raw_status == "p-sora":
            style_warnings.append(f'課題 {quote_file_value(code)}: status "p-sora" は旧形式です。"p-owner" と書いてください。')
        if ball:
            style_warnings.append(f'課題 {quote_file_value(code)}: ball: true は旧形式です。代わりに status: "p-owner" と書いてください。')
        status = mapping.get(raw_status, "todo")
        if raw_status not in mapping:
            if raw_status == "done":
                warnings.append(f'課題 {quote_file_value(code)}: status "done" は使えません。完了は cards から外し done_hidden を増やします。')
            else:
                warnings.append(f"課題 {quote_file_value(code)}: 不明な状態{quote_file_value(raw_status)}を未着手として扱いました。使える値は p-run, p-hold, p-wait, p-owner です（旧形式の p-sora も受け付けます）。")
        section = card["section"]
        phases.setdefault(section, {"id": section, "title": section, "order": len(phases), "is_current": "no"})
        tasks.append({
            "id": code, "title": plain_text(card["text"]), "phase": section, "version": "", "status": status,
            "raw_status": raw_status, "note": card["note"], "label": card["label"], "ball": ball,
            "done_when": "", "deps": "", "blocked_by": "", "ready": "yes" if status == "todo" else "no",
            "source_fields": {"text": plain_text(card["text"]), "ball": ball, **{key: card[key] for key in ("label", "status", "section")}},
        })
        if "progress" in card:
            progress = card["progress"]
            if (not isinstance(progress, dict)
                or not isinstance(progress.get("count_files"), str) or not progress["count_files"].strip()
                or ("total" in progress and (type(progress["total"]) is not int or progress["total"] <= 0))
                or ("label" in progress and not isinstance(progress["label"], str))):
                warnings.append(f"課題 {quote_file_value(code)}: progress の count_files は空でない文字列、total は正の整数、label は文字列にしてください。")
            else:
                tasks[-1]["progress"] = {key: progress[key] for key in ("count_files", "total", "label") if key in progress}
    pending = sum(task["raw_status"] == "p-hold" for task in tasks)
    if pending and not any(task["status"] == "doing" for task in tasks):
        warnings.append(f"進行中の課題がありません（未着手 {pending} 件）。次の課題を進行中へ移すか、止まっている理由をカードに書いてください。")
    for phase in phases.values():
        children = [task for task in tasks if task["phase"] == phase["id"]]
        phase["status"] = next((value for value in ("doing", "blocked", "todo")
                                if any(task["status"] == value for task in children)), "todo")
    return {
        "rows": {"phases": list(phases.values()), "versions": [], "tasks": tasks},
        "meta": {"product": project.get("name", data["lane"]), "updated": data["generated_at"], "current_phase": ""},
        "done_hidden": hidden, "warnings": warnings, "style_warnings": style_warnings,
    }


# Only the worktree root itself: a deeper path is a separate repository (e.g. a submodule).
CLAUDE_WORKTREE = re.compile(r"[\\/]\.claude[\\/]worktrees[\\/][^\\/]+[\\/]?\Z",
                             re.IGNORECASE if os.name == "nt" else 0)


def session_time(value):
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError("Session timestamps require a timezone")
    return timestamp


def folder_name(value):
    return Path(value.replace("\\", "/")).name or value


def session_project_path(value):
    return os.path.normcase(os.path.abspath(os.path.normpath(value))).replace("\\", "/")


def session_project_id(value):
    path = session_project_path(value)
    slug = re.sub(r"[^a-z0-9_-]", "-", folder_name(path).lower())
    return f"{slug}-{hashlib.sha256(path.encode('utf-8')).hexdigest()[:6]}"


SESSION_RETENTION = timedelta(days=7)
ENDED_RETENTION = timedelta(days=1)
STALE_SESSION_TIMEOUT = timedelta(hours=12)
ANTIGRAVITY_RETENTION = timedelta(hours=48)
ANTIGRAVITY_BG_ACTIVE_WINDOW = timedelta(seconds=180)
ANTIGRAVITY_PARENT_REF = re.compile(r"（親:\s*([0-9a-fA-F]{6,12})）")
ANTIGRAVITY_FOLDER_TAG = re.compile(r"^【([^】/]+)(?:/[^】]+)?】")
ANTIGRAVITY_ISO_FRACTION = re.compile(r"\.(\d{6})\d+")
ANTIGRAVITY_BG_START = re.compile(r"task id:\s*[A-Za-z0-9_-]+/(task-\d+)", re.IGNORECASE)
ANTIGRAVITY_BG_DONE = re.compile(r'Task id "[A-Za-z0-9_-]+/(task-\d+)" (?:finished|was canceled)', re.IGNORECASE)
ANTIGRAVITY_UUID_PREFIX = re.compile(r"[^a-z0-9_-]")
_CACHE_LOCK = threading.Lock()
_SESSION_FILE_CACHE = {}
_TRANSCRIPT_CACHE = {}


def _file_sig(st):
    return (st.st_mtime_ns, st.st_size, getattr(st, "st_ctime_ns", None), st.st_ino)


def _validate_session_record(path):
    with path.open(encoding="utf-8") as stream:
        record = json.load(stream)
    if (not isinstance(record, dict) or type(record.get("schema")) is not int or record["schema"] != 1
            or any(not isinstance(record.get(key), str) or not record[key]
                   for key in ("session_id", "cwd", "project", "started_at", "updated_at"))
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", record["session_id"])
            or record["session_id"] != path.stem
            or type(record.get("waiting_for_user")) is not bool
            or not isinstance(record.get("last_prompt"), str)
            or not isinstance(record.get("tasks"), list)):
        raise ValueError("Invalid session record")
    session_time(record["started_at"])
    if not Path(record["project"]).is_absolute():
        raise ValueError("Session project requires an absolute path")
    # shortcut: older records name the worktree; only Claude Code's own layout is
    # recognisable once the folder is gone. The hook now records the main repository.
    record["project"] = CLAUDE_WORKTREE.sub("", record["project"])
    session_time(record["updated_at"])
    if record["ended_at"] is not None:
        session_time(record["ended_at"])
    seen = set()
    for task in record["tasks"]:
        if (not isinstance(task, dict) or not isinstance(task.get("id"), str) or not task["id"]
                or task["id"] in seen or not isinstance(task.get("text"), str)
                or task.get("status") not in {"pending", "in_progress", "completed"}):
            raise ValueError("Invalid session task")
        seen.add(task["id"])
    return record


def read_sessions(source):
    folder = Path(source)
    now = datetime.now(timezone.utc)
    records, warnings = [], []
    if folder.exists() and not folder.is_dir():
        raise ValueError("claude-sessions の source はセッションフォルダーにしてください。")
    folder_key = str(folder)
    seen_paths = set()
    for path in sorted(folder.glob("*.json")):
        try:
            st = path.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        path_key = str(path)
        seen_paths.add(path_key)
        sig = _file_sig(st)
        with _CACHE_LOCK:
            cached = _SESSION_FILE_CACHE.get(folder_key, {}).get(path_key)
        if cached is not None and cached[0] == sig:
            record, warning = cached[1], cached[2]
        else:
            try:
                record = _validate_session_record(path)
                warning = None
            except (OSError, ValueError, TypeError, KeyError):
                record = None
                warning = f"セッション記録 {quote_file_value(path.name)}: 読み込めない記録を除外しました。"
            with _CACHE_LOCK:
                _SESSION_FILE_CACHE.setdefault(folder_key, {})[path_key] = (sig, record, warning)
        if warning is not None:
            warnings.append(warning)
            continue
        updated = session_time(record["updated_at"])
        if updated < now - SESSION_RETENTION:
            continue
        ended = session_time(record["ended_at"]) if record["ended_at"] is not None else None
        if ended is not None and ended < now - ENDED_RETENTION:
            continue
        records.append({**record, "tasks": [dict(task) for task in record["tasks"]]})
    with _CACHE_LOCK:
        folder_cache = _SESSION_FILE_CACHE.get(folder_key)
        if folder_cache is not None:
            for stale_key in list(folder_cache.keys() - seen_paths):
                del folder_cache[stale_key]
    return records, warnings


def read_session_sources(project):
    records, warnings, failed_sources = {}, [], {}
    folder_providers = {}
    for provider in project.get("session_providers", [project]):
        try:
            sessions, messages = read_sessions(provider["source"])
        except (OSError, ValueError) as error:
            failed_sources[provider["source"]] = error
            continue
        warnings.extend(messages)
        hidden = {session_project_path(path) for path in provider.get("hidden", [])}
        for record in sessions:
            path = session_project_path(record["project"])
            if path in hidden:
                continue
            contributors = folder_providers.setdefault(path, [])
            if provider not in contributors:
                contributors.append(provider)
            key = (path, record["session_id"])
            previous = records.get(key)
            if previous is None or session_time(record["updated_at"]) > session_time(previous[0]["updated_at"]):
                # Keep folder provenance even when a later provider wins a record.
                records[key] = (record, contributors)
    return list(records.values()), list(dict.fromkeys(warnings)), failed_sources


def session_projects(project):
    records, warnings, failed_sources = read_session_sources(project)
    groups = {}
    for record, providers in records:
        path = session_project_path(record["project"])
        groups.setdefault(path, ([], providers))[0].append(record)
    projects = []
    for path, (sessions, providers) in groups.items():
        owner = providers[0]
        config = {**owner, "id": session_project_id(path),
                  "name": folder_name(sessions[0]["project"]) or owner["name"],
                  "session_project": path, "session_providers": providers}
        projects.append((config, claude_sessions(config, sessions, warnings)))
    return sorted(projects, key=lambda item: (
        not item[1]["meta"]["session_active"],
        -session_time(item[1]["meta"]["updated"]).timestamp(), item[0]["id"],
    )), set(failed_sources)


def claude_sessions(project, records=None, warnings=None):
    failed_sources = {}
    if records is None:
        sourced_records, warnings, failed_sources = read_session_sources(project)
        records = [record for record, _ in sourced_records]
    if "session_project" in project:
        records = [record for record in records
                   if session_project_path(record["project"]) == project["session_project"]]
    if failed_sources:
        raise next(iter(failed_sources.values()))
    now = datetime.now(timezone.utc)
    stale_cutoff = now - STALE_SESSION_TIMEOUT
    tasks, hidden, updated, any_active = [], 0, "", False
    section = project["name"]
    for record in records:
        modified = session_time(record["updated_at"])
        updated = max(updated, modified.astimezone(timezone.utc).isoformat())
        ended = record["ended_at"] is not None
        stale = not ended and modified < stale_cutoff
        if not ended and not stale:
            any_active = True
        session_id = record["session_id"]
        entries = record["tasks"]
        if not entries:
            entries = [{"id": "prompt", "text": record["last_prompt"] or "作業中のセッション", "status": "in_progress"}]
        for entry in entries:
            if entry["status"] == "completed":
                hidden += 1
                continue
            status, raw_status = {"pending": ("todo", "p-hold"), "in_progress": ("doing", "p-run")}[entry["status"]]
            paused = (ended or stale) and entry["status"] == "in_progress"
            if paused:
                status, raw_status = "todo", "p-hold"
            elif entry["status"] == "in_progress" and record["waiting_for_user"]:
                status, raw_status = "blocked", "p-owner"
            title = entry["text"]
            tasks.append({
                "id": f"{session_id}:{entry['id']}", "title": title, "phase": section, "version": "",
                "status": status, "raw_status": raw_status,
                "note": session_id[:8], "label": "休止中" if paused else "", "ball": False,
                "done_when": "", "deps": "", "blocked_by": "", "ready": "yes" if status == "todo" else "no",
                "source_fields": {"text": title, "status": raw_status, "section": section,
                                  "paused": paused},
            })
    phases = [{"id": section, "title": section, "order": 0, "is_current": "no",
               "status": next((status for status in ("doing", "blocked", "todo")
                               if any(task["status"] == status for task in tasks)), "done")}] if records else []
    return {"rows": {"phases": phases, "versions": [], "tasks": tasks},
            "meta": {"product": project["name"], "updated": updated, "current_phase": "",
                     "session_active": any_active},
            "done_hidden": hidden, "warnings": warnings or [], "style_warnings": []}


def _antigravity_time(value):
    normalized = ANTIGRAVITY_ISO_FRACTION.sub(r".\1", value.strip())
    timestamp = datetime.fromisoformat(normalized)
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=timezone.utc)
    return timestamp


def _workspace_uri_path(raw_uris):
    if not raw_uris:
        return ""
    try:
        uris = json.loads(raw_uris)
    except (ValueError, TypeError):
        return ""
    if not isinstance(uris, list):
        return ""
    for uri in uris:
        if not isinstance(uri, str) or not uri.startswith("file://"):
            continue
        parsed = urlsplit(uri)
        path = unquote(parsed.path)
        if os.name == "nt":
            path = re.sub(r"^/([A-Za-z]:/)", r"\1", path)
        if path:
            return session_project_path(path)
    return ""


def _clean_prompt_preview(raw):
    text = raw.strip()
    if "<USER_REQUEST>" in text:
        match = re.search(r"<USER_REQUEST>\s*(.*?)(?:\s*</USER_REQUEST>|$)", text, re.DOTALL)
        if match:
            text = match.group(1)
    text = re.sub(r"<ADDITIONAL_METADATA>.*", "", text, flags=re.DOTALL).strip()
    return sanitize_text(text)[:120]


def _format_tool_step(call):
    name = call.get("name") or "tool"
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    summary = args.get("toolSummary")
    if isinstance(summary, str) and summary.strip():
        return sanitize_text(summary.strip('" ').strip())[:60], ""
    if name == "invoke_subagent":
        role = args.get("Role") or args.get("TypeName") or "subagent"
        return f"子エージェント: {sanitize_text(str(role).strip('\" '))[:40]}", ""
    if name == "send_message":
        recipient = str(args.get("Recipient", "")).strip('" ')[:8]
        return f"連絡送信 ({recipient})" if recipient else "連絡送信", ""
    return sanitize_text(str(name))[:60], ""


def _parse_transcript_tail(path, max_bytes=65536):
    try:
        st = path.stat()
    except OSError:
        return {"last_prompt": "", "waiting_for_user": False, "active_tool": None,
                "active_bg_tasks": {}, "model": "", "has_transcript": False,
                "last_type": "", "last_status": "", "pending_tool": False, "canceled": False}
    sig = _file_sig(st)
    key = str(path)
    with _CACHE_LOCK:
        cached = _TRANSCRIPT_CACHE.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]
    entries = []
    try:
        with path.open("rb") as stream:
            if st.st_size > max_bytes:
                stream.seek(-max_bytes, os.SEEK_END)
                stream.readline()
            for raw_line in stream:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    entries.append(item)
    except OSError:
        pass
    last_prompt, model = "", ""
    last_planner = None
    generic_after_planner = 0
    bg_tasks = {}
    for item in entries:
        step_type = item.get("type")
        if step_type == "USER_INPUT" and isinstance(item.get("content"), str):
            cleaned = _clean_prompt_preview(item["content"])
            if cleaned:
                last_prompt = cleaned
            last_planner = None
            generic_after_planner = 0
        elif step_type == "PLANNER_RESPONSE":
            if isinstance(item.get("model"), str) and item["model"]:
                model = item["model"]
            last_planner = item
            generic_after_planner = 0
        elif step_type == "GENERIC":
            generic_after_planner += 1
            content = item.get("content")
            if isinstance(content, str):
                for match in ANTIGRAVITY_BG_START.finditer(content):
                    bg_tasks[match.group(1)] = ""
                for match in ANTIGRAVITY_BG_DONE.finditer(content):
                    bg_tasks.pop(match.group(1), None)
    last_type = str(entries[-1].get("type") or "") if entries else ""
    last_status = str(entries[-1].get("status") or "") if entries else ""
    canceled = last_type == "GENERIC" and last_status == "CANCELED"
    waiting_for_user = False
    active_tool = None
    pending_tool = False
    if last_planner is not None and not canceled:
        calls = last_planner.get("tool_calls")
        if isinstance(calls, list) and generic_after_planner < len(calls):
            pending = [call for call in calls if isinstance(call, dict)]
            if pending:
                pending_tool = True
                if any(call.get("name") == "ask_question" for call in pending):
                    waiting_for_user = True
                else:
                    step, detail = _format_tool_step(pending[-1])
                    stamp = last_planner.get("created_at")
                    at = _antigravity_time(stamp).astimezone(timezone.utc).isoformat() if isinstance(stamp, str) else None
                    active_tool = (step, detail, at)
    result = {"last_prompt": last_prompt, "waiting_for_user": waiting_for_user,
              "active_tool": active_tool, "active_bg_tasks": bg_tasks, "model": model,
              "has_transcript": bool(entries), "last_type": last_type,
              "last_status": last_status, "pending_tool": pending_tool, "canceled": canceled}
    with _CACHE_LOCK:
        _TRANSCRIPT_CACHE[key] = (sig, result)
    return result


def _read_antigravity_brain(source_dir, conv_id, running, not_fully_idle, now):
    base = source_dir / "brain" / conv_id / ".system_generated"
    transcript = _parse_transcript_tail(base / "logs" / "transcript.jsonl")
    bg_task = None
    tasks_dir = base / "tasks"
    active_bg_ids = transcript["active_bg_tasks"]
    if (running or not_fully_idle) and tasks_dir.is_dir():
        newest = None
        try:
            with os.scandir(tasks_dir) as entries:
                for entry in entries:
                    if not entry.name.startswith("task-") or not entry.name.endswith(".log") or not entry.is_file():
                        continue
                    task_id = entry.name[:-4]
                    mtime = entry.stat().st_mtime
                    age_ok = (now.timestamp() - mtime) <= ANTIGRAVITY_BG_ACTIVE_WINDOW.total_seconds()
                    if task_id in active_bg_ids or age_ok:
                        if newest is None or mtime > newest[0]:
                            newest = (mtime, task_id)
        except OSError:
            newest = None
        if newest is not None:
            mtime_iso = datetime.fromtimestamp(newest[0], timezone.utc).isoformat()
            detail = transcript["active_tool"][0] if transcript["active_tool"] else ""
            bg_task = (newest[1], mtime_iso, detail)
    if not running and not not_fully_idle:
        transcript = {**transcript, "active_tool": None}
    undelivered = 0
    undelivered_dir = base / "messages" / "undelivered"
    if undelivered_dir.is_dir():
        try:
            with os.scandir(undelivered_dir) as entries:
                undelivered = sum(1 for entry in entries if entry.is_file())
        except OSError:
            undelivered = 0
    return {**transcript, "bg_task": bg_task, "undelivered": undelivered}


def _read_antigravity_db(source_dir):
    db_path = source_dir / "conversation_summaries.db"
    if source_dir.exists() and not source_dir.is_dir():
        raise ValueError("antigravity-sessions の source は Antigravity データフォルダーにしてください。")
    if not db_path.exists():
        return []
    try:
        with contextlib.closing(sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=0.5)) as con:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only = ON")
            rows = con.execute(
                "SELECT conversation_id, title, step_count, last_modified_time, workspace_uris, "
                "status, source, agent_name, parent_conversation_id, nesting_depth, "
                "not_fully_idle, killed, last_user_input_time "
                "FROM conversation_summaries WHERE killed = 0"
            ).fetchall()
            return [dict(row) for row in rows]
    except sqlite3.Error as error:
        raise ValueError(f"conversation_summaries.db を読み込めません（{type(error).__name__}）。") from None


def _unique_card_ids(rows):
    ids = [row["conversation_id"] for row in rows]
    for length in (8, 12):
        short = [cid[:length] for cid in ids]
        if len(set(short)) == len(ids):
            return dict(zip(ids, short))
    return dict(zip(ids, ids))


def _session_tag_id(tag):
    normalized = tag.strip().lower()
    slug = re.sub(r"[^a-z0-9_-]", "-", normalized).strip("-") or "folder"
    return f"{slug}-{hashlib.sha256(('tag:' + normalized).encode('utf-8')).hexdigest()[:6]}"


def _resolve_ag_folder(cid, by_id, parent_of, ws_by_name, visited=None):
    row = by_id[cid]
    if row["_ws_path"]:
        ws_path = row["_ws_path"]
        return ("ws", ws_path), session_project_id(ws_path), folder_name(ws_path)
    tag_match = ANTIGRAVITY_FOLDER_TAG.match((row.get("title") or "").strip())
    if tag_match:
        tag = tag_match.group(1).strip()
        if tag.lower() in ws_by_name:
            ws_path = ws_by_name[tag.lower()]
            return ("ws", ws_path), session_project_id(ws_path), folder_name(ws_path)
        return ("tag", tag.lower()), _session_tag_id(tag), tag
    parent_id = parent_of.get(cid)
    seen = visited or set()
    if parent_id and parent_id in by_id and parent_id not in seen:
        return _resolve_ag_folder(parent_id, by_id, parent_of, ws_by_name, seen | {cid})
    return ("other", ""), "antigravity-other", "antigravity（その他）"


def antigravity_projects(project, known_folders=None):
    source_dir = Path(project["source"])
    rows = _read_antigravity_db(source_dir)
    if not rows:
        return [], set()
    now = datetime.now(timezone.utc)
    retention_hours = project.get("retention_hours", 48)
    cutoff = now - timedelta(hours=retention_hours if isinstance(retention_hours, (int, float)) and retention_hours > 0 else 48)
    hidden = {session_project_path(path) for path in project.get("hidden", [])}
    by_id = {}
    ws_by_name = dict(known_folders or {})
    for row in rows:
        cid = row.get("conversation_id")
        if not isinstance(cid, str) or not cid:
            continue
        ws_path = _workspace_uri_path(row.get("workspace_uris"))
        if ws_path and ws_path in hidden:
            continue
        try:
            modified = _antigravity_time(row["last_modified_time"])
        except (ValueError, TypeError, KeyError):
            continue
        if ws_path:
            ws_by_name.setdefault(folder_name(ws_path).lower(), ws_path)
        by_id[cid] = {**row, "_ws_path": ws_path, "_modified": modified}
    parent_of = {}
    sorted_ids = sorted(by_id, key=lambda cid: by_id[cid]["_modified"], reverse=True)
    for cid, row in by_id.items():
        explicit = row.get("parent_conversation_id") or ""
        if explicit and explicit in by_id and explicit != cid:
            parent_of[cid] = explicit
            continue
        match = ANTIGRAVITY_PARENT_REF.search(row.get("title") or "")
        if match:
            prefix = match.group(1).lower()
            target = next((cand for cand in sorted_ids if cand != cid and cand.lower().startswith(prefix)), None)
            if target:
                parent_of[cid] = target
    kept_ids = set()
    for cid, row in by_id.items():
        if row.get("status") == "CASCADE_RUN_STATUS_RUNNING" or row.get("not_fully_idle") or row["_modified"] >= cutoff:
            kept_ids.add(cid)
            if parent_of.get(cid) in by_id:
                kept_ids.add(parent_of[cid])
    groups = {}
    for cid in kept_ids:
        row = by_id[cid]
        key, gid, name = _resolve_ag_folder(cid, by_id, parent_of, ws_by_name)
        groups.setdefault(key, (gid, name, []))[2].append(row)
    has_children = {parent_of[cid] for cid in kept_ids if cid in parent_of}
    projects = []
    for _key, (gid, name, group_rows) in groups.items():
        config = {**project, "id": gid, "name": name}
        projects.append((config, antigravity_sessions(config, group_rows, source_dir, parent_of, has_children, now)))
    return sorted(projects, key=lambda item: (
        not item[1]["meta"]["session_active"],
        -session_time(item[1]["meta"]["updated"]).timestamp(), item[0]["id"],
    )), set()


def antigravity_sessions(project, records=None, source_dir=None, parent_of=None, has_children=None, now=None):
    if records is None:
        expanded, _ = antigravity_projects(project)
        matched = next((result for cfg, result in expanded if cfg["id"] == project["id"]), None)
        if matched is not None:
            return matched
        return {"rows": {"phases": [], "versions": [], "tasks": []},
                "meta": {"product": project["name"], "updated": "", "current_phase": "", "session_active": False},
                "done_hidden": 0, "warnings": [], "style_warnings": [], "activity_items": []}
    now = now or datetime.now(timezone.utc)
    source_dir = Path(source_dir or project["source"])
    parent_of = parent_of or {}
    has_children = has_children or set()
    ordered_rows = sorted(records, key=lambda row: (row["_modified"], row["conversation_id"]), reverse=True)
    card_ids = _unique_card_ids(ordered_rows)
    tasks, phases, activity_items = [], {}, []
    updated, any_active = "", False
    for row in ordered_rows:
        cid = row["conversation_id"]
        card_id = card_ids[cid]
        modified = row["_modified"]
        updated = max(updated, modified.astimezone(timezone.utc).isoformat())
        running = row.get("status") == "CASCADE_RUN_STATUS_RUNNING"
        not_fully_idle = bool(row.get("not_fully_idle"))
        brain = _read_antigravity_brain(source_dir, cid, running, not_fully_idle, now)
        if running or not_fully_idle:
            any_active = True
        agent_name = (row.get("agent_name") or "").strip()
        nesting_depth = int(row.get("nesting_depth") or 0)
        if nesting_depth >= 1 or agent_name:
            section = "サブエージェント"
        elif cid in parent_of:
            section = "子セッション"
        elif cid in has_children:
            section = "親GM"
        else:
            section = "Antigravity"
        raw_title = ANTIGRAVITY_PARENT_REF.sub("", row.get("title") or "").strip()
        clean_title = sanitize_text(raw_title)
        if not clean_title:
            prefix = f"[{agent_name}] " if agent_name else ""
            clean_title = f"{prefix}{brain['last_prompt']}" if brain["last_prompt"] else f"{prefix}稼働中のセッション"
        if running:
            status, raw_status, label = "doing", "p-run", ""
        elif brain["waiting_for_user"]:
            status, raw_status, label = "blocked", "p-owner", "質問待ち"
        elif not_fully_idle:
            status, raw_status, label = "blocked", "p-wait", "子稼働中"
        elif (row.get("step_count") or 0) == 0 or (
            brain["has_transcript"] and (brain["last_type"] == "USER_INPUT" or brain["pending_tool"])
        ):
            status, raw_status, label = "todo", "p-hold", "待機中"
        elif brain["canceled"]:
            status, raw_status, label = "done", "p-done", "停止済み"
        else:
            status, raw_status, label = "done", "p-done", "完了"
        note_parts = [cid[:8]]
        if cid in parent_of:
            note_parts.append(f"親:{parent_of[cid][:8]}")
        if agent_name:
            note_parts.append(agent_name)
        if row.get("source") == "CORTEX_TRAJECTORY_SOURCE_CLI":
            note_parts.append("CLI")
        if brain["model"]:
            note_parts.append(brain["model"])
        note_parts.append(f"step {row.get('step_count', 0)}")
        if brain["undelivered"]:
            note_parts.append(f"未配信 {brain['undelivered']}件")
        phases.setdefault(section, {"id": section, "title": section, "order": len(phases), "is_current": "no"})
        tasks.append({
            "id": card_id, "title": clean_title, "phase": section, "version": "",
            "status": status, "raw_status": raw_status,
            "note": " · ".join(note_parts), "label": label, "ball": False,
            "done_when": "", "deps": "", "blocked_by": "", "ready": "yes" if status == "todo" else "no",
            "source_fields": {"text": clean_title, "status": raw_status, "section": section, "label": label},
        })
        if brain["bg_task"]:
            task_id, bg_at, bg_detail = brain["bg_task"]
            activity_items.append({
                "card": card_id, "file": f"{card_id}.json",
                "step": f"BGタスク {task_id}", "detail": bg_detail, "heartbeat_at": bg_at,
            })
        elif brain["active_tool"]:
            tool_step, tool_detail, tool_at = brain["active_tool"]
            activity_items.append({
                "card": card_id, "file": f"{card_id}.json",
                "step": tool_step, "detail": tool_detail,
                "heartbeat_at": tool_at or modified.astimezone(timezone.utc).isoformat(),
            })
        elif running:
            activity_items.append({
                "card": card_id, "file": f"{card_id}.json",
                "step": "推論・実行中", "detail": brain["model"] or "",
                "heartbeat_at": modified.astimezone(timezone.utc).isoformat(),
            })
    for phase in phases.values():
        children = [task for task in tasks if task["phase"] == phase["id"]]
        phase["status"] = next((value for value in ("doing", "blocked", "todo")
                                if any(task["status"] == value for task in children)), "done")
    return {"rows": {"phases": list(phases.values()), "versions": [], "tasks": tasks},
            "meta": {"product": project["name"], "updated": updated, "current_phase": "",
                     "session_active": any_active},
            "done_hidden": 0, "warnings": [], "style_warnings": [],
            "activity_items": activity_items}


ADAPTERS = {
    "winsmux-backlog": winsmux_backlog,
    "wbs-cards": wbs_cards,
    "claude-sessions": claude_sessions,
    "antigravity-sessions": antigravity_sessions,
}
