"""Essai sur un vrai volume NTFS, créé dans un disque virtuel jetable.

Windows uniquement, en administrateur. Prévu pour la machine de GitHub Actions.
"""

import string
import subprocess
import tempfile
import time
from pathlib import Path

from recup.disks import list_disks, locate
from recup.export import recover
from recup.ntfs import Source, Volume

FILES = {
    "petit.txt": b"contenu resident",
    "Photos/grand.bin": bytes(range(256)) * 4000,
    "Photos/été à la plage.dat": b"accents" * 3000,
}


def diskpart(*commands):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as script:
        script.write("\n".join(commands))
    subprocess.run(["diskpart", "/s", script.name], check=True)


def main():
    work = Path(tempfile.mkdtemp())
    vhd = work / "essai.vhd"
    letter = next(c for c in reversed(string.ascii_uppercase) if not Path(f"{c}:\\").exists())
    # Sans cela, la suppression peut déclencher un TRIM qui efface le contenu.
    subprocess.run(["fsutil", "behavior", "set", "disabledeletenotify", "1"], check=True)
    diskpart(f'create vdisk file="{vhd}" maximum=200 type=fixed',
             "attach vdisk", "create partition primary",
             "format fs=ntfs quick label=ESSAI", f"assign letter={letter}")
    try:
        root = Path(f"{letter}:\\")
        for name, content in FILES.items():
            path = root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)

        def flush():
            subprocess.run(["powershell", "-Command", f"Write-VolumeCache {letter}"], check=True)
            time.sleep(3)

        flush()
        found = locate(str(root / "Photos"))
        assert found == {"source": f"\\\\.\\{letter}:", "folder": "Photos"}, found
        assert any(d["source"] == found["source"] and d["ntfs"] for d in list_disks())

        for name in FILES:
            (root / name).unlink()
        flush()

        source = Source(found["source"])
        volume = Volume(source)
        deleted = {f"{f.folder}/{f.name}".lstrip("/"): f for f in volume.scan()}
        for name, content in FILES.items():
            entry = deleted[name]
            assert entry.status == "bon", (name, entry.status)
            assert recover(volume, entry, work / "sortie").read_bytes() == content, name
            print("récupéré à l'identique :", name.encode("ascii", "replace").decode())
        source.close()
    finally:
        diskpart(f'select vdisk file="{vhd}"', "detach vdisk")


if __name__ == "__main__":
    main()
