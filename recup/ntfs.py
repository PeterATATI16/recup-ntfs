"""Lecture seule d'un volume NTFS et recherche des fichiers supprimés dans la MFT."""

import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

ALIGN = 4096
CHUNK = 1024 * 1024

ATTR_STANDARD_INFORMATION = 0x10
ATTR_FILE_NAME = 0x30
ATTR_DATA = 0x80

FLAG_COMPRESSED = 0x00FF
FLAG_ENCRYPTED = 0x4000

ROOT_RECORD = 5
BITMAP_RECORD = 6


class NTFSError(Exception):
    pass


class Source:
    """Disque ou image, ouvert en lecture seule, avec des lectures alignées
    (obligatoire pour les périphériques bruts)."""

    def __init__(self, path):
        self._f = open(path, "rb", buffering=0)

    def read(self, offset, size):
        start = offset - offset % ALIGN
        end = (offset + size + ALIGN - 1) // ALIGN * ALIGN
        self._f.seek(start)
        parts, remaining = [], end - start
        while remaining:
            part = self._f.read(remaining)
            if not part:
                break
            parts.append(part)
            remaining -= len(part)
        skip = offset - start
        return b"".join(parts)[skip:skip + size]

    def close(self):
        self._f.close()


def _is_ntfs(sector):
    return sector[3:11] == b"NTFS    "


def find_volumes(source):
    """Positions (en octets) des volumes NTFS : volume seul, MBR ou GPT."""
    first = source.read(0, 512)
    if _is_ntfs(first):
        return [0]
    candidates = []
    if first[510:512] == b"\x55\xaa":
        for i in range(4):
            entry = first[446 + 16 * i:462 + 16 * i]
            lba = struct.unpack_from("<I", entry, 8)[0]
            if entry[4] and lba:
                candidates.append(lba * 512)
    for sector_size in (512, 4096):
        header = source.read(sector_size, 92)
        if header[:8] != b"EFI PART":
            continue
        table_lba, count, entry_size = struct.unpack_from("<QII", header, 72)
        if not (128 <= entry_size <= 4096 and count <= 1024):
            continue
        table = source.read(table_lba * sector_size, count * entry_size)
        for pos in range(0, len(table) - entry_size + 1, entry_size):
            if any(table[pos:pos + 16]):
                first_lba = struct.unpack_from("<Q", table, pos + 32)[0]
                candidates.append(first_lba * sector_size)
    return sorted({c for c in candidates if _is_ntfs(source.read(c, 512))})


def decode_runs(data):
    """Liste de plages (cluster_de_départ ou None si creuse, longueur)."""
    runs, pos, lcn = [], 0, 0
    while pos < len(data) and data[pos]:
        len_size, off_size = data[pos] & 0x0F, data[pos] >> 4
        pos += 1
        if not len_size or pos + len_size + off_size > len(data):
            raise NTFSError("liste de plages invalide")
        length = int.from_bytes(data[pos:pos + len_size], "little")
        pos += len_size
        if off_size:
            lcn += int.from_bytes(data[pos:pos + off_size], "little", signed=True)
            pos += off_size
            runs.append((lcn, length))
        else:
            runs.append((None, length))
    return runs


@dataclass
class Attribute:
    type: int
    name: str
    flags: int
    resident: bytes | None = None
    start_vcn: int = 0
    runs: tuple = ()
    size: int = 0
    initialized: int = 0


@dataclass
class Record:
    number: int
    sequence: int
    in_use: bool
    is_dir: bool
    base: int
    attributes: list


