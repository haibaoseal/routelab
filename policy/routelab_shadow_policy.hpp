#ifndef ROUTELAB_SHADOW_POLICY_HPP
#define ROUTELAB_SHADOW_POLICY_HPP

// RouteLab Shadow Policy — Standalone Zero-Dependency C++17 Single-Header Decision Library
// Version: 4.0.0 (SHADOW-04C)
//
// Design guarantees:
//   1. ZERO external dependencies (standard C++17 headers only).
//   2. Type-level causality: VisibleJob, RunningJob, and ClusterState expose ZERO future
//      runtime or future capacity fields.
//   3. Integer-only deterministic arithmetic (exact bit-for-bit parity across GCC & Clang).
//   4. KAI-Scheduler Drain-Safe Reclaim Guard (quota[vc] >= units) enabled by default.
//   5. Strictly non-preemptive by default (reclaim_penalty_s = -1); preemption requires
//      explicit opt-in and cluster checkpoint/preemption permission.

#include <algorithm>
#include <array>
#include <cstdint>
#include <map>
#include <set>
#include <stdexcept>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

namespace routelab::shadow {

using Sec = int64_t;
constexpr int kLookahead = 64;

inline void require(bool cond, const char* msg) {
    if (!cond) throw std::runtime_error(msg);
}

// ---------------------------------------------------------------------------
// (a) Strict Causal Domain Types (ZERO future runtime / future calendar fields)
// ---------------------------------------------------------------------------

enum class RankStrategy : int32_t {
    Fit = 0,
    Easy = 1,
    Sjf = 2,
    K2 = 3,
    GuardSjf = 4,
    GuardK2 = 5,
    CoarseK2 = 6,
};

enum class ReleaseMode : int32_t {
    None = 0,
    StaticDrop = 1,
    TsafirDouble = 2,
    TsafirStaged = 3,
    CondTable = 4,
};

enum class VictimPolicy : int32_t {
    None = 0,
    KueueLifo = 1,
    KueueDrs = 2,
    Tiresias2dLasSeg = 3,    // Current-segment attained GPU-seconds (exact SHADOW-03B/04 parity)
    Tiresias2dLasCum = 4,    // True cross-segment cumulative attained GPU-seconds
    WorkCapped2dLas = 5,     // Highest cumulative attained <= max_evict_gpu_s, fallback LIFO
    Tiresias2dLasMin = 6,    // Least attained GPU-seconds
};

struct VisibleJob {
    int64_t id = 0;          // External job key
    int32_t vc = 0;          // Virtual cluster / queue index
    Sec submit_s = 0;        // Submission timestamp (seconds)
    int32_t units = 1;       // Requested GPUs / CPUs (> 0)
    int32_t rank_min = 1;    // Strictly causal ranking duration estimate (1..10000 min)
    int32_t release_min = 1; // Strictly causal release/backfill estimate (1..10000 min)
    int32_t width_min = 1;   // Strictly causal width-only fallback (1..10000 min)
};

struct RunningJob {
    int32_t index = -1;       // Index into VisibleJob array
    int32_t vc = 0;           // Owning VC
    int32_t units = 0;        // Occupied GPUs / CPUs
    Sec cur_start_s = 0;      // Current execution segment start timestamp
    int64_t launch_seq = 0;   // Monotonic launch sequence (LIFO tie-break)
    Sec prior_done_s = 0;     // Cumulative completed seconds from prior preempted segments
    Sec projected_due_s = 0;  // Current causal projected release timestamp
    int32_t ext_count = 0;    // Number of dynamic overrun extensions already applied
    bool borrowed = false;    // True iff launched via external VC borrowing
};

struct ClusterState {
    Sec now_s = 0;
    int32_t capacity = 0;
    std::vector<int32_t> quota; // Per-VC current nominal quota
    std::vector<int32_t> busy;  // Per-VC current busy units

    int32_t used() const {
        int32_t u = 0;
        for (int32_t b : busy) u += b;
        return u;
    }

