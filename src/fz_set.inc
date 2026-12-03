/* ------------------------------------------------------------------ */
/* Set constraints                                                     */
/*                                                                     */
/* Every predicate below is encoded over the 0/1 membership columns the */
/* reader creates for a set declaration: for a set S over lo..hi,      */
/* member(S,v) is a single column, or the constant 0/1 for a parameter */
/* set.  The encodings are exact: a disjunction (set inequality, a     */
/* proper subset, an element choice) gets one selector per disjunct    */
/* plus a covering row, and each product of two binaries is           */
/* linearized with its own 0/1 column.  Nothing is relaxed, so a model */
/* either encodes with its true solution set here or is declined       */
/* (return 1 -> UNKNOWN).  Limits: 128 universe values per set, 64     */
/* sets per list, 4096 auxiliary columns per predicate.                */
/* ------------------------------------------------------------------ */

#define FZ_SET_MAX_SPAN   128
/* A parameter set literal costs one byte per universe value and no column, so
   it may be wider than the span an *encoding* can enumerate; a predicate that
   needs selectors applies FZ_SET_MAX_SPAN itself. */
#define FZ_SET_MAX_LITSPAN 65536
#define FZ_SET_MAX_SETS   64
#define FZ_SET_MAX_AUX    4096

/* One set inside an argument list. */
typedef struct {
    int is_var;                  /* 1 = membership columns, 0 = bits */
    int base;                    /* first membership column of this set */
    int vw;                      /* universe values */
    long lo;                     /* universe lower bound */
    const unsigned char *pset;   /* parameter sets: vw bits (may be NULL) */
} FZSetEl;

typedef struct {
    int n;
    int index_lo;                /* declared array index set (default 1) */
    FZSetEl *el;
    unsigned char **owned;       /* bit buffers allocated for literals */
    int nowned;
} FZSetArr;

static void fz_set_arr_free(FZSetArr*a)
{
    for(int i=0;i<a->nowned;i++)psolve_free(a->owned[i]);
    psolve_free(a->owned);
    psolve_free(a->el);
    memset(a,0,sizeof(*a));
}

/* Membership of value v of this set as a Lin (constant 0/1 or one column).
   Each FZSetEl already carries the absolute column / bit offset of *its* set,
   so an element index would apply the offset twice -- the bug that made the
   second element of an array read the third one. */
static void fz_set_member(const FZSetEl*el,long v,Lin*out)
{
    memset(out,0,sizeof(*out));
    if(!el->is_var){
        int on=(el->pset&&v>=el->lo&&v<el->lo+el->vw)?(el->pset[v-el->lo]?1:0):0;
        out->constant=on?1.0:0.0;
        return;
    }
    if(v<el->lo||v>=el->lo+el->vw){out->constant=0.0;return;}
    int vi=el->base+(int)(v-el->lo);
    if(vi<0){out->constant=0.0;return;}
    lin_term(out,vi,1.0);
}

/* row += coeff*membership(v) of one set */
static void fz_set_add(Lin*row,const FZSetEl*el,long v,double coeff)
{
    Lin m;fz_set_member(el,v,&m);
    lin_into(row,&m,coeff);
    lin_free(&m);
}

/* A visibly infeasible row (0 <= -1), used when a relation is violated by
   constants alone. */
static void fz_set_infeasible(Builder*b)
{
    Lin z;memset(&z,0,sizeof(z));
    b_put(b,'<',-1.0,&z);
    lin_free(&z);
}

/* sum += [A(v) != B(v)] */
static void fz_set_add_xor(Builder*b,Lin*sum,const FZSetEl*A,const FZSetEl*B,long v)
{
    Lin ma,mb;fz_set_member(A,v,&ma);fz_set_member(B,v,&mb);
    if(ma.n==0&&mb.n==0){
        if(ma.constant!=mb.constant)sum->constant+=1.0;
        lin_free(&ma);lin_free(&mb);
        return;
    }
    int d=b_newvar(b,0.0,1.0);
    /* d >= a-b, d >= b-a, d <= a+b, d <= 2-a-b */
    Lin r;memset(&r,0,sizeof(r));lin_into(&r,&ma,1.0);lin_into(&r,&mb,-1.0);lin_term(&r,d,-1.0);
    b_put(b,'<',0.0,&r);lin_free(&r);
    memset(&r,0,sizeof(r));lin_into(&r,&mb,1.0);lin_into(&r,&ma,-1.0);lin_term(&r,d,-1.0);
    b_put(b,'<',0.0,&r);lin_free(&r);
    memset(&r,0,sizeof(r));lin_into(&r,&ma,1.0);lin_into(&r,&mb,1.0);lin_term(&r,d,-1.0);
    b_put(b,'>',0.0,&r);lin_free(&r);
    memset(&r,0,sizeof(r));lin_into(&r,&ma,-1.0);lin_into(&r,&mb,-1.0);lin_term(&r,d,-1.0);
    r.constant+=2.0;b_put(b,'>',0.0,&r);lin_free(&r);
    lin_term(sum,d,1.0);
    lin_free(&ma);lin_free(&mb);
}

/* sum += [A(v) = 1 and B(v) = 0]  (the strict-subset witness direction) */
static void fz_set_add_diff(Builder*b,Lin*sum,const FZSetEl*A,const FZSetEl*B,long v)
{
    Lin ma,mb;fz_set_member(A,v,&ma);fz_set_member(B,v,&mb);
    if(ma.n==0&&mb.n==0){
        if(ma.constant>0.5&&mb.constant<0.5)sum->constant+=1.0;
        lin_free(&ma);lin_free(&mb);
        return;
    }
    int g=b_newvar(b,0.0,1.0);
    /* g >= a-b, g <= a, g <= 1-b  =>  g = a*(1-b) for a,b in {0,1} */
    Lin r;memset(&r,0,sizeof(r));lin_into(&r,&ma,1.0);lin_into(&r,&mb,-1.0);lin_term(&r,g,-1.0);
    b_put(b,'<',0.0,&r);lin_free(&r);
    memset(&r,0,sizeof(r));lin_into(&r,&ma,1.0);lin_term(&r,g,-1.0);
    b_put(b,'>',0.0,&r);lin_free(&r);
    memset(&r,0,sizeof(r));lin_into(&r,&mb,1.0);lin_term(&r,g,1.0);
    b_put(b,'<',1.0,&r);lin_free(&r);
    lin_term(sum,g,1.0);
    lin_free(&ma);lin_free(&mb);
}

