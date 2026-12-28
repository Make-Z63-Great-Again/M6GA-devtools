"""Read QEMU Z63LIVE1, video capture, or FDBG v2 USB menu frames, locally."""
import asyncio
import hashlib
import io
import struct
import sys
import time


def decode_screenshot(body, width, height):
    """Decode Y0 Y1 U V groups plus a full A8 plane to opaque RGB on black."""
    from PIL import Image
    if (width != 1024 or height != 682 or width % 2 or height % 2 or
            len(body) != width * height * 3):
        raise ValueError("screenshot body geometry differs")
    row_bytes = width * 2
    pairs_per_row = width // 2
    y_plane = bytearray(width * height)
    cb_half = bytearray(pairs_per_row * height)
    cr_half = bytearray(pairs_per_row * height)
    view = memoryview(body)
    for y in range(height):
        row = view[y * row_bytes:(y + 1) * row_bytes]
        base = y * width
        half_base = y * pairs_per_row
        y_plane[base:base + width:2] = row[0::4]
        y_plane[base + 1:base + width:2] = row[1::4]
        cb_half[half_base:half_base + pairs_per_row] = row[2::4]
        cr_half[half_base:half_base + pairs_per_row] = row[3::4]
    cb = Image.frombytes("L", (pairs_per_row, height), bytes(cb_half))
    cr = Image.frombytes("L", (pairs_per_row, height), bytes(cr_half))
    ycbcr = Image.merge("YCbCr", (
        Image.frombytes("L", (width, height), bytes(y_plane)),
        cb.resize((width, height), Image.Resampling.NEAREST),
        cr.resize((width, height), Image.Resampling.NEAREST),
    ))
    rgb = ycbcr.convert("RGB")
    alpha = Image.frombytes("L", (width, height), body[width * height * 2:])
    rgba = rgb.convert("RGBA")
    rgba.putalpha(alpha)
    out = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    out.alpha_composite(rgba)
    return out.convert("RGB")


def read_scanout(path):
    # QEMU publishes an odd sequence while writing. Bypass buffered read-ahead
    # so the second read of the sequence actually observes the producer.
    with path.open("rb", buffering=0) as stream:
        for _ in range(50):
            stream.seek(0)
            header = stream.read(49)
            if len(header) != 49 or header[:8] != b"Z63LIVE1":
                raise ValueError("not a Z63LIVE1 scanout")
            offset, capacity, seq, w, h, frames = struct.unpack_from("<IIQIIQ", header, 8)
            size = w * h * 4
            if offset != 4096 or not 0 < capacity <= 2048 * 2048 * 4:
                raise ValueError("invalid scanout geometry")
            if seq and not seq % 2 and not header[48] and w and h:
                if size > capacity or max(w, h) > 4096:
                    raise ValueError("invalid scanout dimensions")
                stream.seek(offset)
                data = stream.read(size)
                stream.seek(16)
                if stream.read(8) == header[16:24]:
                    if len(data) != size:
                        raise ValueError("truncated scanout frame")
                    return (w, h), data, {"sequence": seq, "frames": frames}
            time.sleep(0.02)
    raise TimeoutError("no complete LCD frame available")


def recognize(image, lines):
    # Distinguish the yellow list highlight from the narrow orange tab icon.
    width, height = image.size
    sample = image.resize((64, height))
    yellow = [y for y in range(height) if sum(
        r > 185 and 145 < g <= r and b < 105
        for r, g, b in (sample.getpixel((x, y)) for x in range(8, 62))) >= 32]
    band = None
    if height * .04 <= len(yellow) <= height * .18 and yellow[-1] - yellow[0] < height * .19:
        band = [yellow[0], yellow[-1]]
    title, selected, text = [], [], []
    for y, x, line in sorted(lines):
        if x < width * .1 or not line:
            continue
        text.append(line)
        if y < height * .115:
            title.append(line)
        elif band and band[0] <= y <= band[1]:
            selected.append(line)
    return {"title": "".join(title), "selected": "".join(selected),
            "highlight_y": band, "lines": text}


async def _ocr(engine, image):
    if sys.platform == "darwin":
        from Foundation import NSData, NSDictionary
        from Vision import VNImageRequestHandler

        # Leave the tab icons and the top-right help glyph out of the text region.
        left = image.width // 10
        region = image.crop((left, 0, image.width - left, image.height))
        buffer = io.BytesIO()
        region.save(buffer, format="PNG")
        data = NSData.dataWithBytes_length_(buffer.getvalue(), buffer.tell())
        handler = VNImageRequestHandler.alloc().initWithData_options_(data, NSDictionary.dictionary())
        ok, error = handler.performRequests_error_([engine], None)
        if not ok:
            raise RuntimeError(f"Vision OCR failed: {error}")
        lines = []
        for item in engine.results():
            candidates = item.topCandidates_(1)
            if not candidates:
                continue
            rect = item.boundingBox()
            y = (1 - rect.origin.y - rect.size.height / 2) * region.height
            x = left + rect.origin.x * region.width
            lines.append((y, x, "".join(candidates[0].string().split())))
        return lines

    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import DataWriter

    # The icon rail interferes with Chinese line segmentation. Keep the PNG intact.
    left = image.width // 10
    image = image.crop((left, 0, image.width, image.height))
    data = DataWriter()
    data.write_bytes(image.convert("RGBA").tobytes("raw", "BGRA"))
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        data.detach_buffer(), BitmapPixelFormat.BGRA8, *image.size, BitmapAlphaMode.IGNORE)
    try:
        result = await engine.recognize_async(bitmap)
        lines = []
        for line in result.lines:
            rect = line.words[0].bounding_rect
            lines.append((rect.y + rect.height / 2, left + rect.x, "".join(line.text.split())))
        return lines
    finally:
        bitmap.close()


