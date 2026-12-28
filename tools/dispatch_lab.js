/* RouteLab. One-machine nonpreemptive dispatch, integer arithmetic.
 * Shared offline browser and command-line implementation. No dependencies. */
(function (scope) {
  'use strict';
  const limit = [1000000, 10000, 1000000, 1000];
  function check(jobs) {
    if (!Array.isArray(jobs) || !jobs.length || jobs.length > 100) throw Error('需要 1 至 100 件任务');
    const names = new Set();
    for (const [i, row] of jobs.entries()) {
      if (!Array.isArray(row) || row.length !== 5) throw Error('每件任务需要五列');
      const [id, ...x] = row;
      if (typeof id !== 'string' || id.trim() !== id || !id || id.length > 64 || names.has(id) ||
          /[\u0000-\u001f\u007f]/u.test(id) || /^[=+@-]/.test(id))
        throw Error('第 ' + (i+1) + ' 件任务编号为空、重复或含不安全符号');
      names.add(id);
      x.forEach((v,j) => {
        if (!Number.isSafeInteger(v) || v < (j%2) || v > limit[j])
          throw Error('第 ' + (i+1) + ' 件任务的 ' + 'rpdw'[j] + ' 须为 ' + (j%2) + '–' + limit[j] + ' 的整数');
      });
    }
    return jobs;
  }
  function parse(text) {
    if (typeof text !== 'string' || text.length > 65536) throw Error('请导入不超过 64 KB 的 UTF-8 CSV');
    const lines = text.replace(/^\uFEFF/, '').split(/\r\n?|\n/).filter(l => l.trim());
    if (!lines.length || lines[0].toLowerCase().replace(/\s/g,'') !== 'id,r,p,d,w')
      throw Error('首行应为 id,r,p,d,w');
    return check(lines.slice(1).map((l,i) => {
      const match = l.match(/^\s*(?:"((?:[^"]|"")*)"|([^",]*))\s*,(.*)$/);
      if (!match) throw Error('第 ' + (i+1) + ' 件任务格式有误');
      const id = (match[1] === undefined ? match[2] : match[1].replace(/""/g,'"')).trim();
      const fields = match[3].split(',').map(x => x.trim().replace(/^"(\d+)"$/, '$1'));
      if (fields.length !== 4 || fields.some(x => !/^\d+$/.test(x))) throw Error('第 ' + (i+1) + ' 件任务需要四个非负整数');
      return [id, ...fields.map(Number)];
    }));
  }
  const quote = s => '"' + s.replace(/"/g,'""') + '"';
  const inputCSV = jobs => ['id,r,p,d,w',...check(jobs).map(([id,...x]) => [quote(id),...x].join(','))].join('\r\n');
  const scheduleCSV = result => ['step,id,r,p,d,w,start,completion,tardiness,weighted_tardiness',
    ...result.steps.map((s,i) => [i+1,quote(s.id),s.r,s.p,s.d,s.w,s.start,s.end,s.late,s.wt].join(','))].join('\r\n');

  // Isolated selector. No unreleased jobs, instance size, objective feedback or future arrivals.
  function select(ready, time, k) {
    let best, den;
    for (const a of ready) {
      const q = a.p + k*Math.max(0, a.d-time-a.p);
      const sign = best && (a.w*den-best.w*q || a.w*best.p-best.w*a.p || best.d-a.d || best.i-a.i);
      if (!best || sign > 0) { best = a; den = q; }
    }
    return best;
  }
  function mask(ready, t) {
    let n = ready.length, late = 0, soon = 0, weight = 0, wl = 0, peak = 0;
    for (const a of ready) {
      const s = a.d - t - a.p;
      if (s <= 0) { late++; wl += a.w; }
      soon += +(s <= a.p);
      weight += a.w;
      peak = Math.max(peak, a.w);
    }
    return [n>=8, late>0, 4*late>=n, 2*soon>=n, peak*n>=2*weight, 3*wl>=weight];
  }
  function active(remaining,t) {
    let time = t, ready = remaining.filter(a => a.r <= time);
    if (!ready.length) {
      time = Math.min(...remaining.map(a=>a.r));
      ready = remaining.filter(a => a.r === time);
    }
    return {time, ready};
  }
  function jobRows(jobs) {
    return check(jobs).map(([id,r,p,d,w],i)=>({i,id,r,p,d,w}));
  }
  // Independent from the priority selector. Reject idle jumps, early releases, duplicate or lost jobs.
  function verify(jobs, order, lambda10=0) {
    if (!Number.isInteger(lambda10) || lambda10 < 0 || lambda10 > 20) throw Error('目标权重超界');
    if (!Array.isArray(order) || order.length !== jobs.length) throw Error('任务数量不符');
    const all = jobRows(jobs), todo = new Set(all.map(a=>a.i)), steps = [];
    let wt=0, wc=0, t=0, tardy=0;
    for (const i of order) {
      if (!todo.has(i)) throw Error('排程有重复或未知任务');
      let next=Infinity;
      for (const j of todo) next = Math.min(next,all[j].r);
      const a = all[i], start = Math.max(t,next);
      if (a.r > start) throw Error('选择了尚未到达的任务');
      todo.delete(i);
      t = start + a.p;
      const late = Math.max(0,t-a.d);
      wt += late*a.w;
      wc += t*a.w;
      if (late) tardy++;
      steps.push({...a,start,end:t,late,wt:late*a.w});
    }
    const objective10 = 10*wt + lambda10*wc;
    if (!Number.isSafeInteger(objective10)) throw Error('精度超界');
    return {order,wt,wc,tardy,objective10,steps};
  }
  function checkPatch(rule) {
    const [g,b,k] = rule;
    if (rule.length !== 3 || !Number.isInteger(g) || g < -2 || g > 5 ||
        ![0,1].includes(b) || ![0,1,2,4].includes(k)) throw Error('规则参数有误');
  }
  function run(jobs,rule=[-1,0,2],lambda10=0,once=-1) {
    checkPatch(rule);
    const [g,b,k] = rule, remaining = jobRows(jobs), order = [];
    let t=0;
    while (remaining.length) {
      const {time, ready} = active(remaining,t);
      const enable = g === -2 || (g >= 0 && +mask(ready,time)[g] === b);
      const pick = select(ready,time,enable && (once<0 || once===order.length) ? k : 2);
      order.push(pick.i);
      remaining.splice(remaining.indexOf(pick),1);
      t = time + pick.p;
    }
    return verify(jobs,order,lambda10);
  }
  // Cost of committing one candidate, then returning to the anchor. Only
  // applicable to a fully announced list. No learning or evaluation labels.
  function completion(remaining, first, time, lambda10) {
    let score=0, left=remaining.slice(), a=first, t=time;
    while (a) {
      t += a.p;
      score += a.w*(10*Math.max(0,t-a.d) + lambda10*t);
      left.splice(left.indexOf(a),1);
      if (!left.length) break;
      const next = active(left,t);
      t = next.time;
      a = select(next.ready,t,2);
    }
    return score;
  }
  function repair(jobs,budget=12,lambda10=0) {
    if (!Number.isInteger(budget) || budget<0 || budget>300) throw Error('试排预算须在 0 到 300 之间');
    const original = run(jobs,[-1,0,2],lambda10);
    const remaining = jobRows(jobs), order=[], trials=[];
    let t=0, predicted=original.objective10, prefix=0, accepted=0;
    while (remaining.length) {
      const {ready,time} = active(remaining,t);
      const base = select(ready,time,2);
      const old = predicted, offsets = new Set([base.i]);
      let pick=base;
      const proposals=[];
      for (const k of [0,1,4]) {
        if (trials.length >= budget) break;
        const alt=select(ready,time,k);
        if (offsets.has(alt.i)) continue;
        offsets.add(alt.i);
        const next=prefix + completion(remaining,alt,time,lambda10);
        const rec={step:order.length+1,base:base.id,alt:alt.id,k,before10:old,after10:next,accepted:false};
        trials.push(rec);
        proposals.push(rec);
        if (next < predicted) {predicted=next;pick=alt;}
      }
      if (pick !== base) {
        proposals.find(x=>x.alt===pick.id).accepted=true;
        accepted++;
      }
      order.push(pick.i);
      t=time+pick.p;
      prefix += pick.w*(10*Math.max(0,t-pick.d) + lambda10*t);
      remaining.splice(remaining.indexOf(pick),1);
    }
    const verified=verify(jobs,order,lambda10);
    if (verified.objective10 !== predicted || predicted>original.objective10) throw Error('成本复核失败，禁止导出');
    return {...verified,trials,accepted};
  }
  // A costed baseline portfolio: first try up to three constant coefficients.
  // Remaining evaluations go to one-step deviations, all from the same anchor.
  function portfolio(jobs,budget=12,lambda10=0) {
    if (!Number.isInteger(budget) || budget<0 || budget>300) throw Error('试排预算须在 0 到 300 之间');
    const base=run(jobs,[-1,0,2],lambda10);
    const globalTrials=[];
    let winner=base, policy='base';
    for (const k of [0,1,4].slice(0,budget)) {
      const p=run(jobs,[-2,0,k],lambda10);
      globalTrials.push({k,objective10:p.objective10,wt:p.wt,wc:p.wc});
      if (p.objective10 < winner.objective10) { winner=p; policy='static-'+k; }
    }
    const local=repair(jobs,budget-globalTrials.length,lambda10);
    if (local.objective10 < winner.objective10) { winner=local; policy='local'; }
    const final=verify(jobs,winner.order,lambda10);
    if (final.objective10 !== winner.objective10 || final.objective10 > base.objective10)
      throw Error('组合排程成本复核失败');
    return {...final,policy,globalTrials,local,tried:globalTrials.length+local.trials.length};
  }
  function analyze(jobs,opt={}) {
    const {mode='ready',budget=12,lambda10=0,rule=[2,1,4]}=opt;
    if (!['ready','announced'].includes(mode)) throw Error('必须明确订单可见性');
    const results={wspt:run(jobs,[-2,0,0],lambda10),base:run(jobs,[-1,0,2],lambda10),patch:run(jobs,rule,lambda10)};
    if (mode==='announced') results.repair=portfolio(jobs,budget,lambda10);
    return {version:2,mode,budget:mode==='ready'?0:budget,lambda10,rule,jobs,results,
            selected:mode==='announced' && results.repair.policy!=='base' ? 'repair' : 'base'};
  }
  const api={parse,check,verify,inputCSV,scheduleCSV,run,repair,portfolio,analyze};
  if (typeof module!=='undefined' && module.exports) {
    module.exports=api;
    if (require.main===module) {
      try {
        const fs=require('node:fs');
        const [path,mode='ready',count='12',weight='0']=process.argv.slice(2);
        if (!path) throw Error('node tools/dispatch_lab.js jobs.csv [ready|announced] [budget] [lambda10]');
        const output=analyze(parse(fs.readFileSync(path,'utf8')),{mode,budget:Number(count),lambda10:Number(weight)});
        process.stdout.write(JSON.stringify(output,null,2)+'\n');
      } catch (err) { console.error(err.message);process.exitCode=1; }
    }
  } else {scope.RouteLab=api;}
})(globalThis);
