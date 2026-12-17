"""Run with python tests/privacy.py [--channel chrome|msedge]."""

import argparse
from pathlib import Path
import struct
import zlib

from playwright.sync_api import sync_playwright


APP = Path(__file__).resolve().parents[1] / "index.html"
PNG = b"\x89PNG\r\n\x1a\n"
WIDTH, HEIGHT = 337, 165
# Exclusive right and bottom edges, in original image pixels.
CASES = {
    "whole": [(0, 0, WIDTH, HEIGHT)],
    "adjacent": [(0, 0, 144, 125), (144, 0, 293, 105)],
    "overlap": [(91, 62, WIDTH, HEIGHT), (71, 41, 208, 120), (24, 72, 79, 155)],
    "narrow": [(41, 40, 43, 42), (73, 61, 159, 77), (160, 61, 331, 81)],
}
SIZES = (4, 7, 14, 23, 48)


def chunk(kind, data):
    crc = zlib.crc32(kind + data)
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def fixture(regions, variant):
    """Only the masked pixels and a test metadata field differ between variants."""
    rgb = (b"\xac\x16\xf4", b"\x07\x88\x42")[variant]
    background = b"\x19\x27\x65" * 110 + b"\xaa\xd9\xbe" * (WIDTH - 110)
    rows = []
    for y in range(HEIGHT):
        row = bytearray(background)
        for x0, y0, x1, y1 in regions:
            if y0 <= y < y1:
                row[3 * x0 : 3 * x1] = rgb * (x1 - x0)
        rows.append(b"\0" + row)
    header = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    return b"".join([
        PNG,
        chunk(b"IHDR", header),
        chunk(b"tEXt", b"Comment\0private-" + str(variant).encode()),
        chunk(b"IDAT", zlib.compress(b"".join(rows))),
        chunk(b"IEND", b""),
    ])


def check_png(data):
    assert data.startswith(PNG)
    assert struct.unpack_from(">II", data, 16) == (WIDTH, HEIGHT)
    pos = len(PNG)
    kinds = []
    while pos < len(data):
        length, kind = struct.unpack_from(">I4s", data, pos)
        kinds.append(kind)
        pos += 12 + length
    assert pos == len(data)
    assert kinds[0] == b"IHDR" and kinds[-1] == b"IEND"
    assert len(kinds) >= 3 and set(kinds[1:-1]) == {b"IDAT"}, kinds


def select_regions(page, regions, variant):
    page.locator("#file").set_input_files({
        "name": "fixture.png",
        "mimeType": "image/png",
        "buffer": fixture(regions, variant),
    })
    page.locator("#pic").wait_for()
    assert page.is_disabled("#save")
    page.fill("#padding", "0")
    rect = page.locator("#pic").bounding_box()
    assert (rect["width"], rect["height"]) == (WIDTH, HEIGHT)
    for x0, y0, x1, y1 in regions:
        # Fractional coordinates exercise outward rounding at the canvas edges.
        page.mouse.move(rect["x"] + x0 + 0.25, rect["y"] + y0 + 0.25)
        page.mouse.down()
        page.mouse.move(rect["x"] + x1 - 0.25, rect["y"] + y1 - 0.25)
        page.mouse.up()
    assert page.is_enabled("#save")


def export(page):
    # Pace repeated downloads below Chromium's burst limit.
    page.wait_for_timeout(125)
    with page.expect_download() as event:
        page.click("#save")
    download = event.value
    data = download.path().read_bytes()
    download.delete()
    check_png(data)
    return data


def compare_pairs(page):
    for name, regions in CASES.items():
        first = {}
        for variant in (0, 1):
            select_regions(page, regions, variant)
            for style in ("tiles", "tone", "solid"):
                page.click("#" + style)
                for size in (SIZES if style != "solid" else (None,)):
                    if size is not None:
                        page.fill("#block", str(size))
                    data = export(page)
                    if variant == 0:
                        first[style, size] = data
                    else:
                        assert first[style, size] == data, (name, style, size)
            page.click("#closeBtn")
        print(f"{name}: 10 mosaic pairs and 1 solid pair matched byte for byte")


def check_export_guard(page):
    """Change one covered pixel during encoding. The save handler must abort."""
    select_regions(page, CASES["whole"], 0)
    page.click("#tiles")
    downloads = []
    page.on("download", downloads.append)
    page.evaluate("""async () => {
        const canvas = document.getElementById('pic');
        const original = canvas.toBlob.bind(canvas);
        canvas.toBlob = (...args) => {
            const ctx = canvas.getContext('2d');
            ctx.fillStyle = '#ff00ff';
            ctx.fillRect(0, 0, 1, 1);
            original(...args);
        };
        await document.getElementById('save').onclick();
    }""")
    assert page.is_visible("#message.error") and not downloads
    print("One-pixel corruption blocked")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", choices=["chrome", "msedge"])
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel)
        page = browser.new_page(offline=True, viewport={"width": 1366, "height": 830})
        page.set_default_timeout(10000)
        errors = []
        page.on("pageerror", errors.append)
        page.on("dialog", lambda dialog: dialog.accept())
        page.on("request", lambda r: errors.append(r.url) if r.url.startswith(("http:", "https:")) else None)
        page.goto(APP.as_uri())
        compare_pairs(page)
        check_export_guard(page)
        assert not errors, errors
        browser.close()
    print("PASS: 40 mosaic pairs, 4 solid pairs, PNG chunks and export guard")


if __name__ == "__main__":
    main()
