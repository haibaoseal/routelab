"""C++23 code generators for all EXP-010 (Task E3) execution backends.

Zero-allocation, UB-free, bit-exact across:
- Compile-once Bytecode VM (VM_GCC, VM_FTLC)
- FTLC 0.4.26 (FTLC_PerAST_B1, FTLC_ThinLink, FTLC_FatBatched)
- GCC 13.3.0 & Clang 18.1.3 best-engineered .so + ctypes (ThinSO, FatSO_PCH)
- Naive standalone PerAST baselines (GCC_PerAST_B1, Clang_PerAST_B1)

Important FTLC invariant: NO std::sort on plain int[] anywhere in FTLC-compiled code
(sorting of nbr[i] happens once in precomp_builder.cpp compiled by g++).
"""
from __future__ import annotations

from typing import Any, Dict, Sequence

# Shared C++ struct definition & exact UB-free arithmetic helpers.
_COMMON_STRUCT_AND_HELPERS = r"""
static constexpr int E3_MAXN = 64;
static constexpr int E3_MAXMAPS = 32;
static constexpr int E3_LAMBDA_NUM = 30;
static constexpr int E3_WORKLOAD_GLS = 0;
static constexpr int E3_WORKLOAD_HOTLOOP = 1;

struct PrecompMap {
    int32_t seed;
    int32_t n;
    int32_t init_len;
    int32_t pad0;
    int32_t dmat[E3_MAXN][E3_MAXN];
    int32_t nbr[E3_MAXN][E3_MAXN];
    int32_t rank_mat[E3_MAXN][E3_MAXN];
    int32_t nn1[E3_MAXN];
    int32_t nn2[E3_MAXN];
    uint16_t intr_mat[E3_MAXN][E3_MAXN];
    int16_t static_saddle_mat[E3_MAXN][E3_MAXN];
    int32_t init_tour[E3_MAXN];
    int32_t init_edge_saddle[E3_MAXN];
};

struct PrecompDataset {
    int32_t count;
    int32_t pad0;
    PrecompMap maps[E3_MAXMAPS];
};

typedef int64_t (*UtilFnPtr)(int, int, int, int, int, int, int);

static inline int64_t s_clamp_val(int64_t x) {
    if (x > 4000000000000000000LL) return 4000000000000000000LL;
    if (x < -4000000000000000000LL) return -4000000000000000000LL;
    return x;
}
static inline int64_t s_clamp_mul(int64_t x) {
    if (x > 2000000000LL) return 2000000000LL;
    if (x < -2000000000LL) return -2000000000LL;
    return x;
}
static inline int64_t s_add(int64_t a, int64_t b) { return s_clamp_val(a) + s_clamp_val(b); }
static inline int64_t s_sub(int64_t a, int64_t b) { return s_clamp_val(a) - s_clamp_val(b); }
static inline int64_t s_mul(int64_t a, int64_t b) { return s_clamp_mul(a) * s_clamp_mul(b); }
static inline int64_t s_div(int64_t a, int64_t b) {
    int64_t aa = s_clamp_val(a);
    int64_t bb = s_clamp_val(b);
    int64_t d = (bb <= 0) ? 1LL : bb;
    return aa / d;
}
static inline int64_t s_min(int64_t a, int64_t b) { return (a < b) ? a : b; }
static inline int64_t s_max(int64_t a, int64_t b) { return (a > b) ? a : b; }
static inline int64_t s_abs(int64_t a) { int64_t x = s_clamp_val(a); return (x < 0) ? -x : x; }
static inline int64_t s_neg(int64_t a) { return -s_clamp_val(a); }
static inline int64_t s_pos(int64_t a) { int64_t x = s_clamp_val(a); return (x > 0) ? x : 0LL; }
"""