def parse_record(raw, number):
    if len(raw) < 48 or raw[:4] != b"FILE":
        return None
    buf = bytearray(raw)
    usa_off, usa_count = struct.unpack_from("<HH", buf, 4)
    usn = buf[usa_off:usa_off + 2]
    for i in range(1, usa_count):
        end = i * 512 - 2
        if end + 2 > len(buf) or buf[end:end + 2] != usn:
            return None  # enregistrement corrompu
        buf[end:end + 2] = buf[usa_off + 2 * i:usa_off + 2 * i + 2]
    sequence = struct.unpack_from("<H", buf, 16)[0]
    pos, flags = struct.unpack_from("<HH", buf, 20)
    base = struct.unpack_from("<Q", buf, 32)[0] & 0xFFFFFFFFFFFF
    attributes = []
    while pos + 24 <= len(buf):
        kind, length = struct.unpack_from("<II", buf, pos)
        if kind == 0xFFFFFFFF or length < 24 or pos + length > len(buf):
            break
        block = bytes(buf[pos:pos + length])
        pos += length
        non_resident, name_len = block[8], block[9]
        name_off, attr_flags = struct.unpack_from("<HH", block, 10)
        name = block[name_off:name_off + 2 * name_len].decode("utf-16-le", "replace")
        attr = Attribute(kind, name, attr_flags)
        if non_resident:
            if len(block) < 64:
                continue
            attr.start_vcn = struct.unpack_from("<Q", block, 16)[0]
            run_off = struct.unpack_from("<H", block, 32)[0]
            attr.size, attr.initialized = struct.unpack_from("<QQ", block, 48)
            try:
                attr.runs = tuple(decode_runs(block[run_off:]))
            except NTFSError:
                continue
        else:
            size, off = struct.unpack_from("<IH", block, 16)
            attr.resident = block[off:off + size]
            attr.size = attr.initialized = len(attr.resident)
        attributes.append(attr)
    return Record(number, sequence, bool(flags & 1), bool(flags & 2), base, attributes)


def _filetime(value):
    if not value:
        return ""
    try:
        moment = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=value // 10)
        return moment.astimezone().strftime("%Y-%m-%d %H:%M")
    except (OverflowError, ValueError):
        return ""


def _file_name(record):
    """(nom, parent, séquence du parent), en préférant le nom long au nom DOS."""
    best = None
    for attr in record.attributes:
        data = attr.resident
        if attr.type != ATTR_FILE_NAME or data is None or len(data) < 66:
            continue
        ref = struct.unpack_from("<Q", data, 0)[0]
        name = data[66:66 + 2 * data[64]].decode("utf-16-le", "replace")
        is_dos_only = data[65] == 2
        if best is None or not is_dos_only:
            best = (name, ref & 0xFFFFFFFFFFFF, ref >> 48)
    return best


@dataclass
class DeletedFile:
    id: int
    name: str
    folder: str
    size: int
    modified: str
    status: str  # "bon", "partiel", "ecrase" ou "non_gere"
    resident: bytes | None
    runs: tuple
    initialized: int


def parse_recycle_info(data):
    """Chemin d'origine inscrit dans un fichier $I de la Corbeille, sans la lettre du lecteur."""
    if len(data) < 26:
        return None
    version = struct.unpack_from("<Q", data, 0)[0]
    if version == 1:  # Windows Vista à 8.1
        raw = data[24:]
    elif version == 2 and len(data) >= 28:  # Windows 10 et 11
        raw = data[28:28 + 2 * struct.unpack_from("<I", data, 24)[0]]
    else:
        return None
    path = raw.decode("utf-16-le", "replace").split("\0")[0]
    parts = [p for p in path.split("\\") if p]
    return "/".join(parts[1:]) if len(parts) > 1 else None


