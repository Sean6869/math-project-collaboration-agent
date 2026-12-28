"""Assemble sequential uploads for the authenticated project before saving files."""
import base64
import secrets
import tempfile
import threading
import time

MAX_FILE = 10 * 1024 * 1024
MAX_PENDING = 64  # Up to 20 groups sending two files each, plus teacher uploads.

# The HTTP server serves all requests in one process. Only complete files reach SQLite.
PARTS = {}
PARTS_LOCK = threading.Lock()


def read_upload(handler, body, owner, scope, route, limit=MAX_FILE):
    name = str(body.get('name', '')).replace('\\', '/').split('/')[-1][:180]
    try:
        raw = base64.b64decode(body.get('content', ''), validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError('文件编码无效') from exc
    total, offset = body.get('size', len(raw)), body.get('offset', 0)
    if type(total) is not int or not 0 < total <= limit or not raw:
        raise ValueError('文件为空或超过上传限制')
    if type(offset) is not int or offset < 0 or offset + len(raw) > total:
        raise ValueError('文件分片长度无效')
    if len(raw) == total:
        return name, raw

    upload_id = str(body.get('uploadId', '')) if offset else secrets.token_hex(16)
    key = (owner, scope, route, name, total, upload_id)
    with PARTS_LOCK:
        now = time.monotonic()
        for stale, (updated, stream) in list(PARTS.items()):
            if now - updated > 300:
                PARTS.pop(stale)
                stream.close()
        if offset:
            if key not in PARTS or PARTS[key][1].tell() != offset:
                raise ValueError('文件分片不连续，请重新上传')
            _, stream = PARTS.pop(key)
        else:
            if len(PARTS) >= MAX_PENDING:
                raise ValueError('上传任务较多，请稍后重试')
            stream = tempfile.TemporaryFile()
        stream.write(raw)
        pending = stream.tell() < total
        if pending:
            PARTS[key] = (now, stream)
    if pending:
        handler.json_response({'uploadId': upload_id}, 202)
        return name, None
    with stream:
        stream.seek(0)
        return name, stream.read()