_SOLVER_KERNELS = r"""
static inline uint64_t mix64(uint64_t h, uint64_t v) {
    h ^= v + 0x9e3779b97f4a7c15ULL + (h << 6) + (h >> 2);
    return h;
}

static inline int e3_tour_length(const int* t, int n, const int32_t dmat[E3_MAXN][E3_MAXN]) {
    int tot = 0;
    for (int i = 0; i < n; ++i) tot += dmat[t[i]][t[(i + 1 == n) ? 0 : (i + 1)]];
    return tot;
}

static inline void e3_canonicalize_from_0(int* t, int n) {
    int pos = 0;
    for (int i = 0; i < n; ++i) if (t[i] == 0) { pos = i; break; }
    int tmp[E3_MAXN];
    for (int i = 0; i < n; ++i) tmp[i] = t[(pos + i) % n];
    for (int i = 0; i < n; ++i) t[i] = tmp[i];
}

static bool e3_fast_2opt_cost(
    int* tour,
    int n,
    const int32_t cost[E3_MAXN][E3_MAXN],
    const int32_t nbr[E3_MAXN][E3_MAXN],
    bool* dlb_in,
    bool exact_sweep
) {
    bool local_dlb[E3_MAXN];
    if (!dlb_in) {
        for (int i = 0; i < n; ++i) local_dlb[i] = false;
    }
    bool* dlb = dlb_in ? dlb_in : local_dlb;
    int pos[E3_MAXN];
    for (int i = 0; i < n; ++i) pos[tour[i]] = i;

    int lim = (n - 1 < 24) ? (n - 1) : 24;
    bool ever_changed = false;
    bool improved = true;
    while (improved) {
        improved = false;
        for (int i = 0; i < n; ++i) {
            int a = tour[i];
            if (dlb[a]) continue;
            int i_next = (i + 1 == n) ? 0 : (i + 1);
            int b = tour[i_next];
            int cab = cost[a][b];
            bool found = false;

            for (int r = 0; r < lim; ++r) {
                int c = nbr[a][r];
                int cac = cost[a][c];
                if (exact_sweep && cac >= cab) break;
                int j = pos[c];
                if (j == i) continue;
                int j_next = (j + 1 == n) ? 0 : (j + 1);
                int d = tour[j_next];
                if (c == b || d == a) continue;
                if (cab + cost[c][d] > cac + cost[b][d]) {
                    int len_arc = (j - i_next + n) % n + 1;
                    int lo = i_next, hi = j;
                    for (int k = 0; k < len_arc / 2; ++k) {
                        int u = tour[lo], v = tour[hi];
                        tour[lo] = v; tour[hi] = u;
                        pos[v] = lo; pos[u] = hi;
                        lo = (lo + 1 == n) ? 0 : (lo + 1);
                        hi = (hi == 0) ? (n - 1) : (hi - 1);
                    }
                    dlb[a] = dlb[b] = dlb[c] = dlb[d] = false;
                    found = true;
                    improved = true;
                    ever_changed = true;
                    break;
                }
            }
            if (!found) dlb[a] = true;
        }
    }
    if (exact_sweep) {
        while (true) {
            bool any = false;
            for (int i = 0; i < n - 1; ++i) {
                int a = tour[i], b = tour[i + 1];
                int cab = cost[a][b];
                for (int j = i + 2; j < n; ++j) {
                    if (i == 0 && j == n - 1) continue;
                    int c = tour[j], d = tour[(j + 1 == n) ? 0 : (j + 1)];
                    if (cab + cost[c][d] > cost[a][c] + cost[b][d]) {
                        int lo = i + 1, hi = j;
                        while (lo < hi) {
                            int tmp = tour[lo]; tour[lo] = tour[hi]; tour[hi] = tmp;
                            ++lo; --hi;
                        }
                        any = true;
                        ever_changed = true;
                        cab = cost[tour[i]][tour[i + 1]];
                        b = tour[i + 1];
                    }
                }
            }
            if (!any) break;
        }
    }
    return ever_changed;
}

static void e3_compute_fast_edge_saddles(
    const int* tour,
    int n,
    const int32_t dmat[E3_MAXN][E3_MAXN],
    const int32_t nbr[E3_MAXN][E3_MAXN],
    int* edge_saddle_rel_milli
) {
    int pos[E3_MAXN];
    for (int i = 0; i < n; ++i) pos[tour[i]] = i;
    int lim = (n - 1 < 8) ? (n - 1) : 8;
    for (int i = 0; i < n; ++i) {
        int a = tour[i];
        int b = tour[(i + 1 == n) ? 0 : (i + 1)];
        int dab = dmat[a][b];
        int best_d = -1000000000;
        for (int r = 0; r < lim; ++r) {
            int c = nbr[a][r];
            int j = pos[c];
            if (j == i) continue;
            int d = tour[(j + 1 == n) ? 0 : (j + 1)];
            if (c == b || d == a) continue;
            int delta = dab + dmat[c][d] - dmat[a][c] - dmat[b][d];
            if (delta > best_d) best_d = delta;
        }
        for (int r = 0; r < lim; ++r) {
            int d = nbr[b][r];
            int jn = pos[d];
            int j = (jn == 0) ? (n - 1) : (jn - 1);
            if (j == i) continue;
            int c = tour[j];
            if (c == b || d == a) continue;
            int delta = dab + dmat[c][d] - dmat[a][c] - dmat[b][d];
            if (delta > best_d) best_d = delta;
        }
        int val = (dab > 0 && best_d > -100000000) ? int((int64_t(best_d) * 1000) / dab) : -10000;
        if (val < -10000) val = -10000;
        if (val > 10000) val = 10000;
        edge_saddle_rel_milli[i] = val;
    }
}

template <typename UtilFn>
static void run_gls_kernel(
    const PrecompDataset* ds,
    int num_maps,
    int fixed_iters,
    int need_saddle,
    UtilFn fn,
    int64_t* out_total_len,
    uint64_t* out_cksum,
    int32_t* opt_tour_dump
) {
    int64_t total_len = 0;
    uint64_t ck = 0xcbf29ce484222325ULL;
    int best_tour[E3_MAXN], cur_tour[E3_MAXN], cand_tour[E3_MAXN];
    int32_t aug[E3_MAXN][E3_MAXN];
    uint16_t pen[E3_MAXN][E3_MAXN];
    bool dlb[E3_MAXN];
    int edge_saddle[E3_MAXN];

    for (int mi = 0; mi < num_maps; ++mi) {
        const PrecompMap& m = ds->maps[mi];
        const int n = m.n;
        for (int i = 0; i < n; ++i) {
            cur_tour[i] = m.init_tour[i];
            best_tour[i] = m.init_tour[i];
            dlb[i] = true;
            edge_saddle[i] = -1000;
            for (int j = 0; j < n; ++j) {
                aug[i][j] = m.dmat[i][j];
                pen[i][j] = 0;
            }
        }
        int best_len = m.init_len;
        int lam = (best_len * E3_LAMBDA_NUM) / (100 * n);
        if (lam < 1) lam = 1;
        bool saddle_dirty = true;

        for (int iter = 1; iter < fixed_iters; ++iter) {
            if (need_saddle && saddle_dirty) {
                e3_compute_fast_edge_saddles(cur_tour, n, m.dmat, m.nbr, edge_saddle);
                saddle_dirty = false;
            }
            int64_t best_util = -9000000000000000000LL;
            int best_e = 0;
            for (int i = 0; i < n; ++i) {
                int u = cur_tour[i];
                int v = cur_tour[(i + 1 == n) ? 0 : (i + 1)];
                int duv = m.dmat[u][v];
                int rsum = m.rank_mat[u][v] + m.rank_mat[v][u];
                int rviol = (duv > m.nn2[u] ? duv - m.nn2[u] : 0)
                          + (duv > m.nn2[v] ? duv - m.nn2[v] : 0);
                int intr = int(m.intr_mat[u][v]);
                int nn1m = (m.nn1[u] < m.nn1[v]) ? m.nn1[u] : m.nn1[v];
                int64_t util = fn(duv, rsum, edge_saddle[i], rviol, intr, nn1m, int(pen[u][v]));
                if (util > best_util) {
                    best_util = util;
                    best_e = i;
                }
            }
            int pu = cur_tour[best_e];
            int pv = cur_tour[(best_e + 1 == n) ? 0 : (best_e + 1)];
            ++pen[pu][pv];
            ++pen[pv][pu];
            aug[pu][pv] += lam;
            aug[pv][pu] += lam;
            dlb[pu] = false;
            dlb[pv] = false;

            bool changed = e3_fast_2opt_cost(cur_tour, n, aug, m.nbr, dlb, false);
            if (changed) saddle_dirty = true;

            int tlen = e3_tour_length(cur_tour, n, m.dmat);
            if (tlen < best_len) {
                for (int i = 0; i < n; ++i) cand_tour[i] = cur_tour[i];
                e3_fast_2opt_cost(cand_tour, n, m.dmat, m.nbr, nullptr, true);
                int plen = e3_tour_length(cand_tour, n, m.dmat);
                if (plen < best_len) {
                    best_len = plen;
                    for (int i = 0; i < n; ++i) best_tour[i] = cand_tour[i];
                }
            }
        }
        e3_fast_2opt_cost(best_tour, n, m.dmat, m.nbr, nullptr, true);
        best_len = e3_tour_length(best_tour, n, m.dmat);
        e3_canonicalize_from_0(best_tour, n);
        total_len += best_len;
        ck = mix64(ck, uint64_t(uint32_t(m.seed)));
        ck = mix64(ck, uint64_t(uint32_t(best_len)));
        for (int i = 0; i < n; ++i) {
            ck = mix64(ck, uint64_t(uint32_t(best_tour[i])));
        }
        if (opt_tour_dump) {
            int32_t* dst = opt_tour_dump + mi * E3_MAXN;
            for (int i = 0; i < n; ++i) dst[i] = best_tour[i];
        }
    }
    *out_total_len = total_len;
    *out_cksum = ck;
}

template <typename UtilFn>
static void run_hotloop_kernel(
    const PrecompDataset* ds,
    int num_maps,
    int rounds,
    UtilFn fn,
    int64_t* out_total_len,
    uint64_t* out_cksum
) {
    int64_t total_tag = 0;
    uint64_t ck = 0xcbf29ce484222325ULL;
    for (int mi = 0; mi < num_maps; ++mi) {
        const PrecompMap& m = ds->maps[mi];
        const int n = m.n;
        int32_t prev_j = 0;
        uint64_t acc = 0x123456789abcdef0ULL;
        for (int r = 0; r < rounds; ++r) {
            for (int i = 0; i < n; ++i) {
                int64_t best_u = -9000000000000000000LL;
                int32_t best_j = -1;
                const int nn1_i = m.nn1[i];
                const int nn2_i = m.nn2[i];
                const int pbase = r + prev_j;
                for (int j = 0; j < n; ++j) {
                    if (j == i) continue;
                    int duv = m.dmat[i][j];
                    int rsum = m.rank_mat[i][j] + m.rank_mat[j][i];
                    int ssad = int(m.static_saddle_mat[i][j]);
                    int rviol = (duv > nn2_i ? duv - nn2_i : 0)
                              + (duv > m.nn2[j] ? duv - m.nn2[j] : 0);
                    int intr = int(m.intr_mat[i][j]);
                    int nn1m = (nn1_i < m.nn1[j]) ? nn1_i : m.nn1[j];
                    int p_cnt = (pbase + ((i ^ j ^ prev_j) & 7)) & 7;
                    int64_t u = fn(duv, rsum, ssad, rviol, intr, nn1m, p_cnt);
                    if (u > best_u) {
                        best_u = u;
                        best_j = j;
                    }
                }
                prev_j = best_j;
                acc = (acc * 1315423911ULL) ^ (uint64_t(best_u) + uint64_t(uint32_t(best_j)) * 0x9e3779b97f4a7c15ULL);
            }
        }
        total_tag += int64_t(acc & 0xffffULL);
        ck = mix64(ck, acc);
    }
    *out_total_len = total_tag;
    *out_cksum = ck;
}

static bool load_dataset_file(const char* path, PrecompDataset* out_ds) {
    FILE* f = std::fopen(path, "rb");
    if (!f) return false;
    size_t got = std::fread(out_ds, 1, sizeof(PrecompDataset), f);
    std::fclose(f);
    return got == sizeof(PrecompDataset) && out_ds->count == E3_MAXMAPS;
}
"""

