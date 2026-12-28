"""Prospective development comparison. Separate freeze/eval commands, exclusive output."""
from engine.h11_generate import *
from engine.execution_router import ExecutionRouter
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from statistics import fmean
import argparse
import gzip
import os
import sys
from time import perf_counter
import platform

STREAMS=96
WORKERS=8
TRIAL=OUT/'offline'
PROTO=ROOT/'docs/H11_PROTOCOL.md'
def code_hash():
    return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in
            [PROTO,CPP]+sorted((ROOT/'engine').glob('h11_*.py'))}
def budget():
    return dict(streams=STREAMS,turns=TURNS,width=WIDTH,trials=TRIALS,shadow=SHADOW,
                arms=ARMS,workers=WORKERS,code=code_hash(),python=platform.python_version())
def check_plan():
    require(enc(budget())==enc(read(TRIAL/'plan.json')),'plan mismatch')
def costs(a,b):
    require(len(a)==len(b)>0,'score alignment')
    return round(1e6*fmean((y-x)/y for x,y in zip(a,b)))

def write_log(path,record):
    with path.open('xb') as f:
        f.write(gzip.compress(enc(record).encode(),compresslevel=2,mtime=0))

def observation_hash(data):
    return sha([(i.capacity,i.weights) for i in data])

def learn(kernel,stream,arm,save_rows=True):
    start=perf_counter()
    n0,d0=kernel.n,kernel.diff
    training=panel('fit',stream)
    sel=panel('select',stream)
    bf,ref=kernel.run([BF,O4],training)
    history=[]
    tree=O4
    rankings={}
    for turn in range(TURNS):
        board=panel('probe',stream,turn)
        tag=('fit',stream,turn)
        evidence=measure(kernel,tree,board,tag)
        opts,info=synthesize(evidence,arm,tag)
        children=[split_rule(tree,item['split']) for item in opts]
        results=kernel.run(children,training)
        for i,(candidate,row) in enumerate(zip(children,results)):
            gain=costs(row,bf)
            opts[i].update(ppm=gain,hash=sha(candidate))
            rankings[candidate]=gain
        # Always grow one step; selection later can keep an earlier champion or O4.
        picked=min(range(WIDTH),key=lambda i:(-opts[i]['ppm'],opts[i]['hash']))
        history.append(dict(turn=turn,parent=tree,chosen=picked,
                       info=info,proposals=opts,data=observation_hash(board),
                       contexts=evidence if save_rows else []))
        tree=children[picked]
    require(len(rankings)==TURNS*WIDTH,'redundant structural slots')
    short=[O4]+sorted(rankings,key=lambda x:(-rankings[x],sha(x)))[:3]
    base,*scores=kernel.run([BF]+short,sel,diff=True)
    val=[costs(row,base) for row in scores]
    win=min(range(len(short)),key=lambda i:(-val[i],len(short[i][1]),sha(short[i])))
    return dict(stream=stream,arm=arm,history=history,fit_hash=observation_hash(training),
        selection_hash=observation_hash(sel),pool=short,select_ppm=val,chosen=win,
        champion=short[win],anchor_fit=costs(ref,bf),work=kernel.n-n0,differential=kernel.diff-d0,
        seconds=round(perf_counter()-start,5))

def search_stream(stream):
    t0=perf_counter()
    order=list(ARMS)
    rng("order",stream).shuffle(order)
    results=[]
    for arm in order:
        x=learn(KERNEL,stream,arm)
        p=TRIAL/f's{stream:03d}-{arm}.json.gz'
        write_log(p,x)
        results.append(dict(arm=arm,champion=x['champion'],artifact=p.name,work=x['work'],
                            diff=x['differential'],sha256=hashlib.sha256(p.read_bytes()).hexdigest()))
    save(TRIAL/f's{stream:03d}-freeze.json',results)
    return int(stream),round(perf_counter()-t0,2)