/* Resolve one argument element: a set declaration name or a set literal. */
static int fz_set_one(FZModel*m,const char*txt,FZSetEl*el,FZSetArr*own)
{
    const char*s=txt;
    while(*s==' '||*s=='\t')s++;
    size_t len=strlen(s);
    while(len&&(s[len-1]==' '||s[len-1]=='\t'||s[len-1]=='\n'||s[len-1]=='\r'))len--;
    if(len==0)return -1;
    char*tmp=psolve_strndup(s,len);
    int is_name=1;
    for(size_t i=0;i<len;i++){
        unsigned char ch=(unsigned char)tmp[i];
        if(!(isalnum(ch)||ch=='_')){is_name=0;break;}
    }
    if(is_name){
        FZDecl*d=find_decl(m,tmp);
        if(d&&d->is_set){
            memset(el,0,sizeof(*el));
            el->is_var=d->is_var;
            el->vw=d->vw;el->lo=d->set_lo;
            el->base=d->is_var?d->base_idx:-1;
            el->pset=d->is_var?NULL:d->pset;
            own->index_lo=d->index_lo;
            psolve_free(tmp);
            return 0;
        }
        psolve_free(tmp);
        return -1;
    }
    /* `name[i]` -- one element of a declared set array.  MiniZinc writes
       per-element set constraints this way (`set_card(s[i], k)`), and this
       argument used to fall through to the literal parser and decline, so the
       whole model answered UNKNOWN.  Only a constant subscript resolves here;
       a variable index would need an element-over-sets encoding, which is
       declined rather than approximated. */
    {
        const char*b=strchr(tmp,'[');
        if(b&&b>tmp&&tmp[len-1]==']'){
            char*nm=psolve_strndup(tmp,(size_t)(b-tmp));
            char*endp=NULL;
            long idxv=strtol(b+1,&endp,10);
            int okidx=(endp&&*endp!='\0');
            if(okidx)while(*endp==' '||*endp=='\t')endp++;
            okidx=okidx&&endp&&*endp==']'&&endp[1]=='\0';
            FZDecl*d=find_decl(m,nm);
            psolve_free(nm);
            if(d&&d->is_set&&d->is_array&&okidx){
                long e=idxv-(long)d->index_lo;
                if(e<0||e>=d->n){psolve_free(tmp);return -1;}
                memset(el,0,sizeof(*el));
                el->is_var=d->is_var;
                el->vw=d->vw;el->lo=d->set_lo;
                el->base=d->is_var?d->base_idx+(int)e*d->vw:-1;
                el->pset=d->is_var?NULL:d->pset+(size_t)e*d->vw;
                own->index_lo=(int)idxv;
                psolve_free(tmp);
                return 0;
            }
        }
    }
    long lo=0,hi=0;int emp=0;
    if(fz_set_literal_bounds(tmp,&lo,&hi,&emp)!=0){psolve_free(tmp);return -1;}
    if(emp){lo=0;hi=-1;}
    long vw=hi-lo+1;
    if(vw<=0)vw=1;                        /* the empty set: one zero bit */
    if(vw>FZ_SET_MAX_LITSPAN){psolve_free(tmp);return -1;}
    unsigned char*bits=(unsigned char*)psolve_calloc((size_t)vw,1);
    if(!emp&&fz_set_literal_bits(tmp,lo,hi,bits)!=0){psolve_free(bits);psolve_free(tmp);return -1;}
    own->owned=(unsigned char**)psolve_realloc((void**)&own->owned,
                (size_t)(own->nowned+1)*sizeof(unsigned char*));
    own->owned[own->nowned++]=bits;
    memset(el,0,sizeof(*el));
    el->is_var=0;el->vw=(int)vw;el->lo=lo;el->base=-1;el->pset=bits;
    psolve_free(tmp);
    return 0;
}

/* Resolve a whole argument: one set, an array-of-sets name, or a list literal. */
static int fz_set_arg(FZModel*m,const char*arg,FZSetArr*out)
{
    memset(out,0,sizeof(*out));
    out->index_lo=1;
    const char*s=arg;
    while(*s==' '||*s=='\t')s++;
    size_t len=strlen(s);
    while(len&&(s[len-1]==' '||s[len-1]=='\t'))len--;
    int is_name=len>0;
    for(size_t i=0;i<len;i++){unsigned char ch=(unsigned char)s[i];if(!(isalnum(ch)||ch=='_')){is_name=0;break;}}
    if(is_name){
        char*nm=psolve_strndup(s,len);
        FZDecl*d=find_decl(m,nm);
        psolve_free(nm);
        if(!d||!d->is_set)return -1;
        if(!d->is_array){
            out->n=1;out->index_lo=d->index_lo;
            out->el=(FZSetEl*)psolve_malloc(sizeof(FZSetEl));
            memset(&out->el[0],0,sizeof(FZSetEl));
            out->el[0].is_var=d->is_var;out->el[0].vw=d->vw;out->el[0].lo=d->set_lo;
            out->el[0].base=d->is_var?d->base_idx:-1;
            out->el[0].pset=d->is_var?NULL:d->pset;
            return 0;
        }
        if(d->n<=0||d->n>FZ_SET_MAX_SETS)return -1;
        out->n=d->n;out->index_lo=d->index_lo;
        out->el=(FZSetEl*)psolve_calloc((size_t)d->n,sizeof(FZSetEl));
        for(int e=0;e<d->n;e++){
            /* absolute offsets: element e owns columns base+e*vw .. and bits
               pset[e*vw ..]; membership adds only (v - lo) on top */
            out->el[e].is_var=d->is_var;out->el[e].vw=d->vw;out->el[e].lo=d->set_lo;
            out->el[e].base=d->is_var?d->base_idx+e*d->vw:-1;
            out->el[e].pset=d->is_var?NULL:d->pset+(size_t)e*d->vw;
        }
        return 0;
    }
    char**parts=NULL;int nparts=0;
    if(fz_split_list(arg,&parts,&nparts)!=0)return -1;
    if(nparts<=0||nparts>FZ_SET_MAX_SETS){
        for(int i=0;i<nparts;i++)psolve_free(parts[i]);
        psolve_free(parts);return -1;
    }
    out->el=(FZSetEl*)psolve_calloc((size_t)nparts,sizeof(FZSetEl));
    int ok=1;
    for(int i=0;i<nparts;i++)if(fz_set_one(m,parts[i],&out->el[i],out)!=0){ok=0;break;}
    for(int i=0;i<nparts;i++)psolve_free(parts[i]);
    psolve_free(parts);
    if(!ok){fz_set_arr_free(out);return -1;}
    out->n=nparts;
    return 0;
}