_HEADERLESS_HELPERS = r"""
typedef long int64_t;
typedef int64_t i64;
static inline i64 s_clamp_val(i64 x) {
    if (x > 4000000000000000000LL) return 4000000000000000000LL;
    if (x < -4000000000000000000LL) return -4000000000000000000LL;
    return x;
}
static inline i64 s_clamp_mul(i64 x) {
    if (x > 2000000000LL) return 2000000000LL;
    if (x < -2000000000LL) return -2000000000LL;
    return x;
}
static inline i64 s_add(i64 a, i64 b) { return s_clamp_val(a) + s_clamp_val(b); }
static inline i64 s_sub(i64 a, i64 b) { return s_clamp_val(a) - s_clamp_val(b); }
static inline i64 s_mul(i64 a, i64 b) { return s_clamp_mul(a) * s_clamp_mul(b); }
static inline i64 s_div(i64 a, i64 b) {
    i64 aa = s_clamp_val(a);
    i64 bb = s_clamp_val(b);
    i64 d = (bb <= 0) ? 1LL : bb;
    return aa / d;
}
static inline i64 s_min(i64 a, i64 b) { return (a < b) ? a : b; }
static inline i64 s_max(i64 a, i64 b) { return (a > b) ? a : b; }
static inline i64 s_abs(i64 a) { i64 x = s_clamp_val(a); return (x < 0) ? -x : x; }
static inline i64 s_neg(i64 a) { return -s_clamp_val(a); }
static inline i64 s_pos(i64 a) { i64 x = s_clamp_val(a); return (x > 0) ? x : 0LL; }
typedef i64 (*UtilFnPtr)(int, int, int, int, int, int, int);
"""