def score_held(kernel,stream,trees,split='eval'):
    dev=panel(split,stream)
    n0,d0=kernel.n,kernel.diff
    rows=kernel.run([BF,O4]+trees,dev,diff=True)
    return dict(stream=stream,panel_hash=observation_hash(dev),bf=rows[0],o4=rows[1],
                scores=rows[2:],work=kernel.n-n0,diff=kernel.diff-d0)

def eval_stream(stream):
    frozen=FROZEN[stream]
    rules=[check(frozen[a]) for a in ARMS]
    out=score_held(KERNEL,stream,rules)
    n0,d0=KERNEL.n,KERNEL.diff
    # All champions measured on exactly the same O4-reachable prefix distribution.
    obs=measure(KERNEL,O4,panel('audit',stream),('eval-only',stream))
    out['mechanism']=[signed_mechanism(obs,t) for t in rules]
    out['audit_contexts']=obs
    out['audit_work']=KERNEL.n-n0
    out['audit_diff']=KERNEL.diff-d0
    write_log(TRIAL/f'e{stream:03d}.json.gz',out)
    return stream,0

def worker_init():
    # Every process runs all five arms serially on one allowed core.
    import multiprocessing
    slot=(multiprocessing.current_process()._identity[0]-1)%len(CPUS)
    os.sched_setaffinity(0,{CPUS[slot]})

def parallel(fn,phase):
    global KERNEL,CPUS
    CPUS=sorted(os.sched_getaffinity(0))[2:2+WORKERS] or sorted(os.sched_getaffinity(0))
    t0=perf_counter()
    with ExecutionRouter() as rt:
        KERNEL=Kernel(rt)
        save(TRIAL/(phase+'-audit.json'),dict(audit=KERNEL.audit,cpus=CPUS))
        with ProcessPoolExecutor(max_workers=min(len(CPUS),WORKERS),mp_context=get_context('fork'),initializer=worker_init) as pool:
            for i,_ in pool.map(fn,range(STREAMS)):
                if (i+1)%8==0:print(phase,i+1,'elapsed',round(perf_counter()-t0,1),flush=True)
    save(TRIAL/(phase+'-timing.json'),dict(seconds=round(perf_counter()-t0,4)))

def seal():
    entries=[]
    for s in range(STREAMS):
        entries.append(read(TRIAL/f's{s:03d}-freeze.json'))
        require(sorted(a['arm'] for a in entries[-1])==sorted(ARMS),'incomplete stream')
        for e in entries[-1]:
            z=(TRIAL/e['artifact']).read_bytes()
            require(e['sha256']==hashlib.sha256(z).hexdigest(),'search trace')
            require(json.loads(gzip.decompress(z))['champion']==e['champion'],'wrong freeze')
    return dict(plan=sha(read(TRIAL/'plan.json')),entries=entries)

def main():
    global FROZEN
    phase=sys.argv[1]
    if phase=='dry':
        with ExecutionRouter() as rt:
            k=Kernel(rt)
            for a in ARMS:
                x=learn(k,250,a,False)
                print(a,x['seconds'],x['work'],x['differential'],
                      [(r['info']['pair_count'],r['info']['high_count'],r['info']['sources']) for r in x['history']])
    elif phase=='freeze':
        TRIAL.mkdir(parents=True)
        save(TRIAL/'plan.json',budget())
        print('protocol',sha(budget()))
    elif phase=='search':
        check_plan()
        parallel(search_stream,phase)
        check_plan()
        x=seal()
        save(TRIAL/'frozen.json',x)
        save(TRIAL/'seal.json',sha(x))
    elif phase=='eval':
        check_plan()
        x=read(TRIAL/'frozen.json')
        require(sha(x)==read(TRIAL/'seal.json')==sha(seal()),'changed after search')
        FROZEN=[{z['arm']:z['champion'] for z in stream} for stream in x['entries']]
        parallel(eval_stream,phase)
        save(TRIAL/'evaluation.json',[hashlib.sha256((TRIAL/f'e{i:03d}.json.gz').read_bytes()).hexdigest() for i in range(STREAMS)])
    else:raise ValueError('unknown mode')

if __name__=='__main__':main()
