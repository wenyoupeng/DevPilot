"""Opt-in live fallback/continued-question/report smoke using synthetic documents only."""
import json
from pathlib import Path
import tempfile
from wen_ai_workspace.ai.jobs import Jobs
from wen_ai_workspace.ai.providers import Router, InferenceError, invoke
from wen_ai_workspace.ai.worker import process_job, POLICY
from wen_ai_workspace.knowledge.core import Knowledge
from wen_ai_workspace.knowledge.context import retrieve_context, source_versions
from wen_ai_workspace.knowledge.retrieval import RETRIEVAL_DEFAULTS

if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='wen-takeover-smoke-') as folder:
        root=Path(folder); notes=root/'notes';notes.mkdir()
        (notes/'排障.md').write_text('# 连接池排障\n先检查活动连接数，再检查连接是否及时释放。\n2026-10-21：完成连接池监控检查，发现两处连接未释放并修复。\n',encoding='utf-8')
        jobs=Jobs(root/'queue');kb=Knowledge(notes,root/'state')
        first=jobs.submit('qa_smoke','ask',question='连接池异常怎么排查？')
        def primary_quota(provider,*args,**kwargs):
            if provider=='codex':raise InferenceError('UsageLimitExceeded: synthetic fault injection','codex',1)
            return invoke(provider,*args,**kwargs)
        for number,description in [(1,'quota_to_devin_query'),(2,'continued_question'),(3,'daily_draft')]:
            if number==2:
                submitted=jobs.submit('qa_smoke','ask',question='上一轮说的第二步，请具体解释',conversation_id=first['conversation_id'])
            elif number==3:
                # The production per-minute limit is respected: this is the third task.
                submitted=jobs.submit('qa_smoke','daily',start_date='2026-10-21',end_date='2026-10-21',
                    work_notes='完成连接池监控检查，发现两处连接未释放并修复。',conversation_id=first['conversation_id'])
            else:submitted=first
            job=jobs.claim();router=Router(jobs,job,root,'unused',POLICY,call=primary_quota)
            result=process_job(job,root,'unused',infer=router,
                retrieve=lambda _,query:retrieve_context(kb,query,dict(RETRIEVAL_DEFAULTS,coverage_floor=0)),
                validate=lambda _,sources:source_versions(kb,sources))
            result.update(provider=router.provider,model=router.config[router.provider+'_model'],attempts=router.attempts)
            jobs.finish(job['id'],result=result)
            assert result['provider']=='devin' and result['citations'], 'Missing grounded fallback result'
            assert not result['saved']
            with jobs.db() as db:
                deltas=db.execute("SELECT count(*) FROM events WHERE job_id=? AND kind='delta'",(job['id'],)).fetchone()[0]
            assert deltas>0
            print(json.dumps({'scenario':description,'provider':result['provider'],'model':result['model'],
                'citations':len(result['citations']),'delta_events':deltas,'confidence':result['confidence']['level'],
                'history_turns':len(json.loads(job['context'])),'saved':result['saved']},ensure_ascii=False),flush=True)
