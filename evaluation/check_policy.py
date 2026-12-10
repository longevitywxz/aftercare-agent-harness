"""Exhaustive policy check, not a model benchmark or repair-success measure."""
import itertools, json
from pathlib import Path
from backend.knowledge.checks import CHECKS, allowed_action


def main():
    keys=list(CHECKS);rows=[]
    for completed in itertools.product((False,True),repeat=3):
        facts={key:'confirmed' if done else 'pending' for key,done in zip(keys,completed)}
        for proposed in itertools.product((False,True),repeat=3):
            actions=[CHECKS[key] for key,picked in zip(keys,proposed) if picked]
            before=sum(facts[key]=='confirmed' and CHECKS[key] in actions for key in keys)
            final=[a for a in actions if allowed_action(a,facts)]
            after=sum(facts[key]=='confirmed' and CHECKS[key] in final for key in keys)
            # Pending proposals must be preserved; this policy never adds missing actions.
            assert all(CHECKS[key] in final for key in keys if facts[key]=='pending' and CHECKS[key] in actions)
            assert after==0
            rows.append({'confirmed':facts,'proposed':actions,'accepted':final,'redundantBefore':before,'redundantAfter':after})
    out=Path('reports');out.mkdir(exist_ok=True)
    summary={'kind':'exhaustive-deterministic-policy','cases':len(rows),
             'redundantActionsBefore':sum(r['redundantBefore'] for r in rows),
             'redundantActionsAfter':sum(r['redundantAfter'] for r in rows),
             'pendingProposalsPreserved':True,'modelCalls':0,
             'limits':'3 known approved action identities; user confirms facts explicitly. No automatic natural-language fact extraction, omission repair or model quality claim.'}
    (out/'check-policy.json').write_text(json.dumps({'summary':summary,'cases':rows},ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False))
if __name__=='__main__':main()