    int32_t total_debt() const {
        int32_t d = 0;
        for (size_t v = 0; v < busy.size(); ++v) {
            if (busy[v] > quota[v]) d += (busy[v] - quota[v]);
        }
        return d;
    }
};

// ---------------------------------------------------------------------------
// (b) Audited K2 Priority Comparator (exact bit-for-bit match to rl_policy.cpp)
// ---------------------------------------------------------------------------

struct RankItem {
    int64_t p = 1;
    int64_t d = 1;
    int64_t w = 1;
};

inline int pick_k2_rank(const RankItem* ready, int count, int64_t now_min = 0) {
    if (!ready || count < 1 || count > 100 || now_min < 0 || now_min > 2000000) return -1;
    for (int i = 0; i < count; ++i) {
        const auto& a = ready[i];
        if (a.p < 1 || a.p > 10000 || a.d < 0 || a.d > 1000000 || a.w < 1 || a.w > 1000) return -1;
    }
    if (count == 1) return 0;
    constexpr int64_t k = 2;
    int best = 0;
    int64_t denom = 0;
    for (int i = 0; i < count; ++i) {
        const auto& a = ready[i];
        const auto& b = ready[best];
        const int64_t slack = a.d - now_min - a.p;
        const int64_t den = a.p + k * (slack > 0 ? slack : 0);
        int64_t diff = a.w * denom - b.w * den;
        if (diff == 0) diff = a.w * b.p - b.w * a.p;
        if (i == 0 || diff > 0 || (diff == 0 && a.d < b.d)) {
            best = i;
            denom = den;
        }
    }
    return best;
}

inline int32_t rank_minutes_for(const VisibleJob& j, RankStrategy s) {
    return (s == RankStrategy::CoarseK2) ? j.width_min : j.rank_min;
}

inline int32_t release_minutes_for(const VisibleJob& j, RankStrategy s) {
    return (s == RankStrategy::CoarseK2) ? j.width_min : j.release_min;
}

inline bool is_protected_strategy(RankStrategy s) {
    return s == RankStrategy::Easy || s == RankStrategy::GuardSjf
        || s == RankStrategy::GuardK2 || s == RankStrategy::CoarseK2;
}

inline bool is_guarded_strategy(RankStrategy s) {
    return s == RankStrategy::GuardSjf || s == RankStrategy::GuardK2 || s == RankStrategy::CoarseK2;
}

// ---------------------------------------------------------------------------
// (c) Dynamic Overrun Release Projector (Tsafrir 2007 & Causal Survival Table)
// ---------------------------------------------------------------------------

struct SurvivalBreakpoint {
    Sec elapsed_s = 0;
    Sec rem_s = 60;
};

struct DynamicReleaseModel {
    ReleaseMode mode = ReleaseMode::None;
    std::vector<SurvivalBreakpoint> table; // Sorted strictly increasing by elapsed_s, starting at 0

    bool is_dynamic() const {
        return mode == ReleaseMode::TsafirDouble
            || mode == ReleaseMode::TsafirStaged
            || mode == ReleaseMode::CondTable;
    }

    void validate() const {
        if (mode != ReleaseMode::CondTable) return;
        require(!table.empty(), "CondTable release mode requires non-empty breakpoints");
        require(table.front().elapsed_s == 0, "CondTable must start at elapsed_s == 0");
        for (size_t i = 0; i < table.size(); ++i) {
            require(table[i].rem_s >= 60 && table[i].rem_s <= 1000000000LL, "CondTable rem_s out of range");
            if (i > 0) require(table[i].elapsed_s > table[i - 1].elapsed_s, "CondTable elapsed_s must increase");
        }
    }

    Sec lookup_table(Sec elapsed_s) const {
        require(!table.empty(), "empty survival table");
        auto it = std::upper_bound(
            table.begin(), table.end(), elapsed_s,
            [](Sec e, const SurvivalBreakpoint& bp) { return e < bp.elapsed_s; });
        size_t idx = (it == table.begin()) ? 0 : static_cast<size_t>((it - table.begin()) - 1);
        return table[idx].rem_s;
    }

    Sec extension_seconds(Sec elapsed_s, int32_t ext_count) const {
        require(elapsed_s >= 0, "negative elapsed_s");
        switch (mode) {
            case ReleaseMode::TsafirDouble:
                return std::max<Sec>(60, elapsed_s);
            case ReleaseMode::TsafirStaged:
                if (ext_count == 0) return 60;
                if (ext_count == 1) return 900;
                if (ext_count == 2) return 1800;
                if (ext_count == 3) return 3600;
                return std::max<Sec>(3600, elapsed_s);
            case ReleaseMode::CondTable:
                return std::max<Sec>(60, lookup_table(elapsed_s));
            case ReleaseMode::None:
            case ReleaseMode::StaticDrop:
                break;
        }
        require(false, "extension_seconds called on non-dynamic release mode");
        return 60;
    }

