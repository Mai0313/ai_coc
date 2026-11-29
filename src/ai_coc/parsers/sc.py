"""Supercell's SC version 6 sprite files and their `.sctx` textures, read far enough to draw an export.

Pure, like every parser: the file's bytes in, Pillow images out. Taking the
files out of the game's asset pack is `adapters/gamedata.py`'s.

Read off 19.32.4's `sc/ui.sc`. The file is `SC`, a u32 version, two bytes, a
u32 header size and a FlatBuffers header, then one zstd frame holding
size-prefixed FlatBuffers chunks in a fixed order (`CHUNKS`). An export names a
movie clip; a clip places its children (shapes or clips) with a matrix per
element; a shape is textured polygons whose points are a triangle strip. Colour
transforms, scaling grids, masks, text fields and every frame past the first
are not drawn: a battle card's icon uses none of them.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageChops
import zstandard
import texture2ddecoder

from ai_coc.models import ScClip, ScMovie, ScBitmap

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

MAGIC = b"SC"
VERSION = 6
# The body's chunks, in the order the file writes them.
CHUNKS = ("resources", "exports", "text_fields", "shapes", "clips", "modifiers", "textures")
# A point: x and y in the clip's units, u and v as fractions of the texture's
# width and height out of 65535.
POINT = struct.Struct("<ffHH")
# A matrix: x' = a x + c y + tx, y' = b x + d y + ty.
MATRIX = struct.Struct("<6f")
# An element index that names no matrix or colour.
NONE = 0xFFFF
# The `.sctx` pixel formats met so far, as Metal numbers them, by ASTC block side.
ASTC_BLOCKS = {204: 4, 208: 6}
# A child clip this long is a bar the game drives at runtime: the builder base
# heroes' icons carry a 194-frame one whose first frame is an empty dark bar
# across the top. The longest drawn child of any card icon is far shorter.
RUNTIME_FRAMES = 100


class ScError(ValueError):
    """The file is not an SC version 6 file this reader understands."""


def _table(blob: bytes, pos: int) -> tuple[int, list[int]]:
    """A FlatBuffers table at `pos`: where it is and its fields' offsets, 0 for an absent one."""
    vtable = pos - struct.unpack_from("<i", blob, pos)[0]
    size = struct.unpack_from("<H", blob, vtable)[0]
    return pos, list(struct.unpack_from(f"<{(size - 4) // 2}H", blob, vtable + 4))


def _at(blob: bytes, table: tuple[int, list[int]], field: int) -> int | None:
    pos, offsets = table
    return pos + offsets[field] if field < len(offsets) and offsets[field] else None


def _scalar(
    blob: bytes, table: tuple[int, list[int]], field: int, fmt: str, default: int = 0
) -> int:
    at = _at(blob, table, field)
    return struct.unpack_from(fmt, blob, at)[0] if at is not None else default


def _vector(blob: bytes, table: tuple[int, list[int]], field: int) -> tuple[int, int]:
    """A vector field's length and where its first element is; (0, 0) when absent."""
    at = _at(blob, table, field)
    if at is None:
        return 0, 0
    start = at + struct.unpack_from("<I", blob, at)[0]
    return struct.unpack_from("<I", blob, start)[0], start + 4


def _tables(blob: bytes, table: tuple[int, list[int]], field: int) -> list[tuple[int, list[int]]]:
    count, start = _vector(blob, table, field)
    return [
        _table(blob, start + 4 * k + struct.unpack_from("<I", blob, start + 4 * k)[0])
        for k in range(count)
    ]


def _strings(blob: bytes, table: tuple[int, list[int]], field: int) -> list[str]:
    count, start = _vector(blob, table, field)
    out = []
    for k in range(count):
        at = start + 4 * k + struct.unpack_from("<I", blob, start + 4 * k)[0]
        size = struct.unpack_from("<I", blob, at)[0]
        out.append(blob[at + 4 : at + 4 + size].decode("utf-8", "replace"))
    return out


def _root(blob: bytes, pos: int) -> tuple[int, list[int]]:
    return _table(blob, pos + struct.unpack_from("<I", blob, pos)[0])


