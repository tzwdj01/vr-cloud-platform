"""Export the migrated 737ng-wheelwell project metadata into data/seed_737ng.json for clean Git clones."""

from __future__ import annotations

import json
from pathlib import Path

from db import PlatformDB

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "platform.db"
SEED_PATH = ROOT / "data" / "seed_737ng.json"


def main() -> int:
    db = PlatformDB(DB_PATH)
    proj = db.get_project_by_slug("737ng-wheelwell")
    if not proj:
        raise RuntimeError("Project '737ng-wheelwell' not found in platform.db")

    # Strip volatile fields while keeping exact scene IDs so storage/scenes/{id} lines up on fresh clones.
    payload = {
        "project": {
            "slug": proj["slug"],
            "title": proj["title"],
            "description": proj["description"],
            "cover_path": proj["cover_path"],
            "is_public": bool(proj["is_public"]),
            "default_scene_id": proj["default_scene_id"],
        },
        "scenes": [
            {
                "id": s["id"],
                "title": s["title"],
                "sort_order": s["sort_order"],
                "tile_size": s["tile_size"],
                "levels": s["levels"],
                "face_size": s["face_size"],
                "initial_yaw": s["initial_yaw"],
                "initial_pitch": s["initial_pitch"],
                "initial_fov": s["initial_fov"],
                "fov_min": s["fov_min"],
                "fov_max": s["fov_max"],
                "thumb_path": s["thumb_path"],
                "radar_image_path": s["radar_image_path"],
                "radar_heading_offset": s["radar_heading_offset"],
                "audio_path": s["audio_path"],
                "source_ref": s["source_ref"],
                "hotspots": [
                    {
                        "type": h["type"],
                        "title": h["title"],
                        "description": h["description"],
                        "ata_chapter": h["ata_chapter"],
                        "image_path": h["image_path"],
                        "target_scene_id": h["target_scene_id"],
                        "yaw": h["yaw"],
                        "pitch": h["pitch"],
                        "style_color": h["style_color"],
                        "show_label": bool(h["show_label"]),
                        "sort_order": h["sort_order"],
                    }
                    for h in s["hotspots"]
                ],
            }
            for s in proj["scenes"]
        ],
    }

    SEED_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    total_hs = sum(len(s["hotspots"]) for s in payload["scenes"])
    print(f"Exported {SEED_PATH} ({len(payload['scenes'])} scenes, {total_hs} hotspots, {SEED_PATH.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
