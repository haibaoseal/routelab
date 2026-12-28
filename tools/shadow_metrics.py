"""Paired, restricted waiting times and harm audit on RouteLab trace replays."""
import argparse
import csv
import hashlib
import json
import random
from array import array
from collections import defaultdict
from pathlib import Path


def frac(a, b):
    return round(100*a/b, 6) if b else None


def quantile(x, pct):
    return x[(len(x)*pct+99)//100-1] if x else None


def paired_weeks(weeks):
    """Descriptive stability only. Queue interactions span blocks."""
    pairs = list(weeks)
    rng = random.Random("RouteLab/public-trace/weekly-v1")
    draws = []
    for _ in range(2000):
        b = a = 0
        for __ in pairs:
            baseline, candidate = rng.choice(pairs)
            b += baseline
            a += candidate
        if b:
            draws.append(frac(b-a, b))
    draws.sort()
    return dict(blocks=len(pairs), nonempty_resamples=len(draws),
                wins=sum(x>y for x,y in pairs), losses=sum(x<y for x,y in pairs),
                range95=[draws[int((len(draws)-1)*p)] for p in (0.025,0.975)] if draws else None,
                baseline_then_candidate_s=pairs)


def compare(base, new, meta, blocks=True):
    delta = array('q', (b-a for b,a in zip(base,new,strict=True)))
    harm = sorted(-d for d in delta if d<0)
    saved = sum(delta)
    diff_by_vc = defaultdict(int)
    by_week = [[0,0] for _ in range(1+max(meta["week"]))]
    for b,a,pool,week in zip(base,new,meta["vc"],meta["week"],strict=True):
        diff_by_vc[pool] += b-a
        if blocks:
            by_week[week][0] += b
            by_week[week][1] += a
    return dict(saved_s=saved, saved_pct=frac(saved,sum(base)),
                better=sum(d>0 for d in delta), worse=len(harm), same=delta.count(0),
                harmed_over_1h=sum(d>3600 for d in harm), harmed_p99_s=quantile(harm,99),
                max_harm_s=harm[-1] if harm else 0, harmed_total_s=sum(harm),
                pools_worse=sum(d<0 for d in diff_by_vc.values()),
                pools_better=sum(d>0 for d in diff_by_vc.values()),
                pool_saved_s={str(k):v for k,v in sorted(diff_by_vc.items())},
                week=paired_weeks(by_week) if blocks else None)


def summary(path, mode):
    folder = Path(path)
    info = json.loads((folder/"input.json").read_text("utf8"))
    if hashlib.sha256((folder/"input.txt").read_bytes()).hexdigest()!=info["input_sha256"]:
        raise ValueError("input changed")
    ext = "borrow.gcc" if mode=="borrow" else mode
    chk = "borrow.clang" if mode=="borrow" else mode+".clang"
    for suffix in (".starts",".stats"):
        if (folder/(ext+suffix)).read_bytes()!=(folder/(chk+suffix)).read_bytes():
            raise ValueError("compiler mismatch")
    with (folder/(ext+".stats")).open() as f:
        stats = {}
        for record in csv.DictReader(f, delimiter=" "):
            label=record.pop("policy")
            stats[label]={k:int(v) for k,v in record.items()}
    with (folder/"input.txt").open() as inputs, (folder/(ext+".starts")).open() as f:
        cut, end, count, days=map(int,next(inputs).split())
        for _ in range(days):
            next(inputs)
        names=next(f).split()
        if list(stats)!=names:
            raise ValueError("policy order")
        meta = {k:array('i') for k in ("week","vc")}
        waits={k:array('q') for k in ["history"]+names}
        counts={k:0 for k in waits}
        for job, output in zip(inputs,f,strict=True):
            r=job.split()
            if r[8]!="2":
                continue
            sub=int(r[1])
            meta["week"].append((sub-cut)//604800)
            meta["vc"].append(int(r[0]))
            for k,t in zip(waits, [min(int(r[5]),end),*map(int,output.split())],strict=True):
                if t<sub or t>end:
                    raise ValueError("out of window")
                waits[k].append(t-sub)
                if t==end:
                    counts[k]+=1
    n=info["roles"]["test"]
    if len(waits["history"])!=n:
        raise ValueError("cohort size")
    policies={}
    for name, x in waits.items():
        s=sorted(x)
        total=sum(x)
        policies[name]=dict(total_s=total,mean_s=round(total/n,5),p50_s=quantile(s,50),
            p95_s=quantile(s,95),p99_s=quantile(s,99),max_s=s[-1],not_started=counts[name],
            immediate=s.count(0),telemetry=stats.get(name))
    if mode=="borrow":
        pairs=[("fit_0",k) for k in names]
        pairs += [(f"fit_{b}",f"k2_{b}") for b in (1,2,5,10,20)]
        pairs += [(f"sjf_{b}",f"k2_{b}") for b in (0,1,2,5,10,20)]
    else:
        pairs=[(b,"guard_k2") for b in ("easy","fit","guard_sjf","coarse_k2","k2")]
        pairs += [(b,"k2") for b in ("fit","sjf")]
        pairs += [("fit","sjf"),("fit","easy")]
    contrasts={f"{a}_vs_{b}":compare(waits[b],waits[a],meta,mode!="borrow" or a in ("fit_5","k2_5"))
               for b,a in pairs}
    result=dict(dataset=info["dataset"],mode=mode,n=n,policies=policies,contrasts=contrasts)
    (folder/(mode+".json")).write_text(json.dumps(result,indent=2,sort_keys=True)+"\n",encoding="utf8")
    print(folder.name,mode,n,{k:round(v["total_s"]/3600,1) for k,v in policies.items()},flush=True)
    return result


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("folder",nargs="+",type=Path)
    p.add_argument("--modes",nargs="+",choices=["partition","pooled","borrow"],default=["partition"])
    args=p.parse_args()
    for path in args.folder:
        for mode in args.modes:
            summary(path,mode)