def gen_precomp_builder_cpp() -> str:
    return (
        r"""// Compiled once by /usr/bin/g++ -O3 to produce dataset_precomp.bin.
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <algorithm>
"""
        + _COMMON_STRUCT_AND_HELPERS
        + _SOLVER_KERNELS
        + r"""
static inline int isqrt64(int64_t x) {
    if (x <= 0) return 0;
    int64_t r = 0, bit = int64_t(1) << 62;
    while (bit > x) bit >>= 2;
    while (bit != 0) {
        if (x >= r + bit) { x -= r + bit; r = (r >> 1) + bit; }
        else { r >>= 1; }
        bit >>= 2;
    }
    return static_cast<int>(r);
}

static void build_nn(int n, const int32_t dmat[E3_MAXN][E3_MAXN], int* out) {
    bool used[E3_MAXN] = {};
    out[0] = 0; used[0] = true;
    int cur = 0;
    for (int step = 1; step < n; ++step) {
        int best = 1000000000, pick = -1;
        for (int j = 0; j < n; ++j) {
            if (!used[j] && dmat[cur][j] < best) { best = dmat[cur][j]; pick = j; }
        }
        out[step] = pick; used[pick] = true; cur = pick;
    }
}

static PrecompDataset g_ds;

int main(int argc, char** argv) {
    if (argc != 3) return 2;
    FILE* fin = std::fopen(argv[1], "rb");
    if (!fin) return 3;
    int32_t count = 0;
    if (std::fread(&count, sizeof(int32_t), 1, fin) != 1 || count != E3_MAXMAPS) return 4;
    g_ds.count = count;
    g_ds.pad0 = 0;

    for (int mi = 0; mi < count; ++mi) {
        PrecompMap& m = g_ds.maps[mi];
        int32_t px[E3_MAXN], py[E3_MAXN];
        if (std::fread(&m.seed, sizeof(int32_t), 1, fin) != 1) return 5;
        if (std::fread(&m.n, sizeof(int32_t), 1, fin) != 1 || m.n != E3_MAXN) return 6;
        if (std::fread(px, sizeof(int32_t), E3_MAXN, fin) != E3_MAXN) return 7;
        if (std::fread(py, sizeof(int32_t), E3_MAXN, fin) != E3_MAXN) return 8;
        for (int i = 0; i < E3_MAXN; ++i) {
            if (std::fread(m.dmat[i], sizeof(int32_t), E3_MAXN, fin) != E3_MAXN) return 9;
        }
        const int n = m.n;
        int64_t sx = 0, sy = 0;
        for (int i = 0; i < n; ++i) { sx += px[i]; sy += py[i]; }
        int64_t cx = sx / n, cy = sy / n;
        int max_dc = 1;
        for (int i = 0; i < n; ++i) {
            int64_t dx = px[i] - cx, dy = py[i] - cy;
            int dc = isqrt64(dx * dx + dy * dy);
            if (dc > max_dc) max_dc = dc;

            int cnt = 0;
            for (int j = 0; j < n; ++j) if (j != i) m.nbr[i][cnt++] = j;
            std::sort(m.nbr[i], m.nbr[i] + cnt, [&m, i](int a, int b) {
                if (m.dmat[i][a] != m.dmat[i][b]) return m.dmat[i][a] < m.dmat[i][b];
                return a < b;
            });
            m.nbr[i][cnt] = i;
            m.rank_mat[i][i] = 0;
            for (int r = 0; r < cnt; ++r) m.rank_mat[i][m.nbr[i][r]] = r + 1;
            m.nn1[i] = m.dmat[i][m.nbr[i][0]];
            m.nn2[i] = m.dmat[i][m.nbr[i][1]];
        }
        for (int i = 0; i < n; ++i) {
            m.intr_mat[i][i] = 0;
            for (int j = i + 1; j < n; ++j) {
                int64_t mx = (int64_t(px[i]) + int64_t(px[j])) / 2;
                int64_t my = (int64_t(py[i]) + int64_t(py[j])) / 2;
                int64_t mdx = mx - cx, mdy = my - cy;
                int mdist = isqrt64(mdx * mdx + mdy * mdy);
                int val = 1000 - int((int64_t(mdist) * 1000) / max_dc);
                if (val < 0) val = 0;
                m.intr_mat[i][j] = static_cast<uint16_t>(val);
                m.intr_mat[j][i] = static_cast<uint16_t>(val);
            }
        }
        for (int i = 0; i < n; ++i) {
            for (int j = 0; j < n; ++j) {
                int duv = m.dmat[i][j];
                int denom = (duv > 1) ? duv : 1;
                int val = int((int64_t(duv - m.nn2[i]) * 1000) / denom);
                if (val < -10000) val = -10000;
                if (val > 10000) val = 10000;
                m.static_saddle_mat[i][j] = static_cast<int16_t>(val);
            }
        }
        build_nn(n, m.dmat, m.init_tour);
        e3_fast_2opt_cost(m.init_tour, n, m.dmat, m.nbr, nullptr, true);
        m.init_len = e3_tour_length(m.init_tour, n, m.dmat);
        m.pad0 = 0;
        e3_compute_fast_edge_saddles(m.init_tour, n, m.dmat, m.nbr, m.init_edge_saddle);
    }
    std::fclose(fin);

    FILE* fout = std::fopen(argv[2], "wb");
    if (!fout) return 10;
    size_t wrote = std::fwrite(&g_ds, 1, sizeof(PrecompDataset), fout);
    std::fclose(fout);
    if (wrote != sizeof(PrecompDataset)) return 11;
    std::printf("OK %zu\n", sizeof(PrecompDataset));
    return 0;
}
"""
    )