class Volume:
    def __init__(self, source, offset=0):
        self.source = source
        self.offset = offset
        boot = source.read(offset, 512)
        if not _is_ntfs(boot):
            raise NTFSError("ce n'est pas un volume NTFS")
        sector_size = struct.unpack_from("<H", boot, 11)[0]
        per_cluster = boot[13] if boot[13] <= 128 else 1 << (256 - boot[13])
        self.cluster_size = sector_size * per_cluster
        mft_lcn = struct.unpack_from("<Q", boot, 48)[0]
        size = struct.unpack_from("<b", boot, 64)[0]
        self.record_size = size * self.cluster_size if size > 0 else 1 << -size
        if not self.cluster_size or not 512 <= self.record_size <= 65536:
            raise NTFSError("secteur de démarrage NTFS invalide")
        self.total_clusters = struct.unpack_from("<Q", boot, 40)[0] // per_cluster

        mft = parse_record(self._read_cluster(mft_lcn, 0, self.record_size), 0)
        data = mft and self._data_of(mft.attributes)
        if not data or data.resident is not None:
            raise NTFSError("MFT illisible")
        self.mft_runs, self.mft_size = data.runs, data.size
        self._bitmap = None

    def _read_cluster(self, lcn, skip, size):
        return self.source.read(self.offset + lcn * self.cluster_size + skip, size)

    @staticmethod
    def _data_of(attributes):
        """Assemble les morceaux du flux $DATA principal."""
        parts = sorted((a for a in attributes if a.type == ATTR_DATA and not a.name),
                       key=lambda a: a.start_vcn)
        if not parts or parts[0].start_vcn != 0:
            return None
        first = parts[0]
        if first.resident is not None:
            return first
        runs, vcn = [], 0
        for part in parts:
            if part.start_vcn != vcn:
                break
            runs.extend(part.runs)
            vcn += sum(length for _, length in part.runs)
        return Attribute(ATTR_DATA, "", first.flags, runs=tuple(runs),
                         size=first.size, initialized=first.initialized)

    def iter_stream(self, runs, size, initialized=None):
        """Contenu d'un flux non résident, par blocs, limité à `size` octets."""
        initialized = size if initialized is None else initialized
        done = 0
        for lcn, length in runs:
            run_bytes = length * self.cluster_size
            for skip in range(0, run_bytes, CHUNK):
                if done >= size:
                    return
                want = min(CHUNK, run_bytes - skip, size - done)
                valid = 0 if lcn is None else max(0, min(want, initialized - done))
                block = self._read_cluster(lcn, skip, valid) if valid else b""
                if len(block) != valid:
                    raise NTFSError("lecture hors du disque")
                yield block + bytes(want - valid)
                done += want

    def iter_records(self, progress=None):
        total = self.mft_size // self.record_size
        number, pending = 0, b""
        for chunk in self.iter_stream(self.mft_runs, self.mft_size):
            pending += chunk
            usable = len(pending) - len(pending) % self.record_size
            for pos in range(0, usable, self.record_size):
                try:
                    record = parse_record(pending[pos:pos + self.record_size], number)
                except (struct.error, IndexError):
                    record = None
                if record:
                    yield record
                number += 1
            pending = pending[usable:]
            if progress:
                progress(number, total)

    def _cluster_state(self, bitmap, runs):
        """(clusters réalloués ou hors volume, clusters du fichier)."""
        used = total = 0
        for lcn, length in runs:
            if lcn is None:
                continue
            total += length
            if lcn < 0 or lcn + length > min(self.total_clusters, len(bitmap) * 8):
                used += length
                continue
            bits = int.from_bytes(bitmap[lcn // 8:(lcn + length + 7) // 8], "little")
            used += ((bits >> (lcn % 8)) & ((1 << length) - 1)).bit_count()
        return used, total

    def read_bitmap(self, attributes=None):
        """Carte d'occupation des clusters ($Bitmap)."""
        if attributes is None:
            if self._bitmap is not None:
                return self._bitmap
            attributes = []
            for record in self.iter_records():
                if record.number == BITMAP_RECORD:
                    attributes = record.attributes
                    break
        data = self._data_of(attributes)
        if data is None:
            raise NTFSError("$Bitmap illisible")
        self._bitmap = data.resident if data.resident is not None else b"".join(
            self.iter_stream(data.runs, data.size))
        return self._bitmap

    def scan(self, progress=None):
        folders, deleted, extensions, bitmap_attrs = [], [], {}, []
        for record in self.iter_records(progress):
            if record.base:
                extensions.setdefault(record.base, []).extend(record.attributes)
                continue
            if record.number == BITMAP_RECORD:
                bitmap_attrs = record.attributes
            if record.is_dir:
                folders.append(record)
            elif not record.in_use:
                deleted.append(record)

        # Après la lecture complète : le nom d'un dossier peut se trouver
        # dans un enregistrement d'extension.
        directories = {}
        for record in folders:
            record.attributes += extensions.get(record.number, [])
            name = _file_name(record)
            if name:
                directories[record.number] = (*name, record.sequence, record.in_use)

        bitmap = self.read_bitmap(bitmap_attrs)

        def folder_of(parent, sequence):
            parts, seen = [], set()
            while parent != ROOT_RECORD:
                info = directories.get(parent)
                # La séquence est incrémentée à la suppression du dossier.
                if (info is None or parent in seen or
                        info[3] != (sequence if info[4] else (sequence + 1) & 0xFFFF)):
                    parts.append("_orphelins")
                    break
                seen.add(parent)
                parts.append(info[0])
                parent, sequence = info[1], info[2]
            return "/".join(reversed(parts))

        results = []
        for record in deleted:
            attributes = record.attributes + extensions.get(record.number, [])
            name = _file_name(Record(0, 0, False, False, 0, attributes))
            if not name:
                continue
            modified = ""
            for attr in attributes:
                if attr.type == ATTR_STANDARD_INFORMATION and attr.resident and len(attr.resident) >= 16:
                    modified = _filetime(struct.unpack_from("<Q", attr.resident, 8)[0])
            data = self._data_of(attributes)
            resident, runs, size, initialized, status = None, (), 0, 0, "ecrase"
            if data is not None:
                size, initialized = data.size, data.initialized
                if data.flags & (FLAG_COMPRESSED | FLAG_ENCRYPTED):
                    status = "non_gere"
                elif data.resident is not None:
                    resident, status = data.resident, "bon"
                else:
                    runs = data.runs
                    used, total = self._cluster_state(bitmap, runs)
                    covered = sum(length for _, length in runs) * self.cluster_size >= size
                    if total and used == total:
                        status = "ecrase"
                    elif used or not covered:
                        status = "partiel"
                    else:
                        status = "bon"
            results.append(DeletedFile(record.number, name[0], folder_of(name[1], name[2]),
                                       size, modified, status, resident, runs, initialized))
        return self._restore_recycled(results)

    def _restore_recycled(self, results):
        """Corbeille vidée : $Rxxx est le contenu, $Ixxx garde le chemin d'origine."""
        originals, infos = {}, {}
        for entry in results:
            if (entry.folder.lower().startswith("$recycle.bin/") and entry.name.startswith("$I")
                    and entry.status == "bon" and entry.size <= 4096):
                try:
                    original = parse_recycle_info(b"".join(self.read_file(entry)))
                except NTFSError:
                    continue
                if original:
                    key = f"{entry.folder}/$R{entry.name[2:]}".lower()
                    originals[key], infos[key] = original, entry.id

        used = set()
        for entry in results:
            full = f"{entry.folder}/{entry.name}"
            parts = full.split("/")
            # $Recycle.Bin / identifiant utilisateur / $Rxxx [/ sous-dossiers]
            key = "/".join(parts[:3]).lower()
            if key in originals:
                restored = "/".join([originals[key], *parts[3:]])
                entry.folder, _, entry.name = restored.rpartition("/")
                used.add(infos[key])
        return [entry for entry in results if entry.id not in used]

    def read_file(self, entry):
        if entry.status == "non_gere":
            raise NTFSError("fichier compressé ou chiffré : non géré")
        if entry.resident is not None:
            yield entry.resident
            return
        if not entry.runs and entry.status == "ecrase":
            raise NTFSError("contenu perdu : plus aucune trace dans la MFT")
        written = 0
        for block in self.iter_stream(entry.runs, entry.size, entry.initialized):
            written += len(block)
            yield block
        if written < entry.size:
            raise NTFSError("emplacement du contenu incomplet")
