"""Asynchronous 720yun URL importer that fetches tiles, media, and hotspots into vr-cloud-platform."""

from __future__ import annotations

import concurrent.futures
import io
import json
import math
import re
import secrets
import shutil
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from db import PlatformDB, slugify
from edgeone_client import EdgeOneClient, atomic_write
from tiler import DEFAULT_LEVELS, DEFAULT_TILE_SIZE, FACES, slice_cubemap_faces

MEDIA_HOST = "media-t.720static.com"


def parse_720yun_pid(raw_input: str) -> str:
    """Extract 720yun product pid from URL or raw pid string."""
    s = (raw_input or "").strip()
    if not s:
        raise ValueError("请输入 720yun 作品链接或 ID")
    m = re.search(r"720yun\.com/(?:t|vr)/([a-zA-Z0-9_-]{4,32})", s, re.I)
    if m:
        return m.group(1)
    if re.fullmatch(r"[a-zA-Z0-9_-]{6,24}", s):
        return s
    raise ValueError("无法识别 720yun 链接，请输入类似 https://www.720yun.com/t/6c7jurmyey6 的地址")


def deg_to_rad(val: float | str) -> float:
    return float(val) * math.pi / 180.0


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text or "").strip()


def _extract_initial_state(html_text: str) -> tuple[dict[str, Any], str]:
    m_data = re.search(r"'data':\s*(\{.*\}),\s*\n\s*'playerVersion'", html_text, re.S)
    m_xml = re.search(r"'xml':\s*'(<.*?</krpano>)'", html_text, re.S)
    if not (m_data and m_xml):
        # Fallback for double-quoted JS object variants
        m_data = re.search(r'"data"\s*:\s*(\{.*\}),\s*\n\s*"playerVersion"', html_text, re.S)
        m_xml = re.search(r'"xml"\s*:\s*"(<.*?</krpano>)"', html_text, re.S)
    if not (m_data and m_xml):
        raise RuntimeError("未能从 720yun 页面提取作品数据（可能链接已失效或开启了密码保护）")
    return json.loads(m_data.group(1)), m_xml.group(1)


def _unique_slug(db: PlatformDB, base_slug: str) -> str:
    slug = slugify(base_slug)
    if not db.get_project_by_slug(slug):
        return slug
    for i in range(2, 50):
        cand = f"{slug[:56]}-{i}"
        if not db.get_project_by_slug(cand):
            return cand
    return f"{slug[:50]}-{secrets.token_hex(3)}"


def _download_face_hd(
    eo: EdgeOneClient, cdn_num: str, imgs_rel: str, face: str, level_num: int, face_width: int, tile_size: int = 512
) -> Image.Image:
    n = math.ceil(face_width / tile_size)
    canvas = Image.new("RGB", (face_width, face_width))
    coords = [(v, h) for v in range(1, n + 1) for h in range(1, n + 1)]

    def fetch_tile(vh: tuple[int, int]) -> tuple[int, int, bytes]:
        v, h = vh
        url = f"https://ssl-panoimg{cdn_num}.720static.com/{imgs_rel}/{face}/l{level_num}/{v:02d}/l{level_num}_{face}_{v:02d}_{h:02d}.jpg"
        data, _ = eo.fetch(url, expected_kind="jpg")
        return v, h, data

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for v, h, raw in ex.map(fetch_tile, coords):
            with Image.open(io.BytesIO(raw)) as tile:
                canvas.paste(tile.convert("RGB"), ((h - 1) * tile_size, (v - 1) * tile_size))
    return canvas


def _download_face_mobile(eo: EdgeOneClient, cdn_num: str, imgs_rel: str, face: str) -> Image.Image:
    url = f"https://ssl-panoimg{cdn_num}.720static.com/{imgs_rel}/mobile_{face}.jpg"
    raw, _ = eo.fetch(url, expected_kind="jpg")
    with Image.open(io.BytesIO(raw)) as im:
        return im.convert("RGB").copy()


