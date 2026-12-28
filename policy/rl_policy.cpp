#include "rl_policy.h"

extern "C" int rl_pick(const RLJob *ready, int count, int64_t now, int *hit) {
    if (hit) *hit = -1;
    if (!ready || count < 1 || count > 100 || now < 0 || now > 2000000) return -1;
    int64_t late = 0, soon = 0, total = 0, heavy = 0, urgent = 0;
    for (int i = 0; i < count; ++i) {
        const RLJob &a = ready[i];
        if (a.p < 1 || a.p > 10000 || a.d < 0 || a.d > 1000000 || a.w < 1 || a.w > 1000) return -1;
        const int64_t slack = a.d - now - a.p;
        if (slack <= 0) { ++late; urgent += a.w; }
        soon += slack <= a.p;
        total += a.w;
        if (a.w > heavy) heavy = a.w;
    }
    if (count == 1) return 0;
    int64_t k = 2;
    [[maybe_unused]] const bool flags[6] = {count >= 8, late > 0, 4*late >= count,
        2*soon >= count, heavy*count >= 2*total, 3*urgent >= total};

    int best = 0;
    int64_t denom = 0;
    for (int i = 0; i < count; ++i) {
        const RLJob &a = ready[i], &b = ready[best];
        const int64_t slack = a.d - now - a.p;
        const int64_t den = a.p + k * (slack > 0 ? slack : 0);
        int64_t diff = a.w * denom - b.w * den;
        if (!diff) diff = a.w * b.p - b.w * a.p;
        if (!i || diff > 0 || (!diff && a.d < b.d)) { best = i; denom = den; }
    }
    return best;
}
