"""Export a portable offline replay of a complete local RouteLab run."""
import argparse
import json
from pathlib import Path
from lab import polish, matrix, length


def export(source, destination):
    r=json.loads(Path(source).read_text(encoding="utf8"))
    for key in ("uniform32","clusters64"):
        for row in r[key]["rows"]:
            d=matrix(row["points"])
            paths=[row["nn"],row["candidate"]]
            if [length(p,d) for p in paths]!=row["lengths"]:
                raise ValueError("bad length")
            row["post_tours"]=[polish(p,d) for p in paths]
            if [length(p,d) for p in row["post_tours"]]!=row["after_2opt"]:
                raise ValueError("inconsistent 2-opt")
    s=json.dumps(r,separators=(",",":"),allow_nan=False).replace("<",r"\u003c")
    template=Path(__file__).with_name("report.template.html").read_text(encoding="utf8")
    Path(destination).write_text(template.replace("/*ROUTELAB_RESULT*/",s),encoding="utf8")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",nargs="?",default="run.json")
    p.add_argument("--out",default="report.html")
    a=p.parse_args()
    export(a.input,a.out)
