"""Bounded-memory, resumable exports of a consistent album snapshot."""

import logging
import os
import shutil
import sqlite3
import tempfile
from contextlib import ExitStack, closing
from datetime import UTC, datetime
from threading import Lock, Thread, Timer
from zipfile import ZipFile, ZipInfo

from flask import Response, abort, request
from werkzeug.wsgi import FileWrapper

from storage import album_version, database

CHUNK = 512 * 1024
CACHE_SECONDS = 900
# The ZIP date field only supports years from 1980 to 2107.
ZIP_START = datetime(1980, 1, 1, tzinfo=UTC).timestamp()
ZIP_END = datetime(2107, 12, 31, 23, 59, 58, tzinfo=UTC).timestamp()


class ZipOutput:
    """A non-seekable sink for zipfile's streaming mode."""

    def __init__(self):
        self.chunks = []

    def write(self, data):
        if data:
            self.chunks.append(data)
        return len(data)

    def flush(self):
        pass

    def drain(self):
        chunks, self.chunks = self.chunks, []
        return chunks


def archive(db):
    output = ZipOutput()
    with ZipFile(output, "w", allowZip64=True) as bundle:
        for photo_id, timestamp in db.execute(
            "SELECT id, created_at FROM photos ORDER BY id"
        ):
            date = datetime.fromtimestamp(min(max(timestamp, ZIP_START), ZIP_END), UTC)
            info = ZipInfo(f"photo-{photo_id:06d}.jpg", date.timetuple()[:6])
            with (
                db.blobopen("photos", "image", photo_id, readonly=True) as blob,
                bundle.open(info, "w") as member,
            ):
                while data := blob.read(CHUNK):
                    member.write(data)
                    yield from output.drain()
            yield from output.drain()
    yield from output.drain()


def stream(path):
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.execute("BEGIN")
        yield from archive(db)


class Exports:
    """One anonymous temporary file per album. Never serve a deleted photo again."""

    def __init__(self):
        self.lock = Lock()
        self.transfer = Lock()
        self.building = False
        self.progress = 0
        self.cached = None
        self.key = None
        self.timer = None

    def _clear(self):
        if self.cached:
            self.cached.close()
            self.cached = None
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def invalidate(self, expected=None):
        with self.lock:
            # A canceled timer may already be waiting on this lock.
            if expected is None or expected is self.cached:
                self._clear()

    def _build(self, path):
        try:
            with closing(sqlite3.connect(path, timeout=10)) as db, ExitStack() as stack:
                db.execute("BEGIN")
                key = album_version(db)
                size = db.execute(
                    "SELECT coalesce(sum(length(image)),0) FROM photos"
                ).fetchone()[0]
                if shutil.disk_usage(path.parent).free < size + 256 * 1024**2:
                    return
                # The volume has room for a large ZIP. /tmp is a small tmpfs.
                tmp = stack.enter_context(tempfile.TemporaryFile(dir=path.parent))
                for chunk in archive(db):
                    tmp.write(chunk)
                    self.progress = min(99, tmp.tell() * 100 // max(1, size))
                tmp.flush()
                db.rollback()
                with self.lock:
                    if album_version(db)[1] != key[1]:
                        return
                    timer = Timer(CACHE_SECONDS, self.invalidate, args=(tmp,))
                    timer.daemon = True
                    timer.start()
                    self.timer = timer
                    self.cached = tmp
                    self.key = key
                    stack.pop_all()
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).exception(
                "Could not stage ZIP, using streaming export"
            )
        finally:
            with self.lock:
                self.building = False

    def _matches(self, key, snapshot=None, *, allow_uploads=False):
        if not self.cached or self.key[1] != key[1]:
            return False
        if snapshot:
            return snapshot == self.tag
        # A concurrent upload must not restart an export already in progress.
        return allow_uploads or self.key == key

    @property
    def tag(self):
        return f"zip-{self.key[0]}-{self.key[1]}"

    def prepare(self, path):
        with self.lock:
            if self.transfer.locked():
                abort(409)
            if self.building:
                return {"progress": self.progress}, 202
            poll = "poll" in request.args
            if self._matches(album_version(database()), allow_uploads=poll):
                return {"url": f"/admin/album.zip?snapshot={self.tag}"}
            if poll:
                # The worker finished without a usable snapshot. Only this
                # request falls back to streaming, never the next fresh export.
                return {"url": "/admin/album.zip?stream=1"}
            self._clear()
            self.progress = 0
            self.building = True
            Thread(target=self._build, args=(path,), daemon=True).start()
            return {"progress": 0}, 202

    def _cached_response(self, cleanup):
        # The duplicate stays readable if the cache expires mid-transfer.
        file = os.fdopen(os.dup(self.cached.fileno()), "rb")
        cleanup.callback(file.close)
        file.seek(0)
        size = os.fstat(file.fileno()).st_size
        response = Response(FileWrapper(file, CHUNK), mimetype="application/zip")
        response.set_etag(self.tag)
        response.content_length = size
        response.accept_ranges = "bytes"
        return response.make_conditional(
            request, accept_ranges=True, complete_length=size
        )

    def download(self, path):
        if not self.transfer.acquire(blocking=False):
            abort(409)
        snapshot = request.args.get("snapshot")
        with ExitStack() as cleanup:
            cleanup.callback(self.transfer.release)
            with self.lock:
                key = album_version(database())
                if self.building:
                    abort(409)
                build = (
                    request.method != "HEAD"
                    and "stream" not in request.args
                    and not self._matches(key, snapshot)
                )
                if build:
                    if snapshot and snapshot != f"zip-{key[0]}-{key[1]}":
                        abort(409)
                    self._clear()
                    self.building = True
            if build:
                self._build(path)
            with self.lock:
                if self._matches(
                    album_version(database()), snapshot, allow_uploads=build
                ):
                    response = self._cached_response(cleanup)
                elif snapshot:
                    abort(409)
                else:
                    response = Response(stream(path), mimetype="application/zip")
            response.headers["Content-Disposition"] = (
                'attachment; filename="album-mariage.zip"'
            )
            response.call_on_close(cleanup.pop_all().close)
            return response
