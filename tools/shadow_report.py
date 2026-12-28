"""Join independently checked tables. Render the local read-only decision explorer."""
import argparse
import csv
import json
from pathlib import Path

NAMES=dict(kth="KTH",sdsc="SDSC",hpc2n="HPC2N",helios_earth="Earth",
           helios_saturn="Saturn",helios_uranus="Uranus",helios_venus="Venus")
BUDGETS=(0,1,2,5,10,20)


def read(path):
    return json.loads(path.read_text("utf8"))


def need(cond):
    if not cond:
        raise ValueError("mismatched denominators or unverified metric")


def row(j):
    keys=("total_s","p95_s","p99_s","not_started")
    return {k:j[k] for k in keys}


def compare(x):
    keys=("better","worse","same","harmed_over_1h","max_harm_s","pools_worse",
          "pools_better","saved_s","saved_pct","harmed_total_s")
    return {**{k:x[k] for k in keys},"range95":(x["week"] or {}).get("range95")}


def collect(root):
    r=root/"results"
    audit=read(r/"validation/audit.json")
    borrowing=read(r/"validation/borrow.json")
    wall=read(r/"walltime/summary.json")
    need(audit["ok"] and borrowing["ok"])
    res={"schema":"RouteLab-public-shadow-1","budgets":BUDGETS,"primary":{},
         "exchange":{},"stable":{},"walltime":{},"window":"min(start,end)-submit"}
    for name,label in NAMES.items():
        d=r/name
        m=read(d/"input.json")
        g=read(d/"partition.json")
        a=audit["datasets"][name]["partition"]
        need(g["n"]==m["roles"]["test"])
        for strategy,x in g["policies"].items():
            y=a["history"] if strategy=="history" else a["policies"][strategy]
            need((x["total_s"],x["not_started"])==(y["test_wait_s"],y["test_unstarted"]))
        support=read(d/"support.json")["all"]
        need(support["n"]==g["n"] and support["fit_s"]==g["policies"]["fit"]["total_s"])
        res["primary"][label]=dict(n=g["n"],days=(m["end"]-m["cut"])/86400,
            rows=m["valid_rows"], floor_s=support["floor_s"],never_fits=support["never_fits"],
            earlier=support["history_earlier_than_floor"],
            observed_overage=a["history"]["excess_slot_s"],
            policies={k:row(x) for k,x in g["policies"].items()},
            contrasts={k:compare(x) for k,x in g["contrasts"].items()})
        e=read(r/"exchange"/(name+".json"))
        b=read(r/"exchange_mean"/(name+".json"))
        need(e["pairs"]["pair_sha256"]==b["pairs"]["pair_sha256"])
        res["exchange"][label]=dict(n=e["split"]["test"],pairs=e["pairs"]["count"],
            history_s=e["policies"]["history"]["wait_s"]["sum"],
            policies={k:dict(swaps=v["swaps"],saved_s=v["saved_s"],max_harm_s=v["harm_s"]["max"])
                      for k,v in {**e["policies"],**b["policies"]}.items()})
        if not name.startswith("helios_"):
            w=wall["datasets"][name]["metrics"]
            for strategy,x in w["median"].items():
                need(x["total_wait_s"]==g["policies"][strategy]["total_s"])
            res["walltime"][label]=w["walltime"]
            continue
        all_vc=read(d/"borrow.json")
        res["primary"][label]["pooled"]={k:row(x) for k,x in read(d/"pooled.json")["policies"].items()}
        for k,x in borrowing["datasets"][name]["policies"].items():
            need(x["test_wait_s"]==all_vc["policies"][k]["total_s"])
        s=r/"stable"/name
        v=read(s/"validation.json")
        info=read(s/"input.json")
        t=read(s/"borrow.json")
        need(v["matches_no_borrowing"] and v["zero_overhang"] and v["compiler_outputs_equal"])
        need(info["roles"]["test"]==t["n"]==read(d/"support.json")["stable"]["n"])
        ps={}
        for k,x in t["policies"].items():
            if k=="history":
                continue
            need(v["checks"][k]["test_wait_s"]==x["total_s"])
            vs=compare(t["contrasts"][k+"_vs_fit_0"])
            need(vs["better"]+vs["same"]+vs["worse"]==t["n"])
            ps[k]={**row(x),**vs,"debt_gpu_s":x["telemetry"]["debt_gpu_s"]}
        res["stable"][label]=dict(n=t["n"],vc=len(info["pool_ids"]),capacity=info["capacity"],
            history=row(t["policies"]["history"]),policies=ps,
            contrasts={k:compare(x) for k,x in t["contrasts"].items() if not k.endswith("_vs_fit_0")})
    return res


def render(root,html):
    data=collect(root)
    (root/"summary.json").write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    with (root/"stable.csv").open("w",encoding="utf-8-sig",newline="") as f:
        cols=["dataset","jobs","vcs","gpu","rule","budget_pct","wait_s","not_started","p99_s",
              "saved_s_vs_fit0","better","worse","harmed_over_1h","max_harm_s","vcs_worse","debt_gpu_s"]
        w=csv.writer(f)
        w.writerow(cols)
        for label,g in data["stable"].items():
            for name,x in g["policies"].items():
                rule,pct=name.split("_")
                w.writerow([label,g["n"],g["vc"],g["capacity"],rule,pct,*[x[k] for k in
                    ("total_s","not_started","p99_s","saved_s","better","worse","harmed_over_1h",
                     "max_harm_s","pools_worse","debt_gpu_s")]])
    template=Path(__file__).with_name("shadow_view.html").read_text("utf8")
    js=json.dumps(data,ensure_ascii=False,separators=(",",":")).replace("<",r"\u003c")
    need(template.count("%%DATA%%")==1)
    html.write_text(template.replace("%%DATA%%",js),encoding="utf8")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("html",type=Path)
    args=p.parse_args()
    render(args.root,args.html)
