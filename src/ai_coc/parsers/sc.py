"""Supercell's SC version 6 sprite files and their `.sctx` textures, read far enough to draw an export.

Pure, like every parser: the file's bytes in, Pillow images out. Taking the
files out of the game's asset pack is `adapters/gamedata.py`'s.

Read off 19.32.4's `sc/ui.sc`, `sc/buildings.sc` and the village grounds. The
file is `SC`, a u32 version, two bytes, a u32 header size and a FlatBuffers
header, then one zstd frame holding size-prefixed FlatBuffers chunks in a fixed
order (`CHUNKS`). An export names a movie clip; a clip places its children
(shapes or clips, each with a name and a blend mode) with a matrix and a colour
transform per element; a shape is textured polygons whose points are a triangle
strip. A texture is a `.sctx` file beside the SC file, or one the SC file
carries itself (the village grounds). Scaling grids, masks and text fields are
not drawn, and a clip plays its first frame unless its name is given another.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageChops
import zstandard
import texture2ddecoder

from ai_coc.models import ScClip, ScView, ScMovie, ScBitmap, ScTexture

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
# A colour transform: red, green and blue multipliers, alpha, then red, green
# and blue added, each a byte. Read off a storage's fill layer, which reads
# 255, 255, 255, 102, 0, 0, 0: full colour at 40 % opacity.
COLOUR = struct.Struct("<7B")
# An element index that names no matrix or colour.
NONE = 0xFFFF
# A string index that names no string.
NO_STRING = 0xFFFFFFFF
# The blend mode that adds a child onto what is under it instead of covering
# it: the glows, 558 children of the buildings' level exports on 19.32.4.
ADDITIVE = 8
# The `.sctx` pixel formats met so far, as Metal numbers them, by ASTC block side.
ASTC_BLOCKS = {204: 4, 208: 6}
# Where a zstd frame starts: a texture whose pixels are compressed carries one
# after its header (`building_bases_*.sctx` on 19.32.4).
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
# A child clip this long is a bar the game drives at runtime: the builder base
# heroes' icons carry a 194-frame one whose first frame is an empty dark bar
# across the top. The longest drawn child of any card icon is far shorter.
RUNTIME_FRAMES = 100
# No transform at all: the multipliers at one, nothing added.
PLAIN = (1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0)
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

# A colour transform as it accumulates down the tree: multipliers and alpha as
# fractions, then what is added, in 0-255.
Tint = tuple[float, float, float, float, float, float, float]
Polygon = tuple[int, list[tuple[float, float, float, float]], Tint, int]
# Where a child lands: the matrix, colour transform and blend mode it inherits.
Placement = tuple[tuple[float, ...], Tint, int]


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


def _child(blob: bytes, table: tuple[int, list[int]], field: int) -> tuple[int, list[int]] | None:
    """A table field's table, None when absent."""
    at = _at(blob, table, field)
    return None if at is None else _table(blob, at + struct.unpack_from("<I", blob, at)[0])


def _root(blob: bytes, pos: int) -> tuple[int, list[int]]:
    return _table(blob, pos + struct.unpack_from("<I", blob, pos)[0])


def _strings_one(blob: bytes, table: tuple[int, list[int]], field: int) -> str | None:
    """A string field, None when absent."""
    count, start = _vector(blob, table, field)
    return blob[start : start + count].decode("utf-8", "replace") if count else None


def _texture_source(body: bytes, texture: tuple[int, list[int]]) -> ScTexture:
    """Where a texture of the textures chunk comes from: its descriptor (field 1) names a file (field 5) or carries the `.sctx` bytes (field 4)."""
    descriptor = _child(body, texture, 1)
    if descriptor is None:
        return ScTexture()
    count, start = _vector(body, descriptor, 4)
    if count:
        return ScTexture(data=body[start : start + count])
    return ScTexture(file=_strings_one(body, descriptor, 5))


def read_movie(blob: bytes) -> ScMovie:
    """What an SC version 6 file holds that drawing its exports needs; `ScError` for anything else, a file cut short or damaged included."""
    try:
        return _read_movie(blob)
    except (struct.error, IndexError, KeyError) as exc:
        raise ScError(f"SC 檔的結構讀不通：{exc}") from exc