    Sec initial_due(Sec start_s, int32_t release_min, Sec prior_done_s = 0, int32_t ext_count = 0) const {
        const Sec init_s = 60LL * static_cast<Sec>(release_min);
        if (prior_done_s == 0) return start_s + init_s;
        if (prior_done_s < init_s) return start_s + std::max<Sec>(60, init_s - prior_done_s);
        if (is_dynamic()) return start_s + extension_seconds(prior_done_s, ext_count);
        return start_s + 60;
    }

    Sec next_due_on_overrun(Sec now_s, Sec elapsed_s, int32_t ext_count) const {
        const Sec ext_s = extension_seconds(elapsed_s, ext_count);
        require(ext_s > 0, "non-positive dynamic extension");
        return now_s + ext_s;
    }

    static std::pair<Sec, int32_t> find_reserve_time(
        int32_t free_slots, int32_t need_units, Sec now_s, const std::map<Sec, int32_t>& predicted) {
        if (free_slots >= need_units) return {now_s, free_slots - need_units};
        int32_t possible = free_slots;
        for (auto it = predicted.upper_bound(now_s); it != predicted.end(); ++it) {
            possible += it->second;
            if (possible >= need_units) return {it->first, possible - need_units};
        }
        return {0, 0};
    }

    static int32_t slack_at_time(
        int32_t free_slots, int32_t need_units, Sec now_s, Sec target_s,
        const std::map<Sec, int32_t>& predicted) {
        int32_t possible = free_slots;
        for (auto it = predicted.upper_bound(now_s); it != predicted.end() && it->first <= target_s; ++it) {
            possible += it->second;
        }
        return possible - need_units;
    }
};

// ---------------------------------------------------------------------------
// (d) Kueue Per-VC borrowingLimit (with optional floor) & lendingLimit Gate
// ---------------------------------------------------------------------------

struct AdmissionConfig {
    int32_t global_budget_pct = 0;     // beta in 0..100
    int32_t borrow_cap_pct = 0;        // 0 = unlimited; >0 = proportional per-VC cap
    int32_t borrow_floor_units = 0;    // optional floor when borrow_cap_pct > 0 (default 0)
    int32_t lend_cap_pct = 100;        // 100 = unlimited; <100 = per-VC lendingLimit
    int32_t reserve_floor_pct = 0;     // R_min % cluster spare floor after borrow

    void validate() const {
        require(global_budget_pct >= 0 && global_budget_pct <= 100, "global_budget_pct out of [0,100]");
        require(borrow_cap_pct >= 0 && borrow_cap_pct <= 1000, "borrow_cap_pct out of [0,1000]");
        require(borrow_floor_units >= 0, "negative borrow_floor_units");
        require(lend_cap_pct >= 0 && lend_cap_pct <= 100, "lend_cap_pct out of [0,100]");
        require(reserve_floor_pct >= 0 && reserve_floor_pct <= 100, "reserve_floor_pct out of [0,100]");
    }

    int32_t global_budget(int32_t capacity) const {
        return capacity * global_budget_pct / 100;
    }

    int32_t reserve_floor(int32_t capacity) const {
        return capacity * reserve_floor_pct / 100;
    }

    int32_t vc_borrow_cap(int32_t vc_quota, int32_t capacity) const {
        const int32_t bud = global_budget(capacity);
        if (borrow_cap_pct <= 0) return bud;
        const int32_t prop = vc_quota * borrow_cap_pct / 100;
        return std::min(bud, std::max(borrow_floor_units, prop));
    }

