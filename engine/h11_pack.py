"""H11-D. Development-only streams, bounded split trees and reference evaluator."""
from dataclasses import replace
from pathlib import Path
import random
import json
import hashlib
import math
from prototypes.cf_popper_v03_d3.binpack_core import BinPackInstance, verify_packing

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'runs/h11-20261228'
CPP=Path(__file__).with_name('h11_packing.cpp')
FIELDS=('six_gap_over_alt','gap_over_min','gap_C','item_C','min_C','mean_C','max_C',
        'alt_C','range_C','fraction_small','fraction_fit','load_C','unused_fraction',
        'elapsed_squash','no_reserve','min_over_max')
DIST=('uniform','weibull','triplet')
BF=(0,())
SAFE=(1,())
O4=(2,())
ALT=(2,4,6,12)
def enc(x):
    return json.dumps(x,sort_keys=True,allow_nan=False,separators=(',',':'))
def sha(x):
    return hashlib.sha256(enc(x).encode()).hexdigest()
def save(path,x):
    with Path(path).open('x',encoding='utf8') as f:
        f.write(enc(x)+'\n')
def read(path):
    return json.loads(Path(path).read_bytes())
def require(v,note):
    if not v:raise ValueError(note)

def rng(*keys):
    # Deliberately separate string namespace. No integer experiment seed input.
    return random.Random('RouteLab-H11-dev-only-v1|'+enc(keys))