def _read_movie(blob: bytes) -> ScMovie:
    if blob[:2] != MAGIC or struct.unpack_from("<I", blob, 2)[0] != VERSION:
        raise ScError(f"不是第 {VERSION} 版的 SC 檔：{blob[:6].hex()}")
    header = struct.unpack_from("<I", blob, 8)[0]
    try:
        body = zstandard.ZstdDecompressor().decompress(
            blob[12 + header :], max_output_size=1 << 31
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
    matrices, colours = [], []
    for bank in _tables(body, resources, 6):
        count, start = _vector(body, bank, 0)
        matrices.append(body[start : start + MATRIX.size * count])
        count, start = _vector(body, bank, 1)
        colours.append(body[start : start + COLOUR.size * count])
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
        count, start = _vector(body, clip, 6)
        child_names = [
            strings[index] or None if index != NO_STRING and index < len(strings) else None
            for index in struct.unpack_from(f"<{count}I", body, start)
        ]
        count, start = _vector(body, clip, 7)
        blends = list(body[start : start + count])
        count, start = _vector(body, clip, 8)
        frames = [struct.unpack_from("<I", body, start + 8 * k)[0] for k in range(count)]
        clips[_scalar(body, clip, 0, "<H")] = ScClip(
            children=children,
            names=child_names,
            blends=blends,
            frames=frames,
            elements=_scalar(body, clip, 9, "<I"),
            bank=_scalar(body, clip, 10, "<I"),
        )
    textures = _tables(body, _root(body, chunk["textures"]), 0)
    return ScMovie(
        exports={strings[name]: id_ for id_, name in zip(ids, names, strict=True)},
        shapes=shapes,
        clips=clips,
        points=points,
        elements=elements,
        matrices=matrices,
        colours=colours,
        textures=len(textures),
        sources=[_texture_source(body, texture) for texture in textures],
    )


def _compressed(blob: bytes, size: int) -> bytes | None:
    """A texture's pixels out of the zstd frame after its header, None when it carries none.

    The frame counts only when it gives exactly the `size` the header names,
    which a run of uncompressed pixels that happens to hold the magic does not.
    """
    start = blob.find(ZSTD_MAGIC, 12)
    if start < 0:
        return None
    try:
        pixels = zstandard.ZstdDecompressor().decompressobj().decompress(blob[start:])
    except zstandard.ZstdError:
        return None
    return pixels if len(pixels) == size else None


def read_texture(blob: bytes) -> Image.Image:
    """An `.sctx` texture as a premultiplied (`RGBa`) image; `ScError` for anything else, a file cut short or damaged included."""
    try:
        return _read_texture(blob)
    except (struct.error, IndexError) as exc:
        raise ScError(f"貼圖的結構讀不通：{exc}") from exc


def _read_texture(blob: bytes) -> Image.Image:
    """An `.sctx` texture as a premultiplied (`RGBa`) image.

    Its pixels are the file's last bytes, or, where the header gives more of
    them than the file holds, a zstd frame after the header.
    """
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
    pixels = _compressed(blob, size)
    if pixels is None:
        if size + 12 > len(blob):
            raise ScError(f"貼圖只有 {len(blob)} 位元組，說要 {size}")
        pixels = blob[-size:]
    # The decoder reads past a short buffer instead of refusing it.
    blocks = -(-width // side) * -(-height // side) * 16
    if len(pixels) < blocks:
        raise ScError(f"貼圖的像素只有 {len(pixels)} 位元組，{width}x{height} 要 {blocks}")
    bgra = texture2ddecoder.decode_astc(pixels, width, height, side, side)
    return Image.frombytes("RGBa", (width, height), bgra, "raw", "BGRa")


def clip_frames(movie: ScMovie, export: str) -> dict[str, int]:
    """Every named child clip under `export` and how many frames it has, the first found of each name."""
    found: dict[str, int] = {}
    stack, seen = [movie.exports[export]], set()
    while stack:
        item = stack.pop()
        if item in seen or (clip := movie.clips.get(item)) is None:
            continue
        seen.add(item)
        names = clip.names + [None] * (len(clip.children) - len(clip.names))
        for kid, name in zip(clip.children, names, strict=True):
            if name and kid in movie.clips:
                found.setdefault(name, len(movie.clips[kid].frames))
            stack.append(kid)
    return found


def peak_frame(movie: ScMovie, export: str) -> int:
    """Which frame to draw `export` on: 0 for a single-frame clip, else the midpoint of the frames placing the most elements."""
    clip = movie.clips.get(movie.exports[export])
    if clip is None or len(clip.frames) <= 1:
        return 0
    peak = max(clip.frames)
    if peak <= 0:
        return 0
    peaks = [index for index, count in enumerate(clip.frames) if count == peak]
    return peaks[len(peaks) // 2]


def _tint(outer: Tint, colours: bytes, index: int) -> Tint:
    """`outer` applied over the element's own transform: multipliers multiply, what is added is scaled by the outer multipliers and added to."""
    if index == NONE or COLOUR.size * (index + 1) > len(colours):
        return outer
    r, g, b, alpha, add_r, add_g, add_b = COLOUR.unpack_from(colours, COLOUR.size * index)
    mr, mg, mb, ma, ar, ag, ab = outer
    return (
        mr * r / 255,
        mg * g / 255,
        mb * b / 255,
        ma * alpha / 255,
        ar + add_r * mr,
        ag + add_g * mg,
        ab + add_b * mb,
    )


def _polygons(
    movie: ScMovie, item: int, placed: Placement, frame: int, view: ScView | None
) -> Iterator[Polygon]:
    """Each textured polygon `item` draws at `frame`, placed by `placed`: its texture, points as (x, y, u, v), colour transform and blend mode.

    A child clip plays the frame the view gives its name, else its first; one
    the view hides is left out, and without a view so is one of
    `RUNTIME_FRAMES` frames or more.
    """
    (a, b, c, d, tx, ty), tint, blend = placed
    if item in movie.shapes:
        for bitmap in movie.shapes[item]:
            corners = []
            for k in range(bitmap.count):
                x, y, u, v = POINT.unpack_from(movie.points, POINT.size * (bitmap.first + k))
                corners.append((a * x + c * y + tx, b * x + d * y + ty, u / 65535, v / 65535))
            yield bitmap.texture, corners, tint, blend
        return
    clip = movie.clips.get(item)
    if clip is None or not clip.frames:
        return
    frame %= len(clip.frames)
    first = clip.elements + 3 * sum(clip.frames[:frame])
    colours = movie.colours[clip.bank] if clip.bank < len(movie.colours) else b""
    for k in range(clip.frames[frame]):
        child, index, colour = struct.unpack_from("<3H", movie.elements, 2 * (first + 3 * k))
        kid = clip.children[child]
        name = clip.names[child] if child < len(clip.names) else None
        if view is None:
            if kid in movie.clips and len(movie.clips[kid].frames) >= RUNTIME_FRAMES:
                continue
        elif name in view.hidden:
            continue
        inner = IDENTITY
        if index != NONE:
            inner = MATRIX.unpack_from(movie.matrices[clip.bank], MATRIX.size * index)
        ia, ib, ic, id_, itx, ity = inner
        yield from _polygons(
            movie,
            kid,
            (
                (
                    a * ia + c * ib,
                    b * ia + d * ib,
                    a * ic + c * id_,
                    b * ic + d * id_,
                    a * itx + c * ity + tx,
                    b * itx + d * ity + ty,
                ),
                _tint(tint, colours, colour),
                (clip.blends[child] if child < len(clip.blends) else 0) or blend,
            ),
            view.frames.get(name, 0) if view is not None and name else 0,
            view,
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


def _tinted(layer: Image.Image, tint: Tint) -> list[Image.Image]:
    """A premultiplied layer's bands with its colour transform applied: each colour times its multiplier, plus what is added where the layer is opaque, all times alpha."""
    bands = layer.split()
    if tint == PLAIN:
        return list(bands)
    mr, mg, mb, ma, ar, ag, ab = tint
    alpha = bands[3]
    out = []
    for band, multiplier, added in zip(bands[:3], (mr, mg, mb), (ar, ag, ab), strict=True):
        scaled = band.point(lambda v, m=multiplier: min(255, round(v * m * ma)))
        if added:
            scaled = ImageChops.add(
                scaled, alpha.point(lambda v, s=added: min(255, round(v * s * ma / 255)))
            )
        out.append(scaled)
    out.append(alpha.point(lambda v: round(v * ma)))
    return out


def drawn(
    movie: ScMovie, export: str, texture: Callable[[int], Image.Image], view: ScView | None = None
) -> tuple[Image.Image, tuple[int, int]] | None:
    """An export drawn at the file's own scale on a transparent canvas just its size, with where the export's origin falls on that canvas; None when it draws nothing.

    Each polygon is warped triangle by triangle out of its texture, its colour
    transform applied, and laid over what is already drawn, premultiplied, in
    the order the clip places them; an additive child adds onto what is under
    it instead of covering it. `view` is `_polygons`', and without one no
    colour transform or blend mode is drawn.
    """
    polygons = list(
        _polygons(
            movie,
            movie.exports[export],
            (IDENTITY, PLAIN, 0),
            0 if view is None else view.frame,
            view,
        )
    )
    # The card icons were checked against the real cards drawn without colour
    # transforms or blending; drawn through a view, the Party Wizard's and six
    # heroes' ability icons come out different, so only a view draws them.
    if view is None:
        polygons = [(index, corners, PLAIN, 0) for index, corners, _, _ in polygons]
    else:
        polygons = [polygon for polygon in polygons if polygon[2][3] > 0]
    if not polygons:
        return None
    xs = [p[0] for _, corners, _, _ in polygons for p in corners]
    ys = [p[1] for _, corners, _, _ in polygons for p in corners]
    left, top = int(min(xs) // 1), int(min(ys) // 1)
    size = (max(1, int(-(-max(xs) // 1)) - left), max(1, int(-(-max(ys) // 1)) - top))
    canvas = Image.new("RGBa", size)
    for index, corners, tint, blend in polygons:
        # Each polygon is drawn only over its own box, since a ground's canvas
        # is thousands of pixels across and carries dozens of them; a pixel
        # wider each way, since a filled polygon paints the pixel its edge ends on.
        box = (
            max(0, int(min(p[0] for p in corners) // 1) - left - 1),
            max(0, int(min(p[1] for p in corners) // 1) - top - 1),
            min(size[0], int(-(-max(p[0] for p in corners) // 1)) - left + 1),
            min(size[1], int(-(-max(p[1] for p in corners) // 1)) - top + 1),
        )
        part = (box[2] - box[0], box[3] - box[1])
        if part[0] <= 0 or part[1] <= 0:
            continue
        source = texture(index)
        layer, cover = Image.new("RGBa", part), Image.new("L", part)
        for k in range(len(corners) - 2):
            triangle = corners[k : k + 3]
            screen = [(x - left - box[0], y - top - box[1]) for x, y, _, _ in triangle]
            data = _inverse(
                screen, [(u * source.width, v * source.height) for _, _, u, v in triangle]
            )
            if data is None:
                continue
            mask = Image.new("L", part)
            ImageDraw.Draw(mask).polygon(screen, fill=255)
            warped = source.transform(
                part, Image.Transform.AFFINE, data, Image.Resampling.BILINEAR
            )
            layer.paste(warped, (0, 0), ImageChops.subtract(mask, cover))
            cover = ImageChops.lighter(cover, mask)
        bands = _tinted(layer, tint)
        keep = Image.new("L", part, 255) if blend == ADDITIVE else ImageChops.invert(bands[3])
        under = canvas.crop(box)
        canvas.paste(
            Image.merge(
                "RGBa",
                [
                    ImageChops.add(top_band, ImageChops.multiply(below, keep))
                    for top_band, below in zip(bands, under.split(), strict=True)
                ],
            ),
            box[:2],
        )
    return canvas.convert("RGBA"), (-left, -top)


def render(
    movie: ScMovie, export: str, texture: Callable[[int], Image.Image]
) -> Image.Image | None:
    """An export drawn as `drawn` draws it, on its first frame with no child named, without where its origin falls."""
    picture = drawn(movie, export, texture)
    return None if picture is None else picture[0]