    int32_t vc_min_keep(int32_t vc_quota) const {
        return vc_quota - (vc_quota * lend_cap_pct / 100);
    }
};

struct BorrowRoom {
    int32_t own_free = 0;
    int32_t borrow_left = 0;
    int32_t max_launch_units = 0;
    int32_t protected_other_vcs = 0;
};

struct AdmissionGate {
    static BorrowRoom compute_vc_borrow_room(
        const ClusterState& st, int32_t vc, const AdmissionConfig& cfg,
        int32_t used, int32_t debt, int32_t total_protected) {
        BorrowRoom br;
        const int32_t bud = cfg.global_budget(st.capacity);
        const int32_t res_floor = cfg.reserve_floor(st.capacity);
        const int32_t left = std::max(0, bud - debt);
        if (left <= 0 || st.capacity - used <= res_floor || st.quota[size_t(vc)] <= 0) return br;

        int32_t v_left = left;
        if (cfg.borrow_cap_pct > 0) {
            const int32_t vc_debt = std::max(0, st.busy[size_t(vc)] - st.quota[size_t(vc)]);
            const int32_t vcap = cfg.vc_borrow_cap(st.quota[size_t(vc)], st.capacity);
            v_left = std::min(v_left, std::max(0, vcap - vc_debt));
        }
        if (v_left <= 0) return br;

        const int32_t self_prot = (cfg.lend_cap_pct < 100)
            ? std::max(0, cfg.vc_min_keep(st.quota[size_t(vc)]) - st.busy[size_t(vc)])
            : 0;
        const int32_t prot_after_v = (cfg.lend_cap_pct < 100) ? (total_protected - self_prot) : 0;
        const int32_t cap_room_v = st.capacity - used - std::max(res_floor, prot_after_v);
        if (cap_room_v <= 0) return br;

        const int32_t own_free_v = std::max(0, st.quota[size_t(vc)] - st.busy[size_t(vc)]);
        br.own_free = own_free_v;
        br.borrow_left = v_left;
        br.protected_other_vcs = prot_after_v;
        br.max_launch_units = std::min(cap_room_v, own_free_v + v_left);
        return br;
    }

    static bool can_admit_borrow(const ClusterState& st, int32_t vc, int32_t units, const AdmissionConfig& cfg) {
        if (units <= 0 || vc < 0 || static_cast<size_t>(vc) >= st.quota.size()) return false;
        const int32_t used = st.used();
        const int32_t debt = st.total_debt();
        int32_t total_prot = 0;
        if (cfg.lend_cap_pct < 100) {
            for (size_t w = 0; w < st.quota.size(); ++w) {
                total_prot += std::max(0, cfg.vc_min_keep(st.quota[w]) - st.busy[w]);
            }
        }
        const BorrowRoom br = compute_vc_borrow_room(st, vc, cfg, used, debt, total_prot);
        return units > br.own_free && units <= br.max_launch_units;
    }
};

// ---------------------------------------------------------------------------
// (e) KAI Drain-Safe Reclaim Guard + Pluggable Victim Selector (COUNTERFACTUAL)
// ---------------------------------------------------------------------------

struct ReclaimConfig {
    int32_t reclaim_penalty_s = -1; // -1 = strictly non-preemptive (SAFE DEFAULT)
    bool drain_safe = true;         // MANDATORY DEFAULT ON: never preempt if quota[vc] < units
    VictimPolicy victim = VictimPolicy::KueueLifo;
    Sec max_evict_gpu_s = 0;        // Work-cap for WorkCapped2dLas (0 = uncapped)

    bool enabled() const { return reclaim_penalty_s >= 0 && victim != VictimPolicy::None; }
};

struct ReclaimDecision {
    int32_t freed_units = 0;
    int64_t drain_safe_skips = 0;
    std::vector<int32_t> victim_indices;
};

struct ReclaimGuard {
    // Exact integer DRS comparison: +1 if busy[ua]/quota[ua] > busy[ub]/quota[ub].
    static int drs_cmp(int32_t ua, int32_t ub,
                       const std::vector<int32_t>& cur_busy,
                       const std::vector<int32_t>& quota) {
        const int64_t qa = quota[size_t(ua)];
        const int64_t qb = quota[size_t(ub)];
        const int64_t ba = cur_busy[size_t(ua)];
        const int64_t bb = cur_busy[size_t(ub)];
        if (qa == 0 && qb == 0) return (ba != bb) ? (ba > bb ? 1 : -1) : 0;
        if (qa == 0) return 1;
        if (qb == 0) return -1;
        const int64_t lhs = ba * qb;
        const int64_t rhs = bb * qa;
        return (lhs != rhs) ? (lhs > rhs ? 1 : -1) : 0;
    }