def read_movie(blob: bytes) -> ScMovie:
    """What an SC version 6 file holds that drawing its exports needs."""
    if blob[:2] != MAGIC or struct.unpack_from("<I", blob, 2)[0] != VERSION:
        raise ScError(f"不是第 {VERSION} 版的 SC 檔：{blob[:6].hex()}")
    header = struct.unpack_from("<I", blob, 8)[0]
    try:
        body = zstandard.ZstdDecompressor().decompress(
            blob[12 + header :], max_output_size=1 << 30
        )
    except zstandard.ZstdError as exc:
        raise ScError(f"SC 檔的內容解不開：{exc}") from exc
    starts, pos = [], 0
    while pos < len(body):
        starts.append(pos + 4)
        pos += 4 + struct.unpack_from("<I", body, pos)[0]
    if len(starts) != len(CHUNKS):
        raise ScError(f"SC 檔有 {len(starts)} 段，這裡只認得 {len(CHUNKS)} 段的")
    chunk = dict(zip(CHUNKS, starts, strict=True))
    resources = _root(body, chunk["resources"])
    strings = _strings(body, resources, 0)
    count, start = _vector(body, resources, 4)
    elements = body[start : start + 2 * count]
    count, start = _vector(body, resources, 5)
    points = body[start : start + count]
    matrices = []
    for bank in _tables(body, resources, 6):
        count, start = _vector(body, bank, 0)
        matrices.append(body[start : start + MATRIX.size * count])
    exported = _root(body, chunk["exports"])
    count, start = _vector(body, exported, 0)
    ids = struct.unpack_from(f"<{count}H", body, start)
    count, start = _vector(body, exported, 1)
    names = struct.unpack_from(f"<{count}I", body, start)
    shapes = {}
    for shape in _tables(body, _root(body, chunk["shapes"]), 0):
        count, start = _vector(body, shape, 1)
        shapes[_scalar(body, shape, 0, "<H")] = [
            ScBitmap(texture=texture, first=first, count=points_)
            for _, texture, points_, first in struct.iter_unpack(
                "<4I", body[start : start + 16 * count]
            )
        ]
    clips = {}
    for clip in _tables(body, _root(body, chunk["clips"]), 0):
        count, start = _vector(body, clip, 5)
        children = list(struct.unpack_from(f"<{count}H", body, start))
        count, start = _vector(body, clip, 8)
        frames = [struct.unpack_from("<I", body, start + 8 * k)[0] for k in range(count)]
        clips[_scalar(body, clip, 0, "<H")] = ScClip(
            children=children,
            frames=frames,
            elements=_scalar(body, clip, 9, "<I"),
            bank=_scalar(body, clip, 10, "<I"),
        )
    return ScMovie(
        exports={strings[name]: id_ for id_, name in zip(ids, names, strict=True)},
        shapes=shapes,
        clips=clips,
        points=points,
        elements=elements,
        matrices=matrices,
        textures=_vector(body, _root(body, chunk["textures"]), 0)[0],
    )


def read_texture(blob: bytes) -> Image.Image:
    """An `.sctx` texture as a premultiplied (`RGBa`) image; its pixels are the file's last bytes."""
    if blob[8:12] != b"SCTX":
        raise ScError(f"不是 SCTX 貼圖：{blob[8:12]!r}")
    texture = _root(blob, 4)
    pixel_format = _scalar(blob, texture, 1, "<I")
    if pixel_format not in ASTC_BLOCKS:
        raise ScError(f"沒見過的貼圖格式 {pixel_format}")
    width = _scalar(blob, texture, 2, "<H")
    at = _at(blob, texture, 2)
    height = struct.unpack_from("<H", blob, at + 2)[0] if at is not None else 0
    size = _scalar(blob, texture, 7, "<I")
    side = ASTC_BLOCKS[pixel_format]
    bgra = texture2ddecoder.decode_astc(blob[-size:], width, height, side, side)
    return Image.frombytes("RGBa", (width, height), bgra, "raw", "BGRa")


