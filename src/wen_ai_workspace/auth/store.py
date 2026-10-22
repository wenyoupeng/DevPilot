"""Password accounts, revocable sessions/keys and bounded metadata-only audit."""
import base64
import contextlib
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time


def password_hash(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        raise ValueError('密码需要 12–128 个字符，建议使用长密码或短语')
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3,
                            maxmem=64 * 1024 * 1024, dklen=32)
    return 'scrypt$32768$8$3$' + base64.b64encode(salt).decode() + '$' + base64.b64encode(digest).decode()


def password_matches(password, stored):
    if not isinstance(password, str) or len(password) > 128:
        return False
    try:
        algorithm, n, r, p, salt, expected = stored.split('$')
        if (algorithm, n, r, p) != ('scrypt', '32768', '8', '3'):
            return False
        digest = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt, validate=True),
                                n=32768, r=8, p=3, maxmem=64 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(digest, base64.b64decode(expected, validate=True))
    except (ValueError, TypeError):
        return False


DUMMY_HASH = password_hash('Not-a-real-user-password-2026')


class AuthStore:
    def __init__(self, state, legacy_file):
        self.path = Path(state) / 'admin.sqlite3'
        self.legacy_file = Path(legacy_file)
        self.basic_cache = {}
        self.cache_lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE NOT NULL,
                    password TEXT NOT NULL, role TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                    created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (
                    digest TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                    csrf TEXT NOT NULL, created REAL NOT NULL, last_seen REAL NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS api_keys (
                    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                    name TEXT NOT NULL, digest TEXT UNIQUE NOT NULL, suffix TEXT NOT NULL,
                    role TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL,
                    last_used REAL);
                CREATE TABLE IF NOT EXISTS legacy_state (
                    digest TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1, last_used REAL);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL,
                    action TEXT NOT NULL, ok INTEGER NOT NULL, duration_ms INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS login_failures (
                    at REAL NOT NULL, ip TEXT NOT NULL, username TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS events_at ON events(at);
                CREATE INDEX IF NOT EXISTS failures_ip ON login_failures(ip,at);
                CREATE TABLE IF NOT EXISTS companies(name TEXT PRIMARY KEY, projects TEXT NOT NULL DEFAULT '{}');
                CREATE TABLE IF NOT EXISTS company_members(username TEXT NOT NULL, company TEXT NOT NULL REFERENCES companies(name), PRIMARY KEY(username,company));
                CREATE TABLE IF NOT EXISTS company_migrations(id INTEGER PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS project_access(username TEXT NOT NULL,company TEXT NOT NULL,
                    project TEXT NOT NULL,permission TEXT NOT NULL,PRIMARY KEY(username,company,project));
            ''')
            db.execute("INSERT OR IGNORE INTO companies(name,projects) VALUES(?,?)",('中国旅游集团',json.dumps({'tmc33':'TMC3.0','TMC3.0':'TMC3.0','Docking':'Docking','currencyapi':'currencyapi','finance':'finance'})))
            if not db.execute('SELECT 1 FROM company_migrations WHERE id=1').fetchone():
                db.execute("INSERT OR IGNORE INTO company_members SELECT username,? FROM users",('中国旅游集团',))
                db.execute('INSERT INTO company_migrations VALUES(1)')
            if not db.execute('SELECT 1 FROM company_migrations WHERE id=2').fetchone():
                for row in db.execute('SELECT projects FROM companies'):
                    mapping=json.loads(row[0])
                    if any(v.casefold()=='@shared' for v in [*mapping,*mapping.values()]):raise ValueError('已有项目使用权限保留名称 @shared，请先更名后升级')
                db.execute("INSERT OR IGNORE INTO project_access SELECT m.username,m.company,'*',CASE WHEN u.role='admin' THEN 'write' ELSE 'read' END FROM company_members m JOIN users u ON u.username=m.username")
                db.execute("INSERT OR IGNORE INTO project_access SELECT username,company,'@shared','read' FROM company_members")
                db.execute('INSERT INTO company_migrations VALUES(2)')
            if 'company' not in {r[1] for r in db.execute('PRAGMA table_info(api_keys)')}:
                db.execute("ALTER TABLE api_keys ADD COLUMN company TEXT NOT NULL DEFAULT '中国旅游集团'")
        self.path.chmod(0o600)

    @contextlib.contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA busy_timeout=3000')
        try:
            with db:
                yield db
        finally:
            db.close()

    def configured(self):
        with self.db() as db:
            return db.execute('SELECT count(*) FROM users').fetchone()[0] > 0

    def basic(self, raw, ip):
        """Cache expensive verification briefly; check account/password state every request."""
        if not isinstance(raw, str) or len(raw) > 1024:
            return None
        try:
            username, password = base64.b64decode(raw, validate=True).decode('utf-8').split(':', 1)
            username = username.strip().lower()
        except (ValueError, UnicodeError):
            return None
        digest, now = hashlib.sha256((username + '\0' + password).encode()).hexdigest(), time.monotonic()
        with self.cache_lock:
            cached = self.basic_cache.get(digest)
        if cached and cached['until'] > now:
            with self.db() as db:
                row = db.execute('SELECT id,username,role,enabled,password FROM users WHERE id=?', (cached['id'],)).fetchone()
            if row and row['enabled'] and hmac.compare_digest(row['password'], cached['hash']):
                return {'role': 'write' if row['role'] == 'admin' else 'read', 'actor': row['username'], 'bucket': 'user:' + str(row['id'])}
            with self.cache_lock:
                self.basic_cache.pop(digest, None)
        user = self.verify_password(username, password, ip)
        if not user:
            return None
        with self.db() as db:
            row = db.execute('SELECT enabled,password,role FROM users WHERE id=?', (user['id'],)).fetchone()
        if not row or not row['enabled'] or row['password'] != user['_verified_hash']:
            return None
        with self.cache_lock:
            self.basic_cache = {k: v for k, v in self.basic_cache.items() if v['until'] > now}
            if len(self.basic_cache) >= 256:
                self.basic_cache.pop(next(iter(self.basic_cache)))
            self.basic_cache[digest] = {'until': now + 30, 'id': user['id'], 'hash': user['_verified_hash']}
        return {'role': 'write' if row['role'] == 'admin' else 'read', 'actor': user['username'], 'bucket': 'user:' + str(user['id'])}

    def create_user(self, username, password, role='viewer'):
        username = username.strip().lower() if isinstance(username, str) else ''
        if not re.fullmatch(r'[a-z0-9_.-]{3,48}', username):
            raise ValueError('账号需要 3–48 位字母、数字、下划线或短横线')
        if role not in {'admin', 'viewer'}:
            raise ValueError('无效的账号权限')
        encoded = password_hash(password)
        with self.db() as db:
            if db.execute('SELECT count(*) FROM users').fetchone()[0] >= 20:
                raise ValueError('账号数量已达到上限')
            try:
                first=not db.execute('SELECT 1 FROM users').fetchone()
                cursor = db.execute('INSERT INTO users(username,password,role,created) VALUES(?,?,?,?)',
                                    (username, encoded, role, time.time()))
                db.execute('INSERT INTO company_members VALUES(?,?)',(username,'中国旅游集团'))
                if first and role=='admin':
                    db.execute("INSERT INTO project_access VALUES(?,?,'*','write')",(username,'中国旅游集团'))
                    db.execute("INSERT INTO project_access VALUES(?,?,'@shared','read')",(username,'中国旅游集团'))
            except sqlite3.IntegrityError:
                raise ValueError('账号已存在') from None
        return cursor.lastrowid

    def companies(self, username=None):
        with self.db() as db:
            rows=db.execute('SELECT name,projects FROM companies ORDER BY name').fetchall() if username is None else db.execute('SELECT c.name,c.projects FROM companies c JOIN company_members m ON m.company=c.name WHERE m.username=? ORDER BY c.name',(username,)).fetchall()
        return [{'name':r['name'],'company_id':self.company_id(r['name']),'projects':json.loads(r['projects'])} for r in rows]

    def company(self, username, name, _include_disabled=False):
        from wen_ai_workspace.knowledge.tenants import segment
        segment(name)
        with self.db() as db:
            row=db.execute('SELECT c.projects FROM companies c JOIN company_members m ON m.company=c.name JOIN users u ON u.username=m.username WHERE m.username=? AND m.company=?'+('' if _include_disabled else ' AND u.enabled=1'),(username,name)).fetchone()
        if not row:raise ValueError('无权访问此公司知识库')
        mapping=json.loads(row['projects'])
        with self.db() as db:
            access={r['project']:r['permission'] for r in db.execute('SELECT project,permission FROM project_access WHERE username=? AND company=?',(username,name))}
        full=access.get('*','')
        return {'name':name,'company_id':self.company_id(name),'projects':{a:p for a,p in mapping.items() if full or p in access},
                'permissions':{p:access.get(p,full) for p in set(mapping.values()) if full or p in access},
                'all_projects':full,'shared_read':'@shared' in access,'restricted':not bool(full)}

    @staticmethod
    def company_id(name):
        return hashlib.sha256(name.encode()).hexdigest()[:16]

    def company_name(self, ident):
        for row in self.companies():
            if row['company_id']==ident:return row['name']
        raise ValueError('公司不存在')

    def project_permissions(self, username):
        return [self.company(username,c['name'],_include_disabled=True) for c in self.companies(username)]

    def access_scope(self,username,company):
        info=self.company(username,company)
        return {'projects':sorted(set(info['projects'].values())), 'shared_read':info['shared_read'], 'unrestricted':not info['restricted'] and info['shared_read']}

    def set_project_permissions(self, actor, username, company, projects, shared_read=False, all_projects=''):
        if actor['role']!='admin':raise ValueError('需要管理员权限')
        if not isinstance(projects,dict) or len(projects)>100 or type(shared_read) is not bool or all_projects not in {'','read','write'}:
            raise ValueError('项目权限格式无效')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT projects FROM companies WHERE name=?',(company,)).fetchone()
            if not row or not db.execute('SELECT 1 FROM company_members WHERE username=? AND company=?',(username,company)).fetchone():raise ValueError('请先分配账号的公司访问权限')
            known=set(json.loads(row[0]).values())
            if any(p not in known or role not in {'read','write'} for p,role in projects.items()):raise ValueError('存在未登记项目或无效权限')
            db.execute('DELETE FROM project_access WHERE username=? AND company=?',(username,company))
            grants=dict(projects)
            if all_projects:grants['*']=all_projects
            if shared_read:grants['@shared']='read'
            db.executemany('INSERT INTO project_access VALUES(?,?,?,?)',[(username,company,p,r) for p,r in grants.items()])
        self.audit(actor['username'],'project_permissions_updated',True)

    def configure_company(self, actor, name, projects):
        from wen_ai_workspace.knowledge.tenants import segment
        segment(name)
        if name in {'项目','共享知识','模板','MCP收件箱'}:raise ValueError('公司名称不能使用保留目录名')
        if not isinstance(projects,dict) or len(projects)>100:raise ValueError('项目映射需要对象，最多100项')
        for alias,project in projects.items():
            segment(alias);segment(project)
            if alias.casefold()=='@shared' or project.casefold()=='@shared':raise ValueError('@shared 是权限系统保留名称')
        folded={}
        for alias,project in projects.items():
            prior=folded.setdefault(alias.casefold(),project)
            if prior!=project:raise ValueError('项目别名大小写冲突')
        values={}
        for project in projects.values():
            prior=values.setdefault(project.casefold(),project)
            if prior!=project:raise ValueError('项目名称大小写冲突')
        with self.db() as db:
            for row in db.execute('SELECT name FROM companies'):
                if row[0]!=name and row[0].casefold()==name.casefold():raise ValueError('公司名称大小写冲突')
            if not db.execute('SELECT 1 FROM companies WHERE name=?',(name,)).fetchone() and db.execute('SELECT count(*) FROM companies').fetchone()[0]>=20:raise ValueError('公司数量已达上限')
            new_company=not db.execute('SELECT 1 FROM companies WHERE name=?',(name,)).fetchone()
            db.execute('INSERT INTO companies VALUES(?,?) ON CONFLICT(name) DO UPDATE SET projects=excluded.projects',(name,json.dumps(projects,ensure_ascii=False)))
            if new_company:
                db.execute('INSERT OR IGNORE INTO company_members VALUES(?,?)',(actor,name))
                db.execute("INSERT OR IGNORE INTO project_access VALUES(?,?,'*','write')",(actor,name))
                db.execute("INSERT OR IGNORE INTO project_access VALUES(?,?,'@shared','read')",(actor,name))

    def company_membership(self, username, company, enabled):
        from wen_ai_workspace.knowledge.tenants import segment
        segment(company)
        if not isinstance(username,str) or not re.fullmatch('[a-z0-9_.-]{3,48}',username):raise ValueError('无效账号')
        if not isinstance(enabled,bool):raise ValueError('无效权限状态')
        with self.db() as db:
            if not db.execute('SELECT 1 FROM companies WHERE name=?',(company,)).fetchone() or not db.execute('SELECT 1 FROM users WHERE username=?',(username,)).fetchone():raise ValueError('账号或公司不存在')
            if enabled:db.execute('INSERT OR IGNORE INTO company_members VALUES(?,?)',(username,company))
            else:
                admin=db.execute("SELECT 1 FROM users WHERE username=? AND role='admin'",(username,)).fetchone()
                if admin and db.execute('SELECT count(*) FROM company_members WHERE username=?',(username,)).fetchone()[0]<=1:raise ValueError('管理员至少保留一个公司入口，避免管理锁定')
                db.execute('DELETE FROM company_members WHERE username=? AND company=?',(username,company))
                db.execute('DELETE FROM project_access WHERE username=? AND company=?',(username,company))

    def verify_password(self, username, password, ip='unknown'):
        username = username.strip().lower()[:100] if isinstance(username, str) else ''
        ip = str(ip)[:64]
        now = time.time()
        with self.db() as db:
            db.execute('DELETE FROM login_failures WHERE at < ?', (now - 600,))
            failures = db.execute('SELECT count(*) FROM login_failures WHERE ip=?', (ip,)).fetchone()[0]
            specific = db.execute('SELECT count(*) FROM login_failures WHERE ip=? AND username=?',
                                  (ip, username)).fetchone()[0]
            if failures >= 30 or specific >= 10:
                raise ValueError('尝试次数过多，请 10 分钟后再试')
            user = db.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
        valid = password_matches(password, user['password'] if user else DUMMY_HASH)
        if not valid or not user or not user['enabled']:
            with self.db() as db:
                db.execute('INSERT INTO login_failures VALUES(?,?,?)', (now, ip, username))
                db.execute('DELETE FROM login_failures WHERE rowid NOT IN '
                           '(SELECT rowid FROM login_failures ORDER BY at DESC LIMIT 5000)')
            self.audit(username or 'unknown', 'login', False)
            return None
        return {'id': user['id'], 'username': user['username'], 'role': user['role'], '_verified_hash': user['password']}

    def login(self, username, password, ip):
        user = self.verify_password(username, password, ip)
        if not user:
            return None
        raw, csrf, now = secrets.token_urlsafe(32), secrets.token_urlsafe(24), time.time()
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT enabled,password,role FROM users WHERE id=?', (user['id'],)).fetchone()
            if not current or not current['enabled'] or current['password'] != user['_verified_hash']:
                return None
            user['role'] = current['role']
            db.execute('DELETE FROM sessions WHERE expires<? OR last_seen<?', (now, now - 1800))
            db.execute('DELETE FROM sessions WHERE user_id=? AND digest NOT IN '
                       '(SELECT digest FROM sessions WHERE user_id=? ORDER BY created DESC LIMIT 4)',
                       (user['id'], user['id']))
            db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?)',
                       (digest, user['id'], csrf, now, now, now + 8 * 3600))
        self.audit(user['username'], 'login', True)
        return {'token': raw, 'csrf': csrf, 'user': {k:v for k,v in user.items() if not k.startswith('_')}}

    def session(self, raw):
        if not raw or len(raw) > 256:
            return None
        digest, now = hashlib.sha256(raw.encode()).hexdigest(), time.time()
        with self.db() as db:
            row = db.execute('SELECT s.*,u.username,u.role,u.enabled FROM sessions s '
                             'JOIN users u ON u.id=s.user_id WHERE s.digest=?', (digest,)).fetchone()
            if not row or not row['enabled'] or row['expires'] < now or row['last_seen'] < now - 1800:
                return None
            if row['last_seen'] < now - 60:
                db.execute('UPDATE sessions SET last_seen=? WHERE digest=?', (now, digest))
            return dict(row)

    def logout(self, raw):
        if raw:
            with self.db() as db:
                db.execute('DELETE FROM sessions WHERE digest=?', (hashlib.sha256(raw.encode()).hexdigest(),))

    def change_password(self, user_id, current, new):
        with self.db() as db:
            user = db.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
        if not user or not password_matches(current, user['password']):
            raise ValueError('当前密码不正确')
        encoded = password_hash(new)
        with self.db() as db:
            changed = db.execute('UPDATE users SET password=? WHERE id=? AND password=? AND enabled=1',
                                 (encoded, user_id, user['password']))
            if changed.rowcount != 1:
                raise ValueError('账号状态或密码已改变，请重新登录')
            db.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
        self.audit(user['username'], 'password_changed', True)

    def legacy(self):
        try:
            with self.legacy_file.open('rb') as stream:
                data = stream.read(65537)
            if len(data) > 65536:
                return []
            return [x for x in json.loads(data)['credentials']
                    if re.fullmatch('[0-9a-f]{64}', x.get('sha256', '')) and x.get('role') in {'read', 'write'}]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def bearer(self, raw):
        if not raw or len(raw) > 256:
            return None
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self.db() as db:
            key = db.execute('SELECT k.*,u.enabled AS user_enabled,u.username,u.role AS user_role '
                             'FROM api_keys k JOIN users u ON u.id=k.user_id WHERE k.digest=?',
                             (digest,)).fetchone()
            if key and key['enabled'] and key['user_enabled']:
                db.execute('UPDATE api_keys SET last_used=? WHERE id=?', (time.time(), key['id']))
                granted = key['role']
                return {'role': granted, 'actor': key['username'], 'id': key['id'], 'bucket': digest, 'company':key['company']}
            if os.environ.get('KB_LEGACY_BEARER')!='1':return None
            for index, entry in enumerate(self.legacy()):
                if hmac.compare_digest(digest, entry['sha256']):
                    record = db.execute('SELECT enabled FROM legacy_state WHERE digest=?', (digest,)).fetchone()
                    if record and not record['enabled']:
                        return None
                    db.execute('INSERT INTO legacy_state(digest,enabled,last_used) VALUES(?,1,?) '
                               'ON CONFLICT(digest) DO UPDATE SET last_used=excluded.last_used',
                               (digest, time.time()))
                    return {'role': entry['role'], 'actor': '原有连接 · ' + entry['role'],
                            'id': f'legacy-{index}', 'bucket': digest, 'company':'中国旅游集团'}
        return None

    def keys(self, user_id, admin=False, company=None):
        with self.db() as db:
            rows = db.execute('SELECT k.id,k.name,k.suffix,k.role,k.enabled,k.created,k.last_used,k.company,u.username '
                              'FROM api_keys k JOIN users u ON u.id=k.user_id ' +
                              ('' if admin else 'WHERE k.user_id=? ') + 'ORDER BY k.created DESC',
                              () if admin else (user_id,)).fetchall()
            result = [dict(r, legacy=False) for r in rows if company is None or r['company']==company]
            if admin and os.environ.get('KB_LEGACY_BEARER')=='1':
                for index, entry in enumerate(self.legacy()):
                    row = db.execute('SELECT enabled,last_used FROM legacy_state WHERE digest=?',
                                     (entry['sha256'],)).fetchone()
                    result.append({'id': f'legacy-{index}', 'name': '本机 Codex / Cursor' if entry['role'] == 'read' else '初始可写连接',
                                   'suffix': '原有密钥', 'role': entry['role'], 'enabled': row['enabled'] if row else 1,
                                   'created': None, 'last_used': row['last_used'] if row else None,
                                   'username': '兼容连接', 'legacy': True})
            return result

    def create_key(self, user, name, role, company='中国旅游集团'):
        name = str(name).strip()
        if not 1 <= len(name) <= 60 or role not in {'read', 'write'}:
            raise ValueError('请填写密钥名称并选择有效权限')
        scope=self.company(user['username'],company)
        if role == 'write' and 'write' not in scope['permissions'].values() and scope['all_projects']!='write':
            raise ValueError('账号没有可写项目，不能创建可写密钥')
        token = 'kbm_' + secrets.token_urlsafe(32)
        key_id = secrets.token_hex(12)
        with self.db() as db:
            if db.execute('SELECT count(*) FROM api_keys WHERE user_id=? AND enabled=1', (user['id'],)).fetchone()[0] >= 20:
                raise ValueError('每个账号最多保留 20 个启用的访问密钥')
            db.execute('INSERT INTO api_keys(id,user_id,name,digest,suffix,role,created,company) VALUES(?,?,?,?,?,?,?,?)',
                       (key_id, user['id'], name, hashlib.sha256(token.encode()).hexdigest(), token[-4:], role, time.time(),company))
        self.audit(user['username'], 'key_created', True)
        return {'id': key_id, 'token': token, 'name': name, 'role': role, 'company':company}

    def revoke_key(self, user, key_id):
        if not isinstance(key_id,str) or not re.fullmatch(r'(?:[a-f0-9]{24}|legacy-\d+)',key_id):raise ValueError('无效Key编号')
        with self.db() as db:
            if key_id.startswith('legacy-'):
                if user['role'] != 'admin':
                    raise ValueError('需要管理员权限')
                try:
                    if not re.fullmatch(r'legacy-\d+', key_id):
                        raise ValueError('Invalid key identifier')
                    entry = self.legacy()[int(key_id.removeprefix('legacy-'))]
                except (ValueError, IndexError):
                    raise ValueError('密钥不存在') from None
                db.execute('INSERT INTO legacy_state(digest,enabled) VALUES(?,0) '
                           'ON CONFLICT(digest) DO UPDATE SET enabled=0', (entry['sha256'],))
            else:
                key = db.execute('SELECT user_id FROM api_keys WHERE id=?', (key_id,)).fetchone()
                if not key or (user['role'] != 'admin' and key['user_id'] != user['id']):
                    raise ValueError('密钥不存在或无权操作')
                db.execute('UPDATE api_keys SET enabled=0 WHERE id=?', (key_id,))
        self.audit(user['username'], 'key_revoked', True)

    def users(self):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT id,username,role,enabled,created FROM users ORDER BY id')]

    def set_user_enabled(self, actor, user_id, enabled):
        if actor['role'] != 'admin' or actor['id'] == user_id:
            raise ValueError('不能停用当前账号')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            target = db.execute('SELECT role,enabled FROM users WHERE id=?', (user_id,)).fetchone()
            if not target:
                raise ValueError('账号不存在')
            if not enabled and target['role'] == 'admin' and target['enabled']:
                if db.execute("SELECT count(*) FROM users WHERE role='admin' AND enabled=1").fetchone()[0] <= 1:
                    raise ValueError('必须保留至少一个启用的管理员')
            db.execute('UPDATE users SET enabled=? WHERE id=?', (int(bool(enabled)), user_id))
            if not enabled:
                db.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
        self.audit(actor['username'], 'user_enabled' if enabled else 'user_disabled', True)

    def set_user_role(self, actor, user_id, role):
        if actor['role'] != 'admin' or type(user_id) is not int or actor['id'] == user_id:
            raise ValueError('不能修改当前账号权限')
        if role not in {'admin', 'viewer'}:
            raise ValueError('无效权限')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            target = db.execute('SELECT role,enabled FROM users WHERE id=?', (user_id,)).fetchone()
            if not target:
                raise ValueError('账号不存在')
            if role != 'admin' and target['role'] == 'admin' and target['enabled']:
                if db.execute("SELECT count(*) FROM users WHERE role='admin' AND enabled=1").fetchone()[0] <= 1:
                    raise ValueError('必须保留至少一个启用的管理员')
            db.execute('UPDATE users SET role=? WHERE id=?', (role, user_id))
            db.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
        self.audit(actor['username'], 'user_role_changed', True)

    def reset_password(self, actor, user_id, new):
        if actor['role'] != 'admin' or type(user_id) is not int or actor['id'] == user_id:
            raise ValueError('自己的密码请在账号设置中修改')
        encoded = password_hash(new)
        with self.db() as db:
            if not db.execute('SELECT id FROM users WHERE id=?', (user_id,)).fetchone():
                raise ValueError('账号不存在')
            db.execute('UPDATE users SET password=? WHERE id=?', (encoded, user_id))
            db.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
        self.audit(actor['username'], 'user_password_reset', True)

    def audit(self, actor, action, ok, duration_ms=0):
        try:
            with self.db() as db:
                db.execute('INSERT INTO events(at,actor,action,ok,duration_ms) VALUES(?,?,?,?,?)',
                           (time.time(), str(actor)[:80], str(action)[:80], int(ok), min(int(duration_ms), 3600000)))
                db.execute('DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 5000)')
        except sqlite3.Error:
            pass

    def events(self, limit=50, username=None):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM events ' +
                    ('WHERE actor=? ' if username else '') + 'ORDER BY id DESC LIMIT ?',
                    (username, min(limit, 100)) if username else (min(limit, 100),))]

    def statistics(self, username=None):
        with self.db() as db:
            rows = db.execute('SELECT at,action,ok,duration_ms FROM events WHERE at>? ' +
                              ('AND actor=?' if username else ''),
                              (time.time() - 7 * 86400, username) if username else (time.time() - 7 * 86400,)).fetchall()
        return [dict(r) for r in rows]
