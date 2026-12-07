"""Analyse par signatures : retrouve des fichiers dans l'espace libre, sans la MFT.

Limite : un fichier n'est reconstitué que s'il est d'un seul tenant. Seuls les
fichiers dont la structure est complète sont retenus.
"""

import re
import struct
import zlib

from .ntfs import CHUNK, DeletedFile, NTFSError

MB = 1024 * 1024
FOLDER = "_signatures"


class Window:
    """Octets à partir d'un cluster libre, lus à la demande."""

    def __init__(self, volume, lcn, clusters, head):
        self.volume = volume
        self.start = lcn * volume.cluster_size
        self.limit = clusters * volume.cluster_size
        self.data = bytearray(head[:self.limit])

    def ensure(self, size):
        """Charge au moins `size` octets ; faux si l'espace libre s'arrête avant."""
        target = min(size, self.limit)
        while len(self.data) < target:
            want = min(max(CHUNK, target - len(self.data)), self.limit - len(self.data))
            block = self.volume.source.read(
                self.volume.offset + self.start + len(self.data), want)
            if not block:
                break
            self.data += block
        return len(self.data) >= size

    def find(self, pattern, start, maximum):
        """Position de `pattern` (octets ou expression compilée), ou -1."""
        end = min(self.limit, maximum)
        while True:
            self.ensure(min(start + CHUNK, end))
            stop = min(len(self.data), end)
            if isinstance(pattern, bytes):
                found = self.data.find(pattern, start, stop)
            else:
                match = pattern.search(self.data, start, stop)
                found = match.start() if match else -1
            if found >= 0 or stop >= end:
                return found
            before = len(self.data)
            start = max(start, stop - 16)
            if not self.ensure(min(before + CHUNK, end)) and len(self.data) == before:
                return -1


# Une fin de données compressées JPEG : FF suivi d'un vrai marqueur.
JPEG_MARKER = re.compile(rb"\xff(?=[^\x00\xd0-\xd7\xff])")


def jpeg(window):
    pos, scanned = 2, False
    while window.ensure(pos + 2) and pos < 50 * MB:
        if window.data[pos] != 0xFF:
            return None
        marker = window.data[pos + 1]
        if marker == 0xFF:
            pos += 1
        elif marker == 0xD9:
            return (pos + 2, "jpg") if scanned else None
        elif marker == 0x01 or 0xD0 <= marker <= 0xD7:
            pos += 2
        else:
            if marker < 0xC0 or not window.ensure(pos + 4):
                return None
            length = struct.unpack_from(">H", window.data, pos + 2)[0]
            if length < 2:
                return None
            pos += 2 + length
            if marker == 0xDA:
                scanned = True
                pos = window.find(JPEG_MARKER, pos, 50 * MB)
                if pos < 0:
                    return None
    return None


def png(window):
    pos = 8
    while window.ensure(pos + 12):
        length, kind = struct.unpack_from(">I4s", window.data, pos)
        end = pos + 12 + length
        if end > 50 * MB or not window.ensure(end):
            return None
        if zlib.crc32(window.data[pos + 4:end - 4]) != struct.unpack_from(">I", window.data, end - 4)[0]:
            return None
        if pos == 8 and kind != b"IHDR":
            return None
        if kind == b"IEND":
            return end, "png"
        pos = end
    return None


def pdf(window):
    end = window.find(b"%%EOF", 5, 100 * MB)
    if end < 0:
        return None
    # Un PDF modifié contient plusieurs « %%EOF » : on garde le dernier proche.
    while True:
        later = window.find(b"%%EOF", end + 5, end + MB)
        if later < 0 or window.data.find(b"%PDF-", end, later) >= 0:
            break
        end = later
    end += 5
    window.ensure(end + 2)
    while end < len(window.data) and window.data[end] in (10, 13):
        end += 1
    return end, "pdf"


def zip_family(window):
    """ZIP et documents Office (docx, xlsx, pptx)."""
    pos = 4
    while True:
        pos = window.find(b"PK\x05\x06", pos, 200 * MB)
        if pos < 0 or not window.ensure(pos + 22):
            return None
        size, offset, comment = struct.unpack_from("<IIH", window.data, pos + 12)
        # La fin n'est la bonne que si le répertoire central tombe juste avant elle.
        stop = pos
        # ZIP64 : un enregistrement de 56 octets et un repère de 20 précèdent la fin.
        if pos >= 76 and window.data[pos - 76:pos - 72] == b"PK\x06\x06":
            size, offset = struct.unpack_from("<QQ", window.data, pos - 36)
            stop = pos - 76
        if size and offset + size == stop and window.data[offset:offset + 4] == b"PK\x01\x02":
            break
        pos += 4
    end = pos + 22 + comment
    if not window.ensure(end):
        return None
    directory = bytes(window.data[offset:offset + size])
    for marker, extension in ((b"xl/", "xlsx"), (b"word/", "docx"), (b"ppt/", "pptx")):
        if marker in directory:
            return end, extension
    return end, "zip"


SIGNATURES = (
    (b"\xff\xd8\xff", jpeg),
    (b"\x89PNG\r\n\x1a\n", png),
    (b"%PDF-", pdf),
    (b"PK\x03\x04", zip_family),
)
PREFIXES = {magic[:2] for magic, _ in SIGNATURES}


def free_extents(bitmap, total):
    """Plages (premier cluster, longueur) marquées libres dans $Bitmap."""
    start = None
    for match in re.finditer(rb"\x00+|\xff+|.", bitmap, re.DOTALL):
        value, first = match.group()[0], match.start() * 8
        if value == 0:
            if start is None:
                start = first
            continue
        for bit in range(8 if value != 0xFF else 1):
            if value != 0xFF and not value >> bit & 1:
                if start is None:
                    start = first + bit
            elif start is not None:
                if start < total:
                    yield start, min(first + bit, total) - start
                start = None
    if start is not None and start < total:
        yield start, min(len(bitmap) * 8, total) - start


def carve(volume, known=(), progress=None, first_id=0):
    """Fichiers trouvés par leur contenu. `known` : résultats de la MFT à ne pas répéter."""
    bitmap = volume.read_bitmap()
    size = volume.cluster_size
    listed = {(f.runs[0][0], f.size) for f in known if f.runs and f.status == "bon"}
    extents = list(free_extents(bitmap, volume.total_clusters))
    total, done, found = sum(n for _, n in extents), 0, []
    step = max(1, CHUNK // size)
    for start, length in extents:
        lcn, end = start, start + length
        while lcn < end:
            count = min(step, end - lcn)
            chunk = volume.source.read(volume.offset + lcn * size, count * size)
            index = 0
            while index < count:
                at = index * size
                advance = 1
                if chunk[at:at + 2] in PREFIXES:
                    for magic, check in SIGNATURES:
                        if not chunk.startswith(magic, at):
                            continue
                        window = Window(volume, lcn + index, end - lcn - index, chunk[at:])
                        try:
                            result = check(window)
                        except (OSError, NTFSError, struct.error):
                            result = None
                        if result:
                            bytes_, extension = result
                            advance = (bytes_ + size - 1) // size
                            if (lcn + index, bytes_) not in listed:
                                number = len(found) + 1
                                found.append(DeletedFile(
                                    first_id + number, f"fichier_{number:06d}.{extension}",
                                    f"{FOLDER}/{extension}", bytes_, "", "bon", None,
                                    ((lcn + index, advance),), bytes_))
                        break
                index += advance
            step_done = min(index, end - lcn)
            lcn += step_done
            done += step_done
            if progress:
                progress(done, total)
    return found
