"""Offline drop-in policy exporter. Standard library only. No compiler required for emit."""
from pathlib import Path
import argparse
import ctypes
import hashlib
import json
import shutil
import statistics
import subprocess

TEMPLATE = Path(__file__).resolve().parent / "policy_cpp17"
DEFAULT = {"core":2, "guards":[], "locked":False}


def validate(obj):
    if not isinstance(obj,dict) or set(obj) != set(DEFAULT) or obj["locked"] is not False:
        raise ValueError("locked or unknown policy schema")
    if type(obj["core"]) is not int or obj["core"] not in (0,1,2,4):
        raise ValueError("invalid coefficient")
    guards = obj["guards"]
    if not isinstance(guards,list) or len(guards)>=6:
        raise ValueError("guard shell full, consolidate before export")
    used=set()
    for guard in guards:
        if not isinstance(guard,list) or len(guard)!=3 or not all(type(v) is int for v in guard):
            raise ValueError("expected [feature,side,k]")
        g,b,k=guard
        if g not in range(6) or b not in (0,1) or k not in (0,1,2,4) or (g,b) in used or k==obj["core"]:
            raise ValueError("invalid or shadowed guard")
        used.add((g,b))
    return obj


def source(obj):
    validate(obj)
    body=[]
    for i,(g,side,k) in enumerate(obj["guards"]):
        keyword="if" if not i else "else if"
        negation="" if side else "!"
        body.append(f"    {keyword} ({negation}flags[{g}]) {{ k = {k}; if (hit) *hit = {i}; }}")
    template=(TEMPLATE/"rl_policy.cpp.in").read_text(encoding="utf8")
    return template.replace("@CORE@",str(obj["core"])).replace("@GUARDS@","\n".join(body))


def write(path,x):
    with path.open("x",encoding="utf8") as out:
        json.dump(x,out,indent=2,sort_keys=True,allow_nan=False)
        out.write("\n")


def emit(dest,obj):
    src=source(obj)
    dest.mkdir()
    for name in ("rl_policy.h","check.cpp"):
        shutil.copyfile(TEMPLATE/name,dest/name)
    (dest/"rl_policy.cpp").write_text(src,encoding="ascii",newline="\n")
    write(dest/"model.json",obj)


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


class Job(ctypes.Structure):
    _fields_=[("p",ctypes.c_int64),("d",ctypes.c_int64),("w",ctypes.c_int64)]


def verify(dll,model,cases):
    pick=dll.rl_pick
    pick.argtypes=[ctypes.POINTER(Job),ctypes.c_int,ctypes.c_int64,ctypes.POINTER(ctypes.c_int)]
    pick.restype=ctypes.c_int
    total=hits=decisions=0
    for record in cases:
        raw=record["jobs"]
        left=list(range(len(raw)))
        elapsed=wt=0
        order=[]
        buf=(Job*len(raw))()
        while left:
            elapsed=max(elapsed,min(raw[j][1] for j in left))
            ready=[j for j in left if raw[j][1]<=elapsed]
            late=soon=total_w=peak=urgent=0
            for i,j in enumerate(ready):
                _,_,p,d,w=raw[j]
                buf[i]=Job(p,d,w)
                slack=d-elapsed-p
                if slack<=0:
                    late+=1
                    urgent+=w
                soon+=int(slack<=p)
                peak=max(peak,w)
                total_w+=w
            n=len(ready)
            flags=[n>=8, late>0, 4*late>=n, 2*soon>=n, peak*n>=2*total_w, 3*urgent>=total_w]
            guard=-1
            k=model["core"]
            if n>1:
                decisions+=1
                for i,(g,side,h) in enumerate(model["guards"]):
                    if flags[g]==side:
                        k=h
                        guard=i
                        hits+=1
                        break
            best=0
            for i,j in enumerate(ready):
                _,_,p,d,w=raw[j]
                den=p+k*max(0,d-elapsed-p)
                if i:
                    delta=(w*div-w0*den) or (w*p0-w0*p) or (d0-d)
                    if delta<=0:
                        continue
                best,div,w0,p0,d0=i,den,w,p,d
            hit=ctypes.c_int(-1)
            actual=pick(buf,n,elapsed,ctypes.byref(hit))
            if actual!=best or hit.value!=guard:
                raise ValueError("native action mismatch")
            j=ready[actual]
            order.append(j)
            left.remove(j)
            elapsed+=p0
            wt+=w0*max(0,elapsed-d0)
            total+=1
        if model==DEFAULT and [wt,order]!=record["expected"]["base"]:
            raise ValueError("C++17 vs FTLC reference schedule mismatch")
    return dict(cases=len(cases),actions=total,choices=decisions,hits=hits,
                over_trigger_limit=hits*100>15*decisions,ftlc_reference=model==DEFAULT)


def build(dest,obj,reference):
    cases=json.loads(reference.read_bytes())["examples"]
    if not cases:
        raise ValueError("empty validation")
    result=dict(reference=digest(reference),model=obj,compilers={})
    for exe,tag in (("g++","gcc"),("clang++","clang")):
        def run(args):
            return subprocess.run(args,cwd=dest,check=True,capture_output=True,text=True,timeout=90).stdout
        flags=[exe,"-std=c++17","-O3","-pedantic-errors","-Wall","-Wextra","-Werror"]
        lib="libroute_"+tag+".so"
        binary="test_"+tag
        link=["-shared","-fPIC","-Wl,--as-needed","-Wl,-z,defs"]
        run(flags+link+["rl_policy.cpp","-o",lib])
        tags=run(["readelf","-d",lib])
        if "(NEEDED)" in tags:
            raise ValueError("unexpected runtime dependency")
        run(flags+["rl_policy.cpp","check.cpp","-o",binary])
        samples={8:[],32:[],100:[]}
        for _ in range(7):
            for line in run(["./"+binary]).splitlines():
                count,nanos,checksum=map(int,line.split())
                if checksum<=0:
                    raise ValueError("benchmark check")
                samples[count].append(nanos/100000)
        checks=verify(ctypes.CDLL(str(dest.resolve()/lib)),obj,cases)
        result["compilers"][tag]=dict(version=run([exe,"--version"]).splitlines()[0],flags=flags,
                 shared_flags=link,needed=[],replay=checks, ns_per_call=samples,median_ns={k:statistics.median(v) for k,v in samples.items()})
    result["files"]={p.name:digest(p) for p in dest.iterdir() if p.is_file()}
    write(dest/"validation.json",result)
    for tag,x in result["compilers"].items():
        print(tag,x["replay"],x["median_ns"])


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output",type=Path)
    cli.add_argument("--model",type=Path)
    cli.add_argument("--build-and-check",type=Path,metavar="REFERENCE_JSON")
    args=cli.parse_args()
    if not __debug__:
        cli.error("use standard Python without -O")
    policy=json.loads(args.model.read_bytes()) if args.model else DEFAULT
    emit(args.output,policy)
    if args.build_and_check:
        build(args.output,policy,args.build_and_check)
