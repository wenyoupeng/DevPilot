"""Opt-in authenticated live smoke test; never print credentials or raw provider errors."""
import argparse
from pathlib import Path
import tempfile
from wen_ai_workspace.ai.providers import invoke, InferenceError

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('provider',choices=['codex','devin'])
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='wen-provider-smoke-') as folder:
        try:
            events=[]
            model='gpt-6-luna' if args.provider=='codex' else 'swe-2-high'
            value=invoke(args.provider,model,'仅返回 JSON: {"markdown":"连接正常"}',
                {'type':'object','properties':{'markdown':{'type':'string'}},'required':['markdown'],'additionalProperties':False},
                Path(folder),'/home/agentops/.local/share/codex/0.163.0/package/vendor/x86_64-unknown-linux-musl/bin/codex',
                lambda:False,lambda kind,data:events.append(kind),timeout=90)
            print({'provider':args.provider,'model':model,'ok':bool(value.get('markdown')),'delta_events':events.count('delta')})
        except InferenceError as error:
            print(error.public())
            raise SystemExit(1)
