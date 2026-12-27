"""Self-hosted VR Panorama Cloud Platform server (zero external Python deps beyond Pillow)."""

from __future__ import annotations

import argparse
import csv
import datetime
import html
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import threading
import time
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from db import PlatformDB
from importer_720 import ImportJobManager
from tiler import DEFAULT_LEVELS, DEFAULT_TILE_SIZE, equirect_to_cube_faces, slice_cubemap_faces

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("VRCLOUD_DATA_DIR", str(ROOT / "data")))
STORAGE_DIR = Path(os.environ.get("VRCLOUD_STORAGE_DIR", str(ROOT / "storage")))
SCENES_DIR = STORAGE_DIR / "scenes"
UPLOADS_DIR = STORAGE_DIR / "uploads"
STATIC_DIR = ROOT / "static"
TEMPLATES_DIR = ROOT / "templates"
DB_PATH = DATA_DIR / "platform.db"

SESSION_COOKIE_NAME = "vrcloud_session"
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_PANO_BYTES = 80 * 1024 * 1024

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
}


def safe_subpath(root: Path, rel_path: str) -> Optional[Path]:
    if "\x00" in rel_path or "\\" in rel_path:
        return None
    parts = [p for p in rel_path.split("/") if p != ""]
    if any(p == ".." for p in parts):
        return None
    root_res = root.resolve()
    cand = (root_res / "/".join(parts)).resolve()
    try:
        cand.relative_to(root_res)
    except ValueError:
        return None
    return cand


def guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in CONTENT_TYPES:
        return CONTENT_TYPES[ext]
    mt, _ = mimetypes.guess_type(str(path))
    return mt or "application/octet-stream"


def safe_json_embed(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    """Minimal, dependency-free multipart/form-data parser compatible with Python 3.12+."""
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, re.I)
    if not m:
        raise ValueError("Missing multipart boundary")
    boundary = (m.group(1) or m.group(2)).encode("latin-1")
    delim = b"--" + boundary
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}

    parts = body.split(delim)
    for part in parts[1:]:
        if part.startswith(b"--"):
            break
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        sep = part.find(b"\r\n\r\n")
        if sep == -1:
            continue
        raw_hdrs = part[:sep].decode("utf-8", errors="replace")
        content = part[sep + 4 :]

        cd_m = re.search(r'Content-Disposition:\s*form-data;\s*(.+)', raw_hdrs, re.I)
        if not cd_m:
            continue
        disp = cd_m.group(1)
        name_m = re.search(r'name="([^"]+)"', disp)
        if not name_m:
            continue
        name = name_m.group(1)
        fn_m = re.search(r'filename="([^"]*)"', disp)
        if fn_m is not None:
            filename = fn_m.group(1)
            files[name] = (filename, content)
        else:
            fields[name] = content.decode("utf-8", errors="replace")
    return fields, files


