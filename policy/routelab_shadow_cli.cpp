// Standalone Zero-Dependency RouteLab Shadow Policy CLI, Parity Replay & Latency Benchmark
// Compiles cleanly with ONLY routelab_shadow_policy.hpp and standard C++17 headers.
#include "routelab_shadow_policy.hpp"

#include <chrono>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <queue>
#include <sstream>
#include <unordered_map>

using namespace routelab::shadow;

namespace {

struct WorldTruth {
    Sec start = 0;
    Sec run = 0;
    int32_t role = 0;
};

struct DayCap {
    Sec t = 0;
    int32_t cap = 0;
    std::vector<int32_t> quota;
};

struct PreemptLog {
    Sec time = 0;
    int32_t job_idx = 0;
    int32_t vc = 0;
    int32_t units = 0;
    Sec seg_start = 0;
    int32_t owner_job_idx = 0;
    int32_t vc_quota = 0;
    int32_t vc_busy_before = 0;
};

struct ExtLog {
    Sec time = 0;
    int32_t job_idx = 0;
    int32_t vc = 0;
    int32_t units = 0;
    Sec elapsed_s = 0;
    int32_t ext_count = 0;
    Sec ext_s = 0;
    Sec new_due = 0;
};

struct FinishItem {
    Sec t = 0;
    int32_t idx = 0;
    int64_t gen = 0;
    bool operator>(const FinishItem& o) const {
        return std::tie(t, idx, gen) > std::tie(o.t, o.idx, o.gen);
    }
};

struct ReprojItem {
    Sec due = 0;
    int32_t idx = 0;
    int64_t gen = 0;
    bool operator>(const ReprojItem& o) const {
        return std::tie(due, idx, gen) > std::tie(o.due, o.idx, o.gen);
    }
};

uint64_t fnv1a_mix(uint64_t h, uint64_t v) {
    for (int k = 0; k < 8; ++k) {
        h ^= (v >> (8 * k)) & 0xffULL;
        h *= 1099511628211ULL;
    }
    return h;
}

RankStrategy parse_strat(const std::string& s) {
    if (s == "fit") return RankStrategy::Fit;
    if (s == "easy") return RankStrategy::Easy;
    if (s == "sjf") return RankStrategy::Sjf;
    if (s == "k2") return RankStrategy::K2;
    if (s == "guard_sjf") return RankStrategy::GuardSjf;
    if (s == "guard_k2") return RankStrategy::GuardK2;
    if (s == "coarse_k2") return RankStrategy::CoarseK2;
    require(false, "unknown strat");
    return RankStrategy::Fit;
}

ReleaseMode parse_bf(const std::string& s) {
    if (s == "none") return ReleaseMode::None;
    if (s == "static_drop") return ReleaseMode::StaticDrop;
    if (s == "tsafir_double") return ReleaseMode::TsafirDouble;
    if (s == "tsafir_staged") return ReleaseMode::TsafirStaged;
    if (s == "cond_median" || s == "dyn_ext_cond_p90" || s == "cond_table") return ReleaseMode::CondTable;
    require(false, "unknown bf mode");
    return ReleaseMode::None;
}

VictimPolicy parse_victim(const std::string& s) {
    if (s == "none") return VictimPolicy::None;
    if (s == "lifo" || s == "kueue_lifo") return VictimPolicy::KueueLifo;
    if (s == "drs" || s == "kueue_drs") return VictimPolicy::KueueDrs;
    if (s == "lasmax" || s == "tiresias_2dlas_max" || s == "tiresias_2dlas_seg") return VictimPolicy::Tiresias2dLasSeg;
    if (s == "lasmax_cum" || s == "tiresias_2dlas_cum") return VictimPolicy::Tiresias2dLasCum;
    if (s == "work_capped_2dlas") return VictimPolicy::WorkCapped2dLas;
    if (s == "lasmin" || s == "tiresias_2dlas_min") return VictimPolicy::Tiresias2dLasMin;
    require(false, "unknown victim policy");
    return VictimPolicy::None;
}

std::vector<SurvivalBreakpoint> load_table(const std::string& path) {
    std::ifstream tf(path);
    require(bool(tf), "cannot open table file");
    std::string h1, h2;
    require(bool(tf >> h1 >> h2) && h1 == "elapsed_s" && h2 == "rem_s", "invalid table header");
    std::vector<SurvivalBreakpoint> tbl;
    Sec e = 0, r = 0;
    while (tf >> std::ws && !tf.eof()) {
        require(bool(tf >> e >> r), "malformed table row");
        tbl.push_back({e, r});
    }
    return tbl;
}

void load_world(const std::string& path, Sec& cut, Sec& end, int32_t& n_vcs,
                std::vector<DayCap>& days, std::vector<VisibleJob>& jobs, std::vector<WorldTruth>& truth) {
    std::ifstream in(path);
    require(bool(in), "cannot open input world");
    int32_t nd = 0;
    require(bool(in >> cut >> end >> n_vcs >> nd) && cut >= 0 && cut < end && n_vcs > 0 && nd > 0, "header");
    days.resize(size_t(nd));
    for (int32_t d = 0; d < nd; ++d) {
        require(bool(in >> days[size_t(d)].t >> days[size_t(d)].cap), "day header");
        days[size_t(d)].quota.resize(size_t(n_vcs));
        int32_t sum = 0;
        for (int32_t v = 0; v < n_vcs; ++v) {
            require(bool(in >> days[size_t(d)].quota[size_t(v)]), "vc quota");
            sum += days[size_t(d)].quota[size_t(v)];
        }
        require(sum == days[size_t(d)].cap, "capacity sum mismatch");
        require((d == 0 ? days[0].t == cut : days[size_t(d-1)].t < days[size_t(d)].t)
                && days[size_t(d)].t < end, "invalid capacity calendar");
    }
    while (in >> std::ws && !in.eof()) {
        VisibleJob vj;
        WorldTruth wt;
        std::string grp;
        require(bool(in >> vj.vc >> vj.submit_s >> vj.units >> vj.rank_min >> vj.width_min
                        >> wt.start >> wt.run >> vj.id >> wt.role >> grp), "job row");
        require(0 <= vj.vc && vj.vc < n_vcs && vj.submit_s >= 0 && vj.submit_s < end
                && (jobs.empty() || vj.submit_s >= jobs.back().submit_s)
                && vj.units > 0 && vj.rank_min > 0 && vj.width_min > 0
                && wt.start >= vj.submit_s && wt.run > 0 && wt.role >= 0 && wt.role <= 2, "invalid job");
        vj.release_min = vj.rank_min;
        jobs.push_back(vj);
        truth.push_back(wt);
    }
    require(!jobs.empty(), "empty job stream");
}

struct ReplayOut {
    std::vector<Sec> first_starts;
    std::vector<Sec> final_starts;
    std::vector<Sec> effective_starts;
    std::vector<int32_t> reclaim_counts;
    std::vector<PreemptLog> preemptions;
    std::vector<ExtLog> extensions;
    int64_t all_unstarted = 0;
    int64_t all_preempted_unfinished = 0;
    int64_t test_wait_s = 0;
    int64_t no_reserve_blocks = 0;
    int64_t overrun_extensions = 0;
    uint64_t trace_fnv64 = 0;
};

ReplayOut replay_partition(
    const std::vector<DayCap>& days, const std::vector<VisibleJob>& jobs,
    const std::vector<WorldTruth>& truth, Sec cut, Sec end,
    RankStrategy strat, const DynamicReleaseModel& rel_model, bool record_ext) {

    const int32_t m = static_cast<int32_t>(days[0].quota.size());
    const size_t n = jobs.size();
    ReplayOut out;
    out.first_starts.assign(n, end);
    out.final_starts.assign(n, end);
    out.effective_starts.assign(n, end);
    out.reclaim_counts.assign(n, 0);

    std::vector<std::vector<int32_t>> by_vc(static_cast<size_t>(m));
    for (size_t i = 0; i < n; ++i) by_vc[size_t(jobs[i].vc)].push_back(static_cast<int32_t>(i));

    const bool dynamic = rel_model.is_dynamic() && is_protected_strategy(strat) && strat != RankStrategy::CoarseK2;
    std::vector<uint8_t> running(n, 0), finished(n, 0);
    std::vector<Sec> job_due(n, 0), finish_time(n, end);
    std::vector<int64_t> job_gen(n, 0);
    std::vector<int32_t> job_ext_count(n, 0);

    for (int32_t v = 0; v < m; ++v) {
        std::priority_queue<std::pair<Sec, int32_t>, std::vector<std::pair<Sec, int32_t>>, std::greater<>> finish;
        std::priority_queue<ReprojItem, std::vector<ReprojItem>, std::greater<>> reproject;
        std::map<Sec, int32_t> predicted, empty_map;
        std::set<int32_t> queue, oversized;
        size_t a = 0, c = 0;
        int32_t capacity = 0, busy = 0;
        Sec now = cut;

        auto start = [&](int32_t i, Sec t) {
            const VisibleJob& j = jobs[size_t(i)];
            const Sec due = rel_model.initial_due(t, release_minutes_for(j, strat));
            out.first_starts[size_t(i)] = t;
            out.final_starts[size_t(i)] = t;
            job_due[size_t(i)] = due;
            job_ext_count[size_t(i)] = 0;
            running[size_t(i)] = 1;
            busy += j.units;
            predicted[due] += j.units;
            finish_time[size_t(i)] = t + truth[size_t(i)].run;
            finish.emplace(finish_time[size_t(i)], i);
            if (dynamic) reproject.push({due, i, ++job_gen[size_t(i)]});
        };

        for (int32_t i : by_vc[size_t(v)]) {
            if (truth[size_t(i)].role == 0) start(i, truth[size_t(i)].start);
        }

        while (now < end) {
            while (!finish.empty() && finish.top().first == now) {
                int32_t i = finish.top().second;
                finish.pop();
                int32_t u = jobs[size_t(i)].units;
                Sec cd = job_due[size_t(i)];
                busy -= u;
                running[size_t(i)] = 0;
                finished[size_t(i)] = 1;
                if ((predicted.at(cd) -= u) == 0) predicted.erase(cd);
            }
            if (dynamic) {
                while (!reproject.empty() && reproject.top().due <= now) {
                    auto item = reproject.top();
                    reproject.pop();
                    if (!running[size_t(item.idx)] || job_gen[size_t(item.idx)] != item.gen) continue;
                    const Sec elapsed = now - out.first_starts[size_t(item.idx)];
                    const Sec ext_s = rel_model.extension_seconds(elapsed, job_ext_count[size_t(item.idx)]);
                    const Sec new_due = now + ext_s;
                    const int32_t u = jobs[size_t(item.idx)].units;
                    if ((predicted.at(item.due) -= u) == 0) predicted.erase(item.due);
                    predicted[new_due] += u;
                    job_due[size_t(item.idx)] = new_due;
                    ++job_ext_count[size_t(item.idx)];
                    ++out.overrun_extensions;
                    if (record_ext) {
                        out.extensions.push_back(
                            {now, item.idx, v, u, elapsed, job_ext_count[size_t(item.idx)], ext_s, new_due});
                    }
                    reproject.push({new_due, item.idx, ++job_gen[size_t(item.idx)]});
                }
            }
            if (c < days.size() && days[c].t == now) {
                capacity = days[c++].quota[size_t(v)];
                queue.merge(oversized);
                for (auto it = queue.begin(); it != queue.end();) {
                    if (jobs[size_t(*it)].units > capacity) {
                        oversized.insert(*it);
                        it = queue.erase(it);
                    } else ++it;
                }
            }
            while (a < by_vc[size_t(v)].size() && jobs[size_t(by_vc[size_t(v)][a])].submit_s <= now) {
                int32_t i = by_vc[size_t(v)][a++];
                if (truth[size_t(i)].role != 0) (jobs[size_t(i)].units > capacity ? oversized : queue).insert(i);
            }
            while (busy < capacity && !queue.empty()) {
                int32_t room = capacity - busy;
                auto dec = decide_own_quota_vc(
                    jobs, queue, now, room, room, room, capacity, capacity,
                    false, 0, predicted, empty_map, strat, rel_model.mode);
                if (dec.job_idx < 0) {
                    if (dec.no_reserve) ++out.no_reserve_blocks;
                    break;
                }
                require(queue.erase(dec.job_idx) == 1, "erase failed");
                start(dec.job_idx, now);
            }
            Sec next = end;
            if (c < days.size()) next = std::min(next, days[c].t);
            if (a < by_vc[size_t(v)].size()) next = std::min(next, jobs[size_t(by_vc[size_t(v)][a])].submit_s);
            if (!finish.empty()) next = std::min(next, finish.top().first);
            if (dynamic) {
                while (!reproject.empty()) {
                    auto top = reproject.top();
                    if (!running[size_t(top.idx)] || job_gen[size_t(top.idx)] != top.gen) reproject.pop();
                    else { next = std::min(next, top.due); break; }
                }
            }
            require(next > now, "non-progress");
            now = next;
        }
    }

    uint64_t h = 14695981039346656037ULL;
    for (size_t i = 0; i < n; ++i) {
        if (truth[i].role == 0) out.effective_starts[i] = truth[i].start;
        else if (finished[i] || running[i]) out.effective_starts[i] = finish_time[i] - truth[i].run;
        else { out.effective_starts[i] = end; ++out.all_unstarted; }
        if (truth[i].role == 2) out.test_wait_s += out.effective_starts[i] - jobs[i].submit_s;
        h = fnv1a_mix(h, uint64_t(out.first_starts[i]));
        h = fnv1a_mix(h, uint64_t(out.final_starts[i]));
        h = fnv1a_mix(h, uint64_t(out.effective_starts[i]));
        h = fnv1a_mix(h, uint64_t(out.reclaim_counts[i]));
    }
    out.trace_fnv64 = h;
    return out;
}

ReplayOut replay_kueue(
    const std::vector<DayCap>& days, const std::vector<VisibleJob>& jobs,
    const std::vector<WorldTruth>& truth, Sec cut, Sec end,
    RankStrategy strat, const DynamicReleaseModel& rel_model,
    const AdmissionConfig& adm_cfg, const ReclaimConfig& rec_cfg, bool record_ext) {

    const int32_t m = static_cast<int32_t>(days[0].quota.size());
    const size_t n = jobs.size();
    const bool protect_strat = is_protected_strategy(strat);
    const bool use_pred = (rel_model.mode != ReleaseMode::None) && protect_strat;
    const bool dynamic = rel_model.is_dynamic() && protect_strat && strat != RankStrategy::CoarseK2;
    const bool pure_03b = (rel_model.mode == ReleaseMode::None) && !protect_strat;
    const bool use_res_borrow = protect_strat && (rel_model.mode != ReleaseMode::None);

    ClusterState st;
    st.now_s = cut;
    st.quota.assign(size_t(m), 0);
    st.busy.assign(size_t(m), 0);

    std::vector<std::set<int32_t>> pending(static_cast<size_t>(m)), dormant(static_cast<size_t>(m));
    std::vector<std::map<Sec, int32_t>> pred_vc(static_cast<size_t>(m));
    std::map<Sec, int32_t> pred_all;
    std::priority_queue<FinishItem, std::vector<FinishItem>, std::greater<>> finish;
    std::priority_queue<ReprojItem, std::vector<ReprojItem>, std::greater<>> reproject;

    std::vector<uint8_t> running(n, 0), finished(n, 0), borrowed_launch(n, 0);
    std::vector<Sec> rem(n, 0), cur_start(n, end), finish_time(n, end), done_total(n, 0), job_due(n, 0);
    std::vector<int64_t> active_gen(n, 0), due_gen(n, 0);
    std::vector<int32_t> job_ext_count(n, 0);
    for (size_t i = 0; i < n; ++i) rem[i] = truth[i].run;

    std::set<std::tuple<Sec, int64_t, int32_t>> active_borrowers;

    ReplayOut out;
    out.first_starts.assign(n, end);
    out.final_starts.assign(n, end);
    out.effective_starts.assign(n, end);
    out.reclaim_counts.assign(n, 0);

    size_t a = 0, d = 0;
    int32_t used = 0, budget = 0;
    int64_t launch_seq = 0;

    auto start = [&](int32_t i, Sec t, bool is_borrow) {
        if (out.first_starts[size_t(i)] == end) out.first_starts[size_t(i)] = t;
        out.final_starts[size_t(i)] = t;
        running[size_t(i)] = 1;
        borrowed_launch[size_t(i)] = (is_borrow && truth[size_t(i)].role != 0) ? 1 : 0;
        cur_start[size_t(i)] = t;
        int64_t gen = ++launch_seq;
        active_gen[size_t(i)] = gen;
        int32_t u = jobs[size_t(i)].units;
        int32_t v = jobs[size_t(i)].vc;
        used += u;
        st.busy[size_t(v)] += u;
        finish_time[size_t(i)] = t + rem[size_t(i)];
        finish.push({finish_time[size_t(i)], i, gen});
        if (borrowed_launch[size_t(i)]) active_borrowers.emplace(t, gen, i);
        if (use_pred) {
            const Sec due = rel_model.initial_due(
                t, release_minutes_for(jobs[size_t(i)], strat), done_total[size_t(i)], job_ext_count[size_t(i)]);
            job_due[size_t(i)] = due;
            pred_vc[size_t(v)][due] += u;
            pred_all[due] += u;
            if (dynamic) reproject.push({due, i, ++due_gen[size_t(i)]});
        }
    };

    for (size_t i = 0; i < n; ++i) {
        if (truth[i].role == 0) start(static_cast<int32_t>(i), truth[i].start, false);
    }

    auto add = [&](int32_t i) {
        int32_t v = jobs[size_t(i)].vc;
        int32_t max_b = adm_cfg.vc_borrow_cap(st.quota[size_t(v)], st.capacity);
        (st.quota[size_t(v)] > 0 && jobs[size_t(i)].units <= st.quota[size_t(v)] + max_b
            ? pending[size_t(v)] : dormant[size_t(v)]).insert(i);
    };

    auto build_running_borrowers = [&]() {
        std::vector<RunningJob> rb;
        rb.reserve(active_borrowers.size());
        for (const auto& it : active_borrowers) {
            int32_t j = std::get<2>(it);
            rb.push_back({
                j, jobs[size_t(j)].vc, jobs[size_t(j)].units,
                cur_start[size_t(j)], active_gen[size_t(j)], done_total[size_t(j)],
                job_due[size_t(j)], job_ext_count[size_t(j)], true
            });
        }
        return rb;
    };

    while (st.now_s < end) {
        // 1. Departures
        while (!finish.empty()) {
            const auto top = finish.top();
            if (!running[size_t(top.idx)] || active_gen[size_t(top.idx)] != top.gen) {
                finish.pop();
                continue;
            }
            if (top.t > st.now_s) break;
            finish.pop();
            int32_t i = top.idx;
            int32_t u = jobs[size_t(i)].units;
            int32_t v = jobs[size_t(i)].vc;
            running[size_t(i)] = 0;
            finished[size_t(i)] = 1;
            if (borrowed_launch[size_t(i)]) {
                require(active_borrowers.erase(std::make_tuple(cur_start[size_t(i)], active_gen[size_t(i)], i)) == 1,
                        "active_borrowers erase failed");
                borrowed_launch[size_t(i)] = 0;
            }
            if (use_pred) {
                Sec cd = job_due[size_t(i)];
                if ((pred_vc[size_t(v)].at(cd) -= u) == 0) pred_vc[size_t(v)].erase(cd);
                if ((pred_all.at(cd) -= u) == 0) pred_all.erase(cd);
                ++due_gen[size_t(i)];
            }
            st.busy[size_t(v)] -= u;
            used -= u;
        }

        // 2. Dynamic extensions
        if (dynamic) {
            while (!reproject.empty() && reproject.top().due <= st.now_s) {
                auto item = reproject.top();
                reproject.pop();
                int32_t i = item.idx;
                if (!running[size_t(i)] || due_gen[size_t(i)] != item.gen) continue;
                const Sec elapsed = done_total[size_t(i)] + (st.now_s - cur_start[size_t(i)]);
                const Sec ext_s = rel_model.extension_seconds(elapsed, job_ext_count[size_t(i)]);
                const Sec new_due = st.now_s + ext_s;
                const int32_t u = jobs[size_t(i)].units;
                const int32_t v = jobs[size_t(i)].vc;
                if ((pred_vc[size_t(v)].at(item.due) -= u) == 0) pred_vc[size_t(v)].erase(item.due);
                if ((pred_all.at(item.due) -= u) == 0) pred_all.erase(item.due);
                pred_vc[size_t(v)][new_due] += u;
                pred_all[new_due] += u;
                job_due[size_t(i)] = new_due;
                ++job_ext_count[size_t(i)];
                ++out.overrun_extensions;
                if (record_ext) {
                    out.extensions.push_back(
                        {st.now_s, i, v, u, elapsed, job_ext_count[size_t(i)], ext_s, new_due});
                }
                reproject.push({new_due, i, ++due_gen[size_t(i)]});
            }
        }

        // 3. Calendar updates
        if (d < days.size() && days[d].t == st.now_s) {
            st.capacity = days[d].cap;
            st.quota = days[d].quota;
            ++d;
            budget = adm_cfg.global_budget(st.capacity);
            for (int32_t v = 0; v < m; ++v) {
                std::set<int32_t> old;
                old.swap(pending[size_t(v)]);
                old.merge(dormant[size_t(v)]);
                for (int32_t i : old) add(i);
            }
        }

        // 4. Arrivals
        while (a < n && jobs[a].submit_s <= st.now_s) {
            if (truth[a].role != 0) add(static_cast<int32_t>(a));
            ++a;
        }

        int32_t debt = st.total_debt();
        const int32_t res_floor = adm_cfg.reserve_floor(st.capacity);

        // Phase A: Own-quota launches (Stage 0a non-preemptive, Stage 0b counterfactual reclaim)
        while (true) {
            int32_t pick = -1;
            bool via_reclaim = false;
            if (used < st.capacity) {
                for (int32_t v = 0; v < m; ++v) {
                    if (pending[size_t(v)].empty()) continue;
                    const int32_t own_free = std::max(0, st.quota[size_t(v)] - st.busy[size_t(v)]);
                    const int32_t cl_free = st.capacity - used;
                    const int32_t room = std::min(cl_free, own_free);
                    if (room <= 0) continue;
                    auto dec = decide_own_quota_vc(
                        jobs, pending[size_t(v)], st.now_s, room, own_free, cl_free,
                        st.quota[size_t(v)], st.capacity, !pure_03b, 0,
                        pred_vc[size_t(v)], pred_all, strat, rel_model.mode);
                    if (dec.no_reserve) ++out.no_reserve_blocks;
                    if (dec.job_idx >= 0 && (pick < 0 || dec.job_idx < pick)) pick = dec.job_idx;
                }
            }
            if (pick < 0 && rec_cfg.enabled() && debt > 0 && !active_borrowers.empty()) {
                auto rb = build_running_borrowers();
                auto probe = ReclaimGuard::select_victims(-1, st, rb, rec_cfg);
                if (probe.freed_units > 0) {
                    const int32_t cap_with_rec = st.capacity - used + probe.freed_units;
                    const int32_t base_free = std::max(0, st.capacity - used);
                    for (int32_t v = 0; v < m; ++v) {
                        if (pending[size_t(v)].empty()) continue;
                        const int32_t own_room = std::max(0, st.quota[size_t(v)] - st.busy[size_t(v)]);
                        const int32_t room = std::min(cap_with_rec, own_room);
                        if (room <= base_free) continue;
                        auto dec = decide_own_quota_vc(
                            jobs, pending[size_t(v)], st.now_s, room, own_room, cap_with_rec,
                            st.quota[size_t(v)], st.capacity, !pure_03b, pure_03b ? 0 : base_free,
                            pred_vc[size_t(v)], pred_all, strat, rel_model.mode);
                        if (dec.job_idx >= 0 && (pick < 0 || dec.job_idx < pick)) pick = dec.job_idx;
                    }
                    if (pick >= 0) via_reclaim = true;
                }
            }
            if (pick < 0) break;

            const int32_t v = jobs[size_t(pick)].vc;
            if (via_reclaim) {
                const int32_t need = used + jobs[size_t(pick)].units - st.capacity;
                auto rb = build_running_borrowers();
                auto rec = ReclaimGuard::select_victims(need, st, rb, rec_cfg);
                require(rec.freed_units >= need && !rec.victim_indices.empty(), "reclaim failed");
                for (int32_t j : rec.victim_indices) {
                    const int32_t u = jobs[size_t(j)].vc;
                    const int32_t ju = jobs[size_t(j)].units;
                    if (rec_cfg.drain_safe) require(st.quota[size_t(u)] >= ju, "drain-safe guard violated");
                    const Sec done = st.now_s - cur_start[size_t(j)];
                    require(active_borrowers.erase(std::make_tuple(cur_start[size_t(j)], active_gen[size_t(j)], j)) == 1,
                            "victim erase failed");
                    if (use_pred) {
                        Sec cd = job_due[size_t(j)];
                        if ((pred_vc[size_t(u)].at(cd) -= ju) == 0) pred_vc[size_t(u)].erase(cd);
                        if ((pred_all.at(cd) -= ju) == 0) pred_all.erase(cd);
                        ++due_gen[size_t(j)];
                    }
                    running[size_t(j)] = 0;
                    borrowed_launch[size_t(j)] = 0;
                    ++active_gen[size_t(j)];
                    const int32_t prev_busy_u = st.busy[size_t(u)];
                    const int32_t prev_exc = std::max(0, prev_busy_u - st.quota[size_t(u)]);
                    st.busy[size_t(u)] -= ju;
                    used -= ju;
                    debt += std::max(0, st.busy[size_t(u)] - st.quota[size_t(u)]) - prev_exc;
                    done_total[size_t(j)] += done;
                    rem[size_t(j)] = (rem[size_t(j)] - done) + Sec(rec_cfg.reclaim_penalty_s);
                    ++out.reclaim_counts[size_t(j)];
                    out.final_starts[size_t(j)] = end;
                    out.preemptions.push_back(
                        {st.now_s, j, u, ju, cur_start[size_t(j)], pick, st.quota[size_t(u)], prev_busy_u});
                    add(j);
                }
            }
            require(pending[size_t(v)].erase(pick) == 1, "pending erase failed");
            start(pick, st.now_s, false);
        }

        // Phase B: Borrowing launches
        while (used < st.capacity) {
            if (budget - debt <= 0 || st.capacity - used <= res_floor) break;
            int32_t total_prot = 0;
            if (adm_cfg.lend_cap_pct < 100) {
                for (int32_t w = 0; w < m; ++w) {
                    total_prot += std::max(0, adm_cfg.vc_min_keep(st.quota[size_t(w)]) - st.busy[size_t(w)]);
                }
            }
            std::vector<ActiveReservation> active_res;
            if (use_res_borrow) {
                const int32_t cl_free = st.capacity - used;
                for (int32_t w = 0; w < m; ++w) {
                    if (pending[size_t(w)].empty()) continue;
                    const int32_t target = *pending[size_t(w)].begin();
                    const VisibleJob& tj = jobs[size_t(target)];
                    if (tj.units > st.quota[size_t(w)] || tj.units > st.capacity) continue;
                    const int32_t own_free_w = std::max(0, st.quota[size_t(w)] - st.busy[size_t(w)]);
                    if (tj.units <= std::min(cl_free, own_free_w)) continue;
                    auto [r_vc, s_vc] = DynamicReleaseModel::find_reserve_time(own_free_w, tj.units, st.now_s, pred_vc[size_t(w)]);
                    auto [r_cl, s_cl] = DynamicReleaseModel::find_reserve_time(cl_free, tj.units, st.now_s, pred_all);
                    (void)s_cl;
                    if (!r_vc || !r_cl) {
                        active_res.push_back({w, target, tj.units, 0, 0, 0, 0, true});
                    } else {
                        Sec t_res = std::max(r_vc, r_cl);
                        int32_t sl_cl = DynamicReleaseModel::slack_at_time(cl_free, tj.units, st.now_s, t_res, pred_all);
                        active_res.push_back({w, target, tj.units, r_vc, s_vc, t_res, sl_cl, false});
                    }
                }
            }
            int32_t pick = -1;
            const int32_t cl_free = st.capacity - used;
            for (int32_t v = 0; v < m; ++v) {
                if (pending[size_t(v)].empty()) continue;
                const BorrowRoom br = AdmissionGate::compute_vc_borrow_room(st, v, adm_cfg, used, debt, total_prot);
                if (br.max_launch_units <= 0) continue;
                const int32_t chosen = decide_borrow_vc(
                    jobs, pending[size_t(v)], v, st.now_s, br.max_launch_units, br.own_free, cl_free,
                    strat, pure_03b, active_res);
                if (chosen >= 0 && (pick < 0 || chosen < pick)) pick = chosen;
            }
            if (pick < 0) break;
            const int32_t v = jobs[size_t(pick)].vc;
            const int32_t u = jobs[size_t(pick)].units;
            const int32_t inc = std::max(0, st.busy[size_t(v)] + u - st.quota[size_t(v)])
                              - std::max(0, st.busy[size_t(v)] - st.quota[size_t(v)]);
            require(inc > 0 && pending[size_t(v)].erase(pick) == 1, "borrow admit failed");
            debt += inc;
            start(pick, st.now_s, true);
        }

        // Advance time
        while (!finish.empty()) {
            const auto top = finish.top();
            if (!running[size_t(top.idx)] || active_gen[size_t(top.idx)] != top.gen) finish.pop();
            else break;
        }
        Sec next = end;
        if (d < days.size()) next = std::min(next, days[d].t);
        if (a < n) next = std::min(next, jobs[a].submit_s);
        if (!finish.empty()) next = std::min(next, finish.top().t);
        if (dynamic) {
            while (!reproject.empty()) {
                auto top = reproject.top();
                if (!running[size_t(top.idx)] || due_gen[size_t(top.idx)] != top.gen) reproject.pop();
                else { next = std::min(next, top.due); break; }
            }
        }
        require(next > st.now_s, "non-progress in kueue replay");
        st.now_s = next;
    }

    uint64_t h = 14695981039346656037ULL;
    for (size_t i = 0; i < n; ++i) {
        if (truth[i].role == 0) out.effective_starts[i] = truth[i].start;
        else if (finished[i] || running[i]) out.effective_starts[i] = finish_time[i] - truth[i].run;
        else if (out.first_starts[i] == end) { out.effective_starts[i] = end; ++out.all_unstarted; }
        else { out.effective_starts[i] = (end + rem[i]) - truth[i].run; ++out.all_preempted_unfinished; }
        if (truth[i].role == 2) out.test_wait_s += out.effective_starts[i] - jobs[i].submit_s;
        h = fnv1a_mix(h, uint64_t(out.first_starts[i]));
        h = fnv1a_mix(h, uint64_t(out.final_starts[i]));
        h = fnv1a_mix(h, uint64_t(out.effective_starts[i]));
        h = fnv1a_mix(h, uint64_t(out.reclaim_counts[i]));
    }
    for (const auto& pe : out.preemptions) {
        h = fnv1a_mix(h, uint64_t(pe.time));
        h = fnv1a_mix(h, uint64_t(pe.job_idx));
        h = fnv1a_mix(h, uint64_t(pe.seg_start));
        h = fnv1a_mix(h, uint64_t(pe.owner_job_idx));
    }
    out.trace_fnv64 = h;
    return out;
}

int cmd_bench(int iterations) {
    // Representative single-decision microbenchmark across all 4 primitives.
    // Deterministic inputs matching real trace queue widths (32..64 candidates, 25 VCs).
    std::vector<VisibleJob> jobs(64);
    std::set<int32_t> queue;
    for (int32_t i = 0; i < 64; ++i) {
        jobs[size_t(i)] = {1000 + i, i % 4, 10000 - (64 - i) * 30, (i == 0) ? 64 : ((i % 8) + 1),
                           ((i * 17) % 120) + 1, ((i * 17) % 120) + 1, 30};
        queue.insert(i);
    }
    std::map<Sec, int32_t> pred_vc{{12500, 32}, {14000, 48}}, pred_all{{12500, 64}, {14000, 96}};
    ClusterState st;
    st.now_s = 12000;
    st.capacity = 512;
    st.quota.assign(25, 20);
    st.busy.assign(25, 18);
    st.quota[0] = 64; st.busy[0] = 48;
    st.quota[1] = 32; st.busy[1] = 48; // indebted VC
    st.quota[2] = 0;  st.busy[2] = 8;  // zero-quota draining VC (protected by KAI drain-safe!)
    st.capacity = 556;

    AdmissionConfig adm{10, 50, 16, 75, 0};
    ReclaimConfig rec{300, true, VictimPolicy::WorkCapped2dLas, 4 * 3600};
    std::vector<RunningJob> borrowers;
    for (int32_t i = 0; i < 16; ++i) {
        borrowers.push_back({i, (i % 4 == 0) ? 2 : 1, (i % 4) + 1, 10000 + i * 60, i + 1, i * 120, 13000, 0, true});
    }
    RankItem rank_arr[64];
    for (int i = 0; i < 64; ++i) rank_arr[i] = {jobs[size_t(i)].rank_min, jobs[size_t(i)].rank_min + 30, 1};

    auto measure = [&](const std::string& name, auto&& fn) {
        // Warmup
        volatile int64_t sink = 0;
        for (int i = 0; i < 1000; ++i) sink += fn(i);
        std::vector<int64_t> samples;
        samples.reserve(size_t(iterations));
        constexpr int kBatch = 8;
        int64_t total_ns = 0;
        for (int i = 0; i < iterations; ++i) {
            auto t0 = std::chrono::steady_clock::now();
            int64_t acc = 0;
            for (int b = 0; b < kBatch; ++b) acc += fn(i + b);
            auto t1 = std::chrono::steady_clock::now();
            sink += acc;
            int64_t dt = std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count();
            int64_t per_call = dt / kBatch;
            samples.push_back(per_call);
            total_ns += dt;
        }
        std::sort(samples.begin(), samples.end());
        auto q = [&](int pct) { return samples[(samples.size() * size_t(pct) + 99) / 100 - 1]; };
        double mean_ns = double(total_ns) / double(int64_t(iterations) * kBatch);
        std::cout << "{\"primitive\":\"" << name << "\""
                  << ",\"samples\":" << iterations
                  << ",\"batch\":" << kBatch
                  << ",\"p50_ns\":" << q(50)
                  << ",\"p95_ns\":" << q(95)
                  << ",\"p99_ns\":" << q(99)
                  << ",\"mean_ns\":" << std::fixed << std::setprecision(1) << mean_ns
                  << ",\"decisions_per_sec\":" << int64_t(mean_ns > 0.0 ? (1e9 / mean_ns) : 0.0)
                  << ",\"checksum\":" << static_cast<int64_t>(sink)
                  << "}\n";
    };

    measure("k2_rank_64", [&](int i) {
        rank_arr[0].p = (i % 60) + 1;
        return int64_t(pick_k2_rank(rank_arr, 64, 0));
    });
    measure("dynamic_bf_choose_64", [&](int i) {
        return int64_t(decide_own_quota_vc(
            jobs, queue, 12000 + (i & 31), 16, 16, 32, 64, 556,
            true, 0, pred_vc, pred_all, RankStrategy::GuardK2, ReleaseMode::CondTable).job_idx);
    });
    measure("kueue_borrow_gate_25vc", [&](int i) {
        return int64_t(AdmissionGate::can_admit_borrow(st, 0, (i % 16) + 1, adm));
    });
    measure("kai_drain_safe_reclaim_16", [&](int i) {
        auto r = ReclaimGuard::select_victims((i % 8) + 1, st, borrowers, rec);
        return int64_t(r.freed_units) + r.drain_safe_skips;
    });
    return 0;
}

int cmd_decide_tsv(const std::string& path) {
    // Deterministic single-step CLI decision mode reading causal TSV snapshots.
    // Header: case_id now_s cap vc_quota vc_busy other_quota other_busy need_units rel_min bc floor lc
    std::ifstream f(path);
    require(bool(f), "cannot open decide TSV");
    std::string header;
    require(bool(std::getline(f, header)), "empty decide TSV");
    std::cout << "case_id\taction\tallow_borrow\tdrain_safe_victim_ok\tdue_after_tsafir_s\n";
    std::string line;
    while (std::getline(f, line)) {
        if (line.empty()) continue;
        std::istringstream iss(line);
        std::string cid;
        Sec now_s = 0;
        int32_t cap = 0, vc_q = 0, vc_b = 0, other_q = 0, other_b = 0, need = 0, rel_min = 1, bc = 0, flr = 0, lc = 100;
        require(bool(iss >> cid >> now_s >> cap >> vc_q >> vc_b >> other_q >> other_b >> need >> rel_min >> bc >> flr >> lc),
                "malformed decide TSV row");
        ClusterState st;
        st.now_s = now_s;
        st.capacity = cap;
        st.quota = {vc_q, other_q};
        st.busy = {vc_b, other_b};
        AdmissionConfig adm{10, bc, flr, lc, 0};
        const bool own_ok = (vc_q > 0 && vc_b + need <= vc_q && st.used() + need <= cap);
        const bool borrow_ok = !own_ok && AdmissionGate::can_admit_borrow(st, 0, need, adm);
        // Check KAI Drain-Safe guard on a hypothetical borrowing job of size `need` inside VC 1
        RunningJob probe{0, 1, need, now_s - 600, 1, 0, now_s, 0, true};
        const bool ds_ok = ReclaimGuard::is_victim_eligible(st, probe, true);
        DynamicReleaseModel drm{ReleaseMode::TsafirDouble, {}};
        const Sec next_due = drm.next_due_on_overrun(now_s, 60LL * rel_min, 0);
        const char* action = own_ok ? "ADMIT_OWN" : (borrow_ok ? "ADMIT_BORROW" : "HOLD");
        std::cout << cid << '\t' << action << '\t' << int(borrow_ok) << '\t' << int(ds_ok) << '\t' << next_due << '\n';
    }
    return 0;
}

} // namespace