    static bool is_victim_eligible(
        const ClusterState& st, const RunningJob& r, bool drain_safe, bool* skipped_by_drain_safe = nullptr) {
        if (!r.borrowed) return false;
        if (st.busy[size_t(r.vc)] <= st.quota[size_t(r.vc)]) return false;
        if (r.cur_start_s >= st.now_s) return false;
        if (drain_safe && st.quota[size_t(r.vc)] < r.units) {
            if (skipped_by_drain_safe) *skipped_by_drain_safe = true;
            return false;
        }
        return true;
    }

    static Sec attained_gpu_s(const RunningJob& r, Sec now_s, VictimPolicy policy) {
        const Sec seg = now_s - r.cur_start_s;
        if (policy == VictimPolicy::Tiresias2dLasSeg) return seg * static_cast<Sec>(r.units);
        return (r.prior_done_s + seg) * static_cast<Sec>(r.units);
    }

    static bool victim_better(
        const RunningJob& a, const RunningJob& b, const ReclaimConfig& cfg, Sec now_s,
        const std::vector<int32_t>& cur_busy, const std::vector<int32_t>& quota) {
        switch (cfg.victim) {
            case VictimPolicy::KueueDrs: {
                const int c = drs_cmp(a.vc, b.vc, cur_busy, quota);
                if (c != 0) return c > 0;
                break;
            }
            case VictimPolicy::Tiresias2dLasSeg:
            case VictimPolicy::Tiresias2dLasCum: {
                const Sec aa = attained_gpu_s(a, now_s, cfg.victim);
                const Sec bb = attained_gpu_s(b, now_s, cfg.victim);
                if (aa != bb) return aa > bb;
                break;
            }
            case VictimPolicy::WorkCapped2dLas: {
                const Sec aa = attained_gpu_s(a, now_s, VictimPolicy::Tiresias2dLasCum);
                const Sec bb = attained_gpu_s(b, now_s, VictimPolicy::Tiresias2dLasCum);
                const bool a_ok = (cfg.max_evict_gpu_s <= 0) || (aa <= cfg.max_evict_gpu_s);
                const bool b_ok = (cfg.max_evict_gpu_s <= 0) || (bb <= cfg.max_evict_gpu_s);
                if (a_ok != b_ok) return a_ok;
                if (a_ok && b_ok && aa != bb) return aa > bb;
                // Both exceed cap: fall back to LIFO (lowest-disruption newest start).
                break;
            }
            case VictimPolicy::Tiresias2dLasMin: {
                const Sec aa = attained_gpu_s(a, now_s, VictimPolicy::Tiresias2dLasSeg);
                const Sec bb = attained_gpu_s(b, now_s, VictimPolicy::Tiresias2dLasSeg);
                if (aa != bb) return aa < bb;
                break;
            }
            case VictimPolicy::KueueLifo:
            case VictimPolicy::None:
                break;
        }
        return std::tie(a.cur_start_s, a.launch_seq) > std::tie(b.cur_start_s, b.launch_seq);
    }

