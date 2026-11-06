"""Private video library: original bytes on disk, metadata in SQLite."""
import mimetypes
import os
import secrets
import sqlite3
import time
from pathlib import Path
from starlette.responses import JSONResponse, FileResponse

LIMIT = 2 * 1024**3
EXTENSIONS = {'.mp4', '.mov', '.webm', '.mkv', '.m4v', '.avi'}

class VideoLibrary:
    def __init__(self, directory):
        self.directory = Path(directory) / 'video-library'
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.dbpath = self.directory / 'library.sqlite3'
        with self.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS folders(id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS videos(id TEXT PRIMARY KEY, owner TEXT NOT NULL, folder TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL, created REAL NOT NULL);''')
        self.dbpath.chmod(0o600)

    def db(self):
        db = sqlite3.connect(self.dbpath, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def folder(self, db, owner, ident):
        if ident and not db.execute('SELECT 1 FROM folders WHERE id=? AND owner=?', (ident, owner)).fetchone():
            raise ValueError('卡片不存在')

    async def handle(self, request, user, action):
        owner = str(user['id'])
        try:
            if action == 'upload' and request.method == 'POST':
                folder = request.query_params.get('folder', '')
                name = request.query_params.get('name', '')
                if not name or len(name) > 200 or any(c in name for c in '/\\\x00') or Path(name).suffix.lower() not in EXTENSIONS:
                    raise ValueError('请选择 MP4、MOV、WebM、MKV、M4V 或 AVI 视频')
                length = request.headers.get('content-length', '')
                if not length.isascii() or not length.isdigit() or not 0 < int(length) <= LIMIT:
                    raise ValueError('视频大小须在 2 GB 以内')
                with self.db() as db: self.folder(db, owner, folder)
                ident = secrets.token_hex(16)
                temp = self.directory / (ident + '.part')
                target = self.directory / ident
                size = 0
                try:
                    with temp.open('xb') as f:
                        temp.chmod(0o600)
                        async for chunk in request.stream():
                            size += len(chunk)
                            if size > LIMIT or size > int(length): raise ValueError('视频大小超出限制')
                            f.write(chunk)
                    if size != int(length): raise ValueError('上传未完成')
                    os.replace(temp, target)
                    with self.db() as db:
                        self.folder(db, owner, folder)
                        db.execute('INSERT INTO videos VALUES(?,?,?,?,?,?,?)', (ident, owner, folder, name, size, 'pending', time.time()))
                except BaseException:
                    temp.unlink(missing_ok=True)
                    target.unlink(missing_ok=True)
                    raise
                return JSONResponse({'ok': True})
            if action == 'file' and request.method == 'GET':
                with self.db() as db:
                    row = db.execute('SELECT * FROM videos WHERE id=? AND owner=?', (request.query_params.get('id'), owner)).fetchone()
                if not row: return JSONResponse({'error': '视频不存在'}, 404)
                preview = request.query_params.get('preview') == '1'
                media = mimetypes.guess_type(row['name'])[0] or 'application/octet-stream'
                return FileResponse(self.directory / row['id'], filename=row['name'], media_type=media if preview else 'application/octet-stream', content_disposition_type='inline' if preview else 'attachment')
            if action == 'list' and request.method == 'GET':
                with self.db() as db:
                    folders = [dict(r) for r in db.execute('SELECT id,name FROM folders WHERE owner=? ORDER BY name', (owner,))]
                    videos = [dict(r) for r in db.execute('SELECT id,folder,name,size,status,created FROM videos WHERE owner=? ORDER BY created DESC', (owner,))]
                return JSONResponse({'folders': folders, 'videos': videos})
            if request.method != 'POST': return JSONResponse({'error':'请求方法无效'}, 405)
            data = await request.json()
            with self.db() as db:
                if action == 'folder':
                    name = data.get('name', '').strip()
                    if not name or len(name) > 80: raise ValueError('卡片名称须为 1 至 80 个字符')
                    ident = data.get('id')
                    if ident:
                        if not db.execute('UPDATE folders SET name=? WHERE id=? AND owner=?', (name, ident, owner)).rowcount: raise ValueError('卡片不存在')
                    else: db.execute('INSERT INTO folders VALUES(?,?,?)', (secrets.token_hex(16), owner, name))
                elif action == 'update':
                    folder, status = data.get('folder', ''), data.get('status')
                    self.folder(db, owner, folder)
                    if status not in ('pending', 'published'): raise ValueError('状态无效')
                    if not db.execute('UPDATE videos SET folder=?,status=? WHERE id=? AND owner=?', (folder, status, data.get('id'), owner)).rowcount: raise ValueError('视频不存在')
                else: return JSONResponse({'error':'未找到接口'}, 404)
            return JSONResponse({'ok':True})
        except (ValueError, TypeError) as exc:
            return JSONResponse({'error':str(exc)}, 400)