def gen_vm_cpp() -> str:
    """Compile-once native C++ RPN Bytecode VM (zero per-AST recompilation)."""
    return (
        r"""// Compile-once native C++ RPN Bytecode VM (EXP-010 Task E3).
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <chrono>
"""
        + _COMMON_STRUCT_AND_HELPERS
        + _SOLVER_KERNELS
        + r"""
struct VmInstr {
    int32_t op;
    int32_t pad;
    int64_t imm;
};

static constexpr int MAX_INSTR = 16;

struct VmProg {
    int32_t len;
    VmInstr ins[MAX_INSTR];

    inline int64_t operator()(int duv, int rank_sum, int saddle_milli, int reg_viol, int intr_mid, int nn1_min, int p_cnt) const {
        int64_t vars[7] = {
            int64_t(duv), int64_t(rank_sum), int64_t(saddle_milli),
            int64_t(reg_viol), int64_t(intr_mid), int64_t(nn1_min), int64_t(p_cnt)
        };
        int64_t st[MAX_INSTR];
        int sp = 0;
        for (int k = 0; k < len; ++k) {
            int32_t op = ins[k].op;
            switch (op) {
                case 0: st[sp++] = vars[ins[k].imm]; break;
                case 1: st[sp++] = ins[k].imm; break;
                case 2: st[sp - 1] = s_abs(st[sp - 1]); break;
                case 3: st[sp - 1] = s_neg(st[sp - 1]); break;
                case 4: st[sp - 1] = s_pos(st[sp - 1]); break;
                case 5: { int64_t b = st[--sp]; st[sp - 1] = s_add(st[sp - 1], b); break; }
                case 6: { int64_t b = st[--sp]; st[sp - 1] = s_sub(st[sp - 1], b); break; }
                case 7: { int64_t b = st[--sp]; st[sp - 1] = s_mul(st[sp - 1], b); break; }
                case 8: { int64_t b = st[--sp]; st[sp - 1] = s_div(st[sp - 1], b); break; }
                case 9: { int64_t b = st[--sp]; st[sp - 1] = s_min(st[sp - 1], b); break; }
                case 10: { int64_t b = st[--sp]; st[sp - 1] = s_max(st[sp - 1], b); break; }
                default: break;
            }
        }
        return st[0];
    }
};

static PrecompDataset g_ds;
static VmProg g_progs[2048];
static int32_t g_idxs[2048];
static int32_t g_need_sad[2048];
static int64_t g_out_lens[2048];
static uint64_t g_out_cks[2048];

int main(int argc, char** argv) {
    if (argc < 6) return 2;
    const char* ds_path = argv[1];
    const char* prog_path = argv[2];
    const int workload = std::atoi(argv[3]);
    const int num_maps = std::atoi(argv[4]);
    const int param = std::atoi(argv[5]);
    if (!load_dataset_file(ds_path, &g_ds)) return 3;

    FILE* fp = std::fopen(prog_path, "rb");
    if (!fp) return 4;
    int32_t n_progs = 0;
    if (std::fread(&n_progs, sizeof(int32_t), 1, fp) != 1 || n_progs < 1 || n_progs > 2048) return 5;
    for (int p = 0; p < n_progs; ++p) {
        int32_t hdr[4];
        if (std::fread(hdr, sizeof(int32_t), 4, fp) != 4) return 6;
        g_idxs[p] = hdr[0];
        g_need_sad[p] = hdr[1];
        int32_t plen = hdr[2];
        if (plen < 1 || plen > MAX_INSTR) return 7;
        g_progs[p].len = plen;
        if (std::fread(g_progs[p].ins, sizeof(VmInstr), size_t(plen), fp) != size_t(plen)) return 8;
    }
    std::fclose(fp);

    auto t0 = std::chrono::steady_clock::now();
    for (int p = 0; p < n_progs; ++p) {
        if (workload == E3_WORKLOAD_GLS) {
            run_gls_kernel(&g_ds, num_maps, param, g_need_sad[p], g_progs[p], &g_out_lens[p], &g_out_cks[p], nullptr);
        } else {
            run_hotloop_kernel(&g_ds, num_maps, param, g_progs[p], &g_out_lens[p], &g_out_cks[p]);
        }
    }
    auto t1 = std::chrono::steady_clock::now();
    double exec_ms = std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count() / 1e6;
    std::printf("EXEC_MS %.6f\n", exec_ms);
    for (int p = 0; p < n_progs; ++p) {
        std::printf("%d %lld %llu\n", g_idxs[p], (long long)g_out_lens[p], (unsigned long long)g_out_cks[p]);
    }
    return 0;
}
"""
    )