/* Universe covering every set of the list. */
static int fz_set_span(const FZSetArr*a,long*lo,long*hi)
{
    if(a->n<=0)return -1;
    long mn=a->el[0].lo,mx=a->el[0].lo+a->el[0].vw-1;
    for(int i=1;i<a->n;i++){
        if(a->el[i].lo<mn)mn=a->el[i].lo;
        long h=a->el[i].lo+a->el[i].vw-1;
        if(h>mx)mx=h;
    }
    if(mx<mn||mx-mn+1>FZ_SET_MAX_SPAN)return -1;
    *lo=mn;*hi=mx;
    return 0;
}

/* Span over exactly two sets. */
static int fz_set_span2(const FZSetEl*A,const FZSetEl*B,long*lo,long*hi)
{
    long mn=A->lo<B->lo?A->lo:B->lo;
    long ha=A->lo+A->vw-1,hb=B->lo+B->vw-1;
    long mx=ha>hb?ha:hb;
    if(mx<mn||mx-mn+1>FZ_SET_MAX_SPAN)return -1;
    *lo=mn;*hi=mx;
    return 0;
}

/* Set relation.  rel: 0 eq, 1 ne, 2 subset, 3 proper subset.  With reif the
   relation is reified into that 0/1 Lin; otherwise it is posted. */
static int fz_set_relation(Builder*b,const FZSetEl*A,const FZSetEl*B,
                           int rel,const Lin*reif)
{
    long vlo,vhi;
    if(fz_set_span2(A,B,&vlo,&vhi)!=0)return 1;
    int nv=(int)(vhi-vlo+1);
    Lin diff;memset(&diff,0,sizeof(diff));   /* A \ B witness sum (incl. constants) */
    Lin add;memset(&add,0,sizeof(add));     /* B \ A witness sum */
    Lin xr;memset(&xr,0,sizeof(xr));        /* symmetric difference */
    for(int i=0;i<nv;i++){
        if(rel==0||rel==1)fz_set_add_xor(b,&xr,A,B,vlo+i);
        if(rel==2||rel==3){
            fz_set_add_diff(b,&diff,A,B,vlo+i);
            fz_set_add_diff(b,&add,B,A,vlo+i);
        }
    }
    int rc=0;
    if(rel==0||rel==1){
        if(!reif){
            if(rel==0){
                if(xr.constant>0.5){fz_set_infeasible(b);}
                else b_put(b,'=',0.0,&xr);
            } else {
                b_put(b,'>',1.0,&xr);
            }
        } else if(rel==0){
            /* b=1 -> no difference; b=0 -> some difference */
            Lin r1;memset(&r1,0,sizeof(r1));lin_into(&r1,&xr,1.0);lin_into(&r1,reif,(double)nv);
            b_put(b,'<',(double)nv,&r1);lin_free(&r1);
            Lin r2;memset(&r2,0,sizeof(r2));lin_into(&r2,&xr,1.0);lin_into(&r2,reif,1.0);
            b_put(b,'>',1.0,&r2);lin_free(&r2);
        } else {
            Lin r1;memset(&r1,0,sizeof(r1));lin_into(&r1,&xr,1.0);lin_into(&r1,reif,-1.0);
            b_put(b,'>',0.0,&r1);lin_free(&r1);
            /* b=0 -> no difference at all (xr = 0); b=1 -> xr in [1, nv] */
            Lin r2;memset(&r2,0,sizeof(r2));lin_into(&r2,&xr,1.0);lin_into(&r2,reif,-(double)nv);
            b_put(b,'<',0.0,&r2);lin_free(&r2);
        }
        lin_free(&xr);
    } else {
        int proper=(rel==3);
        if(!reif){
            if(diff.n==0){
                if(diff.constant>0.5)fz_set_infeasible(b);
            } else b_put(b,'=',0.0,&diff);
            if(proper){
                if(add.n==0){
                    if(add.constant<0.5)fz_set_infeasible(b);
                } else b_put(b,'>',1.0,&add);
            }
        } else if(!proper){
            /* b=1 -> subset ; b=0 -> some v in A\B */
            Lin r1;memset(&r1,0,sizeof(r1));lin_into(&r1,&diff,1.0);lin_into(&r1,reif,(double)nv);
            b_put(b,'<',(double)nv,&r1);lin_free(&r1);
            Lin r2;memset(&r2,0,sizeof(r2));lin_into(&r2,&diff,1.0);lin_into(&r2,reif,1.0);
            b_put(b,'>',1.0,&r2);lin_free(&r2);
        } else {
            /* b=1: A subset B and A!=B.  b=0: either A is not a subset of B,
               or A = B.  Three selectors: p = b, and q/r splitting !b. */
            int q=b_newvar(b,0.0,1.0), r=b_newvar(b,0.0,1.0);
            Lin qr;memset(&qr,0,sizeof(qr));lin_term(&qr,q,1.0);lin_term(&qr,r,1.0);
            lin_into(&qr,reif,1.0);qr.constant-=1.0;
            b_put(b,'=',0.0,&qr);lin_free(&qr);
            /* b -> no A\B and at least one B\A */
            Lin b1;memset(&b1,0,sizeof(b1));lin_into(&b1,&diff,1.0);lin_into(&b1,reif,(double)nv);
            b_put(b,'<',(double)nv,&b1);lin_free(&b1);
            Lin b2;memset(&b2,0,sizeof(b2));lin_into(&b2,&add,1.0);lin_into(&b2,reif,-1.0);
            b_put(b,'>',0.0,&b2);lin_free(&b2);
            /* q -> A = B */
            Lin q1;memset(&q1,0,sizeof(q1));lin_into(&q1,&diff,1.0);lin_term(&q1,q,(double)nv);
            b_put(b,'<',(double)nv,&q1);lin_free(&q1);
            Lin q2;memset(&q2,0,sizeof(q2));lin_into(&q2,&add,1.0);lin_term(&q2,q,(double)nv);
            b_put(b,'<',(double)nv,&q2);lin_free(&q2);
            /* r -> some A\B */
            Lin r1;memset(&r1,0,sizeof(r1));lin_into(&r1,&diff,1.0);lin_term(&r1,r,-1.0);
            b_put(b,'>',0.0,&r1);lin_free(&r1);
        }
        lin_free(&diff);lin_free(&add);
    }
    return rc;
}

