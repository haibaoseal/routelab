#ifndef ROUTELAB_POLICY_V1_H
#define ROUTELAB_POLICY_V1_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Input contains only ready jobs, in stable input order. p in 1..10000,
   d in 0..1000000, w in 1..1000, now in 0..2000000, count in 1..100.
   Return zero-based index, or -1 for invalid input. Never keeps pointers.
   Optional hit receives zero-based guard index, -1 if the core was used. */
typedef struct { int64_t p, d, w; } RLJob;
int rl_pick(const RLJob *ready, int count, int64_t now, int *hit);
#ifdef __cplusplus
}
#endif
#endif