class ImportJobManager:
    """Runs background 720yun import jobs with persistent status in SQLite."""

    def __init__(self, db: PlatformDB, scenes_dir: Path, uploads_dir: Path) -> None:
        self.db = db
        self.scenes_dir = scenes_dir
        self.uploads_dir = uploads_dir
        self._lock = threading.Lock()

    def start_import(
        self,
        raw_url: str,
        title_override: str = "",
        quality: str = "fast",
        owner_id: Optional[int] = None,
        actor: str = "admin",
        ip: str = "",
    ) -> dict[str, Any]:
        pid = parse_720yun_pid(raw_url)
        qual = quality if quality in ("fast", "hd") else "fast"
        canonical_url = f"https://www.720yun.com/t/{pid}"
        job_id = f"imp-{int(time.time())}-{secrets.token_hex(4)}"

        job = self.db.create_import_job(job_id, canonical_url, qual, actor=actor)
        self.db.log_action(actor, "import_started", f"job={job_id}, pid={pid}, quality={qual}", ip)

        t = threading.Thread(
            target=self._run_job,
            args=(job_id, pid, canonical_url, title_override.strip(), qual, owner_id, actor, ip),
            daemon=True,
        )
        t.start()
        return job

    def _run_job(
        self,
        job_id: str,
        pid: str,
        canonical_url: str,
        title_override: str,
        quality: str,
        owner_id: Optional[int],
        actor: str,
        ip: str,
    ) -> None:
        created_project_id: Optional[int] = None
        created_scene_dirs: list[Path] = []
        try:
            self.db.update_import_job(job_id, status="running", progress=5, stage_text=f"正在解析 720yun 作品 {pid}...")
            eo = EdgeOneClient(referer=canonical_url)
            html_bytes, _ = eo.fetch(canonical_url, expected_kind="html")
            data, xml_str = _extract_initial_state(html_bytes.decode("utf-8", errors="replace"))

            prod = data.get("product") or {}
            prop = prod.get("property") or {}
            cfg = prod.get("config") or {}
            scenes_cfg = cfg.get("scenes") or []
            if not scenes_cfg:
                raise RuntimeError("作品中未找到任何全景场景")

            xml_root = ET.fromstring(xml_str)
            xml_scenes: dict[str, dict[str, Any]] = {}
            for sc_el in xml_root.findall("scene"):
                name = sc_el.attrib.get("name", "")
                prev = sc_el.find("preview")
                if prev is None:
                    continue
                m = re.match(r"%\$cdnDomain(\d+)%/(.*)/preview\.jpg$", prev.attrib.get("url", ""))
                if not m:
                    continue
                cdn_num, imgs_rel = m.group(1), m.group(2)
                best_level_num = 0
                best_level_width = 0
                for img_el in sc_el.findall("image"):
                    if img_el.attrib.get("multires") != "true":
                        continue
                    for lv in img_el.findall("level"):
                        cube = lv.find("cube")
                        if cube is None:
                            continue
                        ml = re.search(r"/l(\d+)/", cube.attrib.get("url", ""))
                        if not ml:
                            continue
                        lnum = int(ml.group(1))
                        lw = int(lv.attrib.get("tiledimagewidth", "0"))
                        # Prefer l3 (3200-3712px) for HD mode to balance quality and speed
                        if lnum == 3 or (best_level_num != 3 and lnum <= 3 and lnum > best_level_num):
                            best_level_num = lnum
                            best_level_width = lw
                xml_scenes[name] = {
                    "cdn_num": cdn_num,
                    "imgs_rel": imgs_rel,
                    "best_level_num": best_level_num,
                    "best_level_width": best_level_width,
                    "view": {"hlookat": 0.0, "vlookat": 0.0, "fov": 100.0, "fovmin": 30.0, "fovmax": 125.0},
                    "radar_rel": "",
                    "radar_offset": 0.0,
                }

            for pano_el in xml_root.findall("./config/panos/pano"):
                name = pano_el.attrib.get("name", "")
                if name not in xml_scenes:
                    continue
                vw = pano_el.find("view")
                if vw is not None:
                    xml_scenes[name]["view"] = {
                        "hlookat": float(vw.attrib.get("hlookat", 0.0)),
                        "vlookat": float(vw.attrib.get("vlookat", 0.0)),
                        "fov": float(vw.attrib.get("fov", 100.0)),
                        "fovmin": float(vw.attrib.get("fovmin", 30.0)),
                        "fovmax": float(vw.attrib.get("fovmax", 125.0)),
                    }
                rd = pano_el.find("radar")
                if rd is not None:
                    xml_scenes[name]["radar_rel"] = rd.attrib.get("map_url", "").replace("%$mediaDomain%/", "").lstrip("/")
                    xml_scenes[name]["radar_offset"] = float(rd.attrib.get("heading_offset", 0.0))

            proj_title = title_override or (prop.get("name") or f"720yun-{pid}").strip()
            proj_desc = (prop.get("remark") or "").strip()
            proj_slug = _unique_slug(self.db, f"720-{pid}")
            total_scenes = len(scenes_cfg)

            proj = self.db.create_project(
                title=proj_title,
                slug=proj_slug,
                description=proj_desc,
                owner_id=owner_id,
                actor=actor,
                ip=ip,
            )
            created_project_id = proj["id"]
            self.db.update_import_job(
                job_id,
                progress=12,
                total_scenes=total_scenes,
                done_scenes=0,
                project_id=proj["id"],
                project_slug=proj["slug"],
                stage_text=f"已创建项目「{proj_title}」，共 {total_scenes} 个场景，开始抓取切片...",
            )

            # Download shared audio assets once per unique URL path
            audio_cache: dict[str, str] = {}
            self.uploads_dir.mkdir(parents=True, exist_ok=True)
            pano_id_to_sid: dict[str, int] = {}
            old_sid_to_sid: dict[str, int] = {}
            scene_records: list[tuple[dict[str, Any], int]] = []

            for idx, sc_data in enumerate(scenes_cfg):
                old_sid = str(sc_data.get("id", ""))
                old_pid = str(sc_data.get("panoId", ""))
                sc_name = (sc_data.get("name") or f"场景 {idx + 1}").strip()
                meta = xml_scenes.get(f"s_{old_sid}")
                if not meta:
                    continue

                self.db.update_import_job(
                    job_id,
                    progress=12 + int(72 * idx / max(1, total_scenes)),
                    done_scenes=idx,
                    stage_text=f"[{idx + 1}/{total_scenes}] 正在抓取并切片「{sc_name}」（{'超清' if quality == 'hd' else '极速'}模式）...",
                )

                # Optional radar map
                radar_url = ""
                if meta["radar_rel"]:
                    try:
                        r_raw, _ = eo.fetch(f"https://{MEDIA_HOST}/{meta['radar_rel']}")
                        r_ext = Path(urllib.parse.urlparse(meta["radar_rel"]).path).suffix.lower() or ".jpg"
                        r_name = f"radar-{pid}-{old_sid}{r_ext}"
                        atomic_write(self.uploads_dir / r_name, r_raw)
                        radar_url = f"/media/uploads/{r_name}"
                    except Exception:
                        radar_url = ""

                # Optional background audio
                audio_url = ""
                sound_cfg = sc_data.get("sound") or {}
                raw_sound_path = str(sound_cfg.get("url") or "").lstrip("/")
                if raw_sound_path:
                    if raw_sound_path in audio_cache:
                        audio_url = audio_cache[raw_sound_path]
                    else:
                        try:
                            a_raw, _ = eo.fetch(f"https://{MEDIA_HOST}/{raw_sound_path}", expected_kind="mp3")
                            a_ext = Path(raw_sound_path).suffix.lower() or ".mp3"
                            a_name = f"bgm-{pid}-{secrets.token_hex(3)}{a_ext}"
                            atomic_write(self.uploads_dir / a_name, a_raw)
                            audio_url = f"/media/uploads/{a_name}"
                            audio_cache[raw_sound_path] = audio_url
                        except Exception:
                            audio_url = ""

                # Fetch 6 cubemap faces
                faces: dict[str, Image.Image] = {}
                cdn_num = meta["cdn_num"]
                imgs_rel = meta["imgs_rel"]
                for face in FACES:
                    if quality == "hd" and meta["best_level_num"] > 0 and meta["best_level_width"] > 0:
                        try:
                            faces[face] = _download_face_hd(
                                eo, cdn_num, imgs_rel, face, meta["best_level_num"], meta["best_level_width"]
                            )
                            continue
                        except Exception:
                            pass
                    faces[face] = _download_face_mobile(eo, cdn_num, imgs_rel, face)

                vw = meta["view"]
                new_sc = self.db.create_scene(
                    project_id=proj["id"],
                    title=sc_name,
                    sort_order=idx,
                    tile_size=DEFAULT_TILE_SIZE,
                    levels=list(DEFAULT_LEVELS),
                    face_size=DEFAULT_LEVELS[-1],
                    initial_yaw=deg_to_rad(vw["hlookat"]),
                    initial_pitch=deg_to_rad(vw["vlookat"]),
                    initial_fov=max(0.6, min(1.9, deg_to_rad(vw["fov"]))),
                    fov_min=max(0.25, deg_to_rad(vw["fovmin"])),
                    fov_max=min(2.2, deg_to_rad(vw["fovmax"])),
                    radar_image_path=radar_url,
                    radar_heading_offset=meta["radar_offset"],
                    audio_path=audio_url,
                    source_ref=f"720yun:{pid}:{old_sid}:{old_pid}",
                    actor=actor,
                    ip=ip,
                )
                new_sid = new_sc["id"]
                out_dir = self.scenes_dir / str(new_sid)
                created_scene_dirs.append(out_dir)
                slice_cubemap_faces(faces, out_dir, levels=DEFAULT_LEVELS, tile_size=DEFAULT_TILE_SIZE, quality=85)
                self.db.update_scene(new_sid, {"thumb_path": f"/media/scenes/{new_sid}/thumb.jpg"}, actor=actor, ip=ip)

                pano_id_to_sid[old_pid] = new_sid
                old_sid_to_sid[old_sid] = new_sid
                scene_records.append((sc_data, new_sid))

            if not scene_records:
                raise RuntimeError("未能成功导入任何场景")

            # Pass 2: migrate hotspots cleanly (strip 720yun branding, preserve component descriptions)
            self.db.update_import_job(job_id, progress=88, done_scenes=len(scene_records), stage_text="正在导入场景热点与部件说明...")
            total_hs = 0
            for sc_data, new_sid in scene_records:
                for h_idx, h in enumerate(sc_data.get("hotspot") or []):
                    htype_num = h.get("type", 4)
                    is_scene_link = htype_num == 0
                    title = (h.get("title") or "").strip() or ("场景跳转" if is_scene_link else "部件说明")
                    yaw = deg_to_rad(h.get("ath", 0.0))
                    pitch = deg_to_rad(h.get("atv", 0.0))
                    show_label = str(h.get("showTitle", "1")) != "0"

                    if is_scene_link:
                        raw_data = h.get("data") or {}
                        t_pano = str(raw_data.get("panoId", "")) if isinstance(raw_data, dict) else ""
                        t_scene_old = str(raw_data.get("sceneId", "")) if isinstance(raw_data, dict) else ""
                        target_sid = pano_id_to_sid.get(t_pano) or old_sid_to_sid.get(t_scene_old)
                        self.db.create_hotspot(
                            new_sid,
                            {
                                "type": "scene",
                                "title": title,
                                "description": "",
                                "target_scene_id": target_sid,
                                "yaw": yaw,
                                "pitch": pitch,
                                "style_color": "#fbbf24",
                                "show_label": True,
                                "sort_order": h_idx,
                            },
                            actor=actor,
                            ip=ip,
                        )
                    else:
                        raw_desc = h.get("data", "")
                        desc = _strip_html(raw_desc) if isinstance(raw_desc, str) else ""
                        self.db.create_hotspot(
                            new_sid,
                            {
                                "type": "info",
                                "title": title,
                                "description": desc,
                                "ata_chapter": "",
                                "yaw": yaw,
                                "pitch": pitch,
                                "style_color": "#38bdf8",
                                "show_label": show_label,
                                "sort_order": h_idx,
                            },
                            actor=actor,
                            ip=ip,
                        )
                    total_hs += 1

            first_sid = scene_records[0][1]
            self.db.update_project(
                proj["id"],
                {"cover_path": f"/media/scenes/{first_sid}/thumb.jpg", "default_scene_id": first_sid},
                actor=actor,
                ip=ip,
            )
            self.db.update_import_job(
                job_id,
                status="done",
                progress=100,
                done_scenes=len(scene_records),
                total_scenes=len(scene_records),
                stage_text=f"导入完成：{len(scene_records)} 个场景，{total_hs} 个热点",
                finished_at=int(time.time()),
            )
            self.db.log_action(actor, "import_done", f"job={job_id}, slug={proj['slug']}, scenes={len(scene_records)}, hotspots={total_hs}", ip)
        except Exception as e:
            # Roll back partial project & tile folders on error
            if created_project_id is not None:
                try:
                    self.db.delete_project(created_project_id, actor=actor, ip=ip)
                except Exception:
                    pass
            for d in created_scene_dirs:
                shutil.rmtree(d, ignore_errors=True)
            self.db.update_import_job(
                job_id,
                status="failed",
                stage_text="导入失败",
                error_msg=str(e)[:500],
                finished_at=int(time.time()),
            )
            self.db.log_action(actor, "import_failed", f"job={job_id}, err={str(e)[:200]}", ip)
