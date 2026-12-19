/* Independent 60-second replay, constant net load loss and limited upward controls.
   Input: loss MW, synchronous inertia MWs/Hz, load damping MW/Hz, surviving SG
   reserve MW, virtual reserve MW. Limits and turbine values for IEEE39 only. */
#include <stdio.h>
#include <math.h>
typedef struct {double z,u;} state;
static double L,A,D,U,Q;
static inline state rhs(state y) {
    double deficit=L-D*y.z-.3*U*y.z/.5-y.u;
    double v=(deficit-Q*y.z/.2)/(A+Q/.5);
    if (A>1.e-9 && v/.5+y.z/.2>1.) v=(deficit-Q)/A;
    else if (A>1.e-9 && v/.5+y.z/.2<0.) v=deficit/A;
    return (state){v,(.7*U*y.z/.5-y.u)/5.};
}
static inline state add(state y,state a,double h) {
    return (state){y.z+h*a.z,y.u+h*a.u};
}
int main(void) {
    while (scanf("%lf %lf %lf %lf %lf",&L,&A,&D,&U,&Q)==5) {
        state y={0.,0.};
        double nad=0.,rebound=0.,maxv=0.;
        int steps=3000;
        const double h=60./steps;
        for (int i=0;i<steps;i++) {
            state a=rhs(y),b=rhs(add(y,a,h/2)),c=rhs(add(y,b,h/2)),d=rhs(add(y,c,h));
            y.z+=h*(a.z+2*b.z+2*c.z+d.z)/6;
            y.u+=h*(a.u+2*b.u+2*c.u+d.u)/6;
            maxv=fmax(maxv,fabs(a.z)); nad=fmax(nad,y.z); rebound=fmin(rebound,y.z);
            if (!isfinite(y.z) || !isfinite(y.u)) return 2;
        }
        printf("%.11g %.11g %.11g %.11g\n",maxv,60.-nad,60.-y.z,60.-rebound);
    }
    return 0;
}
