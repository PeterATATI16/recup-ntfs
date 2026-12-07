"""Vérifie que l'exécutable démarre, sert sa page et liste les disques."""

import subprocess
import sys
import urllib.request

process = subprocess.Popen([sys.argv[1], "--sans-navigateur"], stdout=subprocess.PIPE)
try:
    url = process.stdout.readline().decode("ascii", "replace").split()[-1]
    page = urllib.request.urlopen(url, timeout=30).read().decode()
    assert "browseSource" in page
    base, token = url.split("/?token=")
    request = urllib.request.Request(base + "/api/disks", headers={"X-Token": token})
    disks = urllib.request.urlopen(request, timeout=30).read().decode()
    assert '"ntfs": true' in disks, disks
    print("exécutable OK")
finally:
    process.kill()
