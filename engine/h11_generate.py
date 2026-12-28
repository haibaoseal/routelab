"""On-policy, paired continuation experiments and cost-targeted program synthesis."""
from itertools import combinations
from collections import Counter
from engine.h11_pack import *

ARMS=('Random','Telemetry','BR_single','Pair_uniform','Pair_high')
WIDTH=12
TURNS=4
TRIALS=12
SHADOW=8
PROBES=4

def measure(kernel,tree,insts,tag):
    """Condition on the training multiset; use the same ordered tail on both sides.
    The policy sees only the causal prefix, never the multiset or the response table.
    """
    rows=[]
    forks=[]
    overrides=[]
    prior=[]
    for e,inst in enumerate(insts):
        k,assign,events=python_play(tree,inst,trace=True)
        avail=[u for u in events if u['t']<len(assign)-5]
        order=rng('probe-events',tag,e)
        order.shuffle(avail)
        for u in avail[:PROBES]:
            t=u['t']
            w=inst.weights
            rows.append(dict(**u,episode=e,dist=inst.dist,excess=k-inst.l1_bound,
                             # Trajectory telemetry: stranded room in the chosen bin.
                             stranded=div(inst.capacity-sum(w[i] for i,b in enumerate(assign) if b==assign[t]),inst.capacity)))
            prefix=w[:t+1]
            for rep in range(TRIALS+SHADOW):
                tail=list(w[t+1:])
                rng('paired-tail',tag,e,t,rep).shuffle(tail)
                twin=replace(inst,weights=prefix+tuple(tail))
                for a in (0,1):
                    forks.append(twin)
                    overrides.append((t,a))
                    prior.append((assign[:t],u['reserve'] if a else u['tight']))
    if not rows:return []
    result=kernel.run([tree],forks,overrides,prior=prior)[0]
    for j,u in enumerate(rows):
        stride=2*(TRIALS+SHADOW)
        costs=result[stride*j:stride*(j+1)]
        ds=[t-p for t,p in zip(costs[::2],costs[1::2])]
        # Positive d favors P, negative d favors T. All losses use the same denominator.
        u.update(costs=costs,d=sum(ds[:TRIALS]),shadow=sum(ds[TRIALS:]))
    return rows

def pairs(rows):
    # First index prefers tight, second reserve. Common weight 1/(len(rows)*TRIALS).
    out=[]
    for i,j in combinations(range(len(rows)),2):
        a,b=rows[i],rows[j]
        if a['episode']==b['episode'] or a['node']!=b['node'] or a['d']*b['d']>=0 or a['x']==b['x']:
            continue
        u,v=(i,j) if a['d']<0 else (j,i)
        out.append((min(-rows[u]['d'],rows[v]['d']),u,v))
    return out

