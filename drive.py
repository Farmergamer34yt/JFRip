"""Finds DVD drives and talks to them. Works while drives are plugged in or removed."""
import ast
import asyncio
import ctypes
import fcntl
import glob
import hashlib
import os
import re
import stat
from pathlib import Path

PATTERNS = os.environ.get("DRIVES", "/host/dev/sr*").split(",")
DRIVE_STATUS, EJECT, CLOSE, LOCK, READ_STRUCT = 0x5326, 0x5309, 0x5319, 0x5329, 0x5390
EMPTY, OPEN, BUSY, READY = "empty", "open", "busy", "ready"


class Drive:
    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.physical = stat.S_ISBLK(os.stat(path).st_mode)
        self.model = self._model()

    def _model(self):
        parts = []
        for part in ("vendor", "model"):
            try:
                parts.append((Path("/sys/block") / self.name / "device" / part).read_text().strip())
            except OSError:
                pass
        return " ".join(parts) or ("DVD drive" if self.physical else "Disc image")

    def _ioctl(self, request, arg=0):
        fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            return fcntl.ioctl(fd, request, arg)
        finally:
            os.close(fd)

    def status(self):
        if not self.physical:
            return READY if os.path.getsize(self.path) else EMPTY
        return {1: EMPTY, 2: OPEN, 3: BUSY, 4: READY}.get(self._ioctl(DRIVE_STATUS), BUSY)

    def eject(self):
        if self.physical:
            try:
                self._ioctl(LOCK, 0)
            except OSError:
                pass
            self._ioctl(EJECT)

    def locked(self):
        """True if the disc has CSS copy protection, False if not, None if the drive will not say."""
        if not self.physical:
            return None
        request = bytearray(2060)
        request[0] = 1
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
            try:
                fcntl.ioctl(fd, READ_STRUCT, request)
            finally:
                os.close(fd)
            return request[2] != 0
        except OSError:
            return None

    def identity(self):
        """Volume label and a fingerprint of the disc."""
        with open(self.path, "rb") as f:
            f.seek(16 * 2048)
            block = f.read(2048)
        if block[1:6] != b"CD001":
            return "", hashlib.sha1(block).hexdigest()
        return block[40:72].decode("ascii", "replace").strip(), hashlib.sha1(block).hexdigest()


def find():
    out = []
    for path in sorted({p for pattern in PATTERNS for p in glob.glob(pattern.strip())}):
        try:
            out.append(Drive(path))
        except OSError:
            continue
    return out


def can_unlock():
    try:
        ctypes.CDLL("libdvdcss.so.2")
        return True
    except OSError:
        return False


async def titles(path, scale=1.0):
    """Reads the table of titles. `scale` lets tests use short discs."""
    process = await asyncio.create_subprocess_exec("lsdvd", "-x", "-Oy", path, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(process.communicate(), 180)
    except asyncio.TimeoutError:
        process.kill()
        raise RuntimeError("The drive stopped answering while the disc was being read. Clean the disc and try again.")
    text = out.decode("utf-8", "replace")
    if "lsdvd = {" not in text:
        raise RuntimeError("This is not a video DVD, or it cannot be read.")
    data = ast.literal_eval(re.sub(r"[\x00-\x08\x0b-\x1f]", "", text[text.index("lsdvd = {") + 8:].strip()))
    result = []
    for t in data.get("track", []):
        cells = t.get("cell", [])
        key = (t.get("vts"), tuple((c.get("first_sector"), c.get("last_sector")) for c in cells)) if cells and "first_sector" in cells[0] else (t["ix"],)
        size = sum(max(0, c.get("last_sector", 0) - c.get("first_sector", 0) + 1) for c in cells) * 2048
        result.append({"ix": t["ix"], "seconds": float(t["length"]), "minutes": round(float(t["length"]) / 60 * scale, 1), "chapters": len(t.get("chapter", [])),
                       "audio": sorted({a.get("language") or "Unknown" for a in t.get("audio", [])}), "size": size, "key": key})
    return data.get("title", ""), result
