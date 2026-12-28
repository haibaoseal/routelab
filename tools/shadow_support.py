"""What part of measured wait is unavoidably imposed by the quota calendar?"""
import argparse
from bisect import bisect_right
from collections import defaultdict
import json
from pathlib import Path


def earliest(t, units, clocks, cap, end):
    i=bisect_right(clocks,t)-1
    if i<0 or t>=end:
        raise ValueError("outside active calendar")
    if cap[i]>=units:
        return t
    return next((clocks[j] for j in range(i+1,len(clocks)) if cap[j]>=units),end)


def analyze(folder):
    info=json.loads((folder/"input.json").read_text("utf8"))
    with (folder/"input.txt").open() as f, (folder/"partition.starts").open() as g:
        cut,end,m,n=map(int,next(f).split())
        dates=[list(map(int,next(f).split())) for _ in range(n)]
        clocks=[r[0] for r in dates]
        capacity=[[r[2+i] for r in dates] for i in range(m)]
        names=next(g).split()
        observed=[defaultdict(int) for _ in range(m)]
        output=[defaultdict(int) for _ in range(m)]
        for row, starts in zip(f,g,strict=True):
            v,t,u,p,w,a,r,k,role=map(int,row.split()[:9])
            hist=min(end,a)
            if a<end:
                observed[v][max(cut,a)]+=u
                observed[v][min(end,a+r)]-=u
            if role!=2:
                continue
            d=output[v]
            d["n"]+=1
            d["history_s"]+=hist-t
            possible=earliest(t,u,clocks,capacity[v],end)
            d["floor_s"]+=possible-t
            d["blocked_arrival"]+=possible>t
            d["never_fits"]+=possible==end
            d["history_earlier_than_floor"]+=hist<possible
            d["floor_gap_s"]+=max(0,possible-hist)
            for tag, start in zip(names,map(int,starts.split()),strict=True):
                if start<possible:
                    raise ValueError("scheduled before possible")
                d[tag+"_s"]+=start-t
                d[tag+"_pending"]+=start==end
        for i,d in enumerate(output):
            timeline=observed[i]
            times=sorted(set(timeline).union(clocks,{end}))
            busy=0
            for t,next_t in zip(times,times[1:]):
                busy+=timeline[t]
                limit=capacity[i][bisect_right(clocks,t)-1]
                d["overlap_slot_s"]+=max(0,busy-limit)*(next_t-t)
            d["constant"]=int(len(set(capacity[i]))==1)
            d["clean"]=int(d["overlap_slot_s"]==0)
    def aggregate(p):
        sel=[d for d in output if d["n"] and p(d)]
        out={k:sum(d[k] for d in sel) for k in set().union(*output) if k not in ("constant","clean")}
        out["pools"]=len(sel)
        return out
    result=dict(all=aggregate(lambda d:True),compatible=aggregate(lambda d:d["clean"]),
                stable=aggregate(lambda d:d["constant"] and d["clean"]),
                per_pool=dict(zip(info["pool_ids"],output)))
    (folder/"support.json").write_text(json.dumps(result,indent=2,sort_keys=True)+"\n",encoding="utf8")
    for k in ("all","compatible","stable"):
        d=result[k]
        print(folder.name,k,d["n"],d["pools"],d["history_earlier_than_floor"],d["never_fits"],
              *(round(d[x+"_s"]/3600,2) for x in ("history","floor","fit","sjf","k2","guard_k2")))
    return result


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("folder",type=Path,nargs="+")
    for folder in p.parse_args().folder:
        analyze(folder)
