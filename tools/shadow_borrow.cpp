// Counterfactual borrowing budgets. No preemption and no knowledge of future completions.
#include "shadow_policy.h"
struct Day {
    Sec t;
    int cap;
    vector<int> quota;
};
struct Result {
    vector<Sec> starts;
    Sec borrowed=0, borrowing_starts=0, budget_overhang=0, total_overhang=0, max_debt=0;
};
static Result experiment(const vector<Day>& days, const vector<Visible>& req,
                         const vector<World>& env, const vector<int>& vc,
                         Sec cut, Sec end, int percent, Strategy s) {
    int m=int(days[0].quota.size());
    vector<int> busy(m), quota(m);
    vector<set<int>> pending(m), dormant(m);
    map<Sec,int> no_reservations;
    Counters counters;
    priority_queue<pair<Sec,int>,vector<pair<Sec,int>>,greater<pair<Sec,int>>> finish;
    Result result;
    result.starts.assign(req.size(),end);
    size_t a=0,d=0;
    int used=0, capacity=0,budget=0;
    auto start=[&](int i, Sec t) {
        check(t>=req[i].submit && result.starts[i]==end,"double or early start");
        result.starts[i]=t;
        used+=req[i].units;
        busy[vc[i]]+=req[i].units;
        finish.emplace(t+env[i].run,i);
    };
    for (size_t i=0;i<env.size();++i) if (env[i].role==0) start(int(i),env[i].start);
    auto add=[&](int i) {
        int v=vc[i];
        (quota[v]>0 && req[i].units<=quota[v]+budget ? pending[v] : dormant[v]).insert(i);
    };
    Sec now=cut;
    while(now<end) {
        while (!finish.empty() && finish.top().first==now) {
            int i=finish.top().second;
            finish.pop();
            busy[vc[i]]-=req[i].units;
            used-=req[i].units;
        }
        if (d<days.size() && days[d].t==now) {
            const auto& day=days[d++];
            capacity=day.cap;
            quota=day.quota;
            budget=capacity*percent/100;
            for(int v=0;v<m;++v) {
                set<int> old;
                old.swap(pending[v]);
                old.merge(dormant[v]);
                for (int i:old) add(i);
            }
        }
        while(a<req.size() && req[a].submit<=now) {
            if(env[a].role!=0) add(int(a));
            ++a;
        }
        int debt=0;
        for(int v=0;v<m;++v) debt+=max(0,busy[v]-quota[v]);
        while(used<capacity) {
            int pick=-1;
            for (int stage=0;stage<=1 && pick<0;++stage) {
                int left=stage ? max(0,budget-debt) : 0;
                if(stage && left==0) break;
                for(int v=0;v<m;++v) {
                    if(pending[v].empty()) continue;
                    int room=min(capacity-used,max(0,quota[v]-busy[v])+left);
                    if(room<=0) continue;
                    int i=choose(req,pending[v],now,room,no_reservations,s,counters).index;
                    if (i>=0 && (pick<0 || i<pick)) pick=i;
                }
            }
            if (pick<0) break;
            int v=vc[pick];
            int inc=max(0,busy[v]+req[pick].units-quota[v])-max(0,busy[v]-quota[v]);
            check((!inc || debt+inc<=budget) && quota[v]>0 && used+req[pick].units<=capacity
                  && pending[v].erase(pick)==1,"borrowing admission violation");
            result.borrowing_starts+=inc>0;
            debt+=inc;
            start(pick,now);
        }
        Sec next=end;
        if(d<days.size()) next=min(next,days[d].t);
        if(a<req.size()) next=min(next,req[a].submit);
        if(!finish.empty()) next=min(next,finish.top().first);
        check(next>now && used>=0,"invalid event order");
        Sec dt=next-now;
        result.borrowed+=dt*debt;
        result.budget_overhang+=dt*max(0,debt-budget);
        result.total_overhang+=dt*max(0,used-capacity);
        result.max_debt=max<Sec>(result.max_debt,debt);
        now=next;
    }
    return result;
}

int main(int argc,char** argv) try {
    check(argc==3,"usage: borrow PREPARED_INPUT OUTPUT_PREFIX");
    ifstream in(argv[1]);
    Sec cut,end;
    int m,n;
    check(bool(in>>cut>>end>>m>>n) && 0<=cut && cut<end && end<10000000000LL
          && m>0 && m<5000 && n>0 && n<100000,"invalid header");
    vector<Day> days(n);
    Sec prev=-1;
    for(auto& day:days) {
        check(bool(in>>day.t>>day.cap) && day.t>prev && day.t<end && day.cap>=0
              && day.cap<10000000,"invalid day");
        prev=day.t;
        int sum=day.cap;
        day.quota.resize(m);
        for(auto& x:day.quota) {
            check(bool(in>>x) && x>=0 && x<=sum,"quota");
            sum-=x;
        }
        check(sum==0,"capacity mismatch");
    }
    check(days.front().t==cut,"missing initial quota");
    vector<int> vc;
    vector<Visible> req;
    vector<World> env;
    while(in>>ws && !in.eof()) {
        Visible j;
        World h;
        int v;
        Sec key;
        string group;
        check(bool(in>>v>>j.submit>>j.units>>j.full>>j.width>>h.start>>h.run>>key>>h.role>>group)
              && v>=0 && v<m && j.submit>=0 && j.submit<end && h.start>=j.submit
              && h.start<10000000000LL && h.run>0 && h.run<10000000000LL
              && j.full>=1 && j.full<=10000 && j.units>0 && j.units<10000000
              && (req.empty() || j.submit>=req.back().submit),"invalid job");
        check((h.role==0 && h.start<cut && h.start+h.run>cut) ||
              (h.role==1 && j.submit<=cut && h.start>=cut) ||
              (h.role==2 && j.submit>=cut),"state");
        req.push_back(j);
        env.push_back(h);
        vc.push_back(v);
    }
    check(in.eof() && !req.empty(),"empty or malformed log");
    vector<Result> all;
    string prefix(argv[2]);
    ofstream out(prefix+".starts"),stat(prefix+".stats");
    stat<<"policy debt_gpu_s borrowing_starts budget_overhang_gpu_s total_overhang_gpu_s max_debt\n";
    for(int b : {0,1,2,5,10,20}) for(auto s : {Fit,Sjf,K2}) {
        string key=string(names[s])+"_"+to_string(b);
        auto r=experiment(days,req,env,vc,cut,end,b,s);
        stat<<key<<" "<<r.borrowed<<" "<<r.borrowing_starts<<" "<<r.budget_overhang<<" "
            <<r.total_overhang<<" "<<r.max_debt<<"\n";
        out<<(all.empty()?"":" ")<<key;
        all.push_back(std::move(r));
    }
    out<<'\n';
    for (size_t i=0;i<req.size();++i) {
        for(size_t k=0;k<all.size();++k) out<<(k?" ":"")<<all[k].starts[i];
        out<<'\n';
    }
    stat.close();
    out.close();
    check(bool(out)&&bool(stat),"write failed");
    cout<<prefix<<" jobs="<<req.size()<<" policies="<<all.size()<<" OK\n";
    return 0;
} catch(const exception& e) {
    cerr<<"borrow aborted: "<<e.what()<<'\n';
    return 2;
}
