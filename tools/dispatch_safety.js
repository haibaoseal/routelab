/* Additional offline planner and optional per-job non-regression gate. */
(function(scope){
  'use strict';
  const lab = typeof module!=='undefined' && module.exports ? require('./dispatch_lab.js') : scope.RouteLab;
  const grid=[0,1,2,3,4,5,6,7,9,10,12,16];
  function fixed(jobs,h,lambda10) {
    const pending=jobs.map((_,i)=>i), order=[];
    let t=0;
    while(pending.length) {
      t=Math.max(t,Math.min(...pending.map(j=>jobs[j][1])));
      let original,weight,div,duration,due;
      for(const j of pending) {
        const [,release,p,d,w]=jobs[j];
        if(release>t) continue;
        const den=4*p+h*Math.max(0,d-t-p);
        if(original!==undefined && (w*div-weight*den || w*duration-weight*p || due-d || original-j)<=0) continue;
        original=j;div=den;weight=w;duration=p;due=d;
      }
      order.push(original);pending.splice(pending.indexOf(original),1);t+=duration;
    }
    return lab.verify(jobs,order,lambda10);
  }
  function hurt(ref,trial) {
    const times=[];for(const x of ref.steps) times[x.i]=x.wt;
    return trial.steps.filter(x=>x.wt>times[x.i]).map(x=>x.id);
  }
  function analyze(jobs,opt={}) {
    const method=opt.method||'grid',protect=opt.protect===true;
    if (!['combo','grid'].includes(method)) throw Error('未知试排方法');
    const budget=opt.budget??12;
    if (!Number.isInteger(budget) || budget<0 || budget>300) throw Error('预算范围有误');
    const announced=opt.mode==='announced';
    const x=lab.analyze(jobs,{...opt,mode:announced && method==='combo'?'announced':'ready'});
    x.method=announced?method:'ready';x.protect=announced && protect;
    if (!announced) return x;
    const ref=x.results.base;
    x.mode='announced';x.budget=budget;
    if(method==='grid') {
      let best=ref,policy='base';
      const globalTrials=[];
      for(const h of grid.slice(0,budget)) {
        const v=fixed(jobs,h,x.lambda10),damage=hurt(ref,v);
        const blocked=protect && damage.length>0;
        globalTrials.push({k:h/4,objective10:v.objective10,wt:v.wt,wc:v.wc,blocked,harmCount:damage.length});
        if (!blocked && v.objective10<best.objective10) {best=v;policy='static-'+h/4;}
      }
      x.results.repair={...best,policy,globalTrials,tried:globalTrials.length};
    }
    const trial=x.results.repair;
    x.harmed=hurt(ref,trial);
    x.veto=protect && x.harmed.length>0;
    x.selected=!x.veto && trial.objective10<ref.objective10 ? 'repair' : 'base';
    const chosen=x.results[x.selected];
    if ((protect && hurt(ref,chosen).length) || chosen.objective10>ref.objective10)
      throw Error('安全检查失败');
    return x;
  }
  if (typeof module!=='undefined' && module.exports) {
    module.exports={analyze,hurt};
    if(require.main===module){
      const fs=require('node:fs');
      try{
        const [file,mode='ready',method='grid',cap='12',guard='protect',weight='0']=process.argv.slice(2);
        if (!file || !['ready','announced'].includes(mode) || !['protect','total'].includes(guard)) throw Error('node tools/dispatch_safety.js jobs.csv ready|announced grid|combo budget protect|total lambda10');
        const out=analyze(lab.parse(fs.readFileSync(file,'utf8')),{mode,method,budget:Number(cap),protect:guard==='protect',lambda10:Number(weight)});
        process.stdout.write(JSON.stringify(out,null,2)+'\n');
      }catch(e){console.error(e.message);process.exitCode=1;}
    }
  }else scope.RouteSafety={analyze,hurt};
})(globalThis);
