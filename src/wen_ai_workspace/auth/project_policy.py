"""Dormant project-policy primitives; callers must enforce them at every entry point.

This module does not enable restricted projects. Legacy project_access rows are
deliberately ignored: they predate the current company identity model.
"""
import json
import time


CAPABILITIES = frozenset({'graph_reader', 'graph_curator', 'graph_builder', 'graph_admin'})
MODES = frozenset({'company_compatible', 'restricted'})


class ProjectPolicy:
    def __init__(self, store):
        self.store = store
        with store.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS project_policy_v1 (
                    company TEXT NOT NULL, project TEXT NOT NULL, mode TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(company, project));
                CREATE TABLE IF NOT EXISTS project_grant_v1 (
                    company TEXT NOT NULL, project TEXT NOT NULL, username TEXT NOT NULL,
                    capability TEXT NOT NULL, PRIMARY KEY(company, project, username, capability));
                CREATE TABLE IF NOT EXISTS project_policy_audit_v1 (
                    id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL,
                    company TEXT NOT NULL, project TEXT NOT NULL, action TEXT NOT NULL,
                    subject TEXT NOT NULL, detail TEXT NOT NULL);
            ''')

    @staticmethod
    def _project(db, company, project):
        row = db.execute('SELECT projects FROM companies WHERE name=?', (company,)).fetchone()
        if not row or project not in set(json.loads(row['projects']).values()):
            raise ValueError('项目未登记')

    @staticmethod
    def _audit(db, actor, company, project, action, subject, detail):
        db.execute('INSERT INTO project_policy_audit_v1(at,actor,company,project,action,subject,detail) VALUES(?,?,?,?,?,?,?)',
                   (time.time(), actor, company, project, action, subject, detail))

    def set_mode(self, actor, company, project, mode):
        if mode not in MODES:
            raise ValueError('无效项目访问模式')
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_company_manager(db, actor, company)
            self._project(db, company, project)
            # The legacy knowledge, review and AI entry points do not yet
            # enforce this policy.  Persisting restricted mode here would
            # give administrators a false impression that access is isolated.
            if mode == 'restricted':
                raise ValueError('受限项目尚未接入全部访问入口，暂不能启用')
            db.execute('INSERT INTO project_policy_v1(company,project,mode) VALUES(?,?,?) '
                       'ON CONFLICT(company,project) DO UPDATE SET mode=excluded.mode,revision=revision+1',
                       (company, project, mode))
            self._audit(db, actor, company, project, 'set_mode', '', mode)

    def set_grant(self, actor, company, project, username, capability, enabled):
        if capability not in CAPABILITIES or not isinstance(enabled, bool):
            raise ValueError('无效图谱权限')
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_company_manager(db, actor, company)
            self._project(db, company, project)
            user = db.execute("SELECT 1 FROM users WHERE username=? AND company=? AND enabled=1 "
                              "AND identity_version=1 AND role IN ('owner','viewer')", (username, company)).fetchone()
            if not user:
                raise ValueError('账号不属于此公司或未启用')
            if enabled:
                db.execute('INSERT OR IGNORE INTO project_grant_v1 VALUES(?,?,?,?)',
                           (company, project, username, capability))
            else:
                db.execute('DELETE FROM project_grant_v1 WHERE company=? AND project=? AND username=? AND capability=?',
                           (company, project, username, capability))
            db.execute("INSERT INTO project_policy_v1(company,project,mode,revision) VALUES(?,?,'company_compatible',1) "
                       "ON CONFLICT(company,project) DO UPDATE SET revision=revision+1", (company, project))
            self._audit(db, actor, company, project, 'grant' if enabled else 'revoke', username, capability)

    def evaluate(self, username, company, project, capability='graph_reader'):
        if capability not in CAPABILITIES:
            raise ValueError('无效图谱权限')
        with self.store.db() as db:
            # Read membership, project registration and grants from one SQLite
            # snapshot.  A separate membership connection could observe a
            # different authorization state from the grant query.
            db.execute('BEGIN')
            member = db.execute("SELECT 1 FROM users WHERE username=? AND company=? AND enabled=1 "
                                "AND identity_version=1 AND role IN ('owner','viewer')",
                                (username, company)).fetchone()
            if not member:
                raise ValueError('无权访问此公司知识库')
            self._project(db, company, project)
            row = db.execute('SELECT mode,revision FROM project_policy_v1 WHERE company=? AND project=?',
                             (company, project)).fetchone()
            mode, revision = (row['mode'], row['revision']) if row else ('company_compatible', 0)
            grant = db.execute('SELECT 1 FROM project_grant_v1 WHERE company=? AND project=? AND username=? AND capability=?',
                               (company, project, username, capability)).fetchone()
        # Compatibility grants reading only; no graph mutation follows from a company key.
        return {'allowed': bool(grant) or (capability == 'graph_reader' and mode == 'company_compatible'),
                'mode': mode, 'revision': revision}
