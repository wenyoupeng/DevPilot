"""Loopback-only disposable UI QA with a synthetic worker, never production accounts."""
import os
from pathlib import Path
import tempfile
import threading
import time
import uvicorn

if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='wen-ui-preview-') as folder:
        root=Path(folder);(root/'notes').mkdir();(root/'inbox').mkdir()
        os.environ.update(KB_ROOT=str(root/'notes'),KB_INBOX=str(root/'inbox'),KB_STATE=str(root/'state'),
            KB_AI_QUEUE=str(root/'queue'),KB_AUTH_FILE=str(root/'unused.json'),KB_LEGACY_BEARER='0',
            KB_PUBLIC_ORIGIN='http://127.0.0.1:18766')
        from wen_ai_workspace.api import server
        server.store.create_user('qa_admin','Local-QA-Only-2026','admin')
        def worker():
            jobs=server.ai_jobs()
            while True:
                jobs.heartbeat();job=jobs.claim()
                if not job:time.sleep(.3);continue
                jobs.event(job['id'],'stage',{'stage':'answer','provider':'qa-synthetic','model':'fixture','attempt':1})
                content='这是隔离的页面验证回答。\n资料不足，需要补充现场记录。\n'
                for char in content:
                    if jobs.cancelled(job['id']):break
                    jobs.event(job['id'],'delta',{'text':char});time.sleep(.06)
                jobs.finish(job['id'],result={'provider':'qa-synthetic','model':'fixture','markdown':content,
                    'citations':[],'sources':[],'missing_information':['现场记录'],
                    'confidence':{'label':'低','meaning':'证据充分程度，不代表正确率','reasons':['测试资料不足']},
                    'draft':True,'saved':False,'notice':'测试回答，未保存。','attempts':[]})
        threading.Thread(target=worker,daemon=True).start()
        uvicorn.run(server.app,host='127.0.0.1',port=18766,access_log=False,log_level='warning')
