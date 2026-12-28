#include "shadow_policy.h"

static void simulate(const Pool& pool, Sec cut, Sec end, Strategy s,
                     const vector<Visible>& data, const vector<World>& world,
                     vector<Sec>& starts, Counters& count) {
    using Event=tuple<Sec,int,Sec>; // end, index, predicted end for removal
    priority_queue<Event,vector<Event>,greater<Event>> finish;
    map<Sec,int> predicted;
    set<int> queue, oversized;
    size_t a=0,c=0;
    int capacity=0, busy=0;
    Sec now=cut;
    auto start=[&](int i,Sec t) {
        const auto& j=data[i];
        Sec due=t+60LL*minutes_for(j,s);
        check(starts[i]==end && t>=j.submit && t<end,"invalid start");
        starts[i]=t;
        busy+=j.units;
        predicted[due]+=j.units;
        finish.emplace(t+world[i].run,i,due);
    };
    // Only jobs already running in the observed world are pinned.
    for (int i:pool.jobs) if (world[i].role==0) start(i,world[i].start);
    while (now<end) {
        while (!finish.empty() && get<0>(finish.top())==now) {
            auto [t,i,due]=finish.top();
            finish.pop();
            int u=data[i].units;
            busy-=u;
            if ((predicted.at(due)-=u)==0) predicted.erase(due);
        }
        if (c<pool.calendar.size() && pool.calendar[c].first==now) {
            capacity=pool.calendar[c++].second;
            queue.merge(oversized);
            for(auto it=queue.begin();it!=queue.end();) {
                if (data[*it].units>capacity) {
                    oversized.insert(*it);
                    it=queue.erase(it);
                } else ++it;
            }
        }
        while (a<pool.jobs.size() && data[pool.jobs[a]].submit<=now) {
            int i=pool.jobs[a++];
            if (world[i].role!=0) (data[i].units>capacity ? oversized : queue).insert(i);
        }
        count.peak_queue=max<Sec>(count.peak_queue,queue.size()+oversized.size());
        while (busy<capacity && !queue.empty()) {
            Choice proposal=choose(data,queue,now,capacity-busy,predicted,s,count);
            if (proposal.index<0) break;
            int i=proposal.index;
            check(queue.erase(i)==1 && busy+data[i].units<=capacity,"invalid pick");
            start(i,now);
            ++count.launched;
            if (proposal.reserve) {
                ++count.protected_picks;
                if (proposal.squeezed && now+world[i].run>proposal.reserve) ++count.long_backfills;
            }
        }
        Sec next=end;
        if (c<pool.calendar.size()) next=min(next,pool.calendar[c].first);
        if (a<pool.jobs.size()) next=min(next,data[pool.jobs[a]].submit);
        if (!finish.empty()) next=min(next,get<0>(finish.top()));
        check(next>now && busy>=0,"non-progress");
        Sec dt=next-now;
        if (busy>capacity) count.overcap_s+=dt;
        count.excess_slot_s+=dt*max(0,busy-capacity);
        count.usable_slot_s+=dt*capacity;
        count.busy_slot_s+=dt*busy;
        now=next;
    }
}

int main(int argc,char**argv) try {
    check(argc==4,"usage: shadow_replay INPUT OUT_PREFIX partition|pooled");
    bool all=string(argv[3])=="pooled";
    check(all || string(argv[3])=="partition","mode");
    ifstream in(argv[1]);
    Sec cut,end;
    int np,nd;
    check(bool(in>>cut>>end>>np>>nd) && cut>=0 && cut<end && end<10000000000LL
          && np>0 && np<5000 && nd>0 && nd<100000,"header");
    vector<Pool> pools(all?1:np);
    Sec prev=-1;
    for(int d=0;d<nd;++d) {
        Sec t,sum;
        check(bool(in>>t>>sum) && t>prev && t<end && (d || t==cut)
              && sum>=0 && sum<10000000,"calendar");
        prev=t;
        if (all) pools[0].calendar.emplace_back(t,int(sum));
        for (int i=0;i<np;++i) {
            int n;
            check(bool(in>>n) && n>=0 && n<=sum,"capacity");
            sum-=n;
            if (!all) pools[i].calendar.emplace_back(t,n);
        }
        check(sum==0,"aggregate capacity mismatch");
    }
    vector<Visible> data;
    vector<World> world;
    int vc;
    while (in>>ws && !in.eof()) {
        Visible v;
        World h;
        Sec key;
        string group;
        check(bool(in>>vc>>v.submit>>v.units>>v.full>>v.width>>h.start>>h.run>>key>>h.role>>group),
              "incomplete job");
        check(vc>=0 && vc<np && v.units>0 && v.units<=10000000 &&
              min(v.full,v.width)>0 && max(v.full,v.width)<=10000 &&
              v.submit>=0 && v.submit<end && (data.empty() || data.back().submit<=v.submit)
              && h.run>0 && h.run<10000000000LL && h.start>=v.submit && h.start<10000000000LL,
              "job bounds");
        check((h.role==0 && h.start<cut && h.start+h.run>cut) ||
              (h.role==1 && v.submit<=cut && h.start>=cut) ||
              (h.role==2 && v.submit>=cut),"initial state");
        pools[all?0:vc].jobs.push_back(int(data.size()));
        data.push_back(v);
        world.push_back(h);
    }
    check(in.eof() && !data.empty(),"malformed stream");
    string prefix(argv[2]);
    ofstream file(prefix+".starts"), stats(prefix+".stats");
    stats<<"policy launched multi core_calls differs_sjf age_locks backfills backfill_overruns "
           "overcap_pool_s excess_slot_s capacity_slot_s busy_slot_s peak_queue\n";
    vector<vector<Sec>> starts;
    for(int k=0;k<=CoarseK2;++k) {
        Counters count;
        starts.emplace_back(data.size(),end);
        for (auto& pool:pools) simulate(pool,cut,end,Strategy(k),data,world,starts.back(),count);
        stats<<names[k]<<' ';
        count.report(stats);
        stats<<'\n';
        file<<(k?" ":"")<<names[k];
    }
    file<<'\n';
    for(size_t i=0;i<data.size();++i) {
        for(int k=0;k<=CoarseK2;++k) file<<(k?" ":"")<<starts[k][i];
        file<<'\n';
    }
    file.close();
    stats.close();
    check(bool(file) && bool(stats),"write failed");
    cout<<prefix<<" jobs="<<data.size()<<" pools="<<pools.size()<<" OK\n";
    return 0;
} catch(const exception& e) {
    cerr<<"replay aborted: "<<e.what()<<'\n';
    return 2;
}
