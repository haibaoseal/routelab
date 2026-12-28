// Fixed interpreter only. All split data are integers, no generated source.
#include <cstdio>
static const int N=400, R=64, D=6, F=16;
struct Rule { int root,d,p[D][4]; };
static Rule rules[R];
static int w[N],fill[N],assigned[N];

static __attribute__((noinline)) int candidate_ast_0(const Rule* a,const int* x,int node){
    for(int i=0;i<a->d;i++){
        const int* s=a->p[i];
        if(node==s[0])node=2+2*i+((x[s[1]]>s[2])^s[3]);
    }
    return node&1;
}
static int ceil_ratio(int a,int b){return (a+b-1)/b;}
int main(){
    int nr,nm;
    if(std::scanf("%d%d",&nr,&nm)!=2 || nr<1||nr>R||nm<1||nm>4096)return 1;
    for(int i=0;i<nr;i++){
        Rule& a=rules[i];
        if(std::scanf("%d%d",&a.root,&a.d)!=2 ||a.root<0||a.root>2||a.d<0||a.d>D)return 2;
        bool live[2+2*D]={true,true};
        for(int j=0;j<a.d;j++){
            int *s=a.p[j];
            if(std::scanf("%d%d%d%d",s,s+1,s+2,s+3)!=4)return 3;
            if(s[0]<0||s[0]>=2+2*j||!live[s[0]]||s[1]<0||s[1]>=F||s[2]<0||s[2]>6000||s[3]<0||s[3]>1)return 4;
            live[s[0]]=false;
            live[2+2*j]=live[3+2*j]=true;
        }
    }
    for(int m=0;m<nm;m++){
        int n,c,t0,forced;
        if(std::scanf("%d%d%d%d",&n,&c,&t0,&forced)!=4||n<1||n>N||c<10||c>10000||
           t0< -1||t0>=n||forced<0||forced>1)return 5;
        for(int t=0;t<n;t++)if(std::scanf("%d",&w[t])!=1||w[t]<1||w[t]>c)return 6;
        for(int i=0;i<nr;i++){
            const Rule* a=&rules[i];
            int k=0,mn=c,mx=0,sum=0,small=0,used=0;
            for(int t=0;t<n;t++){
                int v=w[t];
                sum+=v; if(v<mn)mn=v; if(v>mx)mx=v;
                if(v*3<=c)++small;
                int b=-1,z=-1,r=c,alt=c,feasible=0;
                for(int j=0;j<k;j++){
                    int e=c-fill[j]-v;
                    if(e<0)continue;
                    ++feasible;
                    if(e<r){b=j;r=e;}
                    if(e>=mn&&e<alt){z=j;alt=e;}
                }
                int pick=b;
                if(b>=0&&r>0&&r<mn){
                    int f[F]={ceil_ratio(6000*r,alt),ceil_ratio(1000*r,mn),
                      ceil_ratio(1000*r,c),ceil_ratio(1000*v,c),ceil_ratio(1000*mn,c),
                      ceil_ratio(1000*(sum/(t+1)),c),ceil_ratio(1000*mx,c),ceil_ratio(1000*alt,c),
                      ceil_ratio(1000*(mx-mn),c),ceil_ratio(1000*small,t+1),ceil_ratio(1000*feasible,k),
                      ceil_ratio(1000*(c-r-v),c),ceil_ratio(1000*(k*c-(sum-v)),c*k),
                      ceil_ratio(1000*(t+1),t+11),z<0?1000:0,ceil_ratio(1000*mn,mx)};
                    int node=a->root==2?(6*r>alt||(6*r==alt&&z>=0&&z<b)):a->root;
                    int action=candidate_ast_0(a,f,node);
                    if(t==t0){action=forced;used=1;}
                    if(action)pick=z;
                }
                if(pick<0){pick=k++;fill[pick]=0;}
                fill[pick]+=v;assigned[t]=pick;
            }
            if(t0>=0&&!used)return 7;
            std::printf("%d %d %d",m,i,k);
            for(int t=0;t<n;t++)std::printf(" %d",assigned[t]);
            std::printf("\n");
        }
    }
    return 0;
}
