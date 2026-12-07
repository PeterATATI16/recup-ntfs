"""Serveur web local. Accessible uniquement depuis cette machine, avec un jeton."""

import argparse
import errno
import json
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .carve import carve
from .disks import browse, list_disks, locate
from .export import check_destination, recover
from .ntfs import NTFSError, Source, Volume, find_volumes

PAGE = Path(__file__).with_name("index.html")
PAGE_SIZE = 200


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.scanning = False
        self.progress = 0
        self.error = ""
        self.phase = ""
        self.source = ""
        self.files = {}  # id -> (volume, fichier)

    def start_scan(self, path, deep=False):
        with self.lock:
            if self.scanning:
                raise ValueError("une analyse est déjà en cours")
            self.scanning, self.progress, self.error, self.files = True, 0, "", {}
            self.source = path
        threading.Thread(target=self._scan, args=(path, deep), daemon=True).start()

    def _scan(self, path, deep):
        try:
            source = Source(path)
            offsets = find_volumes(source)
            if not offsets:
                raise NTFSError("aucun volume NTFS trouvé")
            files = {}
            for index, offset in enumerate(offsets):
                volume = Volume(source, offset)

                def report(done, total, index=index):
                    self.progress = int(100 * (index + done / max(total, 1)) / len(offsets))

                self.phase, self.progress = "Lecture de l'index (MFT)", 0
                entries = volume.scan(report)
                if deep:
                    self.phase, self.progress = "Recherche par signatures dans l'espace libre", 0
                    entries += carve(volume, entries, report)
                for entry in entries:
                    if len(offsets) > 1:
                        entry.folder = f"volume{index + 1}/{entry.folder}"
                    files[len(files)] = (volume, entry)
            self.files, self.progress = files, 100
        except PermissionError:
            self.error = "accès refusé : relancez avec les droits administrateur (sudo)"
        except Exception as exc:  # affiché dans l'interface
            self.error = str(exc) or type(exc).__name__
        finally:
            self.scanning = False

    def search(self, query, status, page, folder=""):
        query = query.lower()
        prefix = folder.strip("/").lower()
        prefix = prefix + "/" if prefix else ""
        found = [(i, f) for i, (_, f) in self.files.items()
                 if query in f"{f.folder}/{f.name}".lower() and status in ("", f.status)
                 and f"{f.folder}/".lower().startswith(prefix)]
        rows = [{"id": i, "name": f.name, "folder": f.folder, "size": f.size,
                 "modified": f.modified, "status": f.status}
                for i, f in found[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]
        return {"total": len(found), "pageSize": PAGE_SIZE, "files": rows}

    def recover(self, ids, destination):
        if not destination.strip():
            raise ValueError("indiquez un dossier de destination")
        if self.scanning or not self.files:
            raise ValueError("lancez d'abord une analyse")
        folder = check_destination(self.source, destination)
        done, errors = 0, []
        for i in ids:
            volume, entry = self.files[i]
            try:
                recover(volume, entry, folder)
                done += 1
            except (OSError, NTFSError) as exc:
                errors.append(f"{entry.name} : {exc}")
        return {"recovered": done, "errors": errors, "destination": str(folder)}


def make_handler(state, token):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body, kind="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def _local(self):
            """Bloque les attaques par « DNS rebinding »."""
            port = self.server.server_address[1]
            return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def _authorized(self, given):
            return self._local() and secrets.compare_digest((given or "").encode(), token.encode())

        def do_GET(self):
            url = urlparse(self.path)
            args = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path == "/":
                if not self._authorized(args.get("token")):
                    return self._send(403, {"error": "jeton invalide"})
                return self._send(200, PAGE.read_bytes(), "text/html")
            if not self._authorized(self.headers.get("X-Token")):
                return self._send(403, {"error": "jeton invalide"})
            if url.path == "/api/status":
                return self._send(200, {"scanning": state.scanning, "progress": state.progress,
                                        "error": state.error, "phase": state.phase, "count": len(state.files)})
            if url.path == "/api/files":
                page = args.get("page", "0")
                return self._send(200, state.search(args.get("q", ""), args.get("status", ""),
                                                    int(page) if page.isdigit() else 0,
                                                    args.get("folder", "")))
            try:
                if url.path == "/api/disks":
                    return self._send(200, list_disks())
                if url.path == "/api/browse":
                    return self._send(200, browse(args.get("path", "")))
                if url.path == "/api/locate":
                    return self._send(200, locate(args.get("path", "")))
            except Exception as exc:
                return self._send(400, {"error": str(exc)})
            self._send(404, {"error": "introuvable"})

        def do_POST(self):
            if not self._authorized(self.headers.get("X-Token")):
                return self._send(403, {"error": "jeton invalide"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if self.path == "/api/scan":
                    state.start_scan(body["source"].strip(), bool(body.get("deep")))
                    return self._send(200, {})
                if self.path == "/api/recover":
                    return self._send(200, state.recover(body["ids"], body["destination"]))
                self._send(404, {"error": "introuvable"})
            except Exception as exc:
                self._send(400, {"error": str(exc)})

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Récupération de fichiers NTFS supprimés")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--sans-navigateur", action="store_true",
                        help="ne pas ouvrir le navigateur automatiquement")
    args = parser.parse_args()
    token = secrets.token_urlsafe(24)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(State(), token))
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        parser.exit(1, f"Le port {args.port} est déjà utilisé (l'outil tourne peut-être déjà). "
                       f"Essayez : python3 -m recup.web --port {args.port + 1}\n")
    url = f"http://127.0.0.1:{args.port}/?token={token}"
    print(f"Ouvrez : {url}", flush=True)
    if not args.sans_navigateur:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