def is_valid_image_bytes(data: bytes) -> Optional[str]:
    if data.startswith(b"\xff\xd8"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


class RateLimiter:
    def __init__(self, max_failures: int = 20, window_seconds: int = 600) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = {}

    def is_blocked(self, ip: str) -> bool:
        now = time.time()
        with self._lock:
            h = [t for t in self._hits.get(ip, []) if now - t < self.window_seconds]
            self._hits[ip] = h
            return len(h) >= self.max_failures

    def record(self, ip: str) -> None:
        now = time.time()
        with self._lock:
            h = [t for t in self._hits.get(ip, []) if now - t < self.window_seconds]
            h.append(now)
            self._hits[ip] = h

    def clear(self, ip: str) -> None:
        with self._lock:
            self._hits.pop(ip, None)


class AppContext:
    def __init__(self) -> None:
        SCENES_DIR.mkdir(parents=True, exist_ok=True)
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        self.db = PlatformDB(DB_PATH)
        seeded = self.db.seed_from_json_if_empty(DATA_DIR / "seed_737ng.json")
        if seeded:
            print("[INIT] Auto-seeded 737ng-wheelwell from data/seed_737ng.json", flush=True)
        self.importer = ImportJobManager(self.db, SCENES_DIR, UPLOADS_DIR)
        self.limiter = RateLimiter()
        self._stats_lock = threading.Lock()
        self._storage_cache: tuple[float, dict[str, int]] = (0.0, {"file_count": 0, "total_bytes": 0})

    def read_template(self, name: str) -> str:
        # Read fresh so UI edits apply immediately during local development
        return (TEMPLATES_DIR / name).read_text(encoding="utf-8")

    def get_storage_stats(self, max_age: float = 10.0) -> dict[str, int]:
        now = time.time()
        with self._stats_lock:
            ts, val = self._storage_cache
            if now - ts < max_age:
                return val
        files = 0
        total = 0
        if STORAGE_DIR.exists():
            for p in STORAGE_DIR.rglob("*"):
                if p.is_file():
                    try:
                        total += p.stat().st_size
                        files += 1
                    except OSError:
                        pass
        res = {"file_count": files, "total_bytes": total}
        with self._stats_lock:
            self._storage_cache = (now, res)
        return res

    def invalidate_storage_stats(self) -> None:
        with self._stats_lock:
            self._storage_cache = (0.0, {"file_count": 0, "total_bytes": 0})


def make_handler(ctx: AppContext):
    class CloudHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            msg = fmt % args
            if "/media/scenes/" in msg and " 200 " in msg:
                return
            print(f"[{time.strftime('%H:%M:%S')}] {self.client_address[0]} {msg}", flush=True)

        def _ip(self) -> str:
            return self.client_address[0]

        def _token(self) -> Optional[str]:
            raw = self.headers.get("Cookie")
            if not raw:
                return None
            jar = cookies.SimpleCookie()
            try:
                jar.load(raw)
            except cookies.CookieError:
                return None
            m = jar.get(SESSION_COOKIE_NAME)
            return m.value if m else None

        def _user(self) -> Optional[dict[str, Any]]:
            return ctx.db.get_session_user(self._token())

        def _send(
            self,
            status: int,
            data: bytes,
            content_type: str,
            headers: Optional[dict[str, str]] = None,
            head_only: bool = False,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if headers:
                for k, v in headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if not head_only and data:
                self.wfile.write(data)

        def _json(self, status: int, payload: Any, headers: Optional[dict[str, str]] = None) -> None:
            hdrs = {"Cache-Control": "no-store"}
            if headers:
                hdrs.update(headers)
            self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", hdrs)

        def _redirect(self, loc: str) -> None:
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def _read_body(self, max_bytes: int) -> bytes:
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise ValueError("Invalid Content-Length")
            if n < 0 or n > max_bytes:
                raise ValueError(f"Payload too large (max {max_bytes} bytes)")
            return self.rfile.read(n) if n > 0 else b""

        def _read_json(self) -> dict[str, Any]:
            raw = self._read_body(MAX_JSON_BYTES)
            if not raw:
                return {}
            obj = json.loads(raw.decode("utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("JSON object expected")
            return obj

        def _serve_file(self, path: Path, cache: str = "private, max-age=3600", head_only: bool = False) -> None:
            data = path.read_bytes()
            total = len(data)
            ct = guess_mime(path)
            range_hdr = self.headers.get("Range")
            if range_hdr and range_hdr.startswith("bytes="):
                spec = range_hdr[6:].split(",", 1)[0].strip()
                m = re.fullmatch(r"(\d*)-(\d*)", spec)
                if m and (m.group(1) or m.group(2)):
                    start = max(0, total - int(m.group(2))) if not m.group(1) else int(m.group(1))
                    end = (total - 1) if not m.group(2) or not m.group(1) else int(m.group(2))
                    if start >= total or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    end = min(end, total - 1)
                    self._send(
                        206,
                        data[start : end + 1],
                        ct,
                        {"Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{end}/{total}", "Cache-Control": cache},
                        head_only=head_only,
                    )
                    return
            self._send(200, data, ct, {"Accept-Ranges": "bytes", "Cache-Control": cache}, head_only=head_only)

        def _require_auth(self, parsed: urllib.parse.SplitResult, is_page: bool) -> Optional[dict[str, Any]]:
            u = self._user()
            if u is not None:
                return u
            if is_page:
                nxt = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                self._redirect("/login?next=" + urllib.parse.quote(nxt, safe=""))
            else:
                self._json(401, {"error": "unauthorized"})
            return None

        def _require_editor(self, user: dict[str, Any]) -> bool:
            if user["role"] in ("admin", "editor"):
                return True
            self._json(403, {"error": "需要教员或管理员权限"})
            return False

        def _require_admin(self, user: dict[str, Any]) -> bool:
            if user["role"] == "admin":
                return True
            self._json(403, {"error": "仅限管理员操作"})
            return False

        def _render_with_vars(self, tpl_name: str, mapping: dict[str, str], head_only: bool = False) -> None:
            doc = ctx.read_template(tpl_name)
            for k, v in mapping.items():
                doc = doc.replace(k, v)
            self._send(200, doc.encode("utf-8"), "text/html; charset=utf-8", {"Cache-Control": "no-store"}, head_only=head_only)

        # ── Route Dispatch ───────────────────────────────────────────
        def _dispatch(self, method: str) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            head_only = method == "HEAD"

            try:
                # 1. Public endpoints
                if path == "/favicon.ico" and method in ("GET", "HEAD"):
                    svg = (
                        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
                        b'<rect width="32" height="32" rx="7" fill="#0b1628"/>'
                        b'<circle cx="16" cy="16" r="9" fill="none" stroke="#38bdf8" stroke-width="2.4"/>'
                        b'<circle cx="16" cy="16" r="3" fill="#38bdf8"/></svg>'
                    )
                    self._send(200, svg, "image/svg+xml", {"Cache-Control": "public, max-age=86400"}, head_only=head_only)
                    return

                if path == "/health" and method in ("GET", "HEAD"):
                    self._json(200, {"status": "ok", "stats": ctx.db.get_stats(), "storage": ctx.get_storage_stats()})
                    return

                if path.startswith("/static/") and method in ("GET", "HEAD"):
                    rel = urllib.parse.unquote(path[len("/static/") :])
                    fp = safe_subpath(STATIC_DIR, rel)
                    if not fp or not fp.is_file():
                        self._json(404, {"error": "not_found"})
                        return
                    cc = "public, max-age=86400" if "/vendor/" in path else "no-cache"
                    self._serve_file(fp, cache=cc, head_only=head_only)
                    return

                if path == "/login" and method in ("GET", "HEAD"):
                    user = self._user()
                    if user:
                        target = "/admin" if user["role"] in ("admin", "editor") else self._default_viewer_url()
                        self._redirect(target)
                        return
                    self._render_with_vars("login.html", {}, head_only=head_only)
                    return

                if path == "/api/auth/login" and method == "POST":
                    ip = self._ip()
                    if ctx.limiter.is_blocked(ip):
                        self._json(429, {"ok": False, "error": "登录失败次数过多，请 10 分钟后再试"})
                        return
                    body = self._read_json()
                    res = ctx.db.authenticate(
                        str(body.get("username", "")),
                        str(body.get("password", "")),
                        ip=ip,
                        ua=self.headers.get("User-Agent", ""),
                        remember=bool(body.get("remember", False)),
                    )
                    if not res:
                        ctx.limiter.record(ip)
                        self._json(401, {"ok": False, "error": "用户名或密码错误，或账户已停用"})
                        return
                    ctx.limiter.clear(ip)
                    tok, user, ttl = res
                    ck = f"{SESSION_COOKIE_NAME}={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={ttl}"
                    default_next = "/admin" if user["role"] in ("admin", "editor") else self._default_viewer_url()
                    self._json(200, {"ok": True, "user": user, "default_next": default_next}, {"Set-Cookie": ck})
                    return

                if path == "/api/auth/logout" and method == "POST":
                    ctx.db.revoke_session(self._token(), ip=self._ip())
                    ck = f"{SESSION_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
                    self._json(200, {"ok": True}, {"Set-Cookie": ck})
                    return

                # 2. Protected routes (require valid session)
                is_page = (
                    path in ("/", "/admin")
                    or path.startswith("/editor/")
                    or path.startswith("/viewer/")
                )
                user = self._require_auth(parsed, is_page=is_page)
                if user is None:
                    return

                if path == "/api/auth/me" and method == "GET":
                    self._json(200, {"user": user})
                    return

                if path == "/" and method in ("GET", "HEAD"):
                    target = "/admin" if user["role"] in ("admin", "editor") else self._default_viewer_url()
                    self._redirect(target)
                    return

                if path == "/admin" and method in ("GET", "HEAD"):
                    if user["role"] not in ("admin", "editor"):
                        self._redirect(self._default_viewer_url())
                        return
                    self._render_with_vars("admin.html", {"__USER_JSON__": safe_json_embed(user)}, head_only=head_only)
                    return

                m_ed = re.fullmatch(r"/editor/([^/]+)", path)
                if m_ed and method in ("GET", "HEAD"):
                    if user["role"] not in ("admin", "editor"):
                        self._send(
                            403,
                            "<meta charset='utf-8'><h3>403 仅限教员或管理员进入 3D 编辑器</h3>".encode("utf-8"),
                            "text/html; charset=utf-8",
                        )
                        return
                    slug = urllib.parse.unquote(m_ed.group(1))
                    self._render_with_vars(
                        "editor.html",
                        {"__USER_JSON__": safe_json_embed(user), "__SLUG__": html.escape(slug)},
                        head_only=head_only,
                    )
                    return

                m_vw = re.fullmatch(r"/viewer/([^/]+)", path)
                if m_vw and method in ("GET", "HEAD"):
                    slug = urllib.parse.unquote(m_vw.group(1))
                    self._render_with_vars(
                        "viewer.html",
                        {"__USER_JSON__": safe_json_embed(user), "__SLUG__": html.escape(slug)},
                        head_only=head_only,
                    )
                    return

                # 3. Protected media files
                if path.startswith("/media/") and method in ("GET", "HEAD"):
                    rel = urllib.parse.unquote(path[len("/media/") :])
                    fp = safe_subpath(STORAGE_DIR, rel)
                    if not fp or not fp.is_file():
                        self._json(404, {"error": "media_not_found"})
                        return
                    # Short cache for thumbs so updates show right away; longer for tiles
                    cc = "private, max-age=60" if rel.endswith("thumb.jpg") else "private, max-age=86400"
                    self._serve_file(fp, cache=cc, head_only=head_only)
                    return

                # 4. REST APIs
                if path == "/api/projects" and method == "GET":
                    self._json(200, {"projects": ctx.db.list_projects()})
                    return

                if path == "/api/projects" and method == "POST":
                    if not self._require_editor(user):
                        return
                    body = self._read_json()
                    proj = ctx.db.create_project(
                        title=str(body.get("title", "")),
                        slug=str(body.get("slug", "")),
                        description=str(body.get("description", "")),
                        owner_id=user["id"],
                        actor=user["username"],
                        ip=self._ip(),
                    )
                    self._json(200, {"ok": True, "project": proj})
                    return

                m_pget = re.fullmatch(r"/api/projects/([^/]+)", path)
                if m_pget:
                    ident = urllib.parse.unquote(m_pget.group(1))
                    if method == "GET":
                        proj = ctx.db.get_project_by_slug(ident)
                        if not proj and ident.isdigit():
                            proj = ctx.db.get_project_by_id(int(ident))
                        if not proj:
                            self._json(404, {"error": "项目不存在"})
                            return
                        self._json(200, {"project": proj})
                        return
                    if method == "PUT" and ident.isdigit():
                        if not self._require_editor(user):
                            return
                        proj = ctx.db.update_project(int(ident), self._read_json(), actor=user["username"], ip=self._ip())
                        self._json(200, {"ok": True, "project": proj})
                        return
                    if method == "DELETE" and ident.isdigit():
                        if not self._require_editor(user):
                            return
                        sids = ctx.db.delete_project(int(ident), actor=user["username"], ip=self._ip())
                        for sid in sids:
                            shutil.rmtree(SCENES_DIR / str(sid), ignore_errors=True)
                        ctx.invalidate_storage_stats()
                        self._json(200, {"ok": True, "deleted_scenes": len(sids)})
                        return

                # Upload 2:1 equirectangular panorama image -> slice into Marzipano cubemap tiles
                m_up_scene = re.fullmatch(r"/api/projects/(\d+)/scenes/upload", path)
                if m_up_scene and method == "POST":
                    if not self._require_editor(user):
                        return
                    pid = int(m_up_scene.group(1))
                    ct = self.headers.get("Content-Type", "")
                    body = self._read_body(MAX_PANO_BYTES)
                    fields, files = parse_multipart(ct, body)
                    if "image" not in files:
                        self._json(400, {"error": "请选择 2:1 全景图文件"})
                        return
                    fname, img_bytes = files["image"]
                    if not is_valid_image_bytes(img_bytes):
                        self._json(400, {"error": "仅支持合法的 JPG/PNG/WebP 图片文件"})
                        return
                    title = (fields.get("title") or Path(fname).stem or "新场景").strip()
                    with Image.open(io.BytesIO(img_bytes)) as src_im:
                        w, h = src_im.size
                        if w < 512 or h < 256:
                            self._json(400, {"error": "全景图分辨率过低，建议宽度 >= 2048px"})
                            return
                        faces = equirect_to_cube_faces(src_im, face_size=1536, grid=32)

                    scene = ctx.db.create_scene(
                        project_id=pid,
                        title=title,
                        tile_size=DEFAULT_TILE_SIZE,
                        levels=list(DEFAULT_LEVELS),
                        face_size=DEFAULT_LEVELS[-1],
                        source_ref=f"upload:{fname}",
                        actor=user["username"],
                        ip=self._ip(),
                    )
                    out_dir = SCENES_DIR / str(scene["id"])
                    try:
                        res = slice_cubemap_faces(faces, out_dir, levels=DEFAULT_LEVELS, tile_size=DEFAULT_TILE_SIZE, quality=85)
                    except Exception:
                        ctx.db.delete_scene(scene["id"], actor=user["username"], ip=self._ip())
                        shutil.rmtree(out_dir, ignore_errors=True)
                        raise
                    updated = ctx.db.update_scene(
                        scene["id"],
                        {"thumb_path": f"/media/scenes/{scene['id']}/thumb.jpg"},
                        actor=user["username"],
                        ip=self._ip(),
                    )
                    updated["hotspots"] = []
                    updated["hotspot_count"] = 0
                    ctx.invalidate_storage_stats()
                    self._json(200, {"ok": True, "scene": updated, "sliced": res})
                    return

                # Scene update / delete
                m_sc = re.fullmatch(r"/api/scenes/(\d+)", path)
                if m_sc:
                    if not self._require_editor(user):
                        return
                    sid = int(m_sc.group(1))
                    if method == "PUT":
                        sc = ctx.db.update_scene(sid, self._read_json(), actor=user["username"], ip=self._ip())
                        self._json(200, {"ok": True, "scene": sc})
                        return
                    if method == "DELETE":
                        ctx.db.delete_scene(sid, actor=user["username"], ip=self._ip())
                        shutil.rmtree(SCENES_DIR / str(sid), ignore_errors=True)
                        ctx.invalidate_storage_stats()
                        self._json(200, {"ok": True})
                        return

                # Hotspot create
                m_hsc = re.fullmatch(r"/api/scenes/(\d+)/hotspots", path)
                if m_hsc and method == "POST":
                    if not self._require_editor(user):
                        return
                    sid = int(m_hsc.group(1))
                    hs = ctx.db.create_hotspot(sid, self._read_json(), actor=user["username"], ip=self._ip())
                    self._json(200, {"ok": True, "hotspot": hs})
                    return

                # Hotspot update / delete
                m_hs = re.fullmatch(r"/api/hotspots/(\d+)", path)
                if m_hs:
                    if not self._require_editor(user):
                        return
                    hid = int(m_hs.group(1))
                    if method == "PUT":
                        hs = ctx.db.update_hotspot(hid, self._read_json(), actor=user["username"], ip=self._ip())
                        self._json(200, {"ok": True, "hotspot": hs})
                        return
                    if method == "DELETE":
                        ctx.db.delete_hotspot(hid, actor=user["username"], ip=self._ip())
                        self._json(200, {"ok": True})
                        return

                # Upload attachment image for hotspot detail / radar
                if path == "/api/upload/image" and method == "POST":
                    if not self._require_editor(user):
                        return
                    ct = self.headers.get("Content-Type", "")
                    body = self._read_body(MAX_IMAGE_BYTES)
                    _, files = parse_multipart(ct, body)
                    if "image" not in files:
                        self._json(400, {"error": "未收到图片文件"})
                        return
                    _, img_bytes = files["image"]
                    ext = is_valid_image_bytes(img_bytes)
                    if not ext:
                        self._json(400, {"error": "仅支持合法的 JPG/PNG/GIF/WebP 图片"})
                        return
                    name = f"hs-{int(time.time())}-{secrets.token_hex(4)}{ext}"
                    dest = UPLOADS_DIR / name
                    dest.write_bytes(img_bytes)
                    ctx.invalidate_storage_stats()
                    self._json(200, {"ok": True, "url": f"/media/uploads/{name}"})
                    return

                # 720yun URL One-Click Importer (admin/editor)
                if path == "/api/import/720yun" and method == "POST":
                    if not self._require_editor(user):
                        return
                    body = self._read_json()
                    job = ctx.importer.start_import(
                        raw_url=str(body.get("url", "")),
                        title_override=str(body.get("title", "")),
                        quality=str(body.get("quality", "fast")),
                        owner_id=user["id"],
                        actor=user["username"],
                        ip=self._ip(),
                    )
                    self._json(202, {"ok": True, "job": job})
                    return

                if path == "/api/import/jobs" and method == "GET":
                    if not self._require_editor(user):
                        return
                    self._json(200, {"jobs": ctx.db.list_import_jobs(20)})
                    return

                m_job = re.fullmatch(r"/api/import/jobs/([a-zA-Z0-9_-]+)", path)
                if m_job and method == "GET":
                    if not self._require_editor(user):
                        return
                    job = ctx.db.get_import_job(m_job.group(1))
                    if not job:
                        self._json(404, {"error": "导入任务不存在"})
                        return
                    if job["status"] == "done":
                        ctx.invalidate_storage_stats()
                    self._json(200, {"job": job})
                    return

                # Training Exam Submission & Scoreboard
                if path == "/api/exams/submit" and method == "POST":
                    body = self._read_json()
                    attempt = ctx.db.create_exam_attempt(
                        project_id=int(body.get("project_id", 0)),
                        scene_id=body.get("scene_id"),
                        user=user,
                        scope=str(body.get("scope", "scene")),
                        duration_sec=int(body.get("duration_sec", 0) or 0),
                        details=body.get("details") or [],
                        ip=self._ip(),
                    )
                    self._json(200, {"ok": True, "attempt": attempt})
                    return

                if path == "/api/exams/attempts" and method == "GET":
                    qs = urllib.parse.parse_qs(parsed.query)
                    pid_s = (qs.get("project_id") or [""])[0]
                    pid_filter = int(pid_s) if pid_s.isdigit() else None
                    uid_filter = None if user["role"] in ("admin", "editor") else int(user["id"])
                    attempts = ctx.db.list_exam_attempts(project_id=pid_filter, user_id=uid_filter, limit=200)
                    self._json(200, {"attempts": attempts, "stats": ctx.db.get_exam_stats()})
                    return

                if path == "/api/exams/export.csv" and method == "GET":
                    if not self._require_editor(user):
                        return
                    qs = urllib.parse.parse_qs(parsed.query)
                    pid_s = (qs.get("project_id") or [""])[0]
                    pid_filter = int(pid_s) if pid_s.isdigit() else None
                    rows = ctx.db.list_exam_attempts(project_id=pid_filter, limit=500)
                    buf = io.StringIO()
                    writer = csv.writer(buf)
                    writer.writerow(["ID", "考核时间", "账号", "姓名", "项目", "范围", "场景", "答对题数", "总题数", "错点次数", "得分", "耗时(秒)"])
                    for r in rows:
                        ts_str = datetime.datetime.fromtimestamp(r["created_at"]).strftime("%Y-%m-%d %H:%M:%S")
                        scope_lbl = "全项目" if r["scope"] == "project" else "单场景"
                        writer.writerow([
                            r["id"], ts_str, r["username"], r["display_name"],
                            r.get("project_title", ""), scope_lbl, r.get("scene_title") or "-",
                            r["correct_count"], r["total_questions"], r["wrong_clicks"],
                            r["score"], r["duration_sec"],
                        ])
                    csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
                    self._send(
                        200,
                        csv_bytes,
                        "text/csv; charset=utf-8",
                        {
                            "Content-Disposition": 'attachment; filename="vr-exam-scores.csv"',
                            "Cache-Control": "no-store",
                        },
                    )
                    return

                m_ex_del = re.fullmatch(r"/api/exams/attempts/(\d+)", path)
                if m_ex_del and method == "DELETE":
                    if not self._require_admin(user):
                        return
                    ctx.db.delete_exam_attempt(int(m_ex_del.group(1)), actor=user["username"], ip=self._ip())
                    self._json(200, {"ok": True})
                    return

                # Admin overview & user management
                if path == "/api/admin/overview" and method == "GET":
                    if not self._require_editor(user):
                        return
                    payload: dict[str, Any] = {
                        "stats": ctx.db.get_stats(),
                        "storage": ctx.get_storage_stats(),
                        "projects": ctx.db.list_projects(),
                        "exam_stats": ctx.db.get_exam_stats(),
                        "import_jobs": ctx.db.list_import_jobs(15),
                    }
                    if user["role"] == "admin":
                        payload["users"] = ctx.db.list_users()
                        payload["logs"] = ctx.db.list_audit_logs(100)
                    else:
                        payload["users"] = []
                        payload["logs"] = []
                    self._json(200, payload)
                    return

                if path == "/api/admin/users" and method == "POST":
                    if not self._require_admin(user):
                        return
                    body = self._read_json()
                    u = ctx.db.create_user(
                        username=str(body.get("username", "")),
                        password=str(body.get("password", "")),
                        display_name=str(body.get("display_name", "")),
                        role=str(body.get("role", "viewer")),
                        actor=user["username"],
                        ip=self._ip(),
                    )
                    self._json(200, {"ok": True, "user": u})
                    return

                m_upwd = re.fullmatch(r"/api/admin/users/(\d+)/password", path)
                if m_upwd and method == "POST":
                    if not self._require_admin(user):
                        return
                    ctx.db.update_password(int(m_upwd.group(1)), str(self._read_json().get("password", "")), actor=user["username"], ip=self._ip())
                    self._json(200, {"ok": True})
                    return

                m_utog = re.fullmatch(r"/api/admin/users/(\d+)/toggle", path)
                if m_utog and method == "POST":
                    if not self._require_admin(user):
                        return
                    uid = int(m_utog.group(1))
                    if uid == user["id"]:
                        self._json(400, {"error": "不能停用当前登录的管理员账户"})
                        return
                    active = bool(self._read_json().get("is_active", False))
                    ctx.db.set_user_active(uid, active, actor=user["username"], ip=self._ip())
                    self._json(200, {"ok": True})
                    return

                m_urole = re.fullmatch(r"/api/admin/users/(\d+)/role", path)
                if m_urole and method == "POST":
                    if not self._require_admin(user):
                        return
                    uid = int(m_urole.group(1))
                    if uid == user["id"]:
                        self._json(400, {"error": "不能修改当前登录管理员自身角色"})
                        return
                    ctx.db.update_user_role(uid, str(self._read_json().get("role", "viewer")), actor=user["username"], ip=self._ip())
                    self._json(200, {"ok": True})
                    return

                m_udel = re.fullmatch(r"/api/admin/users/(\d+)", path)
                if m_udel and method == "DELETE":
                    if not self._require_admin(user):
                        return
                    uid = int(m_udel.group(1))
                    if uid == user["id"]:
                        self._json(400, {"error": "不能删除当前登录的管理员账户"})
                        return
                    ctx.db.delete_user(uid, actor=user["username"], ip=self._ip())
                    self._json(200, {"ok": True})
                    return

                self._json(404, {"error": "not_found"})
            except ValueError as e:
                self._json(400, {"error": str(e)})
            except Exception as e:
                print(f"[ERR] {method} {path}: {e}", flush=True)
                self._json(500, {"error": f"服务器内部错误: {e}"})

        def _default_viewer_url(self) -> str:
            projs = ctx.db.list_projects()
            if projs:
                return f"/viewer/{projs[0]['slug']}"
            return "/viewer/737ng-wheelwell"

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_HEAD(self) -> None:
            self._dispatch("HEAD")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_PUT(self) -> None:
            self._dispatch("PUT")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

    return CloudHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Self-hosted VR Panorama Cloud Platform")
    parser.add_argument("--host", default=os.environ.get("VRCLOUD_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("VRCLOUD_PORT", "8800")))
    args = parser.parse_args()

    ctx = AppContext()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(ctx))
    print(f"VR Cloud Platform running at http://{args.host}:{args.port}")
    print(f"  Admin Console : http://{args.host}:{args.port}/admin")
    print(f"  3D Editor     : http://{args.host}:{args.port}/editor/737ng-wheelwell")
    print(f"  Viewer        : http://{args.host}:{args.port}/viewer/737ng-wheelwell")
    print(f"  DB: {DB_PATH} | Storage: {STORAGE_DIR}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