int main(int argc, char** argv) try {
    require(argc >= 2, "usage: routelab_shadow_cli bench|decide|replay ...");
    const std::string cmd = argv[1];
    if (cmd == "bench") {
        int iters = (argc >= 3) ? std::stoi(argv[2]) : 20000;
        require(iters > 0 && iters <= 1000000, "bench expects 1 to 1000000 samples");
        return cmd_bench(iters);
    }
    if (cmd == "decide") {
        require(argc == 3, "usage: routelab_shadow_cli decide INPUT.tsv");
        return cmd_decide_tsv(argv[2]);
    }
    if (cmd == "replay") {
        // replay INPUT OUT_PREFIX partition|kueue strat bf b bc floor lc r p ds victim [table_file]
        require(argc >= 15 && argc <= 16,
                "usage: routelab_shadow_cli replay INPUT OUT_PREFIX partition|kueue strat bf b bc floor lc r p ds victim [table]");
        const std::string input_path = argv[2];
        const std::string prefix = argv[3];
        const std::string run_mode = argv[4];
        require(run_mode == "partition" || run_mode == "kueue", "unknown replay mode");
        const RankStrategy strat = parse_strat(argv[5]);
        DynamicReleaseModel rel_model;
        rel_model.mode = parse_bf(argv[6]);
        AdmissionConfig adm;
        adm.global_budget_pct = std::stoi(argv[7]);
        adm.borrow_cap_pct = std::stoi(argv[8]);
        adm.borrow_floor_units = std::stoi(argv[9]);
        adm.lend_cap_pct = std::stoi(argv[10]);
        adm.reserve_floor_pct = std::stoi(argv[11]);
        adm.validate();
        ReclaimConfig rec;
        rec.reclaim_penalty_s = (std::string(argv[12]) == "none") ? -1 : std::stoi(argv[12]);
        rec.drain_safe = (std::stoi(argv[13]) != 0);
        rec.victim = parse_victim(argv[14]);
        if (rel_model.mode == ReleaseMode::CondTable) {
            require(argc == 16 && std::string(argv[15]) != "-", "cond_table requires table file");
            rel_model.table = load_table(argv[15]);
        }
        rel_model.validate();

        Sec cut = 0, end = 0;
        int32_t n_vcs = 0;
        std::vector<DayCap> days;
        std::vector<VisibleJob> jobs;
        std::vector<WorldTruth> truth;
        load_world(input_path, cut, end, n_vcs, days, jobs, truth);

        ReplayOut res = (run_mode == "partition")
            ? replay_partition(days, jobs, truth, cut, end, strat, rel_model, true)
            : replay_kueue(days, jobs, truth, cut, end, strat, rel_model, adm, rec, true);

        std::ofstream sf(prefix + ".starts");
        sf << "first_start final_start effective_start reclaims\n";
        for (size_t i = 0; i < jobs.size(); ++i) {
            sf << res.first_starts[i] << ' ' << res.final_starts[i] << ' '
               << res.effective_starts[i] << ' ' << res.reclaim_counts[i] << '\n';
        }
        std::ofstream pf(prefix + ".preemptions");
        pf << "time job_idx vc units seg_start owner_job_idx vc_quota vc_busy_before\n";
        for (const auto& pe : res.preemptions) {
            pf << pe.time << ' ' << pe.job_idx << ' ' << pe.vc << ' ' << pe.units << ' '
               << pe.seg_start << ' ' << pe.owner_job_idx << ' ' << pe.vc_quota << ' ' << pe.vc_busy_before << '\n';
        }
        std::ofstream ef(prefix + ".extensions");
        ef << "time job_idx vc units elapsed_s ext_count ext_s new_due\n";
        for (const auto& ex : res.extensions) {
            ef << ex.time << ' ' << ex.job_idx << ' ' << ex.vc << ' ' << ex.units << ' '
               << ex.elapsed_s << ' ' << ex.ext_count << ' ' << ex.ext_s << ' ' << ex.new_due << '\n';
        }
        sf.close();
        pf.close();
        ef.close();
        require(sf && pf && ef, "cannot write replay outputs");
        std::ostringstream hex_ss;
        hex_ss << std::hex << std::setfill('0') << std::setw(16) << res.trace_fnv64;
        std::cout << "{\"mode\":\"" << run_mode << "\""
                  << ",\"jobs\":" << jobs.size()
                  << ",\"test_wait_s\":" << res.test_wait_s
                  << ",\"all_unstarted\":" << res.all_unstarted
                  << ",\"all_preempted_unfinished\":" << res.all_preempted_unfinished
                  << ",\"preemptions\":" << res.preemptions.size()
                  << ",\"overrun_extensions\":" << res.overrun_extensions
                  << ",\"no_reserve_blocks\":" << res.no_reserve_blocks
                  << ",\"trace_fnv64\":\"" << hex_ss.str() << "\"}\n";
        return 0;
    }
    require(false, "unknown subcommand");
    return 2;
} catch (const std::exception& e) {
    std::cerr << "routelab_shadow_cli error: " << e.what() << '\n';
    return 2;
}
