"""Cherche un nom dans toute la MFT, fichiers actifs compris. Lecture seule.

    py -m recup.diagnostic C budget        (invite de commandes en administrateur)
"""

import sys

from .ntfs import (ATTR_DATA, ROOT_RECORD, Source, Volume, _file_name, find_volumes,
                   parse_recycle_info)


def diagnose(volume, term):
    """Retourne (lignes trouvées, enregistrements attendus, enregistrements couverts)."""
    term = term.lower()
    names, matches = {}, []
    for record in volume.iter_records():
        name = _file_name(record)
        if not name:
            continue
        if record.is_dir:
            names[record.number] = name
        original = ""
        if name[0].startswith("$I"):
            for attr in record.attributes:
                if attr.type == ATTR_DATA and attr.resident:
                    original = parse_recycle_info(attr.resident) or ""
        if term in name[0].lower() or term in original.lower():
            matches.append((record.number, record.in_use, name, original))

    def folder(parent):
        parts, seen = [], set()
        while parent != ROOT_RECORD and parent in names and parent not in seen:
            seen.add(parent)
            parts.append(names[parent][0])
            parent = names[parent][1]
        if parent != ROOT_RECORD:
            parts.append("?")
        return "/".join(reversed(parts))

    lines = []
    for number, in_use, (name, parent, _), original in matches:
        line = f"{number:>9}  {'actif   ' if in_use else 'SUPPRIME'}  {folder(parent)}/{name}"
        lines.append(line + (f"  (origine : {original})" if original else ""))
    expected = volume.mft_size // volume.record_size
    covered = sum(n for _, n in volume.mft_runs) * volume.cluster_size // volume.record_size
    return lines, expected, min(covered, expected)


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    path, term = sys.argv[1], sys.argv[2]
    if len(path.rstrip(":")) == 1:
        path = f"\\\\.\\{path.rstrip(':')}:"
    source = Source(path)
    for offset in find_volumes(source):
        lines, expected, covered = diagnose(Volume(source, offset), term)
        print(f"MFT : {covered} enregistrements couverts sur {expected}")
        print(f"{len(lines)} nom(s) contenant « {term} »")
        for line in lines[:200]:
            print(line.encode(sys.stdout.encoding, "replace").decode(sys.stdout.encoding))


if __name__ == "__main__":
    main()
