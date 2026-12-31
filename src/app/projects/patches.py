"""Page-local repair overlays. Ordinary repairs are RGB, manual paint is RGBA."""
from pathlib import Path
from uuid import uuid4

import imkit as imk
import numpy as np
from PIL import Image, ImageDraw

from app.path_materialization import ensure_path_materialized


def pixels(patch):
    if "image" in patch:
        return patch["image"]
    path = patch["png_path"]
    ensure_path_materialized(path)
    if not patch.get("paint"):
        return imk.read_image(path)
    with Image.open(path) as img:
        return np.array(img.convert("RGBA"))


def composite(image, patches):
    for patch in patches:
        x, y, w, h = patch["bbox"]
        src = pixels(patch)
        dest = image[y:y+h, x:x+w]
        if src.shape[2] == 4:
            np.copyto(dest, src[:, :, :3], where=src[:, :, 3:] != 0)
        else:
            dest[:] = src
    return image


def sample_color(image, patches, x, y):
    for patch in reversed(patches):
        left, top, w, h = patch["bbox"]
        if left <= x < left+w and top <= y < top+h:
            pixel = pixels(patch)[y-top, x-left]
            if len(pixel) == 3 or pixel[3]:
                return tuple(map(int, pixel[:3]))
    return tuple(map(int, image[y, x, :3]))


def _store(folder, x, y, rgba):
    # Never overwrite a file held by an older undo state or project revision.
    name = Path(folder) / ("paint-" + uuid4().hex + ".png")
    Image.fromarray(rgba).save(name)
    box = [x, y, rgba.shape[1], rgba.shape[0]]
    # Equal strokes on either side of a different color must remain separate scene items.
    return dict(bbox=box, png_path=str(name), hash=name.stem, paint=True)


def paint(patches, folder, size, mode, points, width, color):
    """Return a new patch stack. Use exact pixel bounds, including both rectangle corners."""
    w, h = size
    if not points or not all(0 <= x < w and 0 <= y < h for x, y in points):
        raise ValueError("坐标超出漫画范围")
    if mode == "rect" and len(points) != 2:
        raise ValueError("矩形需要两个对角点")
    xs, ys = zip(*points)
    r = 0 if mode == "rect" else width // 2
    x, y = max(0, min(xs)-r), max(0, min(ys)-r)
    right, bottom = min(w, max(xs)+r+1), min(h, max(ys)+r+1)
    mask = Image.new("L", (right-x, bottom-y))
    draw = ImageDraw.Draw(mask)
    if mode == "rect":
        mask.paste(255, (0, 0, *mask.size))
    else:
        local = [(a-x, b-y) for a, b in points]
        draw.line(local, 255, width=width, joint="curve")
        for a, b in (local[0], local[-1]):
            if width == 1:
                draw.point((a,b), fill=255)
            else:
                draw.ellipse((a-r, b-r, a-r+width-1, b-r+width-1), fill=255)
    if mode != "erase":
        layer = Image.new("RGBA", mask.size, tuple(color))
        layer.putalpha(mask)
        return [*patches, _store(folder, x, y, np.asarray(layer))]

    result = []
    for p in patches:
        left, top, pw, ph = p["bbox"]
        a, b = max(left, x), max(top, y)
        c, d = min(right, left+pw), min(bottom, top+ph)
        if not p.get("paint") or a >= c or b >= d:
            result.append(p)
            continue
        rgba = pixels(p)
        alpha = rgba[b-top:d-top, a-left:c-left, 3]
        erase = np.asarray(mask)[b-y:d-y, a-x:c-x] != 0
        if not alpha[erase].any():
            result.append(p)
            continue
        alpha[erase] = 0
        if rgba[:, :, 3].any():
            result.append(_store(folder, left, top, rgba))
    return result
