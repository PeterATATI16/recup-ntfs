"""Liste des disques, navigation dans les dossiers et choix du volume à analyser."""

import os
import plistlib
import subprocess
import sys
from pathlib import Path

IMAGE_SUFFIXES = {".img", ".dd", ".raw", ".bin"}
DRIVES = "lecteurs"  # sous Windows, niveau au-dessus des racines C:\, E:\...


def _windows_volume(root):
    """(nom, système de fichiers) d'un lecteur Windows tel que 'E:\\'."""
    import ctypes
    label = ctypes.create_unicode_buffer(261)
    filesystem = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        root, label, 261, None, None, None, filesystem, 261)
    return (label.value, filesystem.value) if ok else ("", "")


def _windows_disks():
    import ctypes
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    disks = []
    for index in range(26):
        if mask & (1 << index):
            letter = chr(ord("A") + index)
            label, filesystem = _windows_volume(letter + ":\\")
            disks.append({"source": f"\\\\.\\{letter}:", "ntfs": filesystem == "NTFS",
                          "label": f"{letter}: {label} ({filesystem or 'inconnu'})"})
    return disks


def _diskutil(*args):
    output = subprocess.run(["diskutil", *args], capture_output=True, check=True).stdout
    return plistlib.loads(output)


def _mac_disks():
    disks = []
    for disk in _diskutil("list", "-plist", "external", "physical")["AllDisksAndPartitions"]:
        for part in disk.get("Partitions") or [disk]:
            content = part.get("Content", "")
            if content == "EFI":
                continue
            device = part["DeviceIdentifier"]
            name = part.get("VolumeName") or content or "sans nom"
            disks.append({"source": f"/dev/r{device}",
                          "ntfs": content in ("Windows_NTFS", "Microsoft Basic Data"),
                          "label": f"{device} : {name} ({part.get('Size', 0) / 1e9:.1f} Go)"})
    return disks


def list_disks():
    if os.name == "nt":
        return _windows_disks()
    if sys.platform == "darwin":
        return _mac_disks()
    return []


def browse(path):
    """Contenu d'un dossier : sous-dossiers et images disque."""
    if os.name == "nt" and path == DRIVES:
        letters = [d["source"][-2:] for d in _windows_disks()]
        return {"path": "Lecteurs", "parent": "", "images": [],
                "folders": [{"name": n, "path": n + "\\"} for n in letters]}
    folder = Path(path).expanduser().resolve() if path else Path.home()
    folders, images = [], []
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.startswith((".", "$")):
                continue
            try:
                if entry.is_dir():
                    folders.append(entry.name)
                elif Path(entry.name).suffix.lower() in IMAGE_SUFFIXES:
                    images.append(entry.name)
            except OSError:
                continue
    return {"path": str(folder),
            "parent": str(folder.parent) if folder.parent != folder
            else DRIVES if os.name == "nt" else "",
            "folders": [{"name": n, "path": str(folder / n)} for n in sorted(folders, key=str.lower)],
            "images": [{"name": n, "path": str(folder / n)} for n in sorted(images, key=str.lower)]}


def locate(path):
    """Pour un dossier choisi : le volume à analyser et le chemin à filtrer dedans."""
    folder = Path(path).resolve()
    if os.name == "nt":
        drive = folder.drive
        if len(drive) != 2 or _windows_volume(drive + "\\")[1] != "NTFS":
            raise ValueError("ce dossier n'est pas sur un disque NTFS")
        source, root = f"\\\\.\\{drive}", Path(drive + "\\")
    elif sys.platform == "darwin":
        root = folder
        while not os.path.ismount(root):
            root = root.parent
        info = _diskutil("info", "-plist", str(root))
        if info.get("FilesystemType") != "ntfs":
            raise ValueError("ce dossier n'est pas sur un disque NTFS")
        source = f"/dev/r{info['DeviceIdentifier']}"
    else:
        raise ValueError("choisissez un disque ou une image sur ce système")
    inside = folder.relative_to(root).as_posix()
    return {"source": source, "folder": "" if inside == "." else inside}
