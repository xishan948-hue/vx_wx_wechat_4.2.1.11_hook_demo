import hashlib
import json
import logging
import random
import re
import sqlite3
import sys
import threading
from contextlib import closing
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse, urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import json, os, urllib.request


MEDIA_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


class WebService:
    WEB_HOST = "127.0.0.1"
    WEB_PORT = 9964
    MAX_BODY_SIZE = 1024 * 1024

    def __init__(
        self,
        host=None,
        port=None,
        callback=None,
        data_dir=None,
        friend_auto_accept_callback=None,
        transfer_auto_accept_callback=None,
    ):
        self.host = host if host is not None else self.WEB_HOST
        self.port = port if port is not None else self.WEB_PORT
        self.callback = callback
        self._friend_auto_accept_callback = friend_auto_accept_callback
        self._friend_auto_accept_lock = threading.Lock()
        self._friend_auto_accept_enabled = False
        self._transfer_auto_accept_callback = transfer_auto_accept_callback
        self._transfer_auto_accept_lock = threading.Lock()
        self._transfer_auto_accept_enabled = False
        self._lock = threading.RLock()
        self._conversations = {}
        self._pinned_conversations = {}
        self._auto_reply_settings = {}
        self._global_auto_reply_settings = {
            "enabled": False,
            "mode": "ai",
            "ai_base_url": "",
            "ai_api_key": "",
            "ai_model": "",
            "ai_persona": "",
            "keyword_rules": [],
        }
        self._proactive_settings = {}
        self._proactive_jobs = {}
        self._last_error = ""
        self._server = None
        self._server_thread = None
        if data_dir is None:
            app_dir = (
                Path(sys.executable).resolve().parent
                if getattr(sys, "frozen", False)
                else Path(__file__).resolve().parents[1]
            )
            data_dir = app_dir / "data"
        self._data_dir = Path(data_dir)
        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._media_dir = self._data_dir / "media"
        self._media_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = self._data_dir / "messages.sqlite3"
        self._initialize_database()
        self._load_messages()

    def _connect_database(self):
        return sqlite3.connect(self._db_path, timeout=10)

    def has_received_event(
        self, seq, sender, recipient, event_time, content, raw_content=None
    ):
        if (
            isinstance(seq, bool)
            or not isinstance(seq, int)
            or not isinstance(sender, str)
            or not isinstance(recipient, str)
            or isinstance(event_time, bool)
            or not isinstance(event_time, int)
            or not isinstance(content, str)
        ):
            return False
        with self._lock:
            with closing(self._connect_database()) as db:
                raw_match = raw_content if isinstance(raw_content, str) else content
                row = db.execute(
                    'SELECT 1 FROM messages WHERE direction = ? AND "from" = ? '
                    'AND "to" = ? AND seq = ? AND "time" = ? '
                    "AND (content = ? OR raw_content = ? OR raw_content IS NULL) "
                    "LIMIT 1",
                    (
                        "incoming", sender, recipient, seq, event_time, content,
                        raw_match,
                    ),
                ).fetchone()
        return row is not None

    def _initialize_database(self):
        with self._lock:
            with closing(self._connect_database()) as db:
                with db:
                    db.execute(
                        """
                        CREATE TABLE IF NOT EXISTS messages (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            sender TEXT NOT NULL,
                            content TEXT NOT NULL,
                            direction TEXT NOT NULL,
                            timestamp TEXT NOT NULL,
                            is_read INTEGER NOT NULL DEFAULT 0,
                            event_seq INTEGER,
                            seq INTEGER,
                            "from" TEXT,
                            "to" TEXT,
                            msgtype INTEGER,
                            "time" INTEGER,
                            kind TEXT NOT NULL DEFAULT 'text',
                            raw_content TEXT,
                            media_path TEXT,
                            media_mime TEXT,
                            media_width INTEGER,
                            media_height INTEGER,
                            extra_json TEXT
                        )
                        """
                    )
                    message_columns = {
                        row[1]
                        for row in db.execute("PRAGMA table_info(messages)")
                    }
                    if "event_seq" not in message_columns:
                        db.execute(
                            "ALTER TABLE messages ADD COLUMN event_seq INTEGER"
                        )
                    event_columns = {
                        "seq": "INTEGER",
                        "from": "TEXT",
                        "to": "TEXT",
                        "msgtype": "INTEGER",
                        "time": "INTEGER",
                    }
                    for name, definition in event_columns.items():
                        if name not in message_columns:
                            db.execute(
                                f'ALTER TABLE messages ADD COLUMN "{name}" {definition}'
                            )
                    message_columns = {
                        row[1]
                        for row in db.execute("PRAGMA table_info(messages)")
                    }
                    # 解析后的展示字段。旧数据没有对应值，新增列保留默认值/空，
                    # 已有的 sender/content/direction/timestamp 等数据原样保留。
                    parsed_columns = {
                        "kind": "TEXT NOT NULL DEFAULT 'text'",
                        "raw_content": "TEXT",
                        "media_path": "TEXT",
                        "media_mime": "TEXT",
                        "media_width": "INTEGER",
                        "media_height": "INTEGER",
                        "extra_json": "TEXT",
                    }
                    for name, definition in parsed_columns.items():
                        if name not in message_columns:
                            db.execute(
                                f"ALTER TABLE messages ADD COLUMN {name} {definition}"
                            )
                    db.execute(
                        "UPDATE messages SET kind = 'text' "
                        "WHERE kind IS NULL OR trim(kind) = ''"
                    )
                    db.execute(
                        "DROP INDEX IF EXISTS idx_messages_incoming_event_seq"
                    )
                    db.execute(
                        "UPDATE messages SET seq = event_seq "
                        "WHERE seq IS NULL AND event_seq IS NOT NULL"
                    )
                    db.execute(
                        'UPDATE messages SET "from" = sender '
                        'WHERE "from" IS NULL AND direction = \'incoming\''
                    )
                    db.execute(
                        "CREATE UNIQUE INDEX IF NOT EXISTS "
                        "idx_messages_incoming_event_identity "
                        'ON messages("from", "to", seq, "time", content) '
                        "WHERE direction = 'incoming' AND \"from\" IS NOT NULL "
                        'AND "to" IS NOT NULL AND seq IS NOT NULL '
                        'AND "time" IS NOT NULL'
                    )
                    db.execute(
                        """
                        CREATE TABLE IF NOT EXISTS auto_reply_settings (
                            sender TEXT PRIMARY KEY,
                            enabled INTEGER NOT NULL,
                            ai_base_url TEXT NOT NULL DEFAULT '',
                            ai_api_key TEXT NOT NULL DEFAULT '',
                            ai_model TEXT NOT NULL DEFAULT '',
                            ai_persona TEXT NOT NULL DEFAULT ''
                        )
                        """
                    )
                    db.execute(
                        """
                        CREATE TABLE IF NOT EXISTS proactive_send_settings (
                            sender TEXT PRIMARY KEY,
                            messages TEXT NOT NULL DEFAULT '[]',
                            start_time TEXT NOT NULL DEFAULT '',
                            end_time TEXT NOT NULL DEFAULT '',
                            random_message INTEGER NOT NULL DEFAULT 0
                        )
                        """
                    )
                    db.execute(
                        """
                        CREATE TABLE IF NOT EXISTS pinned_conversations (
                            sender TEXT PRIMARY KEY,
                            pinned_at TEXT NOT NULL
                        )
                        """
                    )
                    db.execute(
                        """
                        CREATE TABLE IF NOT EXISTS global_auto_reply_settings (
                            id INTEGER PRIMARY KEY CHECK (id = 1),
                            enabled INTEGER NOT NULL DEFAULT 0,
                            mode TEXT NOT NULL DEFAULT 'ai',
                            ai_base_url TEXT NOT NULL DEFAULT '',
                            ai_api_key TEXT NOT NULL DEFAULT '',
                            ai_model TEXT NOT NULL DEFAULT '',
                            ai_persona TEXT NOT NULL DEFAULT '',
                            keyword_rules TEXT NOT NULL DEFAULT '[]'
                        )
                        """
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO global_auto_reply_settings (id) "
                        "VALUES (1)"
                    )
                    columns = {
                        row[1]
                        for row in db.execute(
                            "PRAGMA table_info(auto_reply_settings)"
                        )
                    }
                    new_columns = {
                        "ai_base_url": "TEXT NOT NULL DEFAULT ''",
                        "ai_api_key": "TEXT NOT NULL DEFAULT ''",
                        "ai_model": "TEXT NOT NULL DEFAULT ''",
                        "ai_persona": "TEXT NOT NULL DEFAULT ''",
                    }
                    for name, definition in new_columns.items():
                        if name not in columns:
                            db.execute(
                                f"ALTER TABLE auto_reply_settings "
                                f"ADD COLUMN {name} {definition}"
                            )
                    if "reply_text" in columns:
                        db.execute(
                            "DROP TABLE IF EXISTS auto_reply_settings_v2"
                        )
                        db.execute(
                            """
                            CREATE TABLE auto_reply_settings_v2 (
                                sender TEXT PRIMARY KEY,
                                enabled INTEGER NOT NULL,
                                ai_base_url TEXT NOT NULL DEFAULT '',
                                ai_api_key TEXT NOT NULL DEFAULT '',
                                ai_model TEXT NOT NULL DEFAULT '',
                                ai_persona TEXT NOT NULL DEFAULT ''
                            )
                            """
                        )
                        db.execute(
                            """
                            INSERT INTO auto_reply_settings_v2 (
                                sender, enabled, ai_base_url, ai_api_key,
                                ai_model, ai_persona
                            )
                            SELECT
                                sender,
                                CASE WHEN trim(ai_base_url) != ''
                                    AND trim(ai_api_key) != ''
                                    AND trim(ai_model) != ''
                                    AND trim(ai_persona) != ''
                                    THEN enabled ELSE 0 END,
                                ai_base_url, ai_api_key, ai_model, ai_persona
                            FROM auto_reply_settings
                            """
                        )
                        db.execute("DROP TABLE auto_reply_settings")
                        db.execute(
                            "ALTER TABLE auto_reply_settings_v2 "
                            "RENAME TO auto_reply_settings"
                        )

    def _load_messages(self):
        with self._lock:
            with closing(self._connect_database()) as db:
                rows = db.execute(
                    "SELECT id, sender, content, direction, timestamp, is_read, "
                    "kind, msgtype, media_path, media_mime, media_width, "
                    'media_height, extra_json '
                    "FROM messages ORDER BY id"
                ).fetchall()
                settings_rows = db.execute(
                    "SELECT sender, enabled, ai_base_url, ai_api_key, ai_model, ai_persona "
                    "FROM auto_reply_settings"
                ).fetchall()
                proactive_rows = db.execute(
                    "SELECT sender, messages, start_time, end_time, random_message "
                    "FROM proactive_send_settings"
                ).fetchall()
                global_settings_row = db.execute(
                    "SELECT enabled, mode, ai_base_url, ai_api_key, ai_model, "
                    "ai_persona, keyword_rules "
                    "FROM global_auto_reply_settings WHERE id = 1"
                ).fetchone()
                pinned_rows = db.execute(
                    "SELECT sender, pinned_at FROM pinned_conversations"
                ).fetchall()
            self._auto_reply_settings = {
                sender: {
                    "enabled": bool(enabled),
                    "ai_base_url": ai_base_url,
                    "ai_api_key": ai_api_key,
                    "ai_model": ai_model,
                    "ai_persona": ai_persona,
                }
                for (
                    sender,
                    enabled,
                    ai_base_url,
                    ai_api_key,
                    ai_model,
                    ai_persona,
                ) in settings_rows
            }
            self._proactive_settings = {
                sender: {
                    "messages": json.loads(messages),
                    "start_time": start_time,
                    "end_time": end_time,
                    "random_message": bool(random_message),
                }
                for sender, messages, start_time, end_time, random_message
                in proactive_rows
            }
            if global_settings_row:
                (
                    enabled,
                    mode,
                    ai_base_url,
                    ai_api_key,
                    ai_model,
                    ai_persona,
                    keyword_rules,
                ) = global_settings_row
                self._global_auto_reply_settings = {
                    "enabled": bool(enabled),
                    "mode": mode,
                    "ai_base_url": ai_base_url,
                    "ai_api_key": ai_api_key,
                    "ai_model": ai_model,
                    "ai_persona": ai_persona,
                    "keyword_rules": json.loads(keyword_rules),
                }
            self._pinned_conversations = dict(pinned_rows)
            for (
                message_id, sender, content, direction, timestamp, is_read,
                kind, msgtype, media_path, media_mime, media_width,
                media_height, extra_json,
            ) in rows:
                conversation = self._conversations.setdefault(
                    sender, {"messages": [], "unread": 0}
                )
                conversation["messages"].append(
                    self._message_payload(
                        message_id, sender, content, direction, timestamp,
                        kind=kind, msgtype=msgtype, media_path=media_path,
                        media_mime=media_mime, media_width=media_width,
                        media_height=media_height, extra_json=extra_json,
                    )
                )
                if direction == "incoming" and not is_read:
                    conversation["unread"] += 1

    @staticmethod
    def _message_payload(
        message_id,
        sender,
        content,
        direction,
        timestamp,
        kind=None,
        msgtype=None,
        media_path=None,
        media_mime=None,
        media_width=None,
        media_height=None,
        extra_json=None,
    ):
        extra = {}
        if isinstance(extra_json, str) and extra_json.strip():
            try:
                loaded = json.loads(extra_json)
                if isinstance(loaded, dict):
                    extra = loaded
            except (TypeError, ValueError):
                extra = {}
        media_url = None
        if isinstance(media_path, str) and media_path:
            media_url = "/media/" + quote(media_path)
        return {
            "id": message_id,
            "sender": sender,
            "content": content,
            "direction": direction,
            "timestamp": timestamp,
            "kind": kind or "text",
            "msgtype": msgtype,
            "media_url": media_url,
            "media_mime": media_mime,
            "media_width": media_width,
            "media_height": media_height,
            "extra": extra,
        }

    def _store_media(self, data, media_mime):
        """把已解密的图片写入 data/media，按内容哈希命名并返回相对文件名。"""
        if not isinstance(data, (bytes, bytearray)) or not data:
            return None
        suffix = None
        for ext, mime in MEDIA_CONTENT_TYPES.items():
            if mime == media_mime:
                suffix = ext
                break
        if suffix is None:
            return None
        filename = hashlib.sha256(bytes(data)).hexdigest()[:32] + suffix
        target = self._media_dir / filename
        try:
            if not target.exists():
                self._media_dir.mkdir(parents=True, exist_ok=True)
                target.write_bytes(bytes(data))
        except OSError:
            logging.exception("写入媒体文件失败")
            return None
        return filename

    def get_pending_image_messages(self):
        with self._lock:
            with closing(self._connect_database()) as db:
                rows = db.execute(
                    'SELECT seq, "from", "to", "time", msgtype, raw_content '
                    "FROM messages WHERE direction = 'incoming' "
                    "AND kind = 'image' AND media_path IS NULL "
                    "AND raw_content IS NOT NULL ORDER BY id"
                ).fetchall()
        return [
            {
                "seq": seq,
                "sender": sender,
                "recipient": recipient,
                "event_time": event_time,
                "msg_type": msg_type,
                "raw_content": raw_content,
            }
            for seq, sender, recipient, event_time, msg_type, raw_content in rows
        ]

    def update_received_image(
        self,
        seq,
        sender,
        recipient,
        event_time,
        raw_content,
        media_data,
        media_mime,
        media_width=None,
        media_height=None,
    ):
        if (
            isinstance(seq, bool)
            or not isinstance(seq, int)
            or not isinstance(sender, str)
            or not isinstance(recipient, str)
            or isinstance(event_time, bool)
            or not isinstance(event_time, int)
            or not isinstance(raw_content, str)
        ):
            return False
        with self._lock:
            with closing(self._connect_database()) as db:
                with db:
                    row = db.execute(
                        'SELECT id FROM messages WHERE direction = ? AND "from" = ? '
                        'AND "to" = ? AND seq = ? AND "time" = ? '
                        "AND kind = 'image' AND raw_content = ? "
                        "AND media_path IS NULL LIMIT 1",
                        (
                            "incoming", sender, recipient, seq, event_time,
                            raw_content,
                        ),
                    ).fetchone()
                    if row is None:
                        return False
                    media_path = self._store_media(media_data, media_mime)
                    if media_path is None:
                        return False
                    message_id = row[0]
                    cursor = db.execute(
                        "UPDATE messages SET media_path = ?, media_mime = ?, "
                        "media_width = ?, media_height = ? "
                        "WHERE id = ? AND media_path IS NULL",
                        (
                            media_path, media_mime, media_width, media_height,
                            message_id,
                        ),
                    )
                    if cursor.rowcount == 0:
                        return False
            for message in self._conversations.get(sender, {}).get("messages", []):
                if message["id"] == message_id:
                    message.update({
                        "media_url": "/media/" + quote(media_path),
                        "media_mime": media_mime,
                        "media_width": media_width,
                        "media_height": media_height,
                    })
                    break
        return True

    def _append_message(
        self,
        sender,
        content,
        direction,
        seq=None,
        recipient=None,
        msg_type=None,
        event_time=None,
        *,
        kind="text",
        raw_content=None,
        extra=None,
        media_path=None,
        media_mime=None,
        media_width=None,
        media_height=None,
    ):
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        kind = kind if isinstance(kind, str) and kind.strip() else "text"
        extra_json = (
            json.dumps(extra, ensure_ascii=False) if isinstance(extra, dict) and extra
            else None
        )
        with self._lock:
            with closing(self._connect_database()) as db:
                with db:
                    cursor = db.execute(
                        'INSERT OR IGNORE INTO messages '
                        '(sender, content, direction, timestamp, is_read, event_seq, '
                        'seq, "from", "to", msgtype, "time", kind, raw_content, '
                        "media_path, media_mime, media_width, media_height, "
                        "extra_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            sender,
                            content,
                            direction,
                            now,
                            int(direction != "incoming"),
                            seq if direction == "incoming" else None,
                            seq if direction == "incoming" else None,
                            sender if direction == "incoming" else None,
                            recipient if direction == "incoming" else None,
                            msg_type if direction == "incoming" else None,
                            event_time if direction == "incoming" else None,
                            kind,
                            raw_content if direction == "incoming" else None,
                            media_path,
                            media_mime,
                            media_width,
                            media_height,
                            extra_json,
                        ),
                    )
                    if cursor.rowcount == 0:
                        return None
                    message_id = cursor.lastrowid
            conversation = self._conversations.setdefault(
                sender, {"messages": [], "unread": 0}
            )
            message = self._message_payload(
                message_id, sender, content, direction, now,
                kind=kind, msgtype=msg_type if direction == "incoming" else None,
                media_path=media_path, media_mime=media_mime,
                media_width=media_width, media_height=media_height,
                extra_json=extra_json,
            )
            conversation["messages"].append(message)
            if direction == "incoming":
                conversation["unread"] += 1
            return message

    def _send_message(self, target, content):
        if not self.callback:
            raise RuntimeError("消息发送回调未配置")
        result = self.callback(target, content)
        self._append_message(target, content, "outgoing")
        with self._lock:
            self._last_error = ""
        return result

    def set_conversation_pinned(self, sender, pinned):
        if not isinstance(sender, str) or not sender.strip():
            raise ValueError("联系人不能为空")
        if not isinstance(pinned, bool):
            raise ValueError("置顶状态无效")
        sender = sender.strip()
        with self._lock:
            conversation = self._conversations.get(sender)
            if not conversation or not conversation["messages"]:
                raise ValueError("会话不存在")
            with closing(self._connect_database()) as db:
                with db:
                    if pinned:
                        pinned_at = datetime.now().astimezone().isoformat(
                            timespec="microseconds"
                        )
                        db.execute(
                            "INSERT INTO pinned_conversations (sender, pinned_at) "
                            "VALUES (?, ?) ON CONFLICT(sender) DO UPDATE SET "
                            "pinned_at = excluded.pinned_at",
                            (sender, pinned_at),
                        )
                        self._pinned_conversations[sender] = pinned_at
                    else:
                        db.execute(
                            "DELETE FROM pinned_conversations WHERE sender = ?",
                            (sender,),
                        )
                        self._pinned_conversations.pop(sender, None)
            return {
                "sender": sender,
                "is_pinned": pinned,
                "pinned_at": self._pinned_conversations.get(sender),
            }

    def get_friend_auto_accept_status(self):
        with self._lock:
            return self._friend_auto_accept_enabled

    def set_friend_auto_accept(self, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("自动同意好友申请开关无效")
        if not self._friend_auto_accept_callback:
            raise RuntimeError("自动同意好友申请功能未连接到微信服务")
        with self._friend_auto_accept_lock:
            result = self._friend_auto_accept_callback(enabled)
            with self._lock:
                self._friend_auto_accept_enabled = enabled
        return {"enabled": enabled, "result": result}

    def get_transfer_auto_accept_status(self):
        with self._lock:
            return self._transfer_auto_accept_enabled

    def set_transfer_auto_accept(self, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("自动收款开关无效")
        if not self._transfer_auto_accept_callback:
            raise RuntimeError("自动收款功能未连接到微信服务")
        with self._transfer_auto_accept_lock:
            result = self._transfer_auto_accept_callback(enabled)
            with self._lock:
                self._transfer_auto_accept_enabled = enabled
        return {"enabled": enabled, "result": result}

    def get_auto_reply_settings(self, sender):
        with self._lock:
            settings = self._auto_reply_settings.get(sender)
            return dict(settings) if settings else {
                "enabled": False,
                "ai_base_url": "",
                "ai_api_key": "",
                "ai_model": "",
                "ai_persona": "",
            }

    def get_global_auto_reply_settings(self):
        with self._lock:
            return {
                **self._global_auto_reply_settings,
                "keyword_rules": [
                    {
                        "keywords": list(rule["keywords"]),
                        "replies": list(rule["replies"]),
                    }
                    for rule in self._global_auto_reply_settings["keyword_rules"]
                ],
            }

    def save_global_auto_reply_settings(
        self,
        enabled,
        mode,
        ai_base_url,
        ai_api_key,
        ai_model,
        ai_persona,
        keyword_rules,
    ):
        if not isinstance(enabled, bool):
            raise ValueError("全局自动回复开关无效")
        if not isinstance(mode, str) or mode not in {"ai", "keyword"}:
            raise ValueError("请选择 AI 自动回复或关键词回复")
        if not all(
            isinstance(value, str)
            for value in (ai_base_url, ai_api_key, ai_model, ai_persona)
        ):
            raise ValueError("AI 配置格式无效")
        if not isinstance(keyword_rules, list):
            raise ValueError("关键词规则格式无效")

        with self._lock:
            ai_api_key = ai_api_key.strip() or self._global_auto_reply_settings[
                "ai_api_key"
            ]
        ai_base_url = ai_base_url.strip().rstrip("/")
        ai_api_key = ai_api_key.strip()
        ai_model = ai_model.strip()
        ai_persona = ai_persona.strip()
        if (
            len(ai_base_url) > 500
            or len(ai_api_key) > 1000
            or len(ai_model) > 150
            or len(ai_persona) > 2000
        ):
            raise ValueError("AI 配置超出长度限制")

        normalized_rules = []
        total_chars = 0
        for rule in keyword_rules:
            if not isinstance(rule, dict):
                raise ValueError("关键词规则格式无效")
            keywords = rule.get("keywords")
            replies = rule.get("replies")
            if (
                not isinstance(keywords, list)
                or any(not isinstance(keyword, str) for keyword in keywords)
                or not isinstance(replies, list)
                or any(not isinstance(reply, str) for reply in replies)
            ):
                raise ValueError("关键词或回复内容格式无效")
            keywords = list(dict.fromkeys(
                keyword.strip() for keyword in keywords if keyword.strip()
            ))
            replies = [reply.strip() for reply in replies if reply.strip()]
            if not keywords and not replies:
                continue
            if not keywords or not replies:
                raise ValueError("每条关键词规则都需要填写关键词和回复内容")
            if len(keywords) > 50 or len(replies) > 50:
                raise ValueError("每条规则最多填写 50 个关键词和 50 条回复")
            if any(len(keyword) > 100 for keyword in keywords):
                raise ValueError("单个关键词不能超过 100 个字符")
            if any(len(reply) > 2000 for reply in replies):
                raise ValueError("单条回复不能超过 2000 个字符")
            total_chars += sum(map(len, keywords)) + sum(map(len, replies))
            normalized_rules.append({"keywords": keywords, "replies": replies})
        if len(normalized_rules) > 50 or total_chars > 10000:
            raise ValueError("关键词回复最多 50 组，内容合计不超过 10000 字")

        if enabled and mode == "ai":
            if not all((ai_base_url, ai_api_key, ai_model, ai_persona)):
                raise ValueError("启用 AI 自动回复前请填写 URL、Key、Model 和人格")
            parsed_url = urlsplit(ai_base_url)
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                raise ValueError("AI URL 必须是有效的 HTTP 或 HTTPS 地址")
        if enabled and mode == "keyword" and not normalized_rules:
            raise ValueError("启用关键词回复前请至少添加一条完整规则")

        settings = {
            "enabled": enabled,
            "mode": mode,
            "ai_base_url": ai_base_url,
            "ai_api_key": ai_api_key,
            "ai_model": ai_model,
            "ai_persona": ai_persona,
            "keyword_rules": normalized_rules,
        }
        with self._lock:
            with closing(self._connect_database()) as db:
                with db:
                    db.execute(
                        "UPDATE global_auto_reply_settings SET "
                        "enabled = ?, mode = ?, ai_base_url = ?, ai_api_key = ?, "
                        "ai_model = ?, ai_persona = ?, keyword_rules = ? "
                        "WHERE id = 1",
                        (
                            int(enabled),
                            mode,
                            ai_base_url,
                            ai_api_key,
                            ai_model,
                            ai_persona,
                            json.dumps(normalized_rules, ensure_ascii=False),
                        ),
                    )
            self._global_auto_reply_settings = settings
            self._last_error = ""
            return self.get_global_auto_reply_settings()

    def _generate_ai_reply(self, sender, settings):
        base_url = settings["ai_base_url"].rstrip("/")
        parsed_url = urlsplit(base_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise RuntimeError("AI_BASE_URL 必须是有效的 HTTP 或 HTTPS 地址")
        endpoint = (
            base_url
            if base_url.endswith("/chat/completions")
            else base_url + "/chat/completions"
        )
        with self._lock:
            history = list(
                self._conversations.get(sender, {"messages": []})["messages"][-20:]
            )
        messages = [{
            "role": "system",
            "content": "请遵循以下人格设定与用户自然对话：\n" + settings["ai_persona"],
        }]
        messages.extend(
            {
                "role": "user" if message["direction"] == "incoming" else "assistant",
                "content": message["content"],
            }
            for message in history
        )
        body = json.dumps(
            {"model": settings["ai_model"], "messages": messages},
            ensure_ascii=False,
        ).encode("utf-8")
        request = Request(
            endpoint,
            data=body,
            headers={
                "Authorization": "Bearer " + settings["ai_api_key"],
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=60) as response:
                result = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            details = exc.read().decode("utf-8", "replace")[:500]
            raise RuntimeError(f"AI 接口返回 HTTP {exc.code}: {details}") from exc
        except (URLError, TimeoutError) as exc:
            raise RuntimeError(f"无法连接 AI 接口：{exc}") from exc
        try:
            reply = result["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("AI 接口返回格式无效") from exc
        if not isinstance(reply, str) or not reply.strip():
            raise RuntimeError("AI 未返回有效回复内容")
        return reply.strip()

    def _run_auto_reply(self, sender, settings):
        try:
            reply = self._generate_ai_reply(sender, settings)
            self._send_message(sender, reply)
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            logging.exception("AI 自动回复失败，联系人：%s", sender)
            with self._lock:
                self._last_error = str(exc)

    def _run_global_auto_reply(self, sender, settings, content):
        try:
            if settings["mode"] == "ai":
                reply = self._generate_ai_reply(sender, settings)
                self._send_message(sender, reply)
                return
            lowered_content = content.casefold()
            for rule in settings["keyword_rules"]:
                if any(
                    keyword.casefold() in lowered_content
                    for keyword in rule["keywords"]
                ):
                    for reply in rule["replies"]:
                        self._send_message(sender, reply)
                    return
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            logging.exception("全局自动回复失败，联系人：%s", sender)
            with self._lock:
                self._last_error = str(exc)

    @staticmethod
    def _time_window_minutes(start_time, end_time):
        try:
            start = datetime.strptime(start_time, "%H:%M")
            end = datetime.strptime(end_time, "%H:%M")
        except (TypeError, ValueError) as exc:
            raise ValueError("请选择有效的开始和结束时间") from exc
        duration = (end.hour * 60 + end.minute - start.hour * 60 - start.minute) % 1440
        if not 10 <= duration <= 30:
            raise ValueError("发送时间范围必须在 10 到 30 分钟之间")
        return duration

    def get_proactive_settings(self, sender):
        with self._lock:
            settings = self._proactive_settings.get(
                sender,
                {
                    "messages": [],
                    "start_time": "",
                    "end_time": "",
                    "random_message": False,
                },
            )
            job = self._proactive_jobs.get(sender)
            return {
                **settings,
                "running": bool(job and job["thread"].is_alive()),
                "status": job["status"] if job else "stopped",
            }

    def save_proactive_settings(
        self, sender, messages, start_time, end_time, random_message
    ):
        if not isinstance(messages, list) or any(
            not isinstance(message, str) for message in messages
        ):
            raise ValueError("发送内容格式无效")
        messages = [message.strip() for message in messages if message.strip()]
        if not messages:
            raise ValueError("请至少填写一条主动发送内容")
        if len(messages) > 50 or sum(map(len, messages)) > 10000:
            raise ValueError("主动发送内容最多 50 条，合计不超过 10000 字")
        self._time_window_minutes(start_time, end_time)
        with self._lock:
            job = self._proactive_jobs.get(sender)
            if job and job["thread"].is_alive():
                raise ValueError("请先停止主动发送，再修改配置")
            settings = {
                "messages": messages,
                "start_time": start_time,
                "end_time": end_time,
                "random_message": random_message,
            }
            with closing(self._connect_database()) as db:
                with db:
                    db.execute(
                        "INSERT INTO proactive_send_settings "
                        "(sender, messages, start_time, end_time, random_message) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(sender) DO UPDATE SET "
                        "messages = excluded.messages, "
                        "start_time = excluded.start_time, "
                        "end_time = excluded.end_time, "
                        "random_message = excluded.random_message",
                        (
                            sender,
                            json.dumps(messages, ensure_ascii=False),
                            start_time,
                            end_time,
                            int(random_message),
                        ),
                    )
            self._proactive_settings[sender] = settings
            return self.get_proactive_settings(sender)

    def _scheduled_send_delay(self, start_time, end_time, now=None):
        duration = self._time_window_minutes(start_time, end_time)
        now = now or datetime.now().astimezone()
        start_hour, start_minute = map(int, start_time.split(":"))
        start = now.replace(
            hour=start_hour, minute=start_minute, second=0, microsecond=0
        )
        end = start + timedelta(minutes=duration)
        if now > end:
            start += timedelta(days=1)
            end += timedelta(days=1)
        earliest = max(0.0, (start - now).total_seconds())
        latest = max(earliest, (end - now).total_seconds())
        return random.uniform(earliest, latest)

    def _run_proactive_send(self, sender, settings, job):
        status = "stopped"
        try:
            delay = self._scheduled_send_delay(
                settings["start_time"], settings["end_time"]
            )
            if job["stop_event"].wait(delay):
                return
            with self._lock:
                if self._proactive_jobs.get(sender) is not job:
                    return
                if job["stop_event"].is_set():
                    return
                job["status"] = "sending"
            content = (
                random.choice(settings["messages"])
                if settings["random_message"]
                else settings["messages"][0]
            )
            self._send_message(sender, content)
            status = "sent"
        except (OSError, RuntimeError, sqlite3.Error, ValueError) as exc:
            logging.exception("主动发送失败，联系人：%s", sender)
            status = "failed"
            with self._lock:
                self._last_error = str(exc)
        finally:
            with self._lock:
                if self._proactive_jobs.get(sender) is job:
                    job["status"] = status

    def start_proactive_send(self, sender):
        with self._lock:
            settings = self._proactive_settings.get(sender)
            if not settings or not settings["messages"]:
                raise ValueError("请先保存主动发送配置")
            self._time_window_minutes(
                settings["start_time"], settings["end_time"]
            )
            current_job = self._proactive_jobs.get(sender)
            if current_job and current_job["thread"].is_alive():
                raise ValueError("主动发送已在运行")
            job = {"stop_event": threading.Event(), "status": "waiting"}
            thread = threading.Thread(
                target=self._run_proactive_send,
                args=(sender, dict(settings), job),
                name="proactive-send",
                daemon=True,
            )
            job["thread"] = thread
            self._proactive_jobs[sender] = job
            thread.start()
            return self.get_proactive_settings(sender)

    def stop_proactive_send(self, sender):
        with self._lock:
            job = self._proactive_jobs.get(sender)
            if not job or not job["thread"].is_alive():
                return self.get_proactive_settings(sender)
            job["stop_event"].set()
            job["status"] = "stopped"
            return self.get_proactive_settings(sender)

    def start(self):
        if self._server_thread and self._server_thread.is_alive():
            return
        self._server = self._create_server()
        self._server_thread = threading.Thread(
            target=self._server.serve_forever,
            name="web-service",
            daemon=True,
        )
        self._server_thread.start()

    def _create_server(self):
        service = self
        static_dir = Path(__file__).resolve().parent / "siatic"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                logging.info("WebService: " + fmt, *args)

            def _json_response(self, payload, status=200):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self):
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    raise ValueError("请求长度无效")
                if length < 0 or length > service.MAX_BODY_SIZE:
                    raise ValueError("请求内容过大")
                raw = self.rfile.read(length)
                try:
                    return json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise ValueError("请求内容必须是有效的 JSON")

            def _static_response(self, filename, content_type):
                try:
                    body = (static_dir / filename).read_bytes()
                except OSError:
                    self._json_response({"error": "页面文件不可用"}, 500)
                    return
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path == "/":
                    self._static_response("index.html", "text/html; charset=utf-8")
                elif parsed.path == "/index.css":
                    self._static_response("index.css", "text/css; charset=utf-8")
                elif parsed.path == "/api/conversations":
                    with service._lock:
                        conversations = []
                        for sender, data in service._conversations.items():
                            if not data["messages"]:
                                continue
                            latest = data["messages"][-1]
                            conversations.append({
                                "sender": sender,
                                "last_message": latest["content"],
                                "last_timestamp": latest["timestamp"],
                                "last_direction": latest["direction"],
                                "unread": data["unread"],
                                "is_pinned": sender in service._pinned_conversations,
                                "pinned_at": service._pinned_conversations.get(sender),
                            })
                        conversations.sort(
                            key=lambda item: (
                                item["is_pinned"],
                                item["pinned_at"] or "",
                                item["last_timestamp"],
                            ),
                            reverse=True,
                        )
                    self._json_response({"conversations": conversations})
                elif parsed.path == "/api/messages":
                    sender = parse_qs(parsed.query).get("sender", [""])[0]
                    if not sender:
                        self._json_response({"error": "缺少联系人"}, 400)
                        return
                    with service._lock:
                        data = service._conversations.get(
                            sender, {"messages": [], "unread": 0}
                        )
                        messages = list(data["messages"])
                        data["unread"] = 0
                        with closing(service._connect_database()) as db:
                            with db:
                                db.execute(
                                    "UPDATE messages SET is_read = 1 "
                                    "WHERE sender = ? AND direction = 'incoming'",
                                    (sender,),
                                )
                    self._json_response({"messages": messages})
                elif parsed.path.startswith("/media/"):
                    filename = unquote(parsed.path[len("/media/"):])
                    if not re.fullmatch(
                        r"[0-9a-f]{32}\.(?:jpg|jpeg|png|gif|webp|bmp)", filename
                    ):
                        self._json_response({"error": "媒体不存在"}, 404)
                        return
                    content_type = MEDIA_CONTENT_TYPES.get(
                        Path(filename).suffix.lower()
                    )
                    try:
                        body = (service._media_dir / filename).read_bytes()
                    except OSError:
                        self._json_response({"error": "媒体不存在"}, 404)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header(
                        "Cache-Control", "public, max-age=31536000, immutable"
                    )
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                elif parsed.path == "/api/settings":
                    sender = parse_qs(parsed.query).get("sender", [""])[0].strip()
                    if not sender:
                        self._json_response({"error": "缺少联系人"}, 400)
                        return
                    with service._lock:
                        settings = service.get_auto_reply_settings(sender)
                        settings = {
                            "enabled": settings["enabled"],
                            "ai_base_url": settings["ai_base_url"],
                            "ai_model": settings["ai_model"],
                            "ai_persona": settings["ai_persona"],
                            "has_api_key": bool(settings["ai_api_key"]),
                            "last_error": service._last_error,
                        }
                    self._json_response(settings)
                elif parsed.path == "/api/global-settings":
                    settings = service.get_global_auto_reply_settings()
                    self._json_response({
                        "enabled": settings["enabled"],
                        "mode": settings["mode"],
                        "ai_base_url": settings["ai_base_url"],
                        "ai_model": settings["ai_model"],
                        "ai_persona": settings["ai_persona"],
                        "has_api_key": bool(settings["ai_api_key"]),
                        "keyword_rules": settings["keyword_rules"],
                    })
                elif parsed.path == "/api/auto-accept-friend":
                    self._json_response({
                        "enabled": service.get_friend_auto_accept_status(),
                    })
                elif parsed.path == "/api/auto-accept-transfer":
                    self._json_response({
                        "enabled": service.get_transfer_auto_accept_status(),
                    })
                elif parsed.path == "/api/proactive":
                    sender = parse_qs(parsed.query).get("sender", [""])[0].strip()
                    if not sender:
                        self._json_response({"error": "缺少联系人"}, 400)
                        return
                    self._json_response(service.get_proactive_settings(sender))
                else:
                    self._json_response({"error": "未找到页面"}, 404)

            def do_POST(self):
                parsed = urlparse(self.path)
                try:
                    payload = self._read_json()
                    if not isinstance(payload, dict):
                        raise ValueError("请求内容格式无效")
                    if parsed.path == "/api/reply":
                        sender = payload.get("sender")
                        content = payload.get("content")
                        if not isinstance(sender, str) or not sender.strip():
                            raise ValueError("联系人不能为空")
                        if not isinstance(content, str) or not content.strip():
                            raise ValueError("回复内容不能为空")
                        result = service._send_message(sender.strip(), content.strip())
                        self._json_response({"ok": True, "result": result})
                    elif parsed.path == "/api/conversations/pin":
                        result = service.set_conversation_pinned(
                            payload.get("sender"),
                            payload.get("is_pinned"),
                        )
                        self._json_response({"ok": True, **result})
                    elif parsed.path == "/api/global-settings":
                        enabled = payload.get("enabled")
                        mode = payload.get("mode")
                        ai_base_url = payload.get("ai_base_url")
                        ai_api_key = payload.get("ai_api_key", "")
                        ai_model = payload.get("ai_model")
                        ai_persona = payload.get("ai_persona")
                        keyword_rules = payload.get("keyword_rules")
                        result = service.save_global_auto_reply_settings(
                            enabled,
                            mode,
                            ai_base_url,
                            ai_api_key,
                            ai_model,
                            ai_persona,
                            keyword_rules,
                        )
                        self._json_response({
                            "ok": True,
                            "has_api_key": bool(result["ai_api_key"]),
                        })
                    elif parsed.path == "/api/auto-accept-friend":
                        enabled = payload.get("enabled")
                        if not isinstance(enabled, bool):
                            raise ValueError("自动同意好友申请开关无效")
                        result = service.set_friend_auto_accept(enabled)
                        self._json_response({"ok": True, **result})
                    elif parsed.path == "/api/auto-accept-transfer":
                        enabled = payload.get("enabled")
                        if not isinstance(enabled, bool):
                            raise ValueError("自动收款开关无效")
                        result = service.set_transfer_auto_accept(enabled)
                        self._json_response({"ok": True, **result})
                    elif parsed.path == "/api/settings":
                        sender = payload.get("sender")
                        enabled = payload.get("enabled")
                        ai_base_url = payload.get("ai_base_url")
                        ai_api_key = payload.get("ai_api_key", "")
                        ai_model = payload.get("ai_model")
                        ai_persona = payload.get("ai_persona")
                        if not isinstance(sender, str) or not sender.strip():
                            raise ValueError("联系人不能为空")
                        if not isinstance(enabled, bool):
                            raise ValueError("自动回复开关无效")
                        if not isinstance(ai_base_url, str):
                            raise ValueError("AI_BASE_URL 无效")
                        if not isinstance(ai_api_key, str):
                            raise ValueError("AI_API_KEY 无效")
                        if not isinstance(ai_model, str):
                            raise ValueError("AI_MODEL 无效")
                        if not isinstance(ai_persona, str):
                            raise ValueError("AI 人格无效")
                        sender = sender.strip()
                        ai_base_url = ai_base_url.strip().rstrip("/")
                        ai_api_key = ai_api_key.strip()
                        ai_model = ai_model.strip()
                        ai_persona = ai_persona.strip()
                        with service._lock:
                            existing = service.get_auto_reply_settings(sender)
                            if not ai_api_key:
                                ai_api_key = existing["ai_api_key"]
                            if enabled and not all((
                                ai_base_url,
                                ai_api_key,
                                ai_model,
                                ai_persona,
                            )):
                                raise ValueError("启用 AI 自动回复前请填写全部 4 个参数")
                            with closing(service._connect_database()) as db:
                                with db:
                                    db.execute(
                                        "INSERT INTO auto_reply_settings "
                                        "(sender, enabled, ai_base_url, ai_api_key, ai_model, ai_persona) "
                                        "VALUES (?, ?, ?, ?, ?, ?) "
                                        "ON CONFLICT(sender) DO UPDATE SET "
                                        "enabled = excluded.enabled, ai_base_url = excluded.ai_base_url, "
                                        "ai_api_key = excluded.ai_api_key, ai_model = excluded.ai_model, "
                                        "ai_persona = excluded.ai_persona",
                                        (
                                            sender,
                                            int(enabled),
                                            ai_base_url,
                                            ai_api_key,
                                            ai_model,
                                            ai_persona,
                                        ),
                                    )
                            service._auto_reply_settings[sender] = {
                                "enabled": enabled,
                                "ai_base_url": ai_base_url,
                                "ai_api_key": ai_api_key,
                                "ai_model": ai_model,
                                "ai_persona": ai_persona,
                            }
                            service._last_error = ""
                        self._json_response({
                            "ok": True,
                            "has_api_key": bool(ai_api_key),
                        })
                    elif parsed.path == "/api/proactive/settings":
                        sender = payload.get("sender")
                        messages = payload.get("messages")
                        start_time = payload.get("start_time")
                        end_time = payload.get("end_time")
                        random_message = payload.get("random_message")
                        if not isinstance(sender, str) or not sender.strip():
                            raise ValueError("联系人不能为空")
                        if not isinstance(messages, list) or any(
                            not isinstance(message, str) for message in messages
                        ):
                            raise ValueError("发送内容格式无效")
                        if not isinstance(start_time, str) or not isinstance(end_time, str):
                            raise ValueError("发送时间范围无效")
                        if not isinstance(random_message, bool):
                            raise ValueError("随机发送选项无效")
                        messages = [message.strip() for message in messages if message.strip()]
                        result = service.save_proactive_settings(
                            sender.strip(),
                            messages,
                            start_time.strip(),
                            end_time.strip(),
                            random_message,
                        )
                        self._json_response({"ok": True, **result})
                    elif parsed.path in {
                        "/api/proactive/start",
                        "/api/proactive/stop",
                    }:
                        sender = payload.get("sender")
                        if not isinstance(sender, str) or not sender.strip():
                            raise ValueError("联系人不能为空")
                        if parsed.path == "/api/proactive/start":
                            result = service.start_proactive_send(sender.strip())
                        else:
                            result = service.stop_proactive_send(sender.strip())
                        self._json_response({"ok": True, **result})
                    else:
                        self._json_response({"error": "未找到接口"}, 404)
                except ValueError as exc:
                    self._json_response({"error": str(exc)}, 400)
                except (OSError, RuntimeError, sqlite3.Error) as exc:
                    logging.exception("Web API 操作失败")
                    with service._lock:
                        service._last_error = str(exc)
                    self._json_response({"error": str(exc)}, 502)

        return ThreadingHTTPServer((self.host, self.port), Handler)

    def receive_data(
        self,
        seq,
        sender,
        recipient,
        msg_type,
        event_time,
        content,
        *,
        kind="text",
        raw_content=None,
        extra=None,
        media_data=None,
        media_mime=None,
        media_width=None,
        media_height=None,
    ):
        if not isinstance(sender, str) or not sender.strip():
            logging.warning("忽略无效消息事件：联系人为空")
            return
        if not isinstance(content, str) or not content.strip():
            logging.warning("忽略无效消息事件：消息内容为空或非文本")
            return
        sender = sender.strip()
        media_path = None
        if isinstance(media_data, (bytes, bytearray)) and media_data:
            media_path = self._store_media(bytes(media_data), media_mime)
            if media_path is None:
                media_mime = None
                media_width = None
                media_height = None
        message = self._append_message(
            sender,
            content,
            "incoming",
            seq=seq,
            recipient=recipient,
            msg_type=msg_type,
            event_time=event_time,
            kind=kind,
            raw_content=raw_content,
            extra=extra,
            media_path=media_path,
            media_mime=media_mime if media_path else None,
            media_width=media_width if media_path else None,
            media_height=media_height if media_path else None,
        )
        if message is None:
            logging.debug("忽略已处理的消息事件，序号：%s", seq)
            return
        settings = self.get_auto_reply_settings(sender)
        if settings["enabled"]:
            threading.Thread(
                target=self._run_auto_reply,
                args=(sender, settings),
                name="ai-auto-reply",
                daemon=True,
            ).start()
            return
        global_settings = self.get_global_auto_reply_settings()
        if global_settings["enabled"]:
            threading.Thread(
                target=self._run_global_auto_reply,
                args=(sender, global_settings, content),
                name="global-auto-reply",
                daemon=True,
            ).start()

    def send_msg(self, target, content):
        return self._send_message(target, content)