/* x = sum_v v*z_v with z_v <= membership(S,v): exact membership for x in S. */
static int fz_set_encode_in(Builder*b,const Lin*x,const FZSetEl*S,long vlo,long vhi)
{
    long span=vhi-vlo+1;
    if(span<=0||span>FZ_SET_MAX_SPAN)return 1;
    int nv=(int)span;
    int *z=(int*)psolve_malloc((size_t)nv*sizeof(int));
    Lin sum;memset(&sum,0,sizeof(sum));
    int cnt=0;
    for(int i=0;i<nv;i++){
        z[i]=-1;
        Lin m;fz_set_member(S,vlo+i,&m);
        int impossible=(m.n==0&&m.constant<0.5);
        lin_free(&m);
        if(impossible)continue;
        z[i]=b_newvar(b,0.0,1.0);
        lin_term(&sum,z[i],(double)(vlo+i));
        cnt++;
    }
    if(cnt==0){psolve_free(z);return 1;}
    Lin one;memset(&one,0,sizeof(one));
    for(int i=0;i<nv;i++)if(z[i]>=0)lin_term(&one,z[i],1.0);
    one.constant=-1.0;b_put(b,'=',0.0,&one);lin_free(&one);
    Lin xe;memset(&xe,0,sizeof(xe));lin_into(&xe,x,1.0);lin_into(&xe,&sum,-1.0);
    b_put(b,'=',0.0,&xe);lin_free(&xe);
    for(int i=0;i<nv;i++){
        if(z[i]<0)continue;
        Lin m;fz_set_member(S,vlo+i,&m);
        if(m.n!=0){
            Lin r;memset(&r,0,sizeof(r));lin_term(&r,z[i],1.0);lin_into(&r,&m,-1.0);
            b_put(b,'<',0.0,&r);lin_free(&r);
        }
        lin_free(&m);
    }
    psolve_free(z);lin_free(&sum);
    return 0;
}

/* b <-> (x in S), exact. */
static int fz_set_encode_in_reif(Builder*b,const Lin*x,const FZSetEl*S,
                                 const Lin*bb,long vlo,long vhi)
{
    long span=vhi-vlo+1;
    if(span<=0||span>FZ_SET_MAX_SPAN)return 1;
    int nv=(int)span;
    int *z=(int*)psolve_malloc((size_t)nv*sizeof(int));
    Lin sum;memset(&sum,0,sizeof(sum));
    for(int i=0;i<nv;i++){
        z[i]=b_newvar(b,0.0,1.0);
        lin_term(&sum,z[i],(double)(vlo+i));
    }
    Lin one;memset(&one,0,sizeof(one));
    for(int i=0;i<nv;i++)lin_term(&one,z[i],1.0);
    one.constant=-1.0;b_put(b,'=',0.0,&one);lin_free(&one);
    Lin xe;memset(&xe,0,sizeof(xe));lin_into(&xe,x,1.0);lin_into(&xe,&sum,-1.0);
    b_put(b,'=',0.0,&xe);lin_free(&xe);
    Lin s;memset(&s,0,sizeof(s));
    for(int i=0;i<nv;i++){
        Lin m;fz_set_member(S,vlo+i,&m);
        if(m.n==0){
            if(m.constant>0.5)lin_term(&s,z[i],1.0);
            lin_free(&m);
            continue;
        }
        int w=b_newvar(b,0.0,1.0);
        Lin l;memset(&l,0,sizeof(l));lin_term(&l,w,1.0);lin_term(&l,z[i],-1.0);b_put(b,'<',0.0,&l);lin_free(&l);
        memset(&l,0,sizeof(l));lin_term(&l,w,1.0);lin_into(&l,&m,-1.0);b_put(b,'<',0.0,&l);lin_free(&l);
        memset(&l,0,sizeof(l));lin_term(&l,w,1.0);lin_term(&l,z[i],-1.0);lin_into(&l,&m,-1.0);
        l.constant+=1.0;b_put(b,'>',0.0,&l);lin_free(&l);
        lin_term(&s,w,1.0);
        lin_free(&m);
    }
    Lin be;memset(&be,0,sizeof(be));lin_into(&be,bb,1.0);lin_into(&be,&s,-1.0);
    b_put(b,'=',0.0,&be);lin_free(&be);lin_free(&s);
    psolve_free(z);lin_free(&sum);
    return 0;
}

