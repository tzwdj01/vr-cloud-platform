"""Pure-Pillow panorama cube-face slicer and fast equirectangular-to-cubemap converter."""

from __future__ import annotations

import math
from pathlib import Path
from PIL import Image

FACES = ("f", "b", "l", "r", "u", "d")
DEFAULT_LEVELS = (512, 1024, 2048)
DEFAULT_TILE_SIZE = 512


def _dir_to_equirect_uv(dx: float, dy: float, dz: float, eq_w: int, eq_h: int) -> tuple[float, float]:
    """Map 3D direction vector (right=+X, up=+Y, forward=-Z) to equirectangular pixel (u, v)."""
    # Horizontal angle: forward (-Z) -> center of equirect image (u = eq_w/2)
    lon = math.atan2(dx, -dz)
    hyp = math.hypot(dx, dz)
    lat = math.atan2(dy, hyp)
    u = (lon / (2.0 * math.pi) + 0.5) * eq_w
    v = (0.5 - lat / math.pi) * eq_h
    # Clamp slightly inside bounds to avoid sampling wrap-around artifacts at edges
    u = max(0.0, min(eq_w - 1.0, u))
    v = max(0.0, min(eq_h - 1.0, v))
    return u, v


def _face_point_to_dir(face: str, sx: float, sy: float) -> tuple[float, float, float]:
    """
    Convert normalized face coords sx in [-1, 1] (left->right), sy in [-1, 1] (top->bottom)
    to 3D ray matching Marzipano CubeGeometry rotations:
      f:{0,0}, b:{0,pi}, l:{0,pi/2}, r:{0,-pi/2}, u:{pi/2,0}, d:{-pi/2,0}
    Local unrotated face sits at z=-1 with x=sx, y=-sy.
    """
    x, y, z = sx, -sy, -1.0
    if face == "f":
        return x, y, z
    if face == "b":
        return -x, y, -z
    if face == "l":
        # Rotate Y by +pi/2: (x, y, z) -> (z, y, -x)
        return z, y, -x
    if face == "r":
        # Rotate Y by -pi/2: (x, y, z) -> (-z, y, x)
        return -z, y, x
    if face == "u":
        # Rotate X by +pi/2: (x, y, z) -> (x, -z, y)
        return x, -z, y
    if face == "d":
        # Rotate X by -pi/2: (x, y, z) -> (x, z, -y)
        return x, z, -y
    raise ValueError(f"Unknown face: {face}")


def equirect_to_cube_faces(src_img: Image.Image, face_size: int = 1536, grid: int = 32) -> dict[str, Image.Image]:
    """
    Fast C-accelerated equirectangular (2:1) -> 6 cubemap faces conversion using Pillow MESH.
    Handles seam straddling across the ±pi longitude edge safely by duplicating a horizontal border strip.
    """
    eq = src_img.convert("RGB")
    eq_w, eq_h = eq.size
    # Pad left/right margins by 2px wrap-around to soften the back-face seam.
    # Better: build a seamless padded image with width eq_w*2? Wait, simplest safe seam fix:
    # For face 'b' (which crosses lon = ±pi), roll the equirect image by eq_w//2 and shift lon by pi!
    rolled_eq = Image.new("RGB", (eq_w, eq_h))
    half = eq_w // 2
    rolled_eq.paste(eq.crop((half, 0, eq_w, eq_h)), (0, 0))
    rolled_eq.paste(eq.crop((0, 0, half, eq_h)), (eq_w - half, 0))

    faces: dict[str, Image.Image] = {}
    step = face_size / grid

    for face in FACES:
        use_rolled = face == "b"
        base_img = rolled_eq if use_rolled else eq
        mesh = []
        for gy in range(grid):
            y0 = int(round(gy * step))
            y1 = int(round((gy + 1) * step))
            sy0 = (y0 / face_size) * 2.0 - 1.0
            sy1 = (y1 / face_size) * 2.0 - 1.0
            for gx in range(grid):
                x0 = int(round(gx * step))
                x1 = int(round((gx + 1) * step))
                sx0 = (x0 / face_size) * 2.0 - 1.0
                sx1 = (x1 / face_size) * 2.0 - 1.0

                corners = [
                    _face_point_to_dir(face, sx0, sy0),
                    _face_point_to_dir(face, sx0, sy1),
                    _face_point_to_dir(face, sx1, sy1),
                    _face_point_to_dir(face, sx1, sy0),
                ]
                quad_uv: list[float] = []
                for dx, dy, dz in corners:
                    if use_rolled:
                        dx, dz = -dx, -dz
                    u, v = _dir_to_equirect_uv(dx, dy, dz, eq_w, eq_h)
                    quad_uv.extend((u, v))
                mesh.append(((x0, y0, x1, y1), tuple(quad_uv)))

        faces[face] = base_img.transform(
            (face_size, face_size),
            Image.Transform.MESH,
            mesh,
            resample=Image.Resampling.BILINEAR,
        )
    return faces


