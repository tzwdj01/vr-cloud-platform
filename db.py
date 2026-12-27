"""SQLite database layer for the self-hosted VR panorama cloud platform."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

DEFAULT_SESSION_TTL = 24 * 3600
REMEMBER_SESSION_TTL = 30 * 24 * 3600
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32


def hash_password(password: str, salt_hex: Optional[str] = None) -> tuple[str, str]:
    if salt_hex is None:
        salt_bytes = secrets.token_bytes(16)
        salt_hex = salt_bytes.hex()
    else:
        salt_bytes = bytes.fromhex(salt_hex)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt_bytes,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    ).hex()
    return salt_hex, digest


def verify_password(password: str, salt_hex: str, expected_hash_hex: str) -> bool:
    _, candidate = hash_password(password, salt_hex)
    return hmac.compare_digest(candidate, expected_hash_hex)


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def slugify(text: str) -> str:
    import re
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (text or "").strip().lower()).strip("-")
    if not s:
        s = "project-" + secrets.token_hex(3)
    return s[:64]


class PlatformDB:
    """Thread-safe SQLite store for users, projects, scenes, hotspots, and audit logs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._local = threading.local()
        self.init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.db_path), timeout=20.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    def init_db(self) -> None:
        with self._lock:
            conn = self._conn()
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    display_name TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('admin', 'editor', 'viewer')),
                    password_salt TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL,
                    last_login_at INTEGER
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    ip TEXT,
                    user_agent TEXT,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS projects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slug TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    cover_path TEXT NOT NULL DEFAULT '',
                    is_public INTEGER NOT NULL DEFAULT 0,
                    default_scene_id INTEGER,
                    owner_id INTEGER,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    FOREIGN KEY(owner_id) REFERENCES users(id) ON DELETE SET NULL
                );

                CREATE TABLE IF NOT EXISTS scenes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    tile_size INTEGER NOT NULL DEFAULT 512,
                    levels_json TEXT NOT NULL DEFAULT '[512,1024,2048]',
                    face_size INTEGER NOT NULL DEFAULT 2048,
                    initial_yaw REAL NOT NULL DEFAULT 0.0,
                    initial_pitch REAL NOT NULL DEFAULT 0.0,
                    initial_fov REAL NOT NULL DEFAULT 1.75,
                    fov_min REAL NOT NULL DEFAULT 0.45,
                    fov_max REAL NOT NULL DEFAULT 2.15,
                    thumb_path TEXT NOT NULL DEFAULT '',
                    radar_image_path TEXT NOT NULL DEFAULT '',
                    radar_heading_offset REAL NOT NULL DEFAULT 0.0,
                    audio_path TEXT NOT NULL DEFAULT '',
                    source_ref TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS hotspots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scene_id INTEGER NOT NULL,
                    type TEXT NOT NULL CHECK(type IN ('info', 'scene')),
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    ata_chapter TEXT NOT NULL DEFAULT '',
                    image_path TEXT NOT NULL DEFAULT '',
                    target_scene_id INTEGER,
                    yaw REAL NOT NULL DEFAULT 0.0,
                    pitch REAL NOT NULL DEFAULT 0.0,
                    style_color TEXT NOT NULL DEFAULT '#38bdf8',
                    show_label INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    FOREIGN KEY(scene_id) REFERENCES scenes(id) ON DELETE CASCADE,
                    FOREIGN KEY(target_scene_id) REFERENCES scenes(id) ON DELETE SET NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT,
                    action TEXT NOT NULL,
                    detail TEXT,
                    ip TEXT,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS import_jobs (
                    id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    quality TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    stage_text TEXT NOT NULL DEFAULT '',
                    total_scenes INTEGER NOT NULL DEFAULT 0,
                    done_scenes INTEGER NOT NULL DEFAULT 0,
                    project_id INTEGER,
                    project_slug TEXT NOT NULL DEFAULT '',
                    error_msg TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    finished_at INTEGER
                );

                CREATE TABLE IF NOT EXISTS exam_attempts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL,
                    scene_id INTEGER,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'scene',
                    total_questions INTEGER NOT NULL,
                    correct_count INTEGER NOT NULL,
                    wrong_clicks INTEGER NOT NULL DEFAULT 0,
                    score REAL NOT NULL,
                    duration_sec INTEGER NOT NULL DEFAULT 0,
                    details_json TEXT NOT NULL DEFAULT '[]',
                    created_at INTEGER NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_scenes_project ON scenes(project_id, sort_order);
                CREATE INDEX IF NOT EXISTS idx_hotspots_scene ON hotspots(scene_id, sort_order);
                CREATE INDEX IF NOT EXISTS idx_exams_project ON exam_attempts(project_id, created_at DESC);
                """
            )
            now = int(time.time())
            if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
                seeds = [
                    ("admin", "系统管理员", "admin", "Admin@737NG"),
                    ("instructor", "机务教员", "editor", "Teach@737NG"),
                    ("trainee", "机务学员", "viewer", "737NG@2026"),
                ]
                for uname, dname, role, pwd in seeds:
                    salt, digest = hash_password(pwd)
                    conn.execute(
                        """
                        INSERT INTO users (username, display_name, role, password_salt, password_hash, is_active, created_at)
                        VALUES (?, ?, ?, ?, ?, 1, ?)
                        """,
                        (uname, dname, role, salt, digest, now),
                    )
                conn.execute(
                    "INSERT INTO audit_logs (username, action, detail, ip, created_at) VALUES (?, ?, ?, ?, ?)",
                    ("system", "init_seed", "Initialized admin, instructor, and trainee accounts", "127.0.0.1", now),
                )
            conn.commit()

    def _audit(self, conn: sqlite3.Connection, username: str, action: str, detail: str = "", ip: str = "") -> None:
        conn.execute(
            "INSERT INTO audit_logs (username, action, detail, ip, created_at) VALUES (?, ?, ?, ?, ?)",
            (username or "", action, detail[:500], ip, int(time.time())),
        )

    def log_action(self, username: str, action: str, detail: str = "", ip: str = "") -> None:
        with self._lock:
            conn = self._conn()
            self._audit(conn, username, action, detail, ip)
            conn.commit()

    # ── Auth & Sessions ──────────────────────────────────────────────
    def authenticate(
        self, username: str, password: str, ip: str = "", ua: str = "", remember: bool = False
    ) -> Optional[tuple[str, dict[str, Any], int]]:
        uname = (username or "").strip()
        if not uname or not password:
            return None
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            row = conn.execute("SELECT * FROM users WHERE username = ?", (uname,)).fetchone()
            if row is None or not row["is_active"]:
                self._audit(conn, uname, "login_failed", "unknown_or_disabled", ip)
                conn.commit()
                return None
            if not verify_password(password, row["password_salt"], row["password_hash"]):
                self._audit(conn, uname, "login_failed", "wrong_password", ip)
                conn.commit()
                return None
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            ttl = REMEMBER_SESSION_TTL if remember else DEFAULT_SESSION_TTL
            raw_token = secrets.token_urlsafe(32)
            conn.execute(
                """
                INSERT INTO sessions (token_hash, user_id, created_at, expires_at, ip, user_agent)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (hash_token(raw_token), row["id"], now, now + ttl, ip, (ua or "")[:250]),
            )
            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now, row["id"]))
            self._audit(conn, uname, "login_success", f"remember={int(bool(remember))}", ip)
            conn.commit()
            return (
                raw_token,
                {
                    "id": row["id"],
                    "username": row["username"],
                    "display_name": row["display_name"],
                    "role": row["role"],
                    "is_active": True,
                    "created_at": row["created_at"],
                    "last_login_at": now,
                },
                ttl,
            )

    def get_session_user(self, raw_token: Optional[str]) -> Optional[dict[str, Any]]:
        if not raw_token:
            return None
        now = int(time.time())
        tok_hash = hash_token(raw_token)
        with self._lock:
            conn = self._conn()
            row = conn.execute(
                """
                SELECT u.id, u.username, u.display_name, u.role, u.is_active, u.created_at, u.last_login_at,
                       s.expires_at
                FROM sessions s JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (tok_hash,),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] < now or not row["is_active"]:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (tok_hash,))
                conn.commit()
                return None
            return {
                "id": row["id"],
                "username": row["username"],
                "display_name": row["display_name"],
                "role": row["role"],
                "is_active": bool(row["is_active"]),
                "created_at": row["created_at"],
                "last_login_at": row["last_login_at"],
            }

    def revoke_session(self, raw_token: Optional[str], ip: str = "") -> None:
        if not raw_token:
            return
        tok_hash = hash_token(raw_token)
        with self._lock:
            conn = self._conn()
            row = conn.execute(
                "SELECT u.username FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
                (tok_hash,),
            ).fetchone()
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (tok_hash,))
            if row:
                self._audit(conn, row["username"], "logout", "session_revoked", ip)
            conn.commit()

    # ── Users CRUD ───────────────────────────────────────────────────
    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn().execute(
                "SELECT id, username, display_name, role, is_active, created_at, last_login_at FROM users ORDER BY id ASC"
            ).fetchall()
            return [
                {**dict(r), "is_active": bool(r["is_active"])}
                for r in rows
            ]

    def create_user(
        self, username: str, password: str, display_name: str = "", role: str = "viewer", actor: str = "system", ip: str = ""
    ) -> dict[str, Any]:
        uname = (username or "").strip()
        if not (2 <= len(uname) <= 48):
            raise ValueError("用户名长度需在 2-48 字符之间")
        if len(password or "") < 4:
            raise ValueError("密码长度至少为 4 位")
        if role not in ("admin", "editor", "viewer"):
            raise ValueError("角色必须为 admin、editor 或 viewer")
        dname = (display_name or uname).strip()
        salt, digest = hash_password(password)
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO users (username, display_name, role, password_salt, password_hash, is_active, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    """,
                    (uname, dname, role, salt, digest, now),
                )
            except sqlite3.IntegrityError as e:
                raise ValueError(f"用户名 '{uname}' 已存在") from e
            self._audit(conn, actor, "user_created", f"username={uname}, role={role}", ip)
            conn.commit()
            return {
                "id": cur.lastrowid,
                "username": uname,
                "display_name": dname,
                "role": role,
                "is_active": True,
                "created_at": now,
                "last_login_at": None,
            }

    def update_user_role(self, user_id: int, role: str, actor: str = "system", ip: str = "") -> None:
        if role not in ("admin", "editor", "viewer"):
            raise ValueError("角色必须为 admin、editor 或 viewer")
        with self._lock:
            conn = self._conn()
            row = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                raise ValueError("账户不存在")
            conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
            self._audit(conn, actor, "user_role", f"target={row['username']}, role={role}", ip)
            conn.commit()

    def update_password(self, target: int | str, new_password: str, actor: str = "system", ip: str = "") -> None:
        if len(new_password or "") < 4:
            raise ValueError("新密码长度至少为 4 位")
        salt, digest = hash_password(new_password)
        with self._lock:
            conn = self._conn()
            if isinstance(target, int):
                row = conn.execute("SELECT id, username FROM users WHERE id = ?", (target,)).fetchone()
            else:
                row = conn.execute("SELECT id, username FROM users WHERE username = ?", (target,)).fetchone()
            if not row:
                raise ValueError("账户不存在")
            conn.execute(
                "UPDATE users SET password_salt = ?, password_hash = ? WHERE id = ?",
                (salt, digest, row["id"]),
            )
            self._audit(conn, actor, "password_reset", f"target={row['username']}", ip)
            conn.commit()

    def set_user_active(self, user_id: int, active: bool, actor: str = "system", ip: str = "") -> None:
        with self._lock:
            conn = self._conn()
            row = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                raise ValueError("账户不存在")
            conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (1 if active else 0, user_id))
            if not active:
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            self._audit(conn, actor, "user_enable" if active else "user_disable", f"target={row['username']}", ip)
            conn.commit()

    def delete_user(self, user_id: int, actor: str = "system", ip: str = "") -> None:
        with self._lock:
            conn = self._conn()
            row = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                raise ValueError("账户不存在")
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            self._audit(conn, actor, "user_deleted", f"target={row['username']}", ip)
            conn.commit()

    def list_audit_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn().execute(
                "SELECT id, username, action, detail, ip, created_at FROM audit_logs ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_stats(self) -> dict[str, int]:
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            return {
                "users": int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]),
                "active_sessions": int(conn.execute("SELECT COUNT(*) FROM sessions WHERE expires_at >= ?", (now,)).fetchone()[0]),
                "projects": int(conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]),
                "scenes": int(conn.execute("SELECT COUNT(*) FROM scenes").fetchone()[0]),
                "hotspots": int(conn.execute("SELECT COUNT(*) FROM hotspots").fetchone()[0]),
                "exams": int(conn.execute("SELECT COUNT(*) FROM exam_attempts").fetchone()[0]),
            }

    # ── Import Jobs ──────────────────────────────────────────────────
    def create_import_job(self, job_id: str, url: str, quality: str, actor: str) -> dict[str, Any]:
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            conn.execute(
                """
                INSERT INTO import_jobs (id, url, quality, status, progress, stage_text, created_by, created_at)
                VALUES (?, ?, ?, 'queued', 0, '排队等待开始...', ?, ?)
                """,
                (job_id, url, quality, actor, now),
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM import_jobs WHERE id = ?", (job_id,)).fetchone())

    def update_import_job(self, job_id: str, **fields: Any) -> Optional[dict[str, Any]]:
        allowed = {
            "status", "progress", "stage_text", "total_scenes", "done_scenes",
            "project_id", "project_slug", "error_msg", "finished_at",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_import_job(job_id)
        set_sql = ", ".join(f"{k} = ?" for k in updates)
        with self._lock:
            conn = self._conn()
            conn.execute(f"UPDATE import_jobs SET {set_sql} WHERE id = ?", (*updates.values(), job_id))
            conn.commit()
            row = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def get_import_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn().execute("SELECT * FROM import_jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def list_import_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn().execute(
                "SELECT * FROM import_jobs ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
            return [dict(r) for r in rows]

    # ── Exam Attempts ────────────────────────────────────────────────
    def create_exam_attempt(
        self,
        project_id: int,
        scene_id: Optional[int],
        user: dict[str, Any],
        scope: str,
        duration_sec: int,
        details: list[dict[str, Any]],
        ip: str = "",
    ) -> dict[str, Any]:
        import json as _json
        if not isinstance(details, list) or not details:
            raise ValueError("考核明细不能为空")
        clean_details = []
        correct_count = 0
        wrong_clicks = 0
        for item in details[:300]:
            is_correct = bool(item.get("correct", False))
            wc = max(0, int(item.get("wrong_clicks", 0) or 0))
            if is_correct:
                correct_count += 1
            wrong_clicks += wc
            clean_details.append(
                {
                    "hotspot_id": item.get("hotspot_id"),
                    "scene_id": item.get("scene_id"),
                    "scene_title": str(item.get("scene_title", ""))[:80],
                    "title": str(item.get("title", ""))[:120],
                    "ata_chapter": str(item.get("ata_chapter", ""))[:40],
                    "correct": is_correct,
                    "attempts": max(1, int(item.get("attempts", wc + (1 if is_correct else 0)) or 1)),
                    "wrong_clicks": wc,
                    "wrong_titles": [str(x)[:100] for x in (item.get("wrong_titles") or [])[:5]],
                    "skipped": bool(item.get("skipped", False)),
                }
            )
        total_q = len(clean_details)
        score = round(100.0 * correct_count / total_q, 1) if total_q > 0 else 0.0
        clean_scope = scope if scope in ("scene", "project") else "scene"
        dur = max(0, int(duration_sec or 0))
        now = int(time.time())

        with self._lock:
            conn = self._conn()
            if not conn.execute("SELECT id FROM projects WHERE id = ?", (int(project_id),)).fetchone():
                raise ValueError("项目不存在")
            cur = conn.execute(
                """
                INSERT INTO exam_attempts (
                    project_id, scene_id, user_id, username, display_name, scope,
                    total_questions, correct_count, wrong_clicks, score, duration_sec, details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(project_id),
                    int(scene_id) if scene_id not in ("", None) else None,
                    int(user["id"]),
                    str(user["username"]),
                    str(user["display_name"]),
                    clean_scope,
                    total_q,
                    correct_count,
                    wrong_clicks,
                    score,
                    dur,
                    _json.dumps(clean_details, ensure_ascii=False),
                    now,
                ),
            )
            aid = cur.lastrowid
            self._audit(
                conn,
                user["username"],
                "exam_submitted",
                f"attempt={aid}, project_id={project_id}, score={score}, correct={correct_count}/{total_q}",
                ip,
            )
            conn.commit()
            row = conn.execute("SELECT * FROM exam_attempts WHERE id = ?", (aid,)).fetchone()
            out = dict(row)
            out["details"] = _json.loads(out.pop("details_json", "[]"))
            return out

    def list_exam_attempts(
        self, project_id: Optional[int] = None, user_id: Optional[int] = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        import json as _json
        clauses: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            clauses.append("e.project_id = ?")
            params.append(int(project_id))
        if user_id is not None:
            clauses.append("e.user_id = ?")
            params.append(int(user_id))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(limit, 500)))
        with self._lock:
            rows = self._conn().execute(
                f"""
                SELECT e.*, p.title AS project_title, p.slug AS project_slug, s.title AS scene_title
                FROM exam_attempts e
                JOIN projects p ON p.id = e.project_id
                LEFT JOIN scenes s ON s.id = e.scene_id
                {where}
                ORDER BY e.id DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    d["details"] = _json.loads(d.pop("details_json", "[]"))
                except ValueError:
                    d["details"] = []
                out.append(d)
            return out

    def get_exam_stats(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn().execute(
                "SELECT COUNT(*) AS cnt, COALESCE(AVG(score), 0) AS avg_score FROM exam_attempts"
            ).fetchone()
            return {"count": int(row["cnt"]), "avg_score": round(float(row["avg_score"]), 1)}

    def delete_exam_attempt(self, attempt_id: int, actor: str = "system", ip: str = "") -> None:
        with self._lock:
            conn = self._conn()
            conn.execute("DELETE FROM exam_attempts WHERE id = ?", (int(attempt_id),))
            self._audit(conn, actor, "exam_deleted", f"attempt={attempt_id}", ip)
            conn.commit()

    # ── Clean Seed Bootstrap ─────────────────────────────────────────
    def seed_from_json_if_empty(self, seed_path: Path) -> bool:
        """Auto-seed the initial project from seed JSON when booting with an empty projects table."""
        import json as _json
        if not seed_path.is_file():
            return False
        with self._lock:
            conn = self._conn()
            if conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] > 0:
                return False
            payload = _json.loads(seed_path.read_text(encoding="utf-8"))
            p_info = payload["project"]
            scenes_info = payload["scenes"]
            now = int(time.time())
            owner_row = conn.execute("SELECT id FROM users ORDER BY id ASC LIMIT 1").fetchone()
            owner_id = owner_row["id"] if owner_row else None

            cur = conn.execute(
                """
                INSERT INTO projects (slug, title, description, cover_path, is_public, default_scene_id, owner_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    p_info["slug"],
                    p_info["title"],
                    p_info.get("description", ""),
                    p_info.get("cover_path", ""),
                    1 if p_info.get("is_public") else 0,
                    p_info.get("default_scene_id"),
                    owner_id,
                    now,
                    now,
                ),
            )
            pid = cur.lastrowid

            for s in scenes_info:
                conn.execute(
                    """
                    INSERT INTO scenes (
                        id, project_id, title, sort_order, tile_size, levels_json, face_size,
                        initial_yaw, initial_pitch, initial_fov, fov_min, fov_max,
                        thumb_path, radar_image_path, radar_heading_offset, audio_path, source_ref, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(s["id"]),
                        pid,
                        s["title"],
                        int(s.get("sort_order", 0)),
                        int(s.get("tile_size", 512)),
                        _json.dumps(s.get("levels", [512, 1024, 2048])),
                        int(s.get("face_size", 2048)),
                        float(s.get("initial_yaw", 0.0)),
                        float(s.get("initial_pitch", 0.0)),
                        float(s.get("initial_fov", 1.75)),
                        float(s.get("fov_min", 0.45)),
                        float(s.get("fov_max", 2.15)),
                        s.get("thumb_path", ""),
                        s.get("radar_image_path", ""),
                        float(s.get("radar_heading_offset", 0.0)),
                        s.get("audio_path", ""),
                        s.get("source_ref", ""),
                        now,
                    ),
                )

            total_hs = 0
            for s in scenes_info:
                sid = int(s["id"])
                for h in s.get("hotspots", []):
                    conn.execute(
                        """
                        INSERT INTO hotspots (
                            scene_id, type, title, description, ata_chapter, image_path, target_scene_id,
                            yaw, pitch, style_color, show_label, sort_order, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            sid,
                            h["type"],
                            h["title"],
                            h.get("description", ""),
                            h.get("ata_chapter", ""),
                            h.get("image_path", ""),
                            int(h["target_scene_id"]) if h.get("target_scene_id") is not None else None,
                            float(h.get("yaw", 0.0)),
                            float(h.get("pitch", 0.0)),
                            h.get("style_color", "#38bdf8"),
                            1 if h.get("show_label", True) else 0,
                            int(h.get("sort_order", 0)),
                            now,
                            now,
                        ),
                    )
                    total_hs += 1

            self._audit(
                conn,
                "system",
                "seed_project",
                f"slug={p_info['slug']}, scenes={len(scenes_info)}, hotspots={total_hs}",
                "127.0.0.1",
            )
            conn.commit()
            return True

    # ── Projects CRUD ────────────────────────────────────────────────
    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._conn()
            rows = conn.execute(
                """
                SELECT p.*,
                       (SELECT COUNT(*) FROM scenes s WHERE s.project_id = p.id) AS scene_count,
                       (SELECT COUNT(*) FROM hotspots h JOIN scenes s ON s.id = h.scene_id WHERE s.project_id = p.id) AS hotspot_count
                FROM projects p
                ORDER BY p.updated_at DESC, p.id DESC
                """
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_public"] = bool(d["is_public"])
                if not d["cover_path"]:
                    sc_row = None
                    if d["default_scene_id"]:
                        sc_row = conn.execute(
                            "SELECT thumb_path FROM scenes WHERE id = ?", (d["default_scene_id"],)
                        ).fetchone()
                    if not sc_row:
                        sc_row = conn.execute(
                            "SELECT thumb_path FROM scenes WHERE project_id = ? ORDER BY sort_order ASC, id ASC LIMIT 1",
                            (d["id"],),
                        ).fetchone()
                    if sc_row and sc_row["thumb_path"]:
                        d["cover_path"] = sc_row["thumb_path"]
                out.append(d)
            return out

    def get_project_by_slug(self, slug: str) -> Optional[dict[str, Any]]:
        with self._lock:
            conn = self._conn()
            p = conn.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()
            if not p:
                return None
            return self._inflate_project(conn, p)

    def get_project_by_id(self, project_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            conn = self._conn()
            p = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            if not p:
                return None
            return self._inflate_project(conn, p)

    def _inflate_project(self, conn: sqlite3.Connection, p_row: sqlite3.Row) -> dict[str, Any]:
        import json as _json
        proj = dict(p_row)
        proj["is_public"] = bool(proj["is_public"])
        s_rows = conn.execute(
            "SELECT * FROM scenes WHERE project_id = ? ORDER BY sort_order ASC, id ASC",
            (proj["id"],),
        ).fetchall()
        scenes = []
        for sr in s_rows:
            sd = dict(sr)
            try:
                sd["levels"] = _json.loads(sd.pop("levels_json", "[512,1024,2048]"))
            except ValueError:
                sd["levels"] = [512, 1024, 2048]
            h_rows = conn.execute(
                "SELECT * FROM hotspots WHERE scene_id = ? ORDER BY sort_order ASC, id ASC",
                (sd["id"],),
            ).fetchall()
            hotspots = []
            for hr in h_rows:
                hd = dict(hr)
                hd["show_label"] = bool(hd["show_label"])
                hotspots.append(hd)
            sd["hotspots"] = hotspots
            sd["hotspot_count"] = len(hotspots)
            scenes.append(sd)
        proj["scenes"] = scenes
        proj["scene_count"] = len(scenes)
        proj["hotspot_count"] = sum(s["hotspot_count"] for s in scenes)
        return proj

    def create_project(
        self, title: str, slug: str = "", description: str = "", owner_id: Optional[int] = None, actor: str = "system", ip: str = ""
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("项目名称不能为空")
        clean_slug = slugify(slug or clean_title)
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO projects (slug, title, description, cover_path, is_public, owner_id, created_at, updated_at)
                    VALUES (?, ?, ?, '', 0, ?, ?, ?)
                    """,
                    (clean_slug, clean_title, (description or "").strip(), owner_id, now, now),
                )
            except sqlite3.IntegrityError as e:
                raise ValueError(f"项目标识 '{clean_slug}' 已存在") from e
            pid = cur.lastrowid
            self._audit(conn, actor, "project_created", f"id={pid}, slug={clean_slug}, title={clean_title}", ip)
            conn.commit()
            return self._inflate_project(conn, conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone())

    def update_project(
        self, project_id: int, fields: dict[str, Any], actor: str = "system", ip: str = ""
    ) -> dict[str, Any]:
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            if not row:
                raise ValueError("项目不存在")
            title = str(fields.get("title", row["title"])).strip()
            if not title:
                raise ValueError("项目名称不能为空")
            desc = str(fields.get("description", row["description"])).strip()
            cover = str(fields.get("cover_path", row["cover_path"])).strip()
            default_scene = fields.get("default_scene_id", row["default_scene_id"])
            if default_scene is not None:
                default_scene = int(default_scene)
            conn.execute(
                """
                UPDATE projects SET title = ?, description = ?, cover_path = ?, default_scene_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (title, desc, cover, default_scene, now, project_id),
            )
            self._audit(conn, actor, "project_updated", f"id={project_id}, title={title}", ip)
            conn.commit()
            return self._inflate_project(conn, conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())

    def delete_project(self, project_id: int, actor: str = "system", ip: str = "") -> list[int]:
        """Delete project and return list of deleted scene IDs so caller can clean up tile folders."""
        with self._lock:
            conn = self._conn()
            row = conn.execute("SELECT slug, title FROM projects WHERE id = ?", (project_id,)).fetchone()
            if not row:
                raise ValueError("项目不存在")
            scene_ids = [
                int(r["id"]) for r in conn.execute("SELECT id FROM scenes WHERE project_id = ?", (project_id,)).fetchall()
            ]
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            self._audit(conn, actor, "project_deleted", f"id={project_id}, slug={row['slug']}, scenes={len(scene_ids)}", ip)
            conn.commit()
            return scene_ids

    # ── Scenes CRUD ──────────────────────────────────────────────────
    def create_scene(
        self,
        project_id: int,
        title: str,
        sort_order: Optional[int] = None,
        tile_size: int = 512,
        levels: Optional[list[int]] = None,
        face_size: int = 2048,
        initial_yaw: float = 0.0,
        initial_pitch: float = 0.0,
        initial_fov: float = 1.75,
        fov_min: float = 0.45,
        fov_max: float = 2.15,
        thumb_path: str = "",
        radar_image_path: str = "",
        radar_heading_offset: float = 0.0,
        audio_path: str = "",
        source_ref: str = "",
        actor: str = "system",
        ip: str = "",
    ) -> dict[str, Any]:
        import json as _json
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("场景名称不能为空")
        lvls = levels or [512, 1024, 2048]
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            if not conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone():
                raise ValueError("所属项目不存在")
            if sort_order is None:
                mx = conn.execute("SELECT COALESCE(MAX(sort_order), -1) FROM scenes WHERE project_id = ?", (project_id,)).fetchone()[0]
                sort_order = int(mx) + 1
            cur = conn.execute(
                """
                INSERT INTO scenes (
                    project_id, title, sort_order, tile_size, levels_json, face_size,
                    initial_yaw, initial_pitch, initial_fov, fov_min, fov_max,
                    thumb_path, radar_image_path, radar_heading_offset, audio_path, source_ref, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_id, clean_title, int(sort_order), int(tile_size), _json.dumps(lvls), int(face_size),
                    float(initial_yaw), float(initial_pitch), float(initial_fov), float(fov_min), float(fov_max),
                    thumb_path, radar_image_path, float(radar_heading_offset), audio_path, source_ref, now,
                ),
            )
            sid = cur.lastrowid
            # Set as project's default scene if none set yet
            conn.execute(
                "UPDATE projects SET default_scene_id = COALESCE(default_scene_id, ?), updated_at = ? WHERE id = ?",
                (sid, now, project_id),
            )
            self._audit(conn, actor, "scene_created", f"project_id={project_id}, scene_id={sid}, title={clean_title}", ip)
            conn.commit()
            row = conn.execute("SELECT * FROM scenes WHERE id = ?", (sid,)).fetchone()
            sd = dict(row)
            sd["levels"] = _json.loads(sd.pop("levels_json"))
            sd["hotspots"] = []
            sd["hotspot_count"] = 0
            return sd

    def get_scene(self, scene_id: int) -> Optional[dict[str, Any]]:
        import json as _json
        with self._lock:
            row = self._conn().execute("SELECT * FROM scenes WHERE id = ?", (scene_id,)).fetchone()
            if not row:
                return None
            sd = dict(row)
            sd["levels"] = _json.loads(sd.pop("levels_json"))
            return sd

    def update_scene(
        self, scene_id: int, fields: dict[str, Any], actor: str = "system", ip: str = ""
    ) -> dict[str, Any]:
        import json as _json
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            row = conn.execute("SELECT * FROM scenes WHERE id = ?", (scene_id,)).fetchone()
            if not row:
                raise ValueError("场景不存在")
            title = str(fields.get("title", row["title"])).strip()
            if not title:
                raise ValueError("场景名称不能为空")
            sort_order = int(fields.get("sort_order", row["sort_order"]))
            yaw = float(fields.get("initial_yaw", row["initial_yaw"]))
            pitch = float(fields.get("initial_pitch", row["initial_pitch"]))
            fov = float(fields.get("initial_fov", row["initial_fov"]))
            thumb = str(fields.get("thumb_path", row["thumb_path"]))
            radar = str(fields.get("radar_image_path", row["radar_image_path"]))
            radar_off = float(fields.get("radar_heading_offset", row["radar_heading_offset"]))
            audio = str(fields.get("audio_path", row["audio_path"]))
            conn.execute(
                """
                UPDATE scenes SET title = ?, sort_order = ?, initial_yaw = ?, initial_pitch = ?, initial_fov = ?,
                                  thumb_path = ?, radar_image_path = ?, radar_heading_offset = ?, audio_path = ?
                WHERE id = ?
                """,
                (title, sort_order, yaw, pitch, fov, thumb, radar, radar_off, audio, scene_id),
            )
            if fields.get("set_default"):
                conn.execute(
                    "UPDATE projects SET default_scene_id = ?, updated_at = ? WHERE id = ?",
                    (scene_id, now, row["project_id"]),
                )
            else:
                conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, row["project_id"]))
            self._audit(conn, actor, "scene_updated", f"scene_id={scene_id}, title={title}", ip)
            conn.commit()
            updated = conn.execute("SELECT * FROM scenes WHERE id = ?", (scene_id,)).fetchone()
            sd = dict(updated)
            sd["levels"] = _json.loads(sd.pop("levels_json"))
            return sd

    def delete_scene(self, scene_id: int, actor: str = "system", ip: str = "") -> int:
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            row = conn.execute("SELECT project_id, title FROM scenes WHERE id = ?", (scene_id,)).fetchone()
            if not row:
                raise ValueError("场景不存在")
            pid = int(row["project_id"])
            conn.execute("DELETE FROM scenes WHERE id = ?", (scene_id,))
            # Repair project default scene if removed
            p = conn.execute("SELECT default_scene_id FROM projects WHERE id = ?", (pid,)).fetchone()
            if p and p["default_scene_id"] == scene_id:
                nxt = conn.execute("SELECT id FROM scenes WHERE project_id = ? ORDER BY sort_order ASC, id ASC LIMIT 1", (pid,)).fetchone()
                conn.execute("UPDATE projects SET default_scene_id = ?, updated_at = ? WHERE id = ?", (nxt["id"] if nxt else None, now, pid))
            self._audit(conn, actor, "scene_deleted", f"scene_id={scene_id}, title={row['title']}", ip)
            conn.commit()
            return pid

    # ── Hotspots CRUD ────────────────────────────────────────────────
    def create_hotspot(
        self, scene_id: int, fields: dict[str, Any], actor: str = "system", ip: str = ""
    ) -> dict[str, Any]:
        htype = str(fields.get("type", "info"))
        if htype not in ("info", "scene"):
            raise ValueError("热点类型必须为 info 或 scene")
        title = str(fields.get("title", "")).strip()
        if not title:
            title = "新建场景跳转" if htype == "scene" else "新建部件标注"
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            srow = conn.execute("SELECT project_id FROM scenes WHERE id = ?", (scene_id,)).fetchone()
            if not srow:
                raise ValueError("场景不存在")
            target_sid = fields.get("target_scene_id")
            if target_sid in ("", None):
                target_sid = None
            else:
                target_sid = int(target_sid)
            mx = conn.execute("SELECT COALESCE(MAX(sort_order), -1) FROM hotspots WHERE scene_id = ?", (scene_id,)).fetchone()[0]
            sort_order = int(fields.get("sort_order", int(mx) + 1))
            cur = conn.execute(
                """
                INSERT INTO hotspots (
                    scene_id, type, title, description, ata_chapter, image_path, target_scene_id,
                    yaw, pitch, style_color, show_label, sort_order, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    scene_id,
                    htype,
                    title[:120],
                    str(fields.get("description", ""))[:4000],
                    str(fields.get("ata_chapter", "")).strip()[:40],
                    str(fields.get("image_path", "")).strip()[:300],
                    target_sid,
                    float(fields.get("yaw", 0.0)),
                    float(fields.get("pitch", 0.0)),
                    str(fields.get("style_color", "#38bdf8"))[:32],
                    1 if fields.get("show_label", True) else 0,
                    sort_order,
                    now,
                    now,
                ),
            )
            hid = cur.lastrowid
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, srow["project_id"]))
            self._audit(conn, actor, "hotspot_created", f"scene_id={scene_id}, id={hid}, title={title}", ip)
            conn.commit()
            d = dict(conn.execute("SELECT * FROM hotspots WHERE id = ?", (hid,)).fetchone())
            d["show_label"] = bool(d["show_label"])
            return d

    def update_hotspot(
        self, hotspot_id: int, fields: dict[str, Any], actor: str = "system", ip: str = ""
    ) -> dict[str, Any]:
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            row = conn.execute("SELECT * FROM hotspots WHERE id = ?", (hotspot_id,)).fetchone()
            if not row:
                raise ValueError("热点不存在")
            htype = str(fields.get("type", row["type"]))
            if htype not in ("info", "scene"):
                raise ValueError("热点类型必须为 info 或 scene")
            title = str(fields.get("title", row["title"])).strip()
            if not title:
                raise ValueError("热点标题不能为空")
            target_raw = fields.get("target_scene_id", row["target_scene_id"])
            target_sid = None if target_raw in ("", None) else int(target_raw)
            show_label = bool(fields["show_label"]) if "show_label" in fields else bool(row["show_label"])
            conn.execute(
                """
                UPDATE hotspots SET
                    type = ?, title = ?, description = ?, ata_chapter = ?, image_path = ?,
                    target_scene_id = ?, yaw = ?, pitch = ?, style_color = ?, show_label = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    htype,
                    title[:120],
                    str(fields.get("description", row["description"]))[:4000],
                    str(fields.get("ata_chapter", row["ata_chapter"])).strip()[:40],
                    str(fields.get("image_path", row["image_path"])).strip()[:300],
                    target_sid,
                    float(fields.get("yaw", row["yaw"])),
                    float(fields.get("pitch", row["pitch"])),
                    str(fields.get("style_color", row["style_color"]))[:32],
                    1 if show_label else 0,
                    now,
                    hotspot_id,
                ),
            )
            srow = conn.execute("SELECT project_id FROM scenes WHERE id = ?", (row["scene_id"],)).fetchone()
            if srow:
                conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, srow["project_id"]))
            # Avoid spamming audit log on tiny drag adjustments unless title/content changed
            if any(k in fields for k in ("title", "description", "ata_chapter", "type", "image_path", "target_scene_id")):
                self._audit(conn, actor, "hotspot_updated", f"id={hotspot_id}, title={title}", ip)
            conn.commit()
            d = dict(conn.execute("SELECT * FROM hotspots WHERE id = ?", (hotspot_id,)).fetchone())
            d["show_label"] = bool(d["show_label"])
            return d

    def delete_hotspot(self, hotspot_id: int, actor: str = "system", ip: str = "") -> None:
        now = int(time.time())
        with self._lock:
            conn = self._conn()
            row = conn.execute("SELECT scene_id, title FROM hotspots WHERE id = ?", (hotspot_id,)).fetchone()
            if not row:
                raise ValueError("热点不存在")
            conn.execute("DELETE FROM hotspots WHERE id = ?", (hotspot_id,))
            srow = conn.execute("SELECT project_id FROM scenes WHERE id = ?", (row["scene_id"],)).fetchone()
            if srow:
                conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, srow["project_id"]))
            self._audit(conn, actor, "hotspot_deleted", f"id={hotspot_id}, title={row['title']}", ip)
            conn.commit()
