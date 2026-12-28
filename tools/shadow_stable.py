"""Retrospective transport check on independently isolated, constant-quota VCs."""
import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path

if __package__:
    from . import shadow_check as audit, shadow_check_borrow as debt, shadow_metrics as metrics
else:
    import shadow_check as audit, shadow_check_borrow as debt, shadow_metrics as metrics


def restrict(src, dst, source_folder=None):
    meta, days, jobs = audit.world(src)
    audit.check_sources(source_folder or src,meta,days)
    support=json.loads((src/"support.json").read_text("utf8"))
    ids={i:name for i,name in enumerate(meta["pool_ids"])
         if all(support["per_pool"][name][k] for k in ("n","constant","clean"))}
    if not ids:
        raise ValueError("no compatible VC")
    index={v:i for i,v in enumerate(ids)}
    caps=[days[0][2+i] for i in ids]
    audit.require(min(caps)>0 and all([r[2+i] for i in ids]==caps for r in days),"nonconstant")
    dst.mkdir(parents=True,exist_ok=True)
    roles=Counter()
    with (src/"input.txt").open() as f,(dst/"input.txt").open("w",encoding="ascii",newline="\n") as out:
        print(meta["cut"],meta["end"],len(ids),1,file=out)
        print(meta["cut"],sum(caps),*caps,file=out)
        for _ in range(len(days)+1):
            next(f)
        for row,job in zip(f,jobs,strict=True):
            if job.pool in ids:
                roles[("live","pending","test")[job.role]]+=1
                print(index[job.pool],row.split(" ",1)[1].strip(),file=out)
    local=dict(dataset=src.name,cut=meta["cut"],end=meta["end"],pool_ids=list(ids.values()),
               input_sha256=audit.sha(dst/"input.txt"),parent_sha256=meta["input_sha256"],
               roles=roles,capacity=sum(caps),selection="ex post constant, zero excess, positive test volume")
    (dst/"input.json").write_text(json.dumps(local,indent=2)+"\n",encoding="utf8")
    return support["stable"]


def run(src, dst, apps, source_folder=None):
    expected=restrict(src,dst,source_folder)
    meta,rows,jobs=audit.world(dst)
    report=audit.sweep(meta["cut"],meta["end"],rows,jobs)
    audit.require(report["excess_slot_s"]==0 and report["test_wait_s"]==expected["history_s"],
                  "historical support violated")
    for tool in ("gcc","clang"):
        subprocess.run([str((apps/("borrow-"+tool)).resolve()),str(dst/"input.txt"),
                        str(dst/("borrow."+tool))],check=True)
    digests,stats,columns=debt.outputs(dst,len(jobs))
    baseline={}
    with (src/"input.txt").open() as f, (src/"partition.starts").open() as g:
        for _ in range(int(next(f).split()[-1])):
            next(f)
        keys=next(g).split()
        selected={j.key for j in jobs}
        for row,s in zip(f,g,strict=True):
            key=int(row.split()[7])
            if key in selected:
                baseline[key]=dict(zip(keys,map(int,s.split()),strict=True))
    outcomes={}
    for name,starts in columns.items():
        policy,percent=name.split("_")
        if int(percent)==0:
            audit.require(all(t==baseline[job.key][policy] for job,t in zip(jobs,starts,strict=True)),
                          "no borrowing must reproduce original starts")
        x=debt.sweep(meta["cut"],meta["end"],rows,jobs,starts,int(percent))
        debt.compare(x,stats[name])
        audit.require(x["budget_overhang_gpu_s"]==x["total_overhang_gpu_s"]==0,"overflow")
        outcomes[name]=x
    m=metrics.summary(dst,"borrow")
    audit.require(all(x["test_wait_s"]==m["policies"][k]["total_s"] for k,x in outcomes.items()),
                  "metric mismatch")
    results=dict(history=report,checks=outcomes,sha256=digests,compiler_outputs_equal=True,
                 matches_no_borrowing=True,zero_overhang=True)
    (dst/"validation.json").write_text(json.dumps(results,indent=2)+"\n",encoding="utf8")


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("folder",type=Path,nargs="+")
    cli.add_argument("--out",type=Path,required=True)
    cli.add_argument("--apps",type=Path,required=True)
    args=cli.parse_args()
    for src in args.folder:
        run(src,args.out/src.name,args.apps)
