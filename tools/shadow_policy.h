#pragma once
// RouteLab bounded replay. Compile together with the frozen portable rl_policy.cpp.
#include "rl_policy.h"
#include <algorithm>
#include <array>
#include <cassert>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <map>
#include <queue>
#include <set>
#include <stdexcept>
#include <string>
#include <tuple>
#include <utility>
#include <vector>
using namespace std;
using Sec = int64_t;
constexpr int LOOK = 64;
static void check(bool b, const char *s) { if (!b) throw runtime_error(s); }
enum Strategy { Fit, Easy, Sjf, K2, GuardSjf, GuardK2, CoarseK2 };
const char *names[] = {"fit","easy","sjf","k2","guard_sjf","guard_k2","coarse_k2"};
struct Visible { Sec submit; int units, full, width; };
struct World { Sec start, run; int role; };
struct Pool {
    vector<int> jobs;
    vector<pair<Sec,int>> calendar;
};
struct Counters {
    Sec launched=0, choices=0, core=0, different=0, anti_age=0, protected_picks=0;
    Sec long_backfills=0, overcap_s=0, excess_slot_s=0, usable_slot_s=0, busy_slot_s=0, peak_queue=0;
    void report(ostream& s) const {
        s << launched << ' ' << choices << ' ' << core << ' ' << different << ' '
          << anti_age << ' ' << protected_picks << ' ' << long_backfills << ' ' << overcap_s
          << ' ' << excess_slot_s << ' ' << usable_slot_s << ' ' << busy_slot_s << ' ' << peak_queue;
    }
};
struct Choice { int index; Sec reserve; bool squeezed; };
static int minutes_for(const Visible& v, Strategy s) {
    return s == CoarseK2 ? v.width : v.full;
}
// The policy receives neither World, completion events nor the future capacity calendar.
static Choice choose(const vector<Visible>& data, const set<int>& queue, Sec now, int free_slots,
                     const map<Sec,int>& predicted, Strategy s, Counters& count) {
    if (queue.empty() || free_slots <= 0) return {-1,0,false};
    int head = *queue.begin();
    const auto& first = data[head];
    bool guard = s == GuardK2 || s == GuardSjf || s == CoarseK2;
    bool protect = guard || s == Easy;
    if (first.units <= free_slots) {
        if (s == Fit || s == Easy) return {head,0,false};
        if (guard && now - first.submit >= 3600) {
            ++count.anti_age;
            return {head,0,false};
        }
    }
    Sec reserve = 0;
    int slack_slots = 0;
    if (protect && first.units > free_slots) {
        int possible = free_slots;
        // Running late jobs are still occupying their slots. No unobserved end is used.
        for (auto it = predicted.upper_bound(now); it != predicted.end(); ++it) {
            possible += it->second;
            if (possible >= first.units) {
                reserve = it->first;
                slack_slots = possible - first.units;
                break;
            }
        }
        if (!reserve) return {-1,0,false};
    }
    RLJob ready[LOOK];
    int ids[LOOK], n=0, probed=0;
    for (int i : queue) {
        if (++probed > LOOK) break;
        const auto& a=data[i];
        if (a.units > free_slots) continue;
        int p = minutes_for(a,s);
        if (reserve && a.units > slack_slots && now+60LL*p > reserve) continue;
        if (s==Fit || s==Easy) return {i,reserve,a.units>slack_slots};
        // These are *rank coordinates*, never imported SLA/weight observations.
        Sec room=max<Sec>(0,60-(now-a.submit)/60);
        ready[n]={p, p+room, 1};
        ids[n++]=i;
    }
    if (!n) return {-1,0,false};
    if (n>1) ++count.choices;
    int shortest=0, best=0;
    for (int j=1;j<n;++j) {
        if (ready[j].p<ready[shortest].p) shortest=j;
        auto score=[](const RLJob& a) { return make_pair(2*a.d-a.p,a.p); };
        if (score(ready[j])<score(ready[best])) best=j;
    }
    if (s==Sjf || s==GuardSjf) best=shortest;
    else {
        int hit=-1;
        int got=rl_pick(ready,n,0,&hit);
        check(hit==-1 && got==best,"portable rank disagrees with independent age score");
        ++count.core;
        if (got!=shortest) ++count.different;
        best=got;
    }
    return {ids[best],reserve,data[ids[best]].units>slack_slots};
}
