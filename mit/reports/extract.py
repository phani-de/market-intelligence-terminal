"""Read the text of one PDF or image. Run as its own process (see `run`).

Files come from outside, so they are parsed in a separate process with a time limit, started in
Python's isolated mode. Only text comes back: nothing in a file is opened, followed or executed.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

MAX_PAGES = 80
MAX_PAGE_CHARS = 20_000


class Unreadable(RuntimeError):
    pass


def run(kind: str, path, timeout: int = 90, first: int = 0) -> list[str | None]:
    """Text per page (one entry for an image). With `first`, only that many pages are read and the others are None."""
    try:
        out = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), kind, str(Path(path).resolve()), str(int(first))],
                             capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise Unreadable("took too long to read") from None
    if out.returncode:
        last = out.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["unknown error"]
        raise Unreadable(last[0][:200])
    return json.loads(out.stdout.decode("utf-8"))


def pdf_pages(path: str, first: int = 0) -> list[str | None]:
    from pypdf import PdfReader
    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("the PDF is password protected")
    return [(p.extract_text() or "")[:MAX_PAGE_CHARS] if not first or i < first else None
            for i, p in enumerate(reader.pages[:MAX_PAGES])]


MISSING = "[number not read]"
BEFORE = re.compile(r"^(?:at|to|of|vs|from|worth|rs|by|over|above|tops|crosses|est|for)\W*$", re.I)
AFTER = re.compile(r"^(?:cr|crore|mt|mn|bn|lk|lakh|units?|tn)\b", re.I)


def joined(words: list[tuple[str, float, float]], height: float, following: str = "") -> str:
    """One line of text from (word, left, width). Windows skips numbers written with commas (1,09,094) without saying so,
    so a hole where a number belongs is marked instead of being closed up. `following` is the first word of the next line."""
    out = []
    for i, (word, left, width) in enumerate(words):
        out.append(word)
        if i + 1 == len(words):
            hole = BEFORE.match(word) and AFTER.match(following)      # "... AT" / "CR ...": the number was at the line break
        else:
            hole = words[i + 1][1] - left - width > 2.2 * height and (BEFORE.match(word) or AFTER.match(words[i + 1][0]))
        if hole:
            out.append(MISSING)
    return re.sub(r"\?(?=\d)", "₹", " ".join(out))                      # the rupee sign is often read as a question mark


def image_text(path: str, first: int = 0) -> list[str]:
    """Windows' built-in text recognition. Works offline."""
    import asyncio
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapDecoder, BitmapPixelFormat
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    async def go():
        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream.get_output_stream_at(0))
        writer.write_bytes(Path(path).read_bytes())
        await writer.store_async()
        decoder = await BitmapDecoder.create_async(stream)
        if max(decoder.pixel_width, decoder.pixel_height) > OcrEngine.max_image_dimension:
            raise ValueError("the image is too large to read")
        bitmap = await decoder.get_software_bitmap_converted_async(BitmapPixelFormat.BGRA8, BitmapAlphaMode.PREMULTIPLIED)
        engine = OcrEngine.try_create_from_language(Language("en-US")) or OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise ValueError("Windows has no English text recognition installed")
        result = await engine.recognize_async(bitmap)
        lines = [[(w.text, w.bounding_rect.x, w.bounding_rect.width, w.bounding_rect.height) for w in line.words] for line in result.lines]
        lines = [line for line in lines if line]
        after = [line[0][0] for line in lines[1:]] + [""]
        return "\n".join(joined([w[:3] for w in line], max(w[3] for w in line), n) for line, n in zip(lines, after))
    return [asyncio.run(go())[:MAX_PAGE_CHARS]]


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    pages = {"pdf": pdf_pages, "image": image_text}[sys.argv[1]](sys.argv[2], int(sys.argv[3]))
    sys.stdout.buffer.write(json.dumps(pages).encode("utf-8", "replace"))