def gen_host_so_cpp() -> str:
    """Precompiled host engine shared library (.so) for GCC_ThinSO / Clang_ThinSO."""
    return (
        r"""// Precompiled host engine .so for ThinSO ctypes backends (EXP-010 Task E3).
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <chrono>
"""
        + _COMMON_STRUCT_AND_HELPERS
        + _SOLVER_KERNELS
        + r"""
extern "C" void* e3_load_dataset(const char* path) {
    PrecompDataset* ds = static_cast<PrecompDataset*>(std::malloc(sizeof(PrecompDataset)));
    if (!ds) return nullptr;
    if (!load_dataset_file(path, ds)) {
        std::free(ds);
        return nullptr;
    }
    return ds;
}

extern "C" void e3_free_dataset(void* ptr) {
    if (ptr) std::free(ptr);
}

extern "C" double e3_eval_fn_table(
    const void* ds_ptr,
    int workload,
    int num_maps,
    int param,
    int count,
    UtilFnPtr* fns,
    const int32_t* need_saddles,
    int64_t* out_lens,
    uint64_t* out_cks
) {
    const PrecompDataset* ds = static_cast<const PrecompDataset*>(ds_ptr);
    auto t0 = std::chrono::steady_clock::now();
    for (int k = 0; k < count; ++k) {
        if (workload == E3_WORKLOAD_GLS) {
            run_gls_kernel(ds, num_maps, param, need_saddles[k], fns[k], &out_lens[k], &out_cks[k], nullptr);
        } else {
            run_hotloop_kernel(ds, num_maps, param, fns[k], &out_lens[k], &out_cks[k]);
        }
    }
    auto t1 = std::chrono::steady_clock::now();
    return std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count() / 1e6;
}
"""
    )


def gen_host_ftlc_o_cpp() -> str:
    """Precompiled host engine object (.o) for FTLC_ThinLink."""
    return (
        r"""// Precompiled host engine .o for FTLC_ThinLink (EXP-010 Task E3).
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <chrono>
"""
        + _COMMON_STRUCT_AND_HELPERS
        + _SOLVER_KERNELS
        + r"""
extern "C" const int32_t e3_batch_count;
extern "C" const int32_t e3_batch_idxs[];
extern "C" const int32_t e3_batch_need_sad[];
extern "C" UtilFnPtr e3_batch_fns[];

static PrecompDataset g_ds;

int main(int argc, char** argv) {
    if (argc < 5) return 2;
    const char* ds_path = argv[1];
    const int workload = std::atoi(argv[2]);
    const int num_maps = std::atoi(argv[3]);
    const int param = std::atoi(argv[4]);
    if (!load_dataset_file(ds_path, &g_ds)) return 3;

    int64_t lens[512];
    uint64_t cks[512];
    int n = e3_batch_count;
    if (n > 512) return 4;

    auto t0 = std::chrono::steady_clock::now();
    for (int k = 0; k < n; ++k) {
        if (workload == E3_WORKLOAD_GLS) {
            run_gls_kernel(&g_ds, num_maps, param, e3_batch_need_sad[k], e3_batch_fns[k], &lens[k], &cks[k], nullptr);
        } else {
            run_hotloop_kernel(&g_ds, num_maps, param, e3_batch_fns[k], &lens[k], &cks[k]);
        }
    }
    auto t1 = std::chrono::steady_clock::now();
    double exec_ms = std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count() / 1e6;
    std::printf("EXEC_MS %.6f\n", exec_ms);
    for (int k = 0; k < n; ++k) {
        std::printf("%d %lld %llu\n", e3_batch_idxs[k], (long long)lens[k], (unsigned long long)cks[k]);
    }
    return 0;
}
"""
    )