/* y = xs[idx] over set-valued arrays.  idx_lo is the array's index set. */
static int fz_set_encode_element(Builder*b,const Lin*idx,const FZSetArr*xs,
                                 const FZSetEl*y,long idx_lo)
{
    int K=xs->n;
    if(K<=0||K>FZ_SET_MAX_SETS)return 1;
    long ylo,yhi;
    FZSetArr tmp=*xs;
    if(fz_set_span(&tmp,&ylo,&yhi)!=0)return 1;
    if(y->lo<ylo)ylo=y->lo;
    if(y->lo+y->vw-1>yhi)yhi=y->lo+y->vw-1;
    long span=yhi-ylo+1;
    if(span<=0||span>FZ_SET_MAX_SPAN)return 1;
    if(span*K+K>FZ_SET_MAX_AUX)return 1;
    int *z=(int*)psolve_malloc((size_t)K*sizeof(int));
    Lin one;memset(&one,0,sizeof(one));
    Lin ie;memset(&ie,0,sizeof(ie));
    for(int k=0;k<K;k++){
        z[k]=b_newvar(b,0.0,1.0);
        lin_term(&one,z[k],1.0);
        lin_term(&ie,z[k],-(double)(k+idx_lo));
    }
    one.constant=-1.0;b_put(b,'=',0.0,&one);lin_free(&one);
    lin_into(&ie,idx,1.0);b_put(b,'=',0.0,&ie);lin_free(&ie);
    for(int i=0;i<span;i++){
        long v=ylo+i;
        Lin row;memset(&row,0,sizeof(row));
        fz_set_add(&row,y,v,1.0);       /* y(v) - sum_k z_k*xs_k(v) = 0 */
        for(int k=0;k<K;k++){
            Lin m;fz_set_member(&xs->el[k],v,&m);
            if(m.n==0){
                if(m.constant>0.5)lin_term(&row,z[k],-1.0);
                lin_free(&m);
                continue;
            }
            int w=b_newvar(b,0.0,1.0);
            Lin l;memset(&l,0,sizeof(l));lin_term(&l,w,1.0);lin_term(&l,z[k],-1.0);b_put(b,'<',0.0,&l);lin_free(&l);
            memset(&l,0,sizeof(l));lin_term(&l,w,1.0);lin_into(&l,&m,-1.0);b_put(b,'<',0.0,&l);lin_free(&l);
            memset(&l,0,sizeof(l));lin_term(&l,w,1.0);lin_term(&l,z[k],-1.0);lin_into(&l,&m,-1.0);
            l.constant+=1.0;b_put(b,'>',0.0,&l);lin_free(&l);
            lin_term(&row,w,-1.0);
            lin_free(&m);
        }
        /* a row of only constants: 0 or 1 = 0 decides the model */
        b_put(b,'=',0.0,&row);
        lin_free(&row);
    }
    psolve_free(z);
    return 0;
}

/* fzn_all_disjoint: every pair of sets shares no value. */
static int fz_set_all_disjoint(Builder*b,const FZSetArr*S)
{
    long vlo,vhi;
    if(fz_set_span(S,&vlo,&vhi)!=0)return 1;
    for(int i=0;i<S->n;i++)for(int j=i+1;j<S->n;j++){
        for(long v=vlo;v<=vhi;v++){
            Lin r;memset(&r,0,sizeof(r));
            fz_set_add(&r,&S->el[i],v,1.0);
            fz_set_add(&r,&S->el[j],v,1.0);
            if(r.n==0){
                if(r.constant>1.5)fz_set_infeasible(b);
                lin_free(&r);
                continue;
            }
            b_put(b,'<',1.0,&r);
            lin_free(&r);
        }
    }
    return 0;
}

/* fzn_partition_set(S, universe): each universe value occurs exactly once. */
static int fz_set_partition(Builder*b,const FZSetArr*S,const FZSetEl*U)
{
    long vlo,vhi;
    if(fz_set_span(S,&vlo,&vhi)!=0)return 1;
    if(U->lo<vlo)vlo=U->lo;
    if(U->lo+U->vw-1>vhi)vhi=U->lo+U->vw-1;
    if(vhi-vlo+1>FZ_SET_MAX_SPAN)return 1;
    /* sum_i m_i(v) = m_U(v) for every v in the span: a membership sum that is
       itself a 0/1 column when the universe is a variable.  The same row carries
       disjointness -- sum <= 1 because m_U(v) <= 1 -- so one row per value is
       the whole predicate, and the universe may be a variable (it used to be
       refused: "a variable universe is not modelled"). */
    for(long v=vlo;v<=vhi;v++){
        Lin m;fz_set_member(U,v,&m);
        Lin r;memset(&r,0,sizeof(r));
        for(int i=0;i<S->n;i++)fz_set_add(&r,&S->el[i],v,1.0);
        if(r.n==0&&m.n==0){
            if(fabs(r.constant-m.constant)>0.5)fz_set_infeasible(b);
            lin_free(&r);lin_free(&m);
            continue;
        }
        lin_into(&r,&m,-1.0);
        b_put(b,'=',0.0,&r);
        lin_free(&r);lin_free(&m);
    }
    return 0;
}

/* Dispatch: returns -1 when the predicate is not a set predicate, else 0
   (encoded) or 1 (recognised but not encodable for this model shape). */
