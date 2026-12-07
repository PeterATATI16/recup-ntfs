"""Fabrique une petite image NTFS synthétique contenant des fichiers supprimés.

Elle ne contient que ce que notre moteur lit : Windows ne saurait pas la monter.

    python3 tests/make_image.py demo.img
"""

import struct
import sys

CLUSTER = 4096
RECORD = 1024
CLUSTERS = 64
MFT_LCN, MFT_CLUSTERS = 2, 8
BITMAP_LCN = 12

PHOTO = b"\xff\xd8\xff" + bytes(range(256)) * 35   # 3 clusters, fragmenté
NOTE = "Liste de courses : café, pain.\n".encode()


def runlist(runs):
    out, previous = b"", 0
    for lcn, length in runs:
        out += b"\x31" + bytes([length]) + (lcn - previous).to_bytes(3, "little", signed=True)
        previous = lcn
    return out + b"\x00"


def attribute(kind, body, non_resident=False, flags=0):
    length = (16 + len(body) + 7) // 8 * 8
    header = struct.pack("<IIBBHHH", kind, length, non_resident, 0, 0, flags, 0)
    return (header + body).ljust(length, b"\0")


def resident(kind, content):
    return attribute(kind, struct.pack("<IHH", len(content), 24, 0) + content)


def non_resident(kind, runs, size, start_vcn=0):
    clusters = sum(length for _, length in runs)
    body = struct.pack("<QQHHIQQQ", start_vcn, start_vcn + clusters - 1, 64, 0, 0,
                       clusters * CLUSTER, size, size)
    return attribute(kind, body + runlist(runs), non_resident=True)


def file_name(name, parent, parent_seq):
    content = struct.pack("<Q", parent | parent_seq << 48) + bytes(56)
    content += bytes([len(name), 1]) + name.encode("utf-16-le")
    return resident(0x30, content)


def record(attributes, in_use=False, is_dir=False, sequence=2, base=0):
    buf = bytearray(RECORD)
    body = b"".join(attributes) + b"\xff\xff\xff\xff"
    struct.pack_into("<4sHH", buf, 0, b"FILE", 48, 3)
    struct.pack_into("<HHHH", buf, 16, sequence, 1, 56, in_use | is_dir << 1)
    struct.pack_into("<Q", buf, 32, base)
    buf[56:56 + len(body)] = body
    usn = b"\x07\x00"
    buf[48:50] = usn
    for i in (1, 2):
        end = i * 512 - 2
        buf[48 + 2 * i:50 + 2 * i] = buf[end:end + 2]
        buf[end:end + 2] = usn
    return bytes(buf)


def build():
    image = bytearray(CLUSTERS * CLUSTER)

    def put(lcn, data):
        image[lcn * CLUSTER:lcn * CLUSTER + len(data)] = data

    image[3:11] = b"NTFS    "
    struct.pack_into("<HB", image, 11, 512, 8)
    struct.pack_into("<QQ", image, 40, CLUSTERS * 8, MFT_LCN)
    struct.pack_into("<b", image, 64, -10)
    image[510:512] = b"\x55\xaa"

    allocated = [0, 1, *range(MFT_LCN, MFT_LCN + MFT_CLUSTERS), BITMAP_LCN, 40]
    bitmap = bytearray(CLUSTERS // 8)
    for lcn in allocated:
        bitmap[lcn // 8] |= 1 << (lcn % 8)
    put(BITMAP_LCN, bitmap)
    put(20, PHOTO[:2 * CLUSTER])
    put(30, PHOTO[2 * CLUSTER:])
    put(40, b"nouveau contenu")

    records = {
        0: record([non_resident(0x80, [(MFT_LCN, MFT_CLUSTERS)], MFT_CLUSTERS * CLUSTER)], True),
        5: record([file_name(".", 5, 5)], True, True, sequence=5),
        6: record([non_resident(0x80, [(BITMAP_LCN, 1)], len(bitmap))], True),
        # Dossier supprimé : sa séquence (3) dépasse d'un celle citée par ses enfants (2).
        16: record([file_name("Vacances", 5, 5)], is_dir=True, sequence=3),
        17: record([file_name("plage.jpg", 16, 2),
                    non_resident(0x80, [(20, 2), (30, 1)], len(PHOTO))]),
        18: record([file_name("courses.txt", 5, 5), resident(0x80, NOTE)]),
        19: record([file_name("ancien.doc", 5, 5), non_resident(0x80, [(40, 1)], 100)]),
        20: record([file_name("actif.txt", 5, 5), resident(0x80, b"toujours la")], True),
        # Fichier dont le contenu est décrit dans un enregistrement d'extension.
        21: record([file_name("grand.bin", 5, 5)]),
        22: record([non_resident(0x80, [(50, 2)], 5000)], base=21),
    }
    put(50, b"G" * 5000)
    for number, data in records.items():
        start = MFT_LCN * CLUSTER + number * RECORD
        image[start:start + RECORD] = data
    return bytes(image)


if __name__ == "__main__":
    with open(sys.argv[1], "xb") as out:
        out.write(build())
