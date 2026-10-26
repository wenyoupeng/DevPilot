"""Opt-in authenticated live smoke test; never print credentials or raw provider errors."""
import argparse
import getpass
from pathlib import Path
import tempfile
from wen_ai_workspace.ai.providers import invoke, InferenceError

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('provider',choices=['codex','devin','deepseek','zhipu'])
    parser.add_argument('--model',help='模型标识；API Key 使用隐藏输入，不作为命令参数')
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='wen-provider-smoke-') as folder:
        try:
            events=[]
            from wen_ai_workspace.ai.providers import DEFAULTS
            model=args.model or DEFAULTS[args.provider+'_model']
            call=invoke;kwargs={}
            if args.provider in ('deepseek','zhipu'):
                from wen_ai_workspace.ai.chat_completions import invoke_api
                call=invoke_api;kwargs['api_key']=getpass.getpass('API Key (hidden): ').strip()
            value=call(args.provider,model,'仅返回 JSON: {"markdown":"连接正常"}',
                {'type':'object','properties':{'markdown':{'type':'string'}},'required':['markdown'],'additionalProperties':False},
                Path(folder),'/home/agentops/.local/share/codex/0.163.0/package/vendor/x86_64-unknown-linux-musl/bin/codex',
                lambda:False,lambda kind,data:events.append(kind),timeout=90,**kwargs)
            print({'provider':args.provider,'model':model,'ok':bool(value.get('markdown')),'delta_events':events.count('delta')})
        except InferenceError as error:
            print(error.public())
            raise SystemExit(1)