def _create_ocr_engine():
    try:
        import PIL  # noqa: F401
        if sys.platform == "darwin":
            from Vision import VNRecognizeTextRequest
            engine = VNRecognizeTextRequest.new()
            engine.setRecognitionLanguages_(["zh-Hans", "en-US"])
            engine.setUsesLanguageCorrection_(False)
            return engine
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
        engine = OcrEngine.try_create_from_language(Language("zh-Hans-CN"))
        if not engine:
            raise RuntimeError("Windows Simplified Chinese OCR language pack required")
        return engine
    except ImportError as exc:
        backend = "pyobjc-framework-Vision" if sys.platform == "darwin" else "Windows OCR bindings"
        raise RuntimeError(f"menu screenshots require Pillow and {backend}") from exc


def _save_screen(directory, step_number, image, meta, info):
    path = directory / f"step-{step_number:02d}.png"
    with path.open("xb") as output:
        image.save(output, format="PNG")
    return {**meta, **info, "png": path.name, "size": image.size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


class MenuScreen:
    def __init__(self, args):
        self.engine = _create_ocr_engine()
        self.scanout, self.device, self.directory = args.scanout, args.capture_device, args.shots
        # Check the image source and OCR before allowing the first key.
        image, _ = self.frame()
        asyncio.run(_ocr(self.engine, image))
        self.directory.mkdir(parents=True, exist_ok=False)

    def frame(self):
        from PIL import Image
        if self.scanout is not None:
            size, data, meta = read_scanout(self.scanout)
            return Image.frombytes("RGB", size, data, "raw", "BGRX"), meta
        import cv2
        camera = cv2.VideoCapture(self.device)
        try:
            ok, pixels = camera.read()
            if not ok:
                raise RuntimeError("no frame from selected capture device")
            return Image.fromarray(cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB)), {"device": self.device}
        finally:
            camera.release()

    def capture(self, result, checks, previous=None):
        path = self.directory / f"step-{result['step']:02d}.png"
        deadline = time.monotonic() + 3
        while True:
            image, meta = self.frame()
            info = recognize(image, asyncio.run(_ocr(self.engine, image)))
            failed = [key for key, value in checks.items() if info[key] != value]
            if previous is not None and meta.get("sequence") == previous:
                failed.append("unchanged scanout")
            if not failed or time.monotonic() >= deadline:
                break
            time.sleep(.1)
        with path.open("xb") as output:
            image.save(output, format="PNG")
        result["screen"] = {**meta, **info, "png": path.name, "size": image.size,
                            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        if failed:
            raise ValueError("screen mismatch: " + ", ".join(failed))


class UsbMenuScreen:
    """Capture 1024x682 menu frames from Port over FDBG v2 op 38 (one per call)."""

    def __init__(self, args, bridge, *, timeout=30.0):
        self.bridge = bridge
        self.timeout = timeout
        self.directory = args.shots
        self.engine = _create_ocr_engine()
        # Preflight doubles as the initial page/row check, OCR self-check, and the
        # action baseline pixel digest; a non-action step 1 reuses it directly.
        image, meta = self.frame()
        self._pending = (image, meta, asyncio.run(_ocr(self.engine, image)))
        self.initial_meta = dict(meta)
        self.last_pixel_sha256 = meta["pixel_sha256"]
        self.directory.mkdir(parents=True, exist_ok=False)

    def frame(self):
        shot = self.bridge.screenshot(timeout=self.timeout)
        image = decode_screenshot(shot["data"], shot["width"], shot["height"])
        return image, {
            "source": "usb-screen",
            "token": shot["token"],
            "page_id": shot["page_id"],
            "selected_row": shot["selected_row"],
            "pixel_sha256": hashlib.sha256(image.tobytes()).hexdigest(),
        }

    def discard_pending(self):
        self._pending = None

    def capture(self, result, checks, previous=None, expected=None):
        if self._pending is not None:
            image, meta, lines = self._pending
            self._pending = None
        else:
            image, meta = self.frame()
            lines = asyncio.run(_ocr(self.engine, image))
        self.last_pixel_sha256 = meta["pixel_sha256"]
        info = recognize(image, lines)
        failed = [key for key, value in checks.items() if info[key] != value]
        if previous is not None and meta["pixel_sha256"] == previous:
            failed.append("unchanged pixels")
        if expected is not None:
            if meta["page_id"] != expected["page_id"]:
                failed.append("captured page_id differs")
            if meta["selected_row"] != expected["selected_row"]:
                failed.append("captured selected_row differs")
        result["screen"] = _save_screen(self.directory, result["step"], image, meta, info)
        if failed:
            raise ValueError("screen mismatch: " + ", ".join(failed))