def case(c,w,dist='manual',idx=0):
    require(type(c)==int and 10<=c<=10000 and 0<len(w)<=400 and
            all(type(x)==int and 0<x<=c for x in w),'case bounds')
    lb=(sum(w)+c-1)//c
    return BinPackInstance(idx,dist,c,tuple(w),lb,lb,len(w)//3 if dist=='triplet' else None)
def generate(r,dist,c,n):
    if dist=='uniform':
        return [r.randint(round(.15*c),round(.70*c)) for _ in range(n)]
    if dist=='weibull':
        w=[]
        while len(w)<n:
            a=round(.34*c*(-math.log(max(r.random(),1e-12)))**(1/1.4))
            if round(.14*c)<=a<=round(.95*c):w.append(a)
        return w
    require(dist=='triplet' and n%3==0,'unknown family')
    w=[]
    for _ in range(n//3):
        a=r.randint(round(.38*c),round(.49*c))
        lo=c//4+1
        b=r.randint(lo,c-a-lo)
        w.extend((a,b,c-a-b))
    r.shuffle(w)
    return w

def panel(split,stream,turn=0):
    require(split in ('probe','fit','select','eval','audit','dry','model-fit','model-probe','model-eval'),'dev split')
    require(type(stream)==int and 0<=stream<256 and type(turn)==int and 0<=turn<9,'dev block')
    count,n={'probe':(24,72),'fit':(36,90),'select':(54,120),'eval':(128,180),
             'audit':(24,90),'dry':(9,60),'model-fit':(36,90),
             'model-probe':(24,72),'model-eval':(128,180)}[split]
    result=[]
    for i in range(count):
        r=rng('items',split,stream,turn,i)
        if count==128:
            dist=DIST[i//32] if i<96 else DIST[i%2]
            cap=1000 if i<96 else 2500
            size=n if i<96 else 300
        else:
            dist=DIST[i%3]
            cap=(500,1000,2500)[(i//3)%3]
            size=n
        # A local row ordinal only, never passed to any generator as a seed.
        result.append(case(cap,generate(r,dist,cap,size),dist,i))
    return result

def check(policy):
    root,steps=policy
    require(type(root)==int and root in (0,1,2) and type(steps) in (list,tuple) and len(steps)<=6,'tree')
    live={0,1} if root==2 else {root}
    for i,s in enumerate(steps):
        require(type(s) in (tuple,list) and len(s)==4 and all(type(z)==int for z in s),'instruction')
        node,f,k,flip=s
        require(node in live and 0<=f<len(FIELDS) and 0<=k<=6000 and flip in (0,1),'invalid split')
        live.remove(node)
        live.update((2*i+2,2*i+3))
    return root,tuple(map(tuple,steps))

def split_rule(tree,s):
    return check((tree[0],tree[1]+(tuple(s),)))
def apply(tree,x,base):
    node=base if tree[0]==2 else tree[0]
    for i,(target,f,cut,flip) in enumerate(tree[1]):
        if node==target:
            node=2*i+2+((x[f]>cut)^flip)
    return node

def div(a,b):
    return (1000*a+b-1)//b

def python_play(tree,inst,force=-1,action=0,trace=False):
    tree=check(tree)
    w=inst.weights
    c=inst.capacity
    mn,mx,total,small=c,0,0,0
    loads,assign,events=[],[],[]
    applied=False
    for t,v in enumerate(w):
        total+=v
        mn=min(mn,v)
        mx=max(mx,v)
        small+=int(v*3<=c)
        r,alt=c,c
        tight=reserve=-1
        count=0
        for j,load in enumerate(loads):
            e=c-load-v
            if e>=0:
                count+=1
                if e<r:r,tight=e,j
                if mn<=e<alt:alt,reserve=e,j
        chosen=tight
        if tight>=0 and 0<r<mn:
            k=len(loads)
            x=(div(6*r,alt),div(r,mn),div(r,c),div(v,c),div(mn,c),
               div(total//(t+1),c),div(mx,c),div(alt,c),div(mx-mn,c),div(small,t+1),
               div(count,k),div(loads[tight],c),div(k*c-(total-v),k*c),div(t+1,t+11),
               int(reserve==-1)*1000,div(mn,mx))
            base=int(6*r>alt or (6*r==alt and 0<=reserve<tight))
            node=apply(tree,x,base)
            act=node&1
            if t==force:
                applied=True
                act=action
            if act:chosen=reserve
            if trace:
                events.append(dict(t=t,x=x,base=base,node=node,chosen=act,
                                  tight=tight,reserve=reserve if reserve>=0 else k))
        if chosen<0:
            chosen=len(loads)
            loads.append(0)
        loads[chosen]+=v
        assign.append(chosen)
    require(force==-1 or applied,'forced outside choice')
    verify_packing(inst,assign,len(loads))
    return len(loads),assign,events

def o4_ref(inst):
    # Independent direct O4 cost minimization, oldest feasible bin breaks a tie.
    loads=[]
    labels=[]
    m=c=inst.capacity
    for w in inst.weights:
        m=min(m,w)
        chosen=len(loads)
        best=c+1
        for j,a in enumerate(loads):
            r=c-a-w
            if r>=0:
                z=6*r if r<m else r
                if z<best:
                    best,chosen=z,j
        if chosen==len(loads):loads.append(0)
        loads[chosen]+=w
        labels.append(chosen)
    return labels

class Kernel:
    def __init__(self,rt):
        self.rt=rt
        self.exe=rt._audit(CPP.read_text(),1,name='h11_pack')
        self.audit=rt.audits['h11_pack']
        self.n=self.diff=0
    def run(self,trees,insts,overrides=None,diff=False,prior=None):
        require(1<=len(trees)<=64 and 1<=len(insts)<=4096,'batch')
        if overrides is None:overrides=[(-1,0)]*len(insts)
        require(len(overrides)==len(insts),'batch size')
        lines=[f'{len(trees)} {len(insts)}']
        for tree in trees:
            root,steps=check(tree)
            lines.append(' '.join(map(str,[root,len(steps)]+[v for row in steps for v in row])))
        for inst,(t,a) in zip(insts,overrides):
            lines.append(' '.join(map(str,[len(inst.weights),inst.capacity,t,a,*inst.weights])))
        raw=self.rt._run(self.exe,data='\n'.join(lines)+'\n').stdout.splitlines()
        require(len(raw)==len(trees)*len(insts),'result alignment')
        results=[[] for _ in trees]
        for idx,line in enumerate(raw):
            m,i,k,*assign=map(int,line.split())
            require((m,i)==divmod(idx,len(trees)),'order')
            inst=insts[m]
            verify_packing(inst,assign,k)
            self.n+=1
            if prior is not None:
                pre,pick=prior[m]
                require(assign[:len(pre)]==pre and assign[len(pre)]==pick,'counterfactual did not fork exactly')
            if diff or (m<2 and i==0):
                pk,pa,_=python_play(trees[i],inst,*overrides[m])
                require(pa==assign and pk==k,'python divergence')
                if trees[i]==O4 and overrides[m][0]<0:
                    require(o4_ref(inst)==pa,'anchor mismatch')
                self.diff+=1
            results[i].append(k)
        return results
