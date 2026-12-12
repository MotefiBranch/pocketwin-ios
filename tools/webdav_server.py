#!/usr/bin/env python3
"""Minimal WebDAV server so a Windows guest (QEMU SLIRP 10.0.2.2) can mount a host folder as Z:.

Why this exists: PocketWinShell runs `net use Z: http://10.0.2.2:8080/`, which drives Windows'
WebClient redirector. WebClient insists on a real WebDAV conversation - OPTIONS advertising DAV
support, PROPFIND for directory listing, and LOCK/UNLOCK before it will write. A plain static
file server makes the mount read-only (that is exactly why the phone-side server's 405 on LOCK
was fatal), and games that save would fail silently.

Usage:
  python tools/webdav_server.py --root H:\\pw-build\\shared --port 8080
  curl -sS -X PROPFIND -H "Depth: 1" http://127.0.0.1:8080/ | head
"""
import argparse
import datetime
import os
import pathlib
import re
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape

LOCK_PREFIX = "opaquelocktoken:"


def http_date(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime(
        "%a, %d %b %Y %H:%M:%S GMT"
    )


class DavHandler(BaseHTTPRequestHandler):
    server_version = "PocketWinDAV/1.0"
    protocol_version = "HTTP/1.1"

    # ---- helpers -----------------------------------------------------------
    @property
    def root(self):
        return self.server.root

    def fs_path(self):
        """Map the request path onto disk, refusing anything outside root."""
        rel = unquote(urlsplit(self.path).path).lstrip("/")
        target = (self.root / rel).resolve()
        if self.root not in target.parents and target != self.root:
            return None
        return target

    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _entry_xml(self, path, href):
        st = path.stat()
        is_dir = path.is_dir()
        rtype = "<D:collection/>" if is_dir else ""
        length = 0 if is_dir else st.st_size
        return (
            "<D:response><D:href>{href}</D:href><D:propstat><D:prop>"
            "<D:resourcetype>{rtype}</D:resourcetype>"
            "<D:getcontentlength>{length}</D:getcontentlength>"
            "<D:getlastmodified>{modified}</D:getlastmodified>"
            "<D:getetag>&quot;{etag}&quot;</D:getetag>"
            "<D:supportedlock><D:lockentry><D:lockscope><D:exclusive/></D:lockscope>"
            "<D:locktype><D:write/></D:locktype></D:lockentry></D:supportedlock>"
            "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
        ).format(
            href=escape(href),
            rtype=rtype,
            length=length,
            modified=http_date(st.st_mtime),
            etag=f"{int(st.st_mtime)}-{length}",
        )

    # ---- verbs ------------------------------------------------------------
    def do_OPTIONS(self):
        self._send(
            200,
            extra={
                "DAV": "1, 2",
                "MS-Author-Via": "DAV",
                "Allow": "OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, MKCOL, LOCK, UNLOCK",
            },
        )

    def do_PROPFIND(self):
        target = self.fs_path()
        if target is None or not target.exists():
            self._send(404, b"not found")
            return
        depth = self.headers.get("Depth", "1")
        base = urlsplit(self.path).path
        if not base.endswith("/"):
            base += "/"
        parts = [self._entry_xml(target, base)]
        if depth != "0" and target.is_dir():
            for child in sorted(target.iterdir()):
                href = base + child.name + ("/" if child.is_dir() else "")
                parts.append(self._entry_xml(child, href))
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<D:multistatus xmlns:D="DAV:">' + "".join(parts) + "</D:multistatus>"
        ).encode("utf-8")
        self._send(207, body, "application/xml; charset=utf-8")

    def do_GET(self):
        target = self.fs_path()
        if target is None or not target.is_file():
            self._send(404, b"not found")
            return
        data = target.read_bytes()
        self._send(
            200, data, "application/octet-stream",
            {"Last-Modified": http_date(target.stat().st_mtime),
             "Accept-Ranges": "none"},
        )

    def do_HEAD(self):
        self.do_GET()

    def do_PUT(self):
        target = self.fs_path()
        if target is None:
            self._send(403, b"forbidden")
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        self._send(201 if length else 204)

    def do_MKCOL(self):
        target = self.fs_path()
        if target is None:
            self._send(403, b"forbidden")
            return
        target.mkdir(parents=True, exist_ok=True)
        self._send(201)

    def do_DELETE(self):
        target = self.fs_path()
        if target is None or not target.exists():
            self._send(404, b"not found")
            return
        if target.is_dir():
            for child in sorted(target.rglob("*"), reverse=True):
                child.rmdir() if child.is_dir() else child.unlink()
            target.rmdir()
        else:
            target.unlink()
        self._send(204)

    def do_LOCK(self):
        """Windows will not write to a WebDAV share without a granted write lock."""
        token = f"{LOCK_PREFIX}{uuid.uuid4()}"
        self.server.locks[self.path] = token
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<D:prop xmlns:D="DAV:"><D:lockdiscovery><D:activelock>'
            "<D:locktype><D:write/></D:locktype>"
            "<D:lockscope><D:exclusive/></D:lockscope>"
            "<D:depth>infinity</D:depth>"
            f"<D:locktoken><D:href>{token}</D:href></D:locktoken>"
            "<D:lockroot><D:href>{href}</D:href></D:lockroot>"
            "</D:activelock></D:lockdiscovery></D:prop>"
        ).format(href=escape(self.path)).encode("utf-8")
        self._send(
            200, body, "application/xml; charset=utf-8",
            {"Lock-Token": f"<{token}>"},
        )

    def do_UNLOCK(self):
        token = self.headers.get("Lock-Token", "").strip("<>")
        self.server.locks.pop(self.path, None)
        if token:
            self._send(204)
        else:
            self._send(409, b"missing Lock-Token")

    def log_message(self, fmt, *args):
        print("[dav] " + fmt % args, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=r"H:\pw-build\shared")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--bind", default="0.0.0.0")
    args = ap.parse_args()

    root = pathlib.Path(args.root).resolve()
    root.mkdir(parents=True, exist_ok=True)

    httpd = ThreadingHTTPServer((args.bind, args.port), DavHandler)
    httpd.root = root
    httpd.locks = {}
    print(f"[dav] serving {root} at http://{args.bind}:{args.port}/ (DAV 1,2 + LOCK)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("[dav] stopped", flush=True)


if __name__ == "__main__":
    main()