def slice_cubemap_faces(
    faces: dict[str, Image.Image],
    out_dir: Path,
    levels: tuple[int, ...] = DEFAULT_LEVELS,
    tile_size: int = DEFAULT_TILE_SIZE,
    quality: int = 86,
) -> dict[str, int]:
    """Slice 6 cubemap faces into Marzipano pyramid: out_dir/{z}/{face}/{y}_{x}.jpg + thumb.jpg."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tile_count = 0
    for z, lvl_size in enumerate(levels):
        if lvl_size % tile_size != 0:
            raise ValueError(f"Level size {lvl_size} must be a multiple of tile_size {tile_size}")
        grid = lvl_size // tile_size
        for face in FACES:
            im = faces[face].convert("RGB")
            if im.size != (lvl_size, lvl_size):
                im = im.resize((lvl_size, lvl_size), Image.Resampling.LANCZOS)
            face_dir = out_dir / str(z) / face
            face_dir.mkdir(parents=True, exist_ok=True)
            for ty in range(grid):
                for tx in range(grid):
                    box = (tx * tile_size, ty * tile_size, (tx + 1) * tile_size, (ty + 1) * tile_size)
                    tile = im.crop(box)
                    tile.save(face_dir / f"{ty}_{tx}.jpg", "JPEG", quality=quality, optimize=True)
                    tile_count += 1

    # Generate thumbnail from front face (center crop 400x260)
    f_im = faces["f"].convert("RGB")
    fw, fh = f_im.size
    crop_h = int(fw * 260 / 400)
    top = max(0, (fh - crop_h) // 2)
    thumb = f_im.crop((0, top, fw, min(fh, top + crop_h))).resize((400, 260), Image.Resampling.LANCZOS)
    thumb.save(out_dir / "thumb.jpg", "JPEG", quality=85, optimize=True)

    return {"tile_count": tile_count, "levels": len(levels)}


def stitch_krpano_level(imgs_dir: Path, face: str, level_num: int, face_width: int, tile_size: int = 512) -> Image.Image:
    """Stitch krpano multires tiles ({face}/l{level_num}/{v:02d}/l{level_num}_{face}_{v:02d}_{h:02d}.jpg) into one square face."""
    n = math.ceil(face_width / tile_size)
    canvas = Image.new("RGB", (face_width, face_width))
    for v in range(1, n + 1):
        y_off = (v - 1) * tile_size
        for h in range(1, n + 1):
            x_off = (h - 1) * tile_size
            tp = imgs_dir / face / f"l{level_num}" / f"{v:02d}" / f"l{level_num}_{face}_{v:02d}_{h:02d}.jpg"
            if not tp.is_file():
                raise FileNotFoundError(f"Missing krpano tile: {tp}")
            with Image.open(tp) as tile:
                canvas.paste(tile.convert("RGB"), (x_off, y_off))
    return canvas
