"""H11-B/C. Exact finite-horizon packing worlds; no files read and no random stream."""
from fractions import Fraction as F
from functools import cache
from itertools import combinations
import json

def world(c, h, verify=False):
    w = c//5
    x = [(r,s) for r in range(w,c) for s in range(r+1,c) if r+s<c]
    alphabet = tuple(c*i//10 for i in range(2,8))
    den = len(alphabet)**h
    n = len(x)
    @cache
    def value(rooms,left):
        if left == 0:
            return len(rooms)
        v=0
        for size in alphabet:
            nxt=list(rooms)
            for j,u in enumerate(nxt):
                if u>=size:
                    nxt[j]-=size
                    break
            else:
                nxt.append(c-size)
            v+=value(tuple(sorted(nxt)),left-1)
        return v
    q=[]
    for r,s in x:
        branches=((r-w,s),(r,s-w),(r,s,c-w))
        q.append([value(tuple(sorted(b)),h) for b in branches])
    value.cache_clear()
    best=[min(row) for row in q]
    optimal=[min(range(3),key=row.__getitem__) for row in q]
    # Sum of the two excess costs, without the common state/sequence denominator.
    all_edges=[]
    for i,j in combinations(range(n),2):
        loss=min(a+b for a,b in zip(q[i],q[j]))-best[i]-best[j]
        if loss>0:
            all_edges.append((loss,i,j))
    all_edges.sort(reverse=True)
    def leaf_info(ids):
        totals=[sum(q[i][a] for i in ids) for a in range(3)]
        d=len(ids)
        error=F(sum(sum(v*v for v in q[i]) for i in ids))-F(sum(v*v for v in totals),d)
        action=totals.index(min(totals))
        return error,totals[action]-sum(best[i] for i in ids),action

    def tree(coords):
        # Bellman-optimal threshold trees. Deterministic ties favor stopping then
        # the lowest axis/cut. Prediction decoder chooses least mean cost in a leaf.
        @cache
        def leaf(ids):
            return leaf_info(ids)
        @cache
        def solve(ids, depth, objective):
            pred,reg,act=leaf(ids)
            winner=(pred,reg,act)
            if depth>0 and (pred if objective==0 else reg)>0:
                for col in range(len(coords[0])):
                    for cut in sorted({coords[i][col] for i in ids})[1:]:
                        u=tuple(i for i in ids if coords[i][col]<cut)
                        v=tuple(i for i in ids if coords[i][col]>=cut)
                        a=solve(u,depth-1,objective)
                        b=solve(v,depth-1,objective)
                        z=(a[0]+b[0],a[1]+b[1],[col,cut,a[2],b[2]])
                        if z[objective]<winner[objective]:
                            winner=z
            return winner
        def checked(t):
            groups={}
            for i,xx in enumerate(coords):
                branch=t
                path=''
                while isinstance(branch,list):
                    right=int(xx[branch[0]]>=branch[1])
                    path+=str(right)
                    branch=branch[2+right]
                groups.setdefault((path,branch),[]).append(i)
            ss=F(0)
            regret=0
            for (_,action),ids in groups.items():
                a,b,_=leaf_info(ids)
                ss+=a
                regret+=sum(q[i][action]-best[i] for i in ids)
            return ss,regret
        rows=[]
        for depth in range(4):
            ps,pr,pt=solve(tuple(range(n)),depth,0)
            cs,cr,ct=solve(tuple(range(n)),depth,1)
            assert (ps,pr)==checked(pt) and (cs,cr)==checked(ct)
            assert pr>=cr
            rows.append(dict(depth=depth,predict_tree=pt,control_tree=ct,predict_mse=float(ps/(3*n*den**2)),
                             predict_extra=pr,control_extra=cr,gap_bins=(pr-cr)/(n*den)))
        leaf.cache_clear()
        solve.cache_clear()
        return rows

    def sensor_floor(sensor):
        cover={}
        for i,k in enumerate(sensor):
            cover.setdefault(k,[]).append(i)
        return sum(leaf_info(ids)[1] for ids in cover.values())
    raw=tree(x)
    translated=[(r+int(s*10>=6*c),s) for r,s in x]
    assert len(set(translated))==n
    alt=tree(translated)
    return dict(capacity=c,item=w,h=h,n=n,alphabet=alphabet,states=x,sums=q,
                tight_classes=len(set(a[0] for a in q)),intervention_classes=len(set(map(tuple,q))),
                optimal_actions=optimal,loss_denominator=den*n,action_denominator=den,
                hard_edges=len(all_edges),total_pairs=n*(n-1)//2,edges=all_edges,
                sensor_s_only_floor=sensor_floor([s for r,s in x]),raw=raw,translated=alt)

if __name__=="__main__":
    cases=[world(c,h) for c in [10,12,16,20,24,30] for h in range(1,7)]
    print(json.dumps(cases,separators=(',',':')))
