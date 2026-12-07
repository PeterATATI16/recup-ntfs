import struct
import tempfile
import unittest
from pathlib import Path

from recup.export import recover, safe_name
from recup.ntfs import Source, Volume, find_volumes
from tests.make_image import NOTE, PHOTO, build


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