    // need_units < 0 computes maximum reclaimable GPUs; need_units > 0 stops once freed >= need_units.
    static ReclaimDecision select_victims(
        int32_t need_units, const ClusterState& st, const std::vector<RunningJob>& running_borrowers,
        const ReclaimConfig& cfg) {
        ReclaimDecision out;
        if (!cfg.enabled()) return out;

        std::vector<const RunningJob*> cands;
        cands.reserve(running_borrowers.size());
        for (const auto& r : running_borrowers) {
            bool ds_skip = false;
            if (is_victim_eligible(st, r, cfg.drain_safe, &ds_skip)) {
                cands.push_back(&r);
            } else if (ds_skip) {
                ++out.drain_safe_skips;
            }
        }
        if (cands.empty()) return out;

        std::vector<int32_t> cur_busy = st.busy;
        std::vector<uint8_t> taken(cands.size(), 0);
        while (need_units < 0 || out.freed_units < need_units) {
            int best_pos = -1;
            for (size_t idx = 0; idx < cands.size(); ++idx) {
                if (taken[idx]) continue;
                const RunningJob& r = *cands[idx];
                if (cur_busy[size_t(r.vc)] <= st.quota[size_t(r.vc)]) continue;
                if (best_pos < 0 || victim_better(r, *cands[size_t(best_pos)], cfg, st.now_s, cur_busy, st.quota)) {
                    best_pos = static_cast<int>(idx);
                }
            }
            if (best_pos < 0) break;
            taken[size_t(best_pos)] = 1;
            const RunningJob& picked = *cands[size_t(best_pos)];
            out.victim_indices.push_back(picked.index);
            cur_busy[size_t(picked.vc)] -= picked.units;
            out.freed_units += picked.units;
        }
        return out;
    }
};

// ---------------------------------------------------------------------------
// (f) Unified Single-Step Dispatch Decision Primitives
// ---------------------------------------------------------------------------

struct ActiveReservation {
    int32_t vc = -1;
    int32_t job_idx = -1;
    int32_t units = 0;
    Sec reserve_vc = 0;
    int32_t slack_vc = 0;
    Sec target_cl = 0;
    int32_t slack_cl = 0;
    bool hard_block = false;
};

struct DispatchDecision {
    int32_t job_idx = -1;
    Sec reserve_s = 0;
    bool squeezed = false;
    bool no_reserve = false;
    bool anti_age_lock = false;
    int64_t reserve_rejects = 0;
};

inline DispatchDecision decide_own_quota_vc(
    const std::vector<VisibleJob>& jobs,
    const std::set<int32_t>& queue,
    Sec now_s,
    int32_t room,
    int32_t own_free,
    int32_t cluster_free,
    int32_t vc_quota,
    int32_t cluster_cap,
    bool check_cluster_pred,
    int32_t min_units_exclusive,
    const std::map<Sec, int32_t>& pred_vc,
    const std::map<Sec, int32_t>& pred_all,
    RankStrategy strat,
    ReleaseMode rel_mode) {

    DispatchDecision out;
    if (queue.empty() || room <= 0) return out;
    const int32_t head = *queue.begin();
    const VisibleJob& first = jobs[size_t(head)];
    const bool guard = is_guarded_strategy(strat);
    const bool protect = is_protected_strategy(strat);

    if (first.units <= room && first.units > min_units_exclusive) {
        if (strat == RankStrategy::Fit || strat == RankStrategy::Easy) {
            out.job_idx = head;
            return out;
        }
        if (guard && now_s - first.submit_s >= 3600) {
            out.job_idx = head;
            out.anti_age_lock = true;
            return out;
        }
    }

    Sec reserve_vc = 0, reserve_cl = 0;
    int32_t slack_vc = 0, slack_cl = 0;
    if (protect && rel_mode != ReleaseMode::None && first.units > room) {
        if (!check_cluster_pred) {
            auto [rt, sl] = DynamicReleaseModel::find_reserve_time(room, first.units, now_s, pred_vc);
            reserve_vc = rt;
            slack_vc = sl;
            if (!reserve_vc) {
                out.no_reserve = true;
                return out;
            }
        } else {
            const bool need_vc = first.units <= vc_quota;
            const bool need_cl = first.units <= cluster_cap;
            if (need_vc) {
                auto [rt, sl] = DynamicReleaseModel::find_reserve_time(own_free, first.units, now_s, pred_vc);
                reserve_vc = rt;
                slack_vc = sl;
            }
            if (need_cl) {
                auto [rt, sl] = DynamicReleaseModel::find_reserve_time(cluster_free, first.units, now_s, pred_all);
                reserve_cl = rt;
                slack_cl = sl;
            }
            if ((need_vc && !reserve_vc) || (need_cl && !reserve_cl)) {
                out.no_reserve = true;
                return out;
            }
        }
    }

    const Sec reserve = std::max(reserve_vc, reserve_cl);
    RankItem ready[kLookahead];
    int32_t ids[kLookahead];
    int n = 0, probed = 0;
    for (int32_t i : queue) {
        if (++probed > kLookahead) break;
        const VisibleJob& a = jobs[size_t(i)];
        if (a.units > room || a.units <= min_units_exclusive) continue;
        const int32_t rel_p = release_minutes_for(a, strat);
        if (reserve_vc && a.units > slack_vc && now_s + 60LL * rel_p > reserve_vc) {
            ++out.reserve_rejects;
            continue;
        }
        if (reserve_cl && a.units > slack_cl && now_s + 60LL * rel_p > reserve_cl) {
            ++out.reserve_rejects;
            continue;
        }
        if (strat == RankStrategy::Fit || strat == RankStrategy::Easy) {
            out.job_idx = i;
            out.reserve_s = reserve;
            out.squeezed = (reserve_vc && a.units > slack_vc) || (reserve_cl && a.units > slack_cl);
            return out;
        }
        const int32_t rank_p = rank_minutes_for(a, strat);
        const Sec age_room = std::max<Sec>(0, 60 - (now_s - a.submit_s) / 60);
        ready[n] = {rank_p, rank_p + age_room, 1};
        ids[n++] = i;
    }
    if (!n) return out;

    int shortest = 0;
    for (int j = 1; j < n; ++j) {
        if (ready[j].p < ready[shortest].p) shortest = j;
    }
    int best = (strat == RankStrategy::Sjf || strat == RankStrategy::GuardSjf)
        ? shortest
        : pick_k2_rank(ready, n, 0);
    require(best >= 0 && best < n, "invalid K2 rank result");
    const int32_t picked = ids[best];
    out.job_idx = picked;
    out.reserve_s = reserve;
    out.squeezed = (reserve_vc && jobs[size_t(picked)].units > slack_vc)
                || (reserve_cl && jobs[size_t(picked)].units > slack_cl);
    return out;
}

inline int32_t decide_borrow_vc(
    const std::vector<VisibleJob>& jobs,
    const std::set<int32_t>& queue,
    int32_t vc,
    Sec now_s,
    int32_t room,
    int32_t own_free,
    int32_t cluster_free,
    RankStrategy strat,
    bool pure_no_res,
    const std::vector<ActiveReservation>& active_res,
    int64_t* res_borrow_rejects_out = nullptr) {

    if (queue.empty() || room <= 0) return -1;
    if (pure_no_res) {
        // Exact SHADOW-03B compatibility path when bf==none && res==none && strat in {fit,sjf,k2}.
        std::map<Sec, int32_t> empty_pred;
        return decide_own_quota_vc(
            jobs, queue, now_s, room, room, room, room, room,
            false, 0, empty_pred, empty_pred, strat, ReleaseMode::None).job_idx;
    }

    RankItem ready[kLookahead];
    int32_t ids[kLookahead];
    int n = 0, probed = 0;
    for (int32_t i : queue) {
        if (++probed > kLookahead) break;
        const VisibleJob& a = jobs[size_t(i)];
        if (a.units > room || a.units <= own_free) continue;
        if (!active_res.empty()) {
            const int32_t rel_p = release_minutes_for(a, strat);
            bool blocked = false;
            for (const auto& ar : active_res) {
                // Critical invariant (SHADOW-04 Phase-B fix): never let a reserved job block itself!
                if (ar.job_idx == i) continue;
                if (ar.hard_block) {
                    if (vc == ar.vc || (cluster_free - a.units < ar.units)) {
                        blocked = true;
                        break;
                    }
                } else {
                    if (vc == ar.vc && a.units > ar.slack_vc && now_s + 60LL * rel_p > ar.reserve_vc) {
                        blocked = true;
                        break;
                    }
                    if (a.units > ar.slack_cl && now_s + 60LL * rel_p > ar.target_cl) {
                        blocked = true;
                        break;
                    }
                }
            }
            if (blocked) {
                if (res_borrow_rejects_out) ++(*res_borrow_rejects_out);
                continue;
            }
        }
        if (strat == RankStrategy::Fit || strat == RankStrategy::Easy) return i;
        const int32_t rank_p = rank_minutes_for(a, strat);
        const Sec age_room = std::max<Sec>(0, 60 - (now_s - a.submit_s) / 60);
        ready[n] = {rank_p, rank_p + age_room, 1};
        ids[n++] = i;
    }
    if (!n) return -1;
    int shortest = 0;
    for (int j = 1; j < n; ++j) {
        if (ready[j].p < ready[shortest].p) shortest = j;
    }
    const int best = (strat == RankStrategy::Sjf || strat == RankStrategy::GuardSjf)
        ? shortest
        : pick_k2_rank(ready, n, 0);
    require(best >= 0 && best < n, "invalid K2 borrow rank result");
    return ids[best];
}

} // namespace routelab::shadow

#endif // ROUTELAB_SHADOW_POLICY_HPP
