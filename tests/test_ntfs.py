import io
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

from recup.carve import carve, free_extents
from recup.export import recover, safe_name
from recup.ntfs import Source, Volume, find_volumes
from tests.make_image import (CLUSTER, MFT_LCN, NOTE, PHOTO, RECORD, build,
                              file_name, record, resident)


class NTFSTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def open(self, data):
        path = self.dir / "disk.img"
        path.write_bytes(data)
        source = Source(path)
        self.addCleanup(source.close)
        return source

    def scan(self):
        volume = Volume(self.open(build()))
        return volume, {f.name: f for f in volume.scan()}

    def test_finds_only_deleted_files(self):
        _, files = self.scan()
        self.assertEqual(set(files), {"plage.jpg", "courses.txt", "ancien.doc", "grand.bin"})

    def test_status_and_folder(self):
        _, files = self.scan()
        self.assertEqual(files["plage.jpg"].folder, "Vacances")
        self.assertEqual(files["plage.jpg"].status, "bon")
        self.assertEqual(files["ancien.doc"].status, "ecrase")

    def test_recovers_identical_content(self):
        volume, files = self.scan()
        expected = {"plage.jpg": PHOTO, "courses.txt": NOTE, "grand.bin": b"G" * 5000}
        for name, content in expected.items():
            self.assertEqual(recover(volume, files[name], self.dir).read_bytes(), content, name)

    def test_never_overwrites(self):
        volume, files = self.scan()
        first = recover(volume, files["courses.txt"], self.dir)
        second = recover(volume, files["courses.txt"], self.dir)
        self.assertNotEqual(first, second)

    def test_folder_named_in_extension_record(self):
        image = bytearray(build())
        extra = {
            23: record([], True, True),
            24: record([file_name("Documents", 5, 5)], True, base=23),
            25: record([file_name("budget.xlsx", 23, 2), resident(0x80, b"x")]),
        }
        for number, data in extra.items():
            start = MFT_LCN * CLUSTER + number * RECORD
            image[start:start + RECORD] = data
        files = {f.name: f for f in Volume(self.open(bytes(image))).scan()}
        self.assertEqual(files["budget.xlsx"].folder, "Documents")

    def test_emptied_recycle_bin_restores_original_names(self):
        def info(path):
            text = (path + "\0").encode("utf-16-le")
            return struct.pack("<QQQI", 2, 1, 0, len(text) // 2) + text

        image = bytearray(build())
        extra = {
            23: record([file_name("$Recycle.Bin", 5, 5)], True, True),
            24: record([file_name("S-1-5-21", 23, 2)], True, True),
            25: record([file_name("$IAB12.xlsx", 24, 2),
                        resident(0x80, info("C:\\Users\\Moi\\Documents\\budget.xlsx"))]),
            26: record([file_name("$RAB12.xlsx", 24, 2), resident(0x80, b"chiffres")]),
            27: record([file_name("$ICD34", 24, 2),
                        resident(0x80, info("C:\\Users\\Moi\\Projets"))]),
            28: record([file_name("$RCD34", 24, 2)], is_dir=True, sequence=3),
            29: record([file_name("plan.txt", 28, 2), resident(0x80, b"plan")]),
        }
        for number, data in extra.items():
            start = MFT_LCN * CLUSTER + number * RECORD
            image[start:start + RECORD] = data
        files = {f.name: f for f in Volume(self.open(bytes(image))).scan()}
        self.assertEqual(files["budget.xlsx"].folder, "Users/Moi/Documents")
        self.assertEqual(files["plan.txt"].folder, "Users/Moi/Projets")
        self.assertFalse([name for name in files if name.startswith("$")])

    def test_carves_whole_files_from_free_space(self):
        def office(folder):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as archive:
                archive.writestr("[Content_Types].xml", "<x/>")
                archive.writestr(f"{folder}/document.xml", "abc" * 3000)
            return out.getvalue()

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", bytes(13)) + chunk(b"IDAT", b"p" * 5000) + chunk(b"IEND", b"")
        # La vignette dans APP1 contient sa propre fin d'image : elle ne doit pas couper.
        thumbnail = b"\xff\xd8\xff\xd9"
        jpeg = (b"\xff\xd8\xff\xe1" + struct.pack(">H", 2 + len(thumbnail)) + thumbnail
                + b"\xff\xda\x00\x02" + b"i\xff\x00j\xff\xd0" * 900 + b"\xff\xd9")
        pdf = b"%PDF-1.7\ncontenu\n%%EOF\najout\n%%EOF\n"
        expected = {"xlsx": (14, office("xl")), "png": (24, png), "jpg": (32, jpeg),
                    "pdf": (44, pdf), "docx": (55, office("word"))}
        image = bytearray(build())
        for lcn, content in expected.values():
            image[lcn * CLUSTER:lcn * CLUSTER + len(content)] = content
        # Cheval sur un cluster occupé (40) : à ne pas reconstituer.
        broken = office("ppt")
        image[39 * CLUSTER:39 * CLUSTER + len(broken)] = broken

        volume = Volume(self.open(bytes(image)))
        found = {f.name.rsplit(".", 1)[1]: f for f in carve(volume, volume.scan())}
        self.assertEqual(set(found), set(expected))
        for extension, (_, content) in expected.items():
            path = recover(volume, found[extension], self.dir)
            self.assertEqual(path.read_bytes(), content, extension)

    def test_free_extents(self):
        self.assertEqual(list(free_extents(bytes([0b00000011, 0, 0xFF, 0b01111111]), 32)),
                         [(2, 14), (31, 1)])

    def test_mbr_partition(self):
        mbr = bytearray(1024 * 1024)
        mbr[446 + 4] = 0x07
        struct.pack_into("<I", mbr, 446 + 8, 2048)
        mbr[510:512] = b"\x55\xaa"
        source = self.open(bytes(mbr) + build())
        self.assertEqual(find_volumes(source), [1024 * 1024])
        self.assertEqual(len(Volume(source, 1024 * 1024).scan()), 4)

    def test_hostile_names(self):
        for name in ("..", "../x", "a/b", "C:\\x", "CON"):
            cleaned = safe_name(name)
            self.assertNotIn("/", cleaned)
            self.assertNotIn("\\", cleaned)
            self.assertNotIn(cleaned, ("", ".", "..", "CON"))


if __name__ == "__main__":
    unittest.main()
