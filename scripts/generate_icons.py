#!/usr/bin/env python3
"""Generate the 64x64 SVG icon from assets/logo.png and copy both into the component's Resources folder."""
import argparse
import base64
import json
from pathlib import Path
import struct
import sys
import zlib

ROOT = Path(__file__).resolve().parents[1]
# PNG-in-SVG: one 64x64 <image> whose data URI is the byte-identical logo.png.
SVG_HEADER = (
    '<?xml version="1.0" encoding="UTF-8" standalone="no" ?>\n'
    '<svg xmlns="http://www.w3.org/2000/svg" height="64" viewport-fill-opacity="0" '
    'width="64" xmlns:xlink="http://www.w3.org/1999/xlink">\n\n'
    '  <image height="64" width="64" x="0" xlink:href="data:image/png;base64,')
SVG_FOOTER = '" y="0"/>\n\n</svg>\n'


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_BIT_DEPTHS = {
    0: {1, 2, 4, 8, 16},
    2: {8, 16},
    3: {1, 2, 4, 8},
    4: {8, 16},
    6: {8, 16},
}
PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
PNG_INTERLACE_PASSES = (
    (0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
    (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2),
)


def png_scanline_sizes(width, height, bit_depth, color_type, interlace):
    """Yield packed pixel bytes for each PNG scanline, including interlaced passes."""
    channels = PNG_CHANNELS[color_type]

    def row_bytes(pixels):
        return (pixels * channels * bit_depth + 7) // 8

    if interlace == 0:
        size = row_bytes(width)
        for _ in range(height):
            yield size
        return
    for x0, y0, dx, dy in PNG_INTERLACE_PASSES:
        pass_width = (width - x0 + dx - 1) // dx if width > x0 else 0
        pass_height = (height - y0 + dy - 1) // dy if height > y0 else 0
        if pass_width and pass_height:
            size = row_bytes(pass_width)
            for _ in range(pass_height):
                yield size


def png_decoded_size(width, height, bit_depth, color_type, interlace):
    """Return the expected inflated scanline payload size for a PNG IHDR."""
    return sum(size + 1 for size in png_scanline_sizes(
        width, height, bit_depth, color_type, interlace))


def validate_png(png):
    """Require a structurally valid PNG; dimensions and color type may vary."""
    if not png.startswith(PNG_SIGNATURE):
        raise ValueError("logo.png is not a PNG")
    position = len(PNG_SIGNATURE)
    kinds = []
    ihdr = None
    saw_idat = False
    idat_closed = False
    idat = bytearray()
    while position < len(png):
        if position + 12 > len(png):
            raise ValueError("logo.png is truncated")
        length = struct.unpack(">I", png[position:position + 4])[0]
        kind = png[position + 4:position + 8]
        payload = png[position + 8:position + 8 + length]
        if len(payload) != length or position + 12 + length > len(png):
            raise ValueError("logo.png is truncated")
        checksum = struct.unpack(">I", png[position + 8 + length:position + 12 + length])[0]
        if checksum != zlib.crc32(kind + payload) & 0xffffffff:
            raise ValueError("logo.png has a corrupt " + kind.decode("latin-1") + " chunk")
        if not kinds:
            if kind != b"IHDR" or length != 13:
                raise ValueError("logo.png must start with a 13-byte IHDR")
            width, height, bit_depth, color_type, compression, filter_method, interlace = struct.unpack(
                ">IIBBBBB", payload)
            if (width, height, bit_depth, color_type, compression, filter_method, interlace) != (512, 512, 8, 6, 0, 0, 0):
                raise ValueError("logo.png must be a non-interlaced 512x512 8-bit RGBA PNG")
            ihdr = (width, height, bit_depth, color_type, interlace)
        elif kind == b"IHDR":
            raise ValueError("logo.png has a duplicate IHDR")
        if kind == b"IDAT":
            if idat_closed:
                raise ValueError("logo.png has non-consecutive IDAT chunks")
            saw_idat = True
            idat.extend(payload)
        elif saw_idat:
            idat_closed = True
        if kind == b"IEND":
            if length != 0:
                raise ValueError("logo.png has a non-empty IEND chunk")
        kinds.append(kind)
        position += length + 12
    if (not kinds or ihdr is None or b"IDAT" not in kinds or kinds[-1] != b"IEND"
            or kinds.count(b"IEND") != 1):
        raise ValueError("logo.png must contain IHDR, IDAT and end with one IEND")
    try:
        decoder = zlib.decompressobj()
        decoded = decoder.decompress(bytes(idat))
        decoded += decoder.flush()
        if not decoder.eof or decoder.unused_data:
            raise ValueError("incomplete or trailing IDAT data")
    except zlib.error as error:
        raise ValueError("logo.png has corrupt IDAT data") from error
    width, height, bit_depth, color_type, interlace = ihdr
    expected = png_decoded_size(width, height, bit_depth, color_type, interlace)
    if len(decoded) != expected:
        raise ValueError("logo.png image data does not match IHDR")
    offset = 0
    for row_size in png_scanline_sizes(width, height, bit_depth, color_type, interlace):
        if decoded[offset] > 4:
            raise ValueError("logo.png has an invalid scanline filter")
        offset += row_size + 1


def render_svg(png):
    """Build the canonical 64x64 SVG whose single data URI is the byte-identical PNG."""
    return (SVG_HEADER + base64.b64encode(png).decode("ascii") + SVG_FOOTER).encode("utf-8")


def generate(root, check=False):
    """Derive assets/logo.svg and copy logo.png/logo.svg into the component's Resources folder."""
    root = Path(root)
    config = json.loads((root / "template.json").read_text())
    source = root / "assets"
    directory = root / "component" / config["repository"] / "Resources"
    png = (source / "logo.png").read_bytes()
    validate_png(png)
    svg = render_svg(png)
    for path, content in ((source / "logo.svg", svg), (directory / "logo.png", png), (directory / "logo.svg", svg)):
        if path.is_symlink():
            raise ValueError("icon destination must not be a symlink: " + str(path))
        if check:
            if not path.is_file() or path.read_bytes() != content:
                raise ValueError("generated icon is missing or stale: " + str(path))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    return directory


def logo_from_source(root, source=None):
    """Scale full-size artwork (default assets/logo-source.png) into the 512x512 8-bit RGBA assets/logo.png."""
    import io
    try:
        from PIL import Image
    except ImportError:
        raise ValueError("--from-source needs Pillow: python3 -m pip install pillow")
    root = Path(root)
    source = Path(source) if source else root / "assets" / "logo-source.png"
    if not source.is_file():
        raise ValueError("missing source image: " + str(source))
    with Image.open(source) as image:
        image.load()
        image = image.convert("RGBA")
    if image.size != (512, 512):
        scale = 512 / max(image.size)
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        image = image.resize(size, Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
        canvas.paste(image, ((512 - image.width) // 2, (512 - image.height) // 2))
        image = canvas
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    logo = root / "assets" / "logo.png"
    if logo.is_symlink():
        raise ValueError("icon destination must not be a symlink: " + str(logo))
    logo.parent.mkdir(parents=True, exist_ok=True)
    logo.write_bytes(buffer.getvalue())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--check", action="store_true",
                        help="verify the generated SVG/Resources match assets/logo.png without writing")
    parser.add_argument("--from-source", nargs="?", const="", metavar="IMAGE",
                        help="first scale IMAGE (default: assets/logo-source.png) into the 512x512 RGBA "
                             "assets/logo.png; needs Pillow")
    args = parser.parse_args()
    if args.from_source is not None:
        if getattr(args, "check", False):
            print("--from-source cannot be combined with --check", file=sys.stderr)
            return 1
        try:
            logo_from_source(args.root, args.from_source)
        except (ValueError, OSError) as error:
            print(error, file=sys.stderr)
            return 1
    try:
        generate(args.root, args.check)
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
