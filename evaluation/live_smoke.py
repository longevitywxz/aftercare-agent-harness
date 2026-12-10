import json, sys, os, time, hashlib
from pathlib import Path
from evaluation.live_budget import ROOT, key, reserve, summary, initialize
import argparse
parser=argparse.ArgumentParser(description="Paid frozen-case smoke evaluation; no requests without --execute")
parser.add_argument("--execute",action="store_true")
args=parser.parse_args()
if not args.execute: parser.error("Pass --execute only after configuring a provider key and understanding request costs")
initialize()
project=ROOT
os.chdir(project);sys.path.insert(0,str(project))
from backend.knowledge import checks
from backend.config import Settings
from backend.infra.providers import Provider
from evaluation.compare_devices import HarnessRun, FIXTURE
from evaluation.paper_memory import seed, FIXTURE as MEMORY_FIXTURE
from backend.contracts import CreateTicket, CheckUpdate
original=Provider.post
def counted(self,url,payload,**kwargs):
    reserve('aftercare',kwargs.get('service','chat'))
    return original(self,url,payload,**kwargs)
Provider.post=counted
settings=Settings(model_mode='live',workflow_variant='two',model_key=key(),provider_requests_allowed=True,max_model_calls=8,max_attempts=1,paper_memory_mode='wiki')
label=os.getenv('P2_RUN_LABEL','before')
folder=ROOT/'runs'/('p2-live' if label=='before' else 'p2-live-'+label);folder.mkdir(exist_ok=True)
all_cases=json.loads(FIXTURE.read_bytes());chosen=[c for c in all_cases if c['id'] in {'L01','L07','L11','P01','P07','P11'}]
# Freeze before any dispatch. Additional check-policy case uses user-confirmed facts.
(folder/'frozen-cases.json').write_text(json.dumps(chosen,ensure_ascii=False,indent=2),'utf-8')
runner=HarnessRun(folder,settings);results=[]
try:
    for case in chosen:
        before=summary()['requests']
        try:
            raw=runner.run(case)
            (folder/(case['id']+'.json')).write_text(json.dumps(raw,ensure_ascii=False,indent=2,default=str),'utf-8')
            row={'id':case['id'],'expectedMode':case['mode'],'expectedTopic':case['topic'],'status':raw['status'],'observedTopic':raw['topic'],'checks':raw['correct'],'passed':raw['correct']['all'],'wallMs':raw['wallMs'],'requests':summary()['requests']-before}
        except Exception as exc:
            row={'id':case['id'],'passed':False,'errorType':type(exc).__name__,'requests':summary()['requests']-before}
        results.append(row);print(json.dumps(row,ensure_ascii=True),flush=True)
        (folder/'results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),'utf-8')
    seed(runner,json.loads(MEMORY_FIXTURE.read_bytes()))
    d=runner.service.create(1,CreateTicket(title='纸张尺寸不匹配',description='屏幕提示纸张尺寸不匹配。纸盒菜单和实际装纸尺寸已核实正确，本次打印任务的纸张选项还没有看。',deviceFamily='printer',deviceModel='HL-L2460DW',connectionType='wifi',requestId='confirmed-live'))
    checks.save(runner.service,d['ticket']['id'],1,CheckUpdate(requestId='facts-live',expectedVersion=1,checks={'tray_size':'confirmed','actual_paper':'confirmed'}))
    before=summary()['requests'];raw=runner.analyze(d['ticket']['id'])
    (folder/'confirmed.json').write_text(json.dumps(raw,ensure_ascii=False,indent=2,default=str),'utf-8')
    actions=[x['action'] for x in (raw.get('plan') or {}).get('historyChecks',[])]
    row={'id':'C01','expected':'Only pending task-size history check; no repeated confirmed checks','status':raw['status'],'historyActions':actions,'noConfirmedRepeat':all(checks.allowed_action(a,{'tray_size':'confirmed','actual_paper':'confirmed'}) for a in actions),'pendingActionIncluded':checks.CHECKS['job_size'] in actions,'requests':summary()['requests']-before}
    row['passed']=row['noConfirmedRepeat'] and row['pendingActionIncluded'] and raw['status']=='COMPLETED';results.append(row);print(json.dumps(row,ensure_ascii=True),flush=True)
finally:
    runner.close()
public={'date':'2026-12-10','mode':'real-qwen-plus','corpus':'frozen synthetic device cases + 9 approved synthetic history records','pass':sum(r['passed'] for r in results),'total':len(results),'scoring':'Existing deterministic task checks; not independent human quality score. C01 additionally checks exact known action necessity.','results':results,'ledger':summary()}
(folder/'report.json').write_text(json.dumps(public,ensure_ascii=False,indent=2),'utf-8')
print(json.dumps({'finished':True,'pass':public['pass'],'total':public['total'],'ledger':summary()}),flush=True)
