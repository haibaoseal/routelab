"""Training only. Intervene on one decision, then resume the same rule."""
import argparse
import json
from pathlib import Path
from lab import NN, cases, construct, gain_pct, length, rules_from


def fork(case,rule):
    seed,_,d,neighbors=case
    route=construct(case,rule)
    ref=construct(case,NN)
    raw=length(route,d)
    length_ref=length(ref,d)
    deviations=[]
    for i in range(1,len(route)-1):
        j=route[i-1]
        near=min(route[i:],key=lambda k:(d[j][k],k))
        if near==route[i]:
            continue
        changed=route[:i]+[near]
        while len(changed)<len(route):
            remaining=[k for k in range(len(route)) if k not in changed]
            def score(k):
                first=d[changed[-1]][k]
                e=next((d[k][v] for v in neighbors[k] if v in remaining),0)
                return 16*first+rule[0]*d[k][0]+rule[1]*e+rule[2]*min(first,e)
            changed.append(min(remaining,key=score))
        delta=raw-length(changed,d)
        deviations.append(dict(step=i,at=j,original=route[i],alternate=near,
                             saved=delta,original_leg=d[j][route[i]],alternate_leg=d[j][near]))
    return dict(seed=seed,rule=list(rule),length=raw,nn_length=length_ref,
                gain_pct=gain_pct(length_ref,raw),first=deviations[0] if deviations else None,
                best=max(deviations,key=lambda e:e["saved"],default=None))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rules",help="use first rule of a validated file")
    p.add_argument("--out",default="feedback.json")
    a=p.parse_args()
    rule=rules_from(a.rules)[0] if a.rules else (-4,-8,0)
    rows=sorted((fork(c,rule) for c in cases("train")),key=lambda r:r["gain_pct"])
    Path(a.out).write_text(json.dumps(rows,indent=2)+"\n",encoding="utf8")
    print(json.dumps(rows[0],indent=2))