def _polygons(
    movie: ScMovie, item: int, matrix: tuple[float, ...]
) -> Iterator[tuple[int, list[tuple[float, float, float, float]]]]:
    """Each textured polygon `item` draws on its first frame: its texture and points as (x, y, u, v)."""
    a, b, c, d, tx, ty = matrix
    if item in movie.shapes:
        for bitmap in movie.shapes[item]:
            corners = []
            for k in range(bitmap.count):
                x, y, u, v = POINT.unpack_from(movie.points, POINT.size * (bitmap.first + k))
                corners.append((a * x + c * y + tx, b * x + d * y + ty, u / 65535, v / 65535))
            yield bitmap.texture, corners
        return
    clip = movie.clips.get(item)
    if clip is None or not clip.frames:
        return
    for k in range(clip.frames[0]):
        child, index, _ = struct.unpack_from("<3H", movie.elements, 2 * (clip.elements + 3 * k))
        kid = clip.children[child]
        if kid in movie.clips and len(movie.clips[kid].frames) >= RUNTIME_FRAMES:
            continue
        inner = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        if index != NONE:
            inner = MATRIX.unpack_from(movie.matrices[clip.bank], MATRIX.size * index)
        ia, ib, ic, id_, itx, ity = inner
        yield from _polygons(
            movie,
            kid,
            (
                a * ia + c * ib,
                b * ia + d * ib,
                a * ic + c * id_,
                b * ic + d * id_,
                a * itx + c * ity + tx,
                b * itx + d * ity + ty,
            ),
        )


def _inverse(
    screen: list[tuple[float, float]], source: list[tuple[float, float]]
) -> tuple[float, float, float, float, float, float] | None:
    """Pillow's affine data mapping the canvas triangle `screen` back onto the texture triangle `source`."""
    (x0, y0), (x1, y1), (x2, y2) = screen
    det = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
    if abs(det) < 1e-9:
        return None
    out = []
    for k in range(2):
        s0, s1, s2 = (p[k] for p in source)
        p = ((s1 - s0) * (y2 - y0) - (s2 - s0) * (y1 - y0)) / det
        q = ((s2 - s0) * (x1 - x0) - (s1 - s0) * (x2 - x0)) / det
        out += [p, q, s0 - p * x0 - q * y0]
    return out[0], out[1], out[2], out[3], out[4], out[5]


def render(
    movie: ScMovie, export: str, texture: Callable[[int], Image.Image]
) -> Image.Image | None:
    """An export drawn at the file's own scale on a transparent canvas just its size, None when it draws nothing.

    Each polygon is warped triangle by triangle out of its texture and laid
    over what is already drawn, premultiplied, in the order the clip places
    them.
    """
    polygons = list(_polygons(movie, movie.exports[export], (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)))
    if not polygons:
        return None
    xs = [p[0] for _, corners in polygons for p in corners]
    ys = [p[1] for _, corners in polygons for p in corners]
    left, top = int(min(xs) // 1), int(min(ys) // 1)
    size = (int(-(-max(xs) // 1)) - left, int(-(-max(ys) // 1)) - top)
    canvas = Image.new("RGBa", size)
    for index, corners in polygons:
        source = texture(index)
        layer, cover = Image.new("RGBa", size), Image.new("L", size)
        for k in range(len(corners) - 2):
            triangle = corners[k : k + 3]
            screen = [(x - left, y - top) for x, y, _, _ in triangle]
            data = _inverse(
                screen, [(u * source.width, v * source.height) for _, _, u, v in triangle]
            )
            if data is None:
                continue
            mask = Image.new("L", size)
            ImageDraw.Draw(mask).polygon(screen, fill=255)
            warped = source.transform(
                size, Image.Transform.AFFINE, data, Image.Resampling.BILINEAR
            )
            layer.paste(warped, (0, 0), ImageChops.subtract(mask, cover))
            cover = ImageChops.lighter(cover, mask)
        keep = ImageChops.invert(layer.getchannel(3))
        canvas = Image.merge(
            "RGBa",
            [
                ImageChops.add(top_band, ImageChops.multiply(under, keep))
                for top_band, under in zip(layer.split(), canvas.split(), strict=True)
            ],
        )
    return canvas.convert("RGBA")
