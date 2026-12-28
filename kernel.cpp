// Trusted kernel. Arguments are constrained to integers by bench.py.
// Inputs are generated locally by lab.py. No external C++ is accepted.
#include <cstdio>
#include <cstdlib>
static int d[64][64], adj[64][64];
static int score(int x,int h,int e,int a,int b,int c) {
#ifdef FIXED_RULE
    a=COEF_A; b=COEF_B; c=COEF_C;
#endif
    return 16*x + a*h + b*e + c*(x<e?x:e);
}
int main(int argc,char** argv) {
    if(argc!=4) return 2;
    const int a=std::atoi(argv[1]), b=std::atoi(argv[2]), c=std::atoi(argv[3]);
    int m;
    if(std::scanf("%d",&m)!=1 || m<1 || m>1000) return 2;
    while(m-->0) {
        int n;
        if(std::scanf("%d",&n)!=1 || n<2 || n>64) return 2;
        for(int j=0;j<n;j++) for(int k=0;k<n;k++)
            if(std::scanf("%d",&d[j][k])!=1 || d[j][k]<0 || d[j][k]>15000) return 2;
        for(int j=0;j<n;j++) for(int k=0;k<n-1;k++)
            if(std::scanf("%d",&adj[j][k])!=1 || adj[j][k]<0 || adj[j][k]>=n) return 2;
        int ptr[64]={},cur=0;
        bool used[64]={}; used[0]=true; std::printf("0");
        for(int step=1;step<n;step++) {
            int best=1000000000, pick=-1;
            for(int j=1;j<n;j++) if(!used[j]) {
                int e=0;
                if(step<n-1) {
                    while(ptr[j]<n-1 && used[adj[j][ptr[j]]]) ++ptr[j];
                    if(ptr[j]==n-1) return 3;
                    e=d[j][adj[j][ptr[j]]];
                }
                int value=score(d[cur][j],d[j][0],e,a,b,c);
                if(value<best) {best=value; pick=j;}
            }
            if(pick<0) return 3;
            cur=pick; used[pick]=true; std::printf(" %d",pick);
        }
        std::printf("\n");
    }
}
