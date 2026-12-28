#include "rl_policy.h"
#include <cassert>
#include <chrono>
#include <initializer_list>
#include <cstdio>

int main() {
    int flag = 7;
    RLJob test[100]{};
    assert(rl_pick(nullptr,1,0,&flag) == -1 && flag == -1);
    assert(rl_pick(test,1,0,nullptr) == -1);
    test[0] = {1,1,1};
    assert(rl_pick(test,0,0,nullptr) == -1);
    assert(rl_pick(test,101,0,nullptr) == -1);
    assert(rl_pick(test,1,-1,nullptr) == -1);
    assert(rl_pick(test,1,2000001,nullptr) == -1);
    assert(rl_pick(test,1,0,&flag) == 0 && flag == -1);
    test[1] = test[0];
    assert(rl_pick(test,2,0,nullptr) == 0);
    test[1].d = 0;
    assert(rl_pick(test,2,1,nullptr) == 1);
    test[1].w = 1001;
    assert(rl_pick(test,2,1,nullptr) == -1);
    test[1] = {10000,1000000,1000};
    assert(rl_pick(test,2,2000000,nullptr) == 0);
    for (int i=0; i<100; ++i) test[i] = {10+i,100+13*i,1+(i*31)%55};
    long long checksum = 0;
    constexpr int repeat = 100000;
    for (int n : {8,32,100}) {
        auto start = std::chrono::steady_clock::now();
        for (int i=0; i<repeat; ++i) checksum += rl_pick(test,n,i%1300,&flag);
        auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
                      std::chrono::steady_clock::now() - start).count();
        std::printf("%d %lld %lld\n", n, static_cast<long long>(ns), checksum);
    }
}
