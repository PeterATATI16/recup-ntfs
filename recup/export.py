"""Écriture des fichiers récupérés vers un autre support."""

import os
import re
import subprocess
from pathlib import Path

RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM\d|LPT\d)(\..*)?$", re.IGNORECASE)


def safe_name(name):
    """Les noms viennent du disque analysé : on ne leur fait pas confiance."""
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name).rstrip(" .")
    if not name:
        return "_"
    if RESERVED.match(name):
        name = "_" + name
    while len(name.encode("utf-8", "replace")) > 200:
        stem, ext = os.path.splitext(name)
        name = stem[:-1] + ext if stem else name[:-1]
    return name.encode("utf-8", "replace").decode()


def _physical_disk(device):
    """/dev/rdisk4s1 -> disk4 ; /dev/sdb1 -> sdb ; /dev/nvme0n1p2 -> nvme0n1."""
    name = os.path.basename(device)
    for pattern in (r"r?(disk\d+)", r"(nvme\d+n\d+)", r"(mmcblk\d+)", r"((?:sd|vd|hd)[a-z]+)"):
        match = re.match(pattern, name)
        if match:
            return match.group(1)
    return name


def check_destination(source, destination):
    """Refuse d'écrire sur le disque analysé : cela détruirait des données."""
    source = str(source)
    destination = Path(destination).expanduser().resolve()
    if os.name == "nt":
        match = re.match(r"\\\\\.\\([A-Za-z]):", source)
        if match and destination.drive.upper() == match.group(1).upper() + ":":
            raise ValueError("la destination est sur le disque analysé")
    elif source.startswith("/dev/"):
        existing = destination
        while not existing.exists():
            existing = existing.parent
        output = subprocess.run(["df", "-P", str(existing)], capture_output=True,
                                text=True, check=True).stdout
        device = output.splitlines()[-1].split()[0]
        if _physical_disk(device) == _physical_disk(source):
            raise ValueError("la destination est sur le disque analysé")
    return destination


def recover(volume, entry, destination):
    """Écrit un fichier sous `destination` sans jamais en écraser un autre."""
    folder = Path(destination).joinpath(*[safe_name(p) for p in entry.folder.split("/") if p])
    folder.mkdir(parents=True, exist_ok=True)
    stem, ext = os.path.splitext(safe_name(entry.name))
    target, n = folder / (stem + ext), 1
    while True:
        try:
            handle = open(target, "xb")
            break
        except FileExistsError:
            n += 1
            target = folder / f"{stem} ({n}){ext}"
    try:
        with handle:
            for block in volume.read_file(entry):
                handle.write(block)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target
