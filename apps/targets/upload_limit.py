import json
import os
import re
from asyncio import to_thread
from shutil import disk_usage
from tempfile import gettempdir
from threading import Lock

from django.conf import settings

EDITOR_UPLOAD = re.compile(r"/api/projects/[0-9a-f-]{36}/files/content")


def upload_storage_available(receive_bytes, parse_bytes):
    spool = gettempdir()
    uploads = settings.FILE_UPLOAD_TEMP_DIR or spool
    try:
        if os.stat(spool).st_dev == os.stat(uploads).st_dev:
            return disk_usage(spool).free >= receive_bytes + parse_bytes
        return disk_usage(spool).free >= receive_bytes and disk_usage(uploads).free >= parse_bytes
    except OSError:
        return False


def guard_upload_storage(application):
    upload = Lock()

    async def handle(scope, receive, send):
        path = scope["path"].rstrip("/")
        method = scope.get("method")
        headers = dict(scope.get("headers", ()))
        project_import = method == "POST" and path in {"/projects/import", "/api/projects/import"}
        editor_upload = (
            method == "PUT" and EDITOR_UPLOAD.fullmatch(path)
            and headers.get(b"content-type", b"").lower().startswith(b"multipart/form-data")
        )
        if not (project_import or editor_upload):
            return await application(scope, receive, send)

        async def reject(status, code, message):
            if path.startswith("/api/"):
                body = json.dumps({"error": {"code": code, "message": message, "fields": {}}}).encode()
                content_type = b"application/json"
            else:
                body = message.encode()
                content_type = b"text/plain; charset=utf-8"
            await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", content_type)]})
            await send({"type": "http.response.body", "body": body})

        if not upload.acquire(blocking=False):
            await reject(409, "upload_busy", "Wait for the current file transfer to finish.")
            return
        try:
            length = headers.get(b"content-length", b"")
            if length and (not length.isdigit() or len(length) > 20):
                await reject(400, "invalid_length", "The upload length is invalid.")
                return
            declared = int(length) if length else 0
            if declared and not await to_thread(upload_storage_available, declared, declared):
                await reject(507, "storage_full", "There is not enough temporary disk space for this upload.")
                return

            size = 0
            next_check = 0

            async def receive_limited():
                nonlocal size, next_check
                event = await receive()
                if event["type"] == "http.request":
                    chunk_size = len(event.get("body", b""))
                    size += chunk_size
                    if size >= next_check or not event.get("more_body"):
                        if not await to_thread(upload_storage_available, chunk_size, size):
                            await reject(507, "storage_full", "There is not enough temporary disk space for this upload.")
                            return {"type": "http.disconnect"}
                        next_check = size + 8 * 1024 * 1024
                return event

            await application(scope, receive_limited, send)
        finally:
            upload.release()

    return handle