def gen_thin_batch_cpp(batch: Sequence[Dict[str, Any]], for_so: bool) -> str:
    """Headerless C++ candidate batch (ZERO #include directives!)."""
    lines = [_HEADERLESS_HELPERS]
    for k, e in enumerate(batch):
        lines.append(
            f"static i64 ast_{k}(int duv, int rank_sum, int saddle_milli, int reg_viol, "
            f"int intr_mid, int nn1_min, int p_cnt) {{\n"
            f"    (void)duv; (void)rank_sum; (void)saddle_milli; (void)reg_viol; "
            f"(void)intr_mid; (void)nn1_min; (void)p_cnt;\n"
            f"    return ({e['cpp_expr']});\n}}"
        )
    idxs = ", ".join(str(int(e["idx"])) for e in batch)
    sads = ", ".join("1" if e["need_saddle"] else "0" for e in batch)
    fns = ", ".join(f"ast_{k}" for k in range(len(batch)))
    if for_so:
        lines.append(
            f'extern "C" int e3_get_batch_count() {{ return {len(batch)}; }}\n'
            f'extern "C" void e3_fill_batch(int* out_idxs, int* out_sads, UtilFnPtr* out_fns) {{\n'
            f"    static const int idxs[] = {{{idxs}}};\n"
            f"    static const int sads[] = {{{sads}}};\n"
            f"    static const UtilFnPtr fns[] = {{{fns}}};\n"
            f"    for (int i = 0; i < {len(batch)}; ++i) {{\n"
            f"        out_idxs[i] = idxs[i]; out_sads[i] = sads[i]; out_fns[i] = fns[i];\n"
            f"    }}\n}}"
        )
    else:
        lines.append(
            f'extern "C" const int e3_batch_count = {len(batch)};\n'
            f'extern "C" const int e3_batch_idxs[] = {{{idxs}}};\n'
            f'extern "C" const int e3_batch_need_sad[] = {{{sads}}};\n'
            f'extern "C" UtilFnPtr e3_batch_fns[] = {{{fns}}};'
        )
    return "\n".join(lines) + "\n"


def gen_engine_inlined_hpp() -> str:
    """Precompiled Header (PCH) for GCC_FatSO_PCH and Clang_FatSO_PCH."""
    return (
        r"""#pragma once
#ifndef ROUTELAB_E3_PCH_INCLUDED
#define ROUTELAB_E3_PCH_INCLUDED
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <chrono>
"""
        + _COMMON_STRUCT_AND_HELPERS
        + _SOLVER_KERNELS
        + r"""
#endif
"""
    )


def gen_fat_so_batch_cpp(batch: Sequence[Dict[str, Any]], workload: str, include_header: bool) -> str:
    """Fully inlined multi-AST .so batch using precompiled header (GLS OR HotLoop only)."""
    lines = []
    if include_header:
        lines.append('#include "engine_inlined.hpp"')
    for k, e in enumerate(batch):
        lines.append(
            f"struct AstFunctor_{k} {{\n"
            f"    __attribute__((always_inline)) inline int64_t operator()(int duv, int rank_sum, int saddle_milli, int reg_viol, "
            f"int intr_mid, int nn1_min, int p_cnt) const {{\n"
            f"        (void)duv; (void)rank_sum; (void)saddle_milli; (void)reg_viol; "
            f"(void)intr_mid; (void)nn1_min; (void)p_cnt;\n"
            f"        return ({e['cpp_expr']});\n"
            f"    }}\n"
            f"}};"
        )
    idxs = ", ".join(str(int(e["idx"])) for e in batch)
    lines.append(
        'extern "C" double e3_run_fat_batch(const void* ds_ptr, int num_maps, int param, '
        'int* out_idxs, int64_t* out_lens, uint64_t* out_cks) {\n'
        '    const PrecompDataset* ds = static_cast<const PrecompDataset*>(ds_ptr);\n'
        f"    static const int idxs[] = {{{idxs}}};\n"
        f"    for (int i = 0; i < {len(batch)}; ++i) out_idxs[i] = idxs[i];\n"
        "    auto t0 = std::chrono::steady_clock::now();\n"
    )
    for k, e in enumerate(batch):
        ns = 1 if e["need_saddle"] else 0
        if workload == "gls":
            lines.append(
                f"    run_gls_kernel(ds, num_maps, param, {ns}, AstFunctor_{k}{{}}, &out_lens[{k}], &out_cks[{k}], nullptr);"
            )
        else:
            lines.append(
                f"    run_hotloop_kernel(ds, num_maps, param, AstFunctor_{k}{{}}, &out_lens[{k}], &out_cks[{k}]);"
            )
    lines.append(
        "    auto t1 = std::chrono::steady_clock::now();\n"
        "    return std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count() / 1e6;\n"
        "}\n"
    )
    return "\n".join(lines)