def rank_pairs(rows):
    edge=pairs(rows)
    if not edge:return [],[]
    # Top decile with ties. Exclude the lowest discrete tier if it swallows the cutoff.
    values=sorted((w for w,_,_ in edge),reverse=True)
    t=max(values[(len(edge)-1)//10],min(values[0],values[-1]+1))
    return edge,[e for e in edge if e[0]>=t]

def separating(rows,edge,r):
    loss,i,j=edge
    a,b=rows[i],rows[j]
    keys=[k for k,(x,y) in enumerate(zip(a['x'],b['x'])) if x!=y]
    f=r.choice(keys)
    x,y=a['x'][f],b['x'][f]
    lo,hi=sorted((x,y))
    # Left child = flip. Right = 1-flip. Must realize both interventions.
    cut=r.choice([(lo+hi)//2,lo,hi-1])
    return (a['node'],f,cut,int(x>y))

def act(split,u):
    node,f,cut,flip=split
    return ((u['x'][f]>cut)^flip) if node==u['node'] else u['node']&1

def single(rows,index,r):
    # Target just one falsified choice. No second response label is used for construction.
    u=rows[index]
    peers=[v for v in rows if v['node']==u['node'] and v['x']!=u['x']]
    if not peers:return None
    v=r.choice(peers)
    k=r.choice([i for i in range(len(FIELDS)) if u['x'][i]!=v['x'][i]])
    x,y=u['x'][k],v['x'][k]
    lo,hi=sorted((x,y))
    cut=r.choice([lo,(lo+hi)//2,hi-1])
    return (u['node'],k,cut,int(x>cut)^int(u['d']>0))

def unguided(rows,r):
    u=r.choice(rows)
    j=r.randrange(len(FIELDS))
    peers=[v['x'][j] for v in rows if v['node']==u['node'] and v['x'][j]!=u['x'][j]]
    if not peers:return None
    lo,hi=sorted((u['x'][j],r.choice(peers)))
    return (u['node'],j,r.choice([lo,(lo+hi)//2,hi-1]),r.randrange(2))

def synthesize(rows,arm,tag,width=WIDTH):
    """Same guard grammar, width and attempt ceiling. Pair arms differ only in edge pool."""
    require(arm in ARMS and rows,'empty diagnostic')
    r=rng('grafts',tag)
    edges,high=rank_pairs(rows)
    chosen=edges if arm=='Pair_uniform' else high
    wrong=[i for i,u in enumerate(rows) if u['d'] and u['chosen']!=int(u['d']>0)]
    # For the single-edge ablation, focus on the largest measured obstructions too.
    if wrong:
        cutoff=sorted([-abs(rows[i]['d']) for i in wrong])[(len(wrong)-1)//10]
        wrong=[i for i in wrong if abs(rows[i]['d'])>=-cutoff]
    used_s=set()
    used_behavior=set()
    out=[]
    trials=0
    def add(s,wit,strict):
        if s is None or s in used_s:return False
        # Prefer distinct effects on diagnostic states. No test-dependent de-dup.
        sig=tuple(act(s,x) for x in rows)
        if strict and sig in used_behavior:return False
        used_s.add(s)
        used_behavior.add(sig)
        out.append(dict(split=s,witness=wit))
        return True
    # Use the same maximum of eight guard constructions per slot.
    while len(out)<width and trials<width*8:
        trials+=1
        wit=None
        if arm.startswith('Pair') and chosen:
            e=r.choice(chosen)
            s=separating(rows,e,r)
            require(act(s,rows[e[1]])==0 and act(s,rows[e[2]])==1,'failed separation')
            wit=['pair',*e]
        elif arm=='BR_single' and wrong:
            i=r.choice(wrong)
            s=single(rows,i,r)
            wit=['single',i]
        elif arm=='Telemetry':
            # A large realized terminal slack is a warning; flip the incumbent
            # on that side. No interventions, signs or costs in this proposal.
            weights=[1+u['stranded'] for u in rows]
            i=r.choices(range(len(rows)),weights)[0]
            s=single_telemetry(rows,i,r)
            wit=['slack',i]
        else:
            s=unguided(rows,r)
            wit=['random']
        add(s,wit,True)
    # Same deterministic fallback if a target restricts the effective proposal set.
    rescue=rng('reserve-splits',tag)
    for _ in range(width*20):
        if len(out)==width:break
        add(unguided(rows,rescue),['fallback'],False)
    require(len(out)==width,'grammar exhausted')
    return out,dict(pair_count=len(edges),high_count=len(high),wrong_pool=len(wrong),attempts=trials,
                    diagnostic_signatures=len(used_behavior),sources=dict(Counter(z['witness'][0] for z in out)))

def single_telemetry(rows,i,r):
    u=rows[i]
    v=r.choice(rows)
    k=r.randrange(len(FIELDS))
    x,y=u['x'][k],v['x'][k]
    if x==y or v['node']!=u['node']:return None
    lo,hi=sorted((x,y))
    cut=r.choice([lo,(lo+hi)//2,hi-1])
    return (u['node'],k,cut,int(x>cut)^(1-u['chosen']))

def signed_mechanism(rows,tree):
    # Evaluate all rules on the same reference contexts. Continuations fixed to O4.
    all_edges,high=rank_pairs(rows)
    a=[apply(tree,u['x'],u['base'])&1 for u in rows]
    def rate(edges):
        return sum(a[i]==0 and a[j]==1 for _,i,j in edges)/len(edges) if edges else None
    return dict(high_resolved=rate(high),all_resolved=rate(all_edges),
                regret=sum(max(0,u['d']*(1-2*b)) for u,b in zip(rows,a))/(len(rows)*TRIALS),
                changed=sum(u['base']!=b for u,b in zip(rows,a)),high=len(high),n=len(rows))
