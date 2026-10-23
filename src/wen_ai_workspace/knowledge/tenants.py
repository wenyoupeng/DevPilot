"""Explicit company authorization, strict write schema and expiring preview receipts."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from wen_ai_workspace.knowledge.core import Knowledge, parts

DEFAULT='中国旅游集团'

def segment(value):
    if not isinstance(value,str) or not value.strip() or value!=value.strip() or len(value)>60:
        raise ValueError('无效公司或项目名称')
    if len(parts(value,directory=True))!=1:raise ValueError('名称不能包含路径')
    if any(__import__('unicodedata').category(c).startswith('C') for c in value):raise ValueError('名称不能包含隐藏字符')
    return value

class Tenants:
    def __init__(self,store,root,inbox,state,legacy_check=lambda:False, company_check=lambda:None):
        self.store,self.root,self.inbox,self.state=store,Path(root),Path(inbox),Path(state)
        self.legacy_check=legacy_check
        self.company_check=company_check
        self.path=self.state/'previews.sqlite3'
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY,owner TEXT,company TEXT,path TEXT,digest TEXT,original TEXT,expires REAL,result TEXT)')
        self.path.chmod(0o600)

    def db(self):return sqlite3.connect(self.path,timeout=5)

    def scope(self,owner,company=''):
        bound=self.company_check()
        if bound:
            if company and company!=bound:raise ValueError('Key 不属于此公司')
            company=bound
        if not company:
            choices=self.store.companies(owner)
            if self.legacy_check():company=DEFAULT
            elif len(choices)==1:company=choices[0]['name']
            else:raise ValueError('请明确选择knowledge_path，不能跨公司猜测')
        company=segment(company)
        # Legacy bearer is test/migration-only, restricted to the original company.
        if self.legacy_check() and company==DEFAULT and os.environ.get('KB_LEGACY_BEARER')=='1':
            info=next(c for c in self.store.companies() if c['name']==DEFAULT)
        else:info=self.store.company(owner,company)
        root=self.root if company==DEFAULT else self.root.parent/company
        return company,info,Knowledge(root,self.state,enforce_quota=False,
            allowed_projects=set(info['projects'].values()),shared_read=True)

    def authorize_write(self,owner,company,path):
        company,info,_=self.scope(owner,company)
        p=parts(path)
        if p==['00-知识库首页.md']:
            return company
        if len(p)<3 or p[0]!='项目' or p[1] not in set(info['projects'].values()):
            raise ValueError('仅可写入当前公司已登记项目')
        return company

    def incoming(self,company):
        # Provisioning is performed by the isolated import/export bridge, not arbitrary paths.
        return Knowledge(self.inbox/company,self.state)

    def publish(self):
        target=self.inbox/'.companies.json'
        data=json.dumps(self.store.companies(),ensure_ascii=False).encode()
        temporary=self.inbox/('.companies-'+secrets.token_hex(8))
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640)
        with os.fdopen(fd,'wb') as f:f.write(data)
        os.replace(temporary,target)

    @staticmethod
    def validate(info,path,content):
        p=parts(path)
        if not isinstance(content,str) or len(content.encode())>512*1024:raise ValueError('内容过长或格式无效')
        from wen_ai_workspace.sync.engine import sensitive_text
        if sensitive_text(content):raise ValueError('内容疑似包含凭据或未脱敏信息，请本地检查')
        if p==['00-知识库首页.md']:
            return
        projects=set(info['projects'].values())
        if len(p)<3 or p[0]!='项目' or p[1] not in projects:raise ValueError('仅可写入当前公司已登记项目')
        if p[2]=='项目说明.md' and len(p)==3:kind='project-spec'
        elif len(p)==4 and p[2] in {'故障案例','需求规格'}:kind='bug' if p[2]=='故障案例' else 'requirement'
        else:raise ValueError('仅支持项目说明、故障案例和需求规格，不能创建其他知识结构')
        if not content.startswith('---\n') or '\n---\n' not in content[4:]:raise ValueError('需要Markdown YAML元数据')
        header=content.split('\n---\n',1)[0][4:]
        meta={}
        for line in header.splitlines():
            if ':' in line:
                k,v=line.split(':',1);meta[k.strip()]=v.strip().strip('"\'')
        if meta.get('project')!=p[1] or meta.get('type')!=kind:raise ValueError('项目或文档类型与目标路径不一致')
        if kind=='bug':
            if not meta.get('title','').strip():raise ValueError('缺少案例标题')
            if meta.get('status') not in {'resolved','已解决'}:raise ValueError('正式故障案例必须已解决并验证')
            for heading in ['现象','根因','排查步骤','解决方案','验证结果','适用范围','来源']:
                match=re.search(r'^## '+heading+r'\s*\n(.+?)(?=^## |\Z)',content,re.M|re.S)
                if not match or not match[1].strip() or match[1].strip() in {'待补充','未知','无','未验证'}:raise ValueError('缺少有效章节：'+heading)
        for field in (['created','updated'] if kind=='bug' else ['updated']):
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',meta.get(field,'')):raise ValueError('需要有效的updated日期')
            try:__import__('datetime').date.fromisoformat(meta[field])
            except ValueError:raise ValueError('日期不存在') from None

    def preview(self,owner,company,path,content,original=''):
        if not isinstance(original,str) or (original and not re.fullmatch('[a-f0-9]{64}',original)):raise ValueError('无效原文版本')
        company,info,kb=self.scope(owner,company);self.validate(info,path,content)
        result=kb.preview(path,content)
        if original and result['expected_sha256']!=original:raise ValueError('原文已改变，请重新读取')
        if result['expected_sha256'] and not original:raise ValueError('已有文档需要提供原文SHA256并提交修改建议')
        title=re.search(r'^title:\s*(.+)$',content,re.M)
        path_parts=parts(path)
        project=path_parts[1] if len(path_parts)>1 and path_parts[0]=='项目' else ''
        related=kb.search((title[1] if title else Path(path).stem)[:200],3,project=project)
        result['related_notes']=related['matches']
        if not original:
            for old in kb._notes():
                if old!=path and hashlib.sha256(kb.raw(old)).digest()==hashlib.sha256(content.encode()).digest():raise ValueError('已有相同内容，请读取原文并提出修改建议')
        receipt=secrets.token_hex(24)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM receipts WHERE expires<? AND result IS NULL',(time.time(),))
            db.execute('DELETE FROM receipts WHERE expires<?',(time.time()-30*86400,))
            if db.execute('SELECT count(*) FROM receipts WHERE owner=? AND company=? AND result IS NULL',(owner,company)).fetchone()[0]>=30:raise ValueError('当前账号预览过多，请等待过期后重试')
            db.execute('INSERT INTO receipts VALUES(?,?,?,?,?,?,?,NULL)',(receipt,owner,company,path,hashlib.sha256(content.encode()).hexdigest(),original,time.time()+900))
        result.update(preview_id=receipt,knowledge_path=company,mode='proposal' if original else 'create',expires_in=900,
                      notice='预览编号只校验内容一致性，不代表用户已同意；须展示预览并获得明确确认。')
        return result

    def save(self,owner,company,path,content,preview_id,original=''):
        if not isinstance(preview_id,str) or not re.fullmatch('[a-f0-9]{48}',preview_id):raise ValueError('缺少有效预览编号')
        self.authorize_write(owner,company,path)
        company,info,kb=self.scope(owner,company);self.validate(info,path,content)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM receipts WHERE id=?',(preview_id,)).fetchone()
            if not row or row[1:6]!=(owner,company,path,hashlib.sha256(content.encode()).hexdigest(),original):raise ValueError('缺少匹配的预览，请先预览并确认')
            if row[7]:return json.loads(row[7])
            if row[6]<time.time():raise ValueError('预览已过期，请重新预览')
            incoming=self.incoming(company)
            if original:
                if hashlib.sha256(kb.raw(path)).hexdigest()!=original:raise ValueError('原文已改变，请重新读取和预览')
                destination='MCP收件箱/待审稿/'+preview_id+'.md'
                body='---\noriginal_path: '+json.dumps(path,ensure_ascii=False)+'\noriginal_sha256: '+original+'\nstatus: pending_review\n---\n\n'+content
            else:
                try:kb.raw(path)
                except FileNotFoundError:pass
                else:
                    if kb.raw(path)!=content.encode():raise ValueError('原文已存在，请提交修改建议')
                    result={'path':path,'status':'already_present','knowledge_path':company,'preview_id':preview_id}
                    db.execute('UPDATE receipts SET result=? WHERE id=?',(json.dumps(result,ensure_ascii=False),preview_id))
                    return result
                destination,body=path,content
            envelope={'operation':'proposal' if original else 'create','requested_path':path,'preview_id':preview_id,
                      'original_sha256':original,'content_sha256':hashlib.sha256(content.encode()).hexdigest()}
            packet='<!-- WEN_KB_SUBMISSION '+json.dumps(envelope,ensure_ascii=False)+' -->\n'+content
            queued='MCP收件箱/提交/'+preview_id+'.md'
            with incoming.locked():
                try:result=incoming.save(queued,packet)
                except (FileExistsError,ValueError):
                    if incoming.raw(queued)!=packet.encode():raise ValueError('收件箱已存在不同内容，未覆盖')
                    result={'path':queued,'sha256':hashlib.sha256(packet.encode()).hexdigest()}
            result['target_path']=destination
            result.update(status='queued',knowledge_path=company,original_path=path,preview_id=preview_id,
                          notice='已提交收件箱；尚不代表已入库或已推送Gitee。')
            db.execute('UPDATE receipts SET result=? WHERE id=?',(json.dumps(result,ensure_ascii=False),preview_id))
        return result
