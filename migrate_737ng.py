"""One-shot migration of the cached 737NG Wheel Well 720yun project into vr-cloud-platform."""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image

from db import PlatformDB
from tiler import FACES, slice_cubemap_faces, stitch_krpano_level

SRC_ROOT = Path(r"C:\Users\Lucky\.gemini\antigravity\scratch\vr720-737ng-wheelwell")
SRC_STATE = SRC_ROOT / "data" / "project_state.json"
SRC_ASSETS = SRC_ROOT / "assets"

DST_ROOT = Path(__file__).resolve().parent
DST_DB = DST_ROOT / "data" / "platform.db"
DST_SCENES = DST_ROOT / "storage" / "scenes"
DST_UPLOADS = DST_ROOT / "storage" / "uploads"

PROJECT_SLUG = "737ng-wheelwell"
LEVELS = (512, 1024, 2048)
TILE_SIZE = 512


def deg_to_rad(val: float | str) -> float:
    return float(val) * math.pi / 180.0


def migrate(force: bool = False) -> None:
    t0 = time.time()
    db = PlatformDB(DST_DB)
    existing = db.get_project_by_slug(PROJECT_SLUG)
    if existing:
        if not force:
            print(f"Project '{PROJECT_SLUG}' already exists (id={existing['id']}). Use --force to rebuild.")
            return
        print(f"Removing existing project '{PROJECT_SLUG}' (id={existing['id']})...")
        old_sids = db.delete_project(existing["id"], actor="migrate")
        for sid in old_sids:
            shutil.rmtree(DST_SCENES / str(sid), ignore_errors=True)

    state = json.loads(SRC_STATE.read_text(encoding="utf-8"))
    prod = state["data"]["product"]
    cfg = prod["config"]
    xml_root = ET.fromstring(state["xml"])

    # Parse per-scene XML metadata (view + cube path + radar)
    xml_scenes: dict[str, dict] = {}
    for sc_el in xml_root.findall("scene"):
        name = sc_el.attrib["name"]
        prev_url = sc_el.find("preview").attrib["url"]
        m = re.match(r"%\$cdnDomain(\d+)%/(.*)/preview\.jpg$", prev_url)
        if not m:
            continue
        cdn_num, imgs_rel = m.group(1), m.group(2)
        l3_width = 0
        for img_el in sc_el.findall("image"):
            if img_el.attrib.get("multires") != "true":
                continue
            for lv in img_el.findall("level"):
                cube_url = lv.find("cube").attrib.get("url", "")
                if "/l3/" in cube_url:
                    l3_width = int(lv.attrib["tiledimagewidth"])
        xml_scenes[name] = {
            "cdn_num": cdn_num,
            "imgs_rel": imgs_rel,
            "l3_width": l3_width,
            "view": {"hlookat": 0.0, "vlookat": 0.0, "fov": 110.0, "fovmin": 30.0, "fovmax": 135.0},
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
                "fov": float(vw.attrib.get("fov", 110.0)),
                "fovmin": float(vw.attrib.get("fovmin", 30.0)),
                "fovmax": float(vw.attrib.get("fovmax", 135.0)),
            }
        rd = pano_el.find("radar")
        if rd is not None:
            map_url = rd.attrib.get("map_url", "")
            xml_scenes[name]["radar_rel"] = map_url.replace("%$mediaDomain%/", "").lstrip("/")
            xml_scenes[name]["radar_offset"] = float(rd.attrib.get("heading_offset", 0.0))

    # Create project
    proj = db.create_project(
        title=prod["property"]["name"],
        slug=PROJECT_SLUG,
        description="737NG 轮舱与核心舱室部件识别 VR 实训（已迁移至自有 Marzipano 3D 引擎，支持可视化增删改热点与图文附件）。",
        actor="migrate",
    )
    print(f"Created project id={proj['id']} slug={proj['slug']} title={proj['title']}")

    # Copy shared background audio if present
    DST_UPLOADS.mkdir(parents=True, exist_ok=True)
    shared_audio_rel = ""
    audio_src = SRC_ASSETS / "media-t" / "cdcjO0mfey4" / "1" / "42fa7c4443460939879ec56b5133b05e.mp3"
    if audio_src.is_file():
        audio_dst = DST_UPLOADS / "737ng-bgm.mp3"
        if not audio_dst.exists():
            shutil.copy2(audio_src, audio_dst)
        shared_audio_rel = "/media/uploads/737ng-bgm.mp3"

    # First pass: create scenes and slice Marzipano 3-level cube pyramids
    pano_id_to_new_sid: dict[str, int] = {}
    old_sid_to_new_sid: dict[str, int] = {}
    scene_records = []

    for idx, sc_data in enumerate(cfg["scenes"]):
        old_sid = str(sc_data["id"])
        old_pid = str(sc_data["panoId"])
        key = f"s_{old_sid}"
        meta = xml_scenes[key]
        vw = meta["view"]

        radar_url = ""
        if meta["radar_rel"]:
            r_src = SRC_ASSETS / "media-t" / meta["radar_rel"]
            if r_src.is_file():
                r_name = f"radar-{old_sid}{r_src.suffix.lower()}"
                shutil.copy2(r_src, DST_UPLOADS / r_name)
                radar_url = f"/media/uploads/{r_name}"

        has_audio = bool(sc_data.get("sound") and shared_audio_rel)
        new_sc = db.create_scene(
            project_id=proj["id"],
            title=sc_data["name"],
            sort_order=idx,
            tile_size=TILE_SIZE,
            levels=list(LEVELS),
            face_size=LEVELS[-1],
            initial_yaw=deg_to_rad(vw["hlookat"]),
            initial_pitch=deg_to_rad(vw["vlookat"]),
            initial_fov=max(0.6, min(1.9, deg_to_rad(vw["fov"]))),
            fov_min=max(0.25, deg_to_rad(vw["fovmin"])),
            fov_max=min(2.2, deg_to_rad(vw["fovmax"])),
            radar_image_path=radar_url,
            radar_heading_offset=meta["radar_offset"],
            audio_path=shared_audio_rel if has_audio else "",
            source_ref=f"720yun:{old_sid}:{old_pid}",
            actor="migrate",
        )
        new_sid = new_sc["id"]
        pano_id_to_new_sid[old_pid] = new_sid
        old_sid_to_new_sid[old_sid] = new_sid
        scene_records.append((sc_data, new_sid, meta))

        imgs_dir = SRC_ASSETS / f"panoimg{meta['cdn_num']}" / meta["imgs_rel"]
        out_dir = DST_SCENES / str(new_sid)

        print(f"  [{idx+1}/{len(cfg['scenes'])}] Stitching & slicing '{sc_data['name']}' (l3={meta['l3_width']}px) -> scene {new_sid}...")
        faces: dict[str, Image.Image] = {}
        for face in FACES:
            # Prefer high-res stitched l3 face; fallback to mobile_{face}.jpg if missing
            try:
                faces[face] = stitch_krpano_level(imgs_dir, face, 3, meta["l3_width"], tile_size=512)
            except FileNotFoundError:
                with Image.open(imgs_dir / f"mobile_{face}.jpg") as mob:
                    faces[face] = mob.convert("RGB").copy()

        res = slice_cubemap_faces(faces, out_dir, levels=LEVELS, tile_size=TILE_SIZE, quality=86)
        db.update_scene(new_sid, {"thumb_path": f"/media/scenes/{new_sid}/thumb.jpg"}, actor="migrate")
        print(f"       Sliced {res['tile_count']} tiles + thumb.jpg")

    # Second pass: migrate all hotspots now that target scene IDs exist
    total_hs = 0
    for sc_data, new_sid, _ in scene_records:
        hs_list = sc_data.get("hotspot", [])
        for h_idx, h in enumerate(hs_list):
            h_type_num = h.get("type", 4)
            is_scene_link = h_type_num == 0
            title = (h.get("title") or "").strip() or ("场景跳转" if is_scene_link else "部件说明")
            yaw = deg_to_rad(h.get("ath", 0.0))
            pitch = deg_to_rad(h.get("atv", 0.0))
            show_label = str(h.get("showTitle", "1")) != "0"

            if is_scene_link:
                raw_data = h.get("data") or {}
                t_pano = str(raw_data.get("panoId", "")) if isinstance(raw_data, dict) else ""
                t_scene_old = str(raw_data.get("sceneId", "")) if isinstance(raw_data, dict) else ""
                target_sid = pano_id_to_new_sid.get(t_pano) or old_sid_to_new_sid.get(t_scene_old)
                db.create_hotspot(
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
                    actor="migrate",
                )
            else:
                desc = h.get("data", "") if isinstance(h.get("data"), str) else ""
                db.create_hotspot(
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
                    actor="migrate",
                )
            total_hs += 1

    # Cover image = first scene thumb
    first_sid = scene_records[0][1]
    db.update_project(proj["id"], {"cover_path": f"/media/scenes/{first_sid}/thumb.jpg", "default_scene_id": first_sid}, actor="migrate")

    elapsed = time.time() - t0
    print(f"\nMigration complete in {elapsed:.1f}s! Project '{PROJECT_SLUG}' -> {len(scene_records)} scenes, {total_hs} hotspots.")
    print("DB stats:", db.get_stats())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="Replace existing 737ng-wheelwell project")
    args = parser.parse_args()
    migrate(force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