static int fz_set_try(FZModel*m,Builder*b,FZConstr*c)
{
    const char*p=c->pred;
    if(!p)return -1;
    /* --- membership / cardinality ------------------------------------- */
    if(!strcmp(p,"set_card")||!strcmp(p,"fzn_set_card")||!strcmp(p,"ortools_set_card")){
        if(c->nargs<2)return -1;
        FZSetArr S;if(fz_set_arg(m,c->args[0],&S)!=0)return 1;
        Lin k;if(parse_lin(m,c->args[1],&k)!=0){fz_set_arr_free(&S);return -1;}
        /* Every element of the argument counts.  FlatZinc's `set_card` takes a
           single set, so an array here is hand-written; the only sensible
           reading is MiniZinc's `sum(card(s[i]))`, and counting element 0 alone
           (what this did) answered `s = [{1},{1}]` with `k = 1` -- an answer
           that violates the model on disk -- and maximised a 3-element array at
           2 instead of 6. */
        Lin r;memset(&r,0,sizeof(r));
        for(int e=0;e<S.n;e++)
            for(int v=0;v<S.el[e].vw;v++)fz_set_add(&r,&S.el[e],S.el[e].lo+v,1.0);
        lin_into(&r,&k,-1.0);
        b_put(b,'=',0.0,&r);
        lin_free(&r);lin_free(&k);fz_set_arr_free(&S);
        return 0;
    }
    /* set_card_reif(s, k, b): b <-> (|s| = k).  The cardinality expression is
       an integer linear form over the membership columns, so the reification is
       the textbook one (add_int_reif) -- exact, and the whole predicate used to
       decline. */
    if(!strcmp(p,"set_card_reif")||!strcmp(p,"fzn_set_card_reif")){
        if(c->nargs<3)return -1;
        FZSetArr S;if(fz_set_arg(m,c->args[0],&S)!=0)return 1;
        Lin k;if(parse_lin(m,c->args[1],&k)!=0){fz_set_arr_free(&S);return -1;}
        Lin bl;if(parse_lin(m,c->args[2],&bl)!=0){lin_free(&k);fz_set_arr_free(&S);return -1;}
        int r=-1;
        fz_bool_col(b,&bl,&r);
        Lin d;memset(&d,0,sizeof(d));
        for(int e=0;e<S.n;e++)
            for(int v=0;v<S.el[e].vw;v++)fz_set_add(&d,&S.el[e],S.el[e].lo+v,1.0);
        lin_into(&d,&k,-1.0);
        int rr=add_int_reif(b,&d,r,0);
        lin_free(&d);lin_free(&bl);lin_free(&k);fz_set_arr_free(&S);
        return rr;
    }
    if(!strcmp(p,"set_in")||!strcmp(p,"fzn_set_in")||!strcmp(p,"int_in")||!strcmp(p,"fzn_int_in")||
       !strcmp(p,"set_in_reif")||!strcmp(p,"fzn_set_in_reif")||
       !strcmp(p,"int_in_reif")||!strcmp(p,"fzn_int_in_reif")){
        int reified=(strstr(p,"_reif")!=NULL);
        if(c->nargs<(reified?3:2))return -1;
        FZSetArr S;if(fz_set_arg(m,c->args[1],&S)!=0)return 1;
        if(S.n!=1){fz_set_arr_free(&S);return 1;}
        /* Plain membership in a *parameter* set already has a dedicated
           encoder (it folds constants and posts one row per excluded value);
           keep that path so common models keep their current shape. */
        if(!reified&&!S.el[0].is_var){fz_set_arr_free(&S);return -1;}
        Lin x;if(parse_lin(m,c->args[0],&x)!=0){fz_set_arr_free(&S);return -1;}
        /* A constant x against a *parameter* set needs no encoding at all: the
           membership bit is a constant, so the reification is a pin (and the
           plain form is either a no-op or infeasible).  This is also the only
           path for sets whose span is too wide to enumerate. */
        if(reified&&!S.el[0].is_var&&x.n==0){
            Lin bb;if(parse_lin(m,c->args[2],&bb)!=0){lin_free(&x);fz_set_arr_free(&S);return -1;}
            long xv=(long)floor(x.constant+0.5);
            Lin mem;fz_set_member(&S.el[0],xv,&mem);
            int in=(mem.n==0&&mem.constant>0.5);
            lin_free(&mem);
            if(fabs(x.constant-(double)xv)>1e-9)in=0;   /* TOLSHEET TOL-FZN-SETININT */
            Lin r;memset(&r,0,sizeof(r));
            lin_into(&r,&bb,1.0);
            r.constant-=(double)in;
            b_put(b,'=',0.0,&r);
            lin_free(&r);lin_free(&bb);lin_free(&x);fz_set_arr_free(&S);
            return 0;
        }
        long vlo=S.el[0].lo,vhi=S.el[0].lo+S.el[0].vw-1;
        /* b is an equivalence, so x must also be *selectable* when it lies
           outside the set: widen the selector range to x's own bounds, where
           membership is the constant 0.  An unbounded or too wide x cannot be
           enumerated exactly and declines. */
        if(reified){
            double xlo,xhi;
            Lin t;memset(&t,0,sizeof(t));lin_into(&t,&x,1.0);
            int have=(lin_bounds(b,&t,&xlo,&xhi)==0&&isfinite(xlo)&&isfinite(xhi));
            lin_free(&t);
            if(!have){lin_free(&x);fz_set_arr_free(&S);return 1;}
            long l=xlo>=(double)vlo?vlo:(long)floor(xlo+1e-9), u=xhi<=(double)vhi?vhi:(long)ceil(xhi-1e-9);  /* TOLSHEET TOL-FZN-SPAN */
            if(u-l+1>FZ_SET_MAX_SPAN){lin_free(&x);fz_set_arr_free(&S);return 1;}
            vlo=l;vhi=u;
        }
        int rc;
        if(reified){
            Lin bb;if(parse_lin(m,c->args[2],&bb)!=0){lin_free(&x);fz_set_arr_free(&S);return -1;}
            rc=fz_set_encode_in_reif(b,&x,&S.el[0],&bb,vlo,vhi);
            lin_free(&bb);
        } else {
            rc=fz_set_encode_in(b,&x,&S.el[0],vlo,vhi);
        }
        lin_free(&x);fz_set_arr_free(&S);
        return rc;
    }
    /* --- relations ----------------------------------------------------- */
    {
        /* One explicit comparison per accepted spelling, like the rest of the
           dispatcher: a substring or table lookup would let an unrelated name
           reach these encoders (docs/MINIZINC_ANALYSIS.md §10.2). */
        int rel=-1,reified=0,swap=0;
        if(!strcmp(p,"set_eq")){rel=0;}
        else if(!strcmp(p,"fzn_set_eq")){rel=0;}
        else if(!strcmp(p,"set_eq_reif")){rel=0;reified=1;}
        else if(!strcmp(p,"fzn_set_eq_reif")){rel=0;reified=1;}
        else if(!strcmp(p,"set_ne")){rel=1;}
        else if(!strcmp(p,"fzn_set_ne")){rel=1;}
        else if(!strcmp(p,"set_ne_reif")){rel=1;reified=1;}
        else if(!strcmp(p,"fzn_set_ne_reif")){rel=1;reified=1;}
        else if(!strcmp(p,"set_le")){rel=2;}
        else if(!strcmp(p,"fzn_set_le")){rel=2;}
        else if(!strcmp(p,"set_le_reif")){rel=2;reified=1;}
        else if(!strcmp(p,"fzn_set_le_reif")){rel=2;reified=1;}
        else if(!strcmp(p,"set_lt")){rel=3;}
        else if(!strcmp(p,"fzn_set_lt")){rel=3;}
        else if(!strcmp(p,"set_lt_reif")){rel=3;reified=1;}
        else if(!strcmp(p,"fzn_set_lt_reif")){rel=3;reified=1;}
        else if(!strcmp(p,"set_subset")){rel=2;}
        else if(!strcmp(p,"fzn_set_subset")){rel=2;}
        else if(!strcmp(p,"set_subset_reif")){rel=2;reified=1;}
        else if(!strcmp(p,"fzn_set_subset_reif")){rel=2;reified=1;}
        else if(!strcmp(p,"set_superset")){rel=2;swap=1;}
        else if(!strcmp(p,"fzn_set_superset")){rel=2;swap=1;}
        else if(!strcmp(p,"set_superset_reif")){rel=2;reified=1;swap=1;}
        else if(!strcmp(p,"fzn_set_superset_reif")){rel=2;reified=1;swap=1;}
        if(rel>=0){
            if(c->nargs<(reified?3:2))return -1;
            FZSetArr A,Bb;
            if(fz_set_arg(m,c->args[0],&A)!=0)return 1;
            if(fz_set_arg(m,c->args[1],&Bb)!=0){fz_set_arr_free(&A);return 1;}
            if(A.n!=1||Bb.n!=1){fz_set_arr_free(&A);fz_set_arr_free(&Bb);return 1;}
            const FZSetEl*X=swap?&Bb.el[0]:&A.el[0];
            const FZSetEl*Y=swap?&A.el[0]:&Bb.el[0];
            int rc;
            if(reified){
                Lin bb;if(parse_lin(m,c->args[2],&bb)!=0){fz_set_arr_free(&A);fz_set_arr_free(&Bb);return -1;}
                rc=fz_set_relation(b,X,Y,rel,&bb);
                lin_free(&bb);
            } else {
                rc=fz_set_relation(b,X,Y,rel,NULL);
            }
            fz_set_arr_free(&A);fz_set_arr_free(&Bb);
            return rc;
        }
    }
    /* --- union / intersection / difference / symmetric difference ------ */
    {
        int op=-1;
        if(!strcmp(p,"set_union")||!strcmp(p,"fzn_set_union"))op=0;
        else if(!strcmp(p,"set_intersect")||!strcmp(p,"fzn_set_intersect"))op=1;
        else if(!strcmp(p,"set_diff")||!strcmp(p,"fzn_set_diff"))op=2;
        else if(!strcmp(p,"set_symdiff")||!strcmp(p,"fzn_set_symdiff"))op=3;
        if(op>=0){
            if(c->nargs<3)return -1;
            FZSetArr A,Bb,C;
            if(fz_set_arg(m,c->args[0],&A)!=0)return 1;
            if(fz_set_arg(m,c->args[1],&Bb)!=0){fz_set_arr_free(&A);return 1;}
            if(fz_set_arg(m,c->args[2],&C)!=0){fz_set_arr_free(&A);fz_set_arr_free(&Bb);return 1;}
            long vlo,vhi;
            int rc=0;
            if(A.n!=1||Bb.n!=1||C.n!=1)rc=1;
            else if(fz_set_span2(&A.el[0],&Bb.el[0],&vlo,&vhi)!=0)rc=1;
            else {
                if(A.el[0].lo<vlo)vlo=A.el[0].lo;
                if(C.el[0].lo<vlo)vlo=C.el[0].lo;
                long hc=C.el[0].lo+C.el[0].vw-1;
                if(hc>vhi)vhi=hc;
                for(long v=vlo;v<=vhi&&rc==0;v++){
                    Lin m;fz_set_member(&C.el[0],v,&m);
                    Lin a,b2;fz_set_member(&A.el[0],v,&a);fz_set_member(&Bb.el[0],v,&b2);
                    if(op==0){          /* c = max(a,b) */
                        Lin r1;memset(&r1,0,sizeof(r1));lin_into(&r1,&m,1.0);lin_into(&r1,&a,-1.0);
                        b_put(b,'>',0.0,&r1);lin_free(&r1);
                        Lin r2;memset(&r2,0,sizeof(r2));lin_into(&r2,&m,1.0);lin_into(&r2,&b2,-1.0);
                        b_put(b,'>',0.0,&r2);lin_free(&r2);
                        Lin r3;memset(&r3,0,sizeof(r3));lin_into(&r3,&a,1.0);lin_into(&r3,&b2,1.0);lin_into(&r3,&m,-1.0);
                        b_put(b,'>',0.0,&r3);lin_free(&r3);
                    } else if(op==1){   /* c = min(a,b) */
                        Lin r1;memset(&r1,0,sizeof(r1));lin_into(&r1,&m,1.0);lin_into(&r1,&a,-1.0);
                        b_put(b,'<',0.0,&r1);lin_free(&r1);
                        Lin r2;memset(&r2,0,sizeof(r2));lin_into(&r2,&m,1.0);lin_into(&r2,&b2,-1.0);
                        b_put(b,'<',0.0,&r2);lin_free(&r2);
                        Lin r3;memset(&r3,0,sizeof(r3));lin_into(&r3,&m,1.0);lin_into(&r3,&a,-1.0);lin_into(&r3,&b2,-1.0);
                        b_put(b,'>',-1.0,&r3);lin_free(&r3);
                    } else if(op==2){   /* c = a and not b */
                        Lin r1;memset(&r1,0,sizeof(r1));lin_into(&r1,&m,1.0);lin_into(&r1,&a,-1.0);
                        b_put(b,'<',0.0,&r1);lin_free(&r1);
                        Lin r2;memset(&r2,0,sizeof(r2));lin_into(&r2,&m,1.0);lin_into(&r2,&b2,1.0);
                        b_put(b,'<',1.0,&r2);lin_free(&r2);
                        Lin r3;memset(&r3,0,sizeof(r3));lin_into(&r3,&m,1.0);lin_into(&r3,&a,-1.0);lin_into(&r3,&b2,1.0);
                        b_put(b,'>',0.0,&r3);lin_free(&r3);
                    } else {            /* c = a xor b = a+b-2ab, t = ab */
                        /* No extra half-bound rows here: with t = a*b fixed by
                           the three rows below, c = a+b-2t already pins c for
                           every (a,b).  The a+b-m<=1 row that used to sit here
                           made the two shared values infeasible. */
                        int t=b_newvar(b,0.0,1.0);
                        Lin t1;memset(&t1,0,sizeof(t1));lin_term(&t1,t,1.0);lin_into(&t1,&a,-1.0);b_put(b,'<',0.0,&t1);lin_free(&t1);
                        Lin t2;memset(&t2,0,sizeof(t2));lin_term(&t2,t,1.0);lin_into(&t2,&b2,-1.0);b_put(b,'<',0.0,&t2);lin_free(&t2);
                        Lin t3;memset(&t3,0,sizeof(t3));lin_term(&t3,t,1.0);lin_into(&t3,&a,-1.0);lin_into(&t3,&b2,-1.0);
                        b_put(b,'>',-1.0,&t3);lin_free(&t3);
                        Lin t4;memset(&t4,0,sizeof(t4));lin_into(&t4,&m,-1.0);lin_into(&t4,&a,1.0);lin_into(&t4,&b2,1.0);lin_term(&t4,t,-2.0);
                        b_put(b,'=',0.0,&t4);lin_free(&t4);
                    }
                    lin_free(&m);lin_free(&a);lin_free(&b2);
                }
            }
            fz_set_arr_free(&A);fz_set_arr_free(&Bb);fz_set_arr_free(&C);
            return rc;
        }
    }
    /* --- array-wide globals -------------------------------------------- */
    if(!strcmp(p,"fzn_disjoint")){
        /* fzn_disjoint(s1, s2): the two sets share no value.  Same rows as the
           array form, over a two-element list. */
        if(c->nargs<2)return -1;
        FZSetArr S;
        if(fz_set_arg(m,c->args[0],&S)!=0)return 1;
        FZSetArr T;
        if(fz_set_arg(m,c->args[1],&T)!=0){fz_set_arr_free(&S);return 1;}
        int rc=0;
        if(S.n!=1||T.n!=1)rc=1;
        else {
            long vlo=0,vhi=-1;
            if(fz_set_span2(&S.el[0],&T.el[0],&vlo,&vhi)!=0)rc=1;
            for(long v=vlo;v<=vhi&&rc==0;v++){
                Lin r;memset(&r,0,sizeof(r));
                fz_set_add(&r,&S.el[0],v,1.0);
                fz_set_add(&r,&T.el[0],v,1.0);
                if(r.n==0){ if(r.constant>1.5)fz_set_infeasible(b); lin_free(&r); continue; }
                b_put(b,'<',1.0,&r);
                lin_free(&r);
            }
        }
        fz_set_arr_free(&S);fz_set_arr_free(&T);
        return rc;
    }
    if(!strcmp(p,"fzn_all_disjoint")||!strcmp(p,"all_disjoint")){
        if(c->nargs<1)return -1;
        FZSetArr S;if(fz_set_arg(m,c->args[0],&S)!=0)return 1;
        int rc=fz_set_all_disjoint(b,&S);
        fz_set_arr_free(&S);
        return rc;
    }
    if(!strcmp(p,"fzn_all_equal_set")||!strcmp(p,"fzn_all_equal")){
        if(c->nargs<1)return -1;
        FZSetArr S;if(fz_set_arg(m,c->args[0],&S)!=0)return 1;
        int rc=0;
        for(int i=1;i<S.n&&rc==0;i++)rc=fz_set_relation(b,&S.el[0],&S.el[i],0,NULL);
        fz_set_arr_free(&S);
        return rc;
    }
    if(!strcmp(p,"fzn_all_different_set")||!strcmp(p,"fzn_all_different" )){
        if(c->nargs<1)return -1;
        FZSetArr S;if(fz_set_arg(m,c->args[0],&S)!=0)return 1;
        int rc=0;
        for(int i=0;i<S.n&&rc==0;i++)
            for(int j=i+1;j<S.n&&rc==0;j++)
                rc=fz_set_relation(b,&S.el[i],&S.el[j],1,NULL);
        fz_set_arr_free(&S);
        return rc;
    }
    if(!strcmp(p,"fzn_partition_set")){
        if(c->nargs<2)return -1;
        FZSetArr S;if(fz_set_arg(m,c->args[0],&S)!=0)return 1;
        FZSetArr U;int rc;
        if(fz_set_arg(m,c->args[1],&U)!=0)rc=1;
        /* The universe is a single set; an array there is untypeable, and
           reading element 0 alone answered `fzn_partition_set(s, [{1,2},{1}])`
           by silently dropping the second universe.  Decline instead. */
        else if(U.n!=1)rc=1;
        else { rc=fz_set_partition(b,&S,&U.el[0]); fz_set_arr_free(&U); }
        fz_set_arr_free(&S);
        return rc;
    }
    if(!strcmp(p,"int_set_channel")){
        if(c->nargs<2)return -1;
        Lin*ints;int ni;
        if(parse_array(m,c->args[0],&ints,&ni)!=0)return -1;
        FZSetArr S;
        int rc=0;
        if(fz_set_arg(m,c->args[1],&S)!=0)rc=1;
        else if(S.n!=ni)rc=1;
        else for(int i=0;i<ni&&rc==0;i++)
            rc=fz_set_encode_in(b,&ints[i],&S.el[i],S.el[i].lo,S.el[i].lo+S.el[i].vw-1);
        fz_set_arr_free(&S);
        free_lins(ints,ni);
        return rc;
    }
    /* --- set element --------------------------------------------------- */
    {
        int nonshifted=0,gec=0,ort=0;
        if(!strcmp(p,"array_var_set_element")||!strcmp(p,"array_set_element")||
           !strcmp(p,"fzn_array_var_set_element")||!strcmp(p,"fzn_array_set_element")||
           !strcmp(p,"element_set")||!strcmp(p,"fzn_element_set")){}
        else if(!strcmp(p,"array_var_set_element_nonshifted")||
                !strcmp(p,"array_set_element_nonshifted")||
                !strcmp(p,"fzn_array_var_set_element_nonshifted"))nonshifted=1;
        else if(!strcmp(p,"ortools_array_var_set_element"))ort=1;
        else return -1;
        if(nonshifted)return 1;              /* index base of the array is not modelled */
        int idx_arg=0,arr_arg=1,val_arg=2;
        if(ort){
            if(c->nargs<4)return -1;
            Lin is;                              /* explicit index set is ignored: base 1 */
            if(parse_lin(m,c->args[1],&is)!=0)return -1;
            lin_free(&is);
            arr_arg=2;val_arg=3;
        }
        if(c->nargs<val_arg+1)return -1;
        (void)gec;
        Lin idx;if(parse_lin(m,c->args[idx_arg],&idx)!=0)return -1;
        FZSetArr xs;if(fz_set_arg(m,c->args[arr_arg],&xs)!=0){lin_free(&idx);return 1;}
        FZSetArr y;if(fz_set_arg(m,c->args[val_arg],&y)!=0){lin_free(&idx);fz_set_arr_free(&xs);return 1;}
        int rc;
        if(y.n!=1)rc=1;
        else rc=fz_set_encode_element(b,&idx,&xs,&y.el[0],xs.index_lo);
        fz_set_arr_free(&xs);fz_set_arr_free(&y);lin_free(&idx);
        return rc;
    }
    return -1;
}
