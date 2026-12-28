"""Compile the same reviewed kernel once or once per integer rule. Never runs supplied code."""
import argparse
import json
from pathlib import Path
import platform
from random import Random
import shutil
import subprocess
import tempfile
from time import perf_counter as clock

from lab import cases, construct, length, rules_from

SOURCE = Path(__file__).resolve().with_name("kernel.cpp")


def make_input(data):
    lines=[str(len(data))]
    for _, pts, dist, near in data:
        lines.append(str(len(pts)))
        lines.extend(" ".join(map(str,row)) for row in dist+near)
    return ("\n".join(lines)+"\n").encode("ascii")


def build(compiler, path, rule):
    cmd=[compiler, "-O3"]
    if Path(compiler).name != "ftlc":
        cmd.append("-std=c++23")
    if rule is not None:
        cmd.extend(["-DFIXED_RULE", *[f"-DCOEF_{x}={v}" for x,v in zip("ABC",rule)]])
    cmd.extend([str(SOURCE), "-o",str(path)])
    p=subprocess.run(cmd, capture_output=True,timeout=45)
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors="replace")[-1600:])


def measure(compiler, mode, rules, data, blob, oracle):
    metrics = dict(build_s=0.0, run_s=0.0, check_s=0.0, matched=0, rules=len(rules),
                   expected=len(data)*len(rules), status="ok")
    with tempfile.TemporaryDirectory() as td:
        app=Path(td)/"runner"
        start=clock()
        try:
            for i,rule in enumerate(rules):
                if i==0 or mode=="per_rule":
                    t=clock()
                    build(compiler,app,None if mode=="once" else rule)
                    metrics["build_s"]+=clock()-t
                t=clock()
                p=subprocess.run([str(app),*map(str,rule)],input=blob,capture_output=True,
                                 timeout=10,check=True)
                metrics["run_s"]+=clock()-t
                t=clock()
                rows=p.stdout.decode("ascii").splitlines()
                if len(rows)!=len(data):
                    raise ValueError("unexpected row count")
                for line,case,ref in zip(rows,data,oracle[rule]):
                    tour=list(map(int,line.split()))
                    length(tour,case[2])
                    if tour!=ref:
                        raise ValueError(f"mismatch {rule} seed {case[0]}")
                    metrics["matched"]+=1
                metrics["check_s"]+=clock()-t
        except (OSError,subprocess.SubprocessError,RuntimeError,ValueError) as exc:
            metrics.update(status="failed",error=str(exc))
        metrics["wall_s"]=clock()-start
    return metrics


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",choices=["g++","clang++","ftlc"],nargs="+",default=["g++","ftlc"])
    p.add_argument("--repeat",type=int,default=1,choices=range(1,11))
    p.add_argument("--limit",type=int,default=24,choices=range(1,65))
    p.add_argument("--rules")
    p.add_argument("--out",default="bench.json")
    a=p.parse_args()
    rules=rules_from(a.rules)[:a.limit]
    data=cases("train")
    blob=make_input(data)
    expected={r:[construct(c,r) for c in data] for r in rules}
    report={"platform":platform.platform(), "python":platform.python_version(),
            "kernel":SOURCE.name,"rules":rules,"split":"train","compilers":{},"runs":[]}
    arms=[]
    for name in dict.fromkeys(a.compiler):
        path=shutil.which(name)
        if not path:
            print(name,"unavailable")
            report["compilers"][name]="unavailable"
            continue
        ver=subprocess.run([path,"--version"],timeout=10,capture_output=True)
        report["compilers"][name]=(ver.stdout+ver.stderr).decode(errors="replace")[:400]
        arms.extend((name,path,mode) for mode in ("once","per_rule"))
    for i in range(a.repeat):
        Random(888+i).shuffle(arms)
        for name,path,mode in arms:
            row=measure(path,mode,rules,data,blob,expected)
            row.update(compiler=name,mode=mode,repetition=i+1)
            print(json.dumps(row,ensure_ascii=False),flush=True)
            report["runs"].append(row)
    Path(a.out).write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    if not arms or any(x["status"]!="ok" for x in report["runs"]):
        raise SystemExit(1)


if __name__=="__main__":
    main()