def gen_ftlc_fat_batch_cpp(
    batch: Sequence[Dict[str, Any]],
    workload: str,
    noinline_candidates: bool = False,
    allow_tour_dump: bool = False,
) -> str:
    """Standalone single-TU C++23 static ELF for FTLC_FatBatched (and PerAST_B1 baselines)."""
    lines = [
        "#include <cstdio>",
        "#include <cstdlib>",
        "#include <cstdint>",
        "#include <chrono>",
        _COMMON_STRUCT_AND_HELPERS,
        _SOLVER_KERNELS,
        "static PrecompDataset g_ds;",
    ]
    if noinline_candidates:
        for k, e in enumerate(batch):
            lines.append(
                f"static __attribute__((noinline)) int64_t candidate_ast_{k}(int duv, int rank_sum, int saddle_milli, int reg_viol, "
                f"int intr_mid, int nn1_min, int p_cnt) {{\n"
                f"    (void)duv; (void)rank_sum; (void)saddle_milli; (void)reg_viol; "
                f"(void)intr_mid; (void)nn1_min; (void)p_cnt;\n"
                f"    return ({e['cpp_expr']});\n}}"
            )
    else:
        for k, e in enumerate(batch):
            lines.append(
                f"struct AstFunctor_{k} {{\n"
                f"    inline int64_t operator()(int duv, int rank_sum, int saddle_milli, int reg_viol, "
                f"int intr_mid, int nn1_min, int p_cnt) const {{\n"
                f"        (void)duv; (void)rank_sum; (void)saddle_milli; (void)reg_viol; "
                f"(void)intr_mid; (void)nn1_min; (void)p_cnt;\n"
                f"        return ({e['cpp_expr']});\n"
                f"    }}\n"
                f"}};"
            )
    idxs = ", ".join(str(int(e["idx"])) for e in batch)
    lines.append(
        f"static const int g_idxs[{len(batch)}] = {{{idxs}}};\n"
        "int main(int argc, char** argv) {\n"
        "    if (argc < 4) return 2;\n"
        "    const char* ds_path = argv[1];\n"
        "    const int num_maps = std::atoi(argv[2]);\n"
        "    const int param = std::atoi(argv[3]);\n"
        + ("    const int dump_tours = (argc >= 5) ? std::atoi(argv[4]) : 0;\n" if allow_tour_dump else "")
        + "    if (!load_dataset_file(ds_path, &g_ds)) return 3;\n"
        f"    int64_t lens[{len(batch)}];\n"
        f"    uint64_t cks[{len(batch)}];\n"
        + ("    int32_t tours[E3_MAXMAPS * E3_MAXN];\n" if allow_tour_dump else "")
        + "    auto t0 = std::chrono::steady_clock::now();\n"
    )
    for k, e in enumerate(batch):
        ns = 1 if e["need_saddle"] else 0
        callee = f"candidate_ast_{k}" if noinline_candidates else f"AstFunctor_{k}{{}}"
        if workload == "gls":
            if allow_tour_dump:
                lines.append(
                    f"    run_gls_kernel(&g_ds, num_maps, param, {ns}, {callee}, &lens[{k}], &cks[{k}], dump_tours ? tours : nullptr);\n"
                    f"    if (dump_tours) {{\n"
                    f"        for (int mi = 0; mi < num_maps; ++mi) {{\n"
                    f"            std::printf(\"TOUR %d %d\", g_idxs[{k}], g_ds.maps[mi].seed);\n"
                    f"            for (int i = 0; i < E3_MAXN; ++i) std::printf(\" %d\", tours[mi * E3_MAXN + i]);\n"
                    f"            std::printf(\"\\n\");\n"
                    f"        }}\n"
                    f"    }}"
                )
            else:
                lines.append(
                    f"    run_gls_kernel(&g_ds, num_maps, param, {ns}, {callee}, &lens[{k}], &cks[{k}], nullptr);"
                )
        else:
            lines.append(
                f"    run_hotloop_kernel(&g_ds, num_maps, param, {callee}, &lens[{k}], &cks[{k}]);"
            )
    lines.append(
        "    auto t1 = std::chrono::steady_clock::now();\n"
        "    double exec_ms = std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count() / 1e6;\n"
        "    std::printf(\"EXEC_MS %.6f\\n\", exec_ms);\n"
        f"    for (int k = 0; k < {len(batch)}; ++k) {{\n"
        "        std::printf(\"%d %lld %llu\\n\", g_idxs[k], (long long)lens[k], (unsigned long long)cks[k]);\n"
        "    }\n"
        "    return 0;\n"
        "}\n"
    )
    return "\n".join(lines)
