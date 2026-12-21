import json, math, sys
import numpy as np

def mama(price, fast=0.5, slow=0.05):
    n=len(price); s=np.zeros(n); det=np.zeros(n); I1=np.zeros(n); Q1=np.zeros(n)
    I2=np.zeros(n); Q2=np.zeros(n); Re=np.zeros(n); Im=np.zeros(n); per=np.zeros(n)
    sp=np.zeros(n); ph=np.zeros(n); M=np.array(price,float).copy(); F=M.copy()
    for i in range(n):
        if i<6: continue
        s[i]=(4*price[i]+3*price[i-1]+2*price[i-2]+price[i-3])/10
        adj=0.075*per[i-1]+0.54
        det[i]=(0.0962*s[i]+0.5769*s[i-2]-0.5769*s[i-4]-0.0962*s[i-6])*adj
        Q1[i]=(0.0962*det[i]+0.5769*det[i-2]-0.5769*det[i-4]-0.0962*det[i-6])*adj
        I1[i]=det[i-3]
        jI=(0.0962*I1[i]+0.5769*I1[i-2]-0.5769*I1[i-4]-0.0962*I1[i-6])*adj
        jQ=(0.0962*Q1[i]+0.5769*Q1[i-2]-0.5769*Q1[i-4]-0.0962*Q1[i-6])*adj
        I2[i]=I1[i]-jQ; Q2[i]=Q1[i]+jI
        I2[i]=0.2*I2[i]+0.8*I2[i-1]; Q2[i]=0.2*Q2[i]+0.8*Q2[i-1]
        Re[i]=I2[i]*I2[i-1]+Q2[i]*Q2[i-1]; Im[i]=I2[i]*Q2[i-1]-Q2[i]*I2[i-1]
        Re[i]=0.2*Re[i]+0.8*Re[i-1]; Im[i]=0.2*Im[i]+0.8*Im[i-1]
        p=per[i-1]
        if Im[i]!=0 and Re[i]!=0: p=2*math.pi/math.atan(Im[i]/Re[i])
        p=min(p,1.5*per[i-1]) if per[i-1] else p
        p=max(p,0.67*per[i-1]) if per[i-1] else p
        p=min(max(p,6),50); per[i]=0.2*p+0.8*per[i-1]
        sp[i]=0.33*per[i]+0.67*sp[i-1]
        ph[i]=math.degrees(math.atan(Q1[i]/I1[i])) if I1[i]!=0 else ph[i-1]
        dph=max(ph[i-1]-ph[i],1)
        a=max(min(fast/dph,fast),slow)
        M[i]=a*price[i]+(1-a)*M[i-1]; F[i]=0.5*a*M[i]+(1-0.5*a)*F[i-1]
    return M,F,sp

def load(iv):
    b=json.load(open(f'bars_{iv}.json'))
    return {k:np.array(v,float) for k,v in b.items()}

def to4h(b):
    # TradingView US-stock 4h: 09:30-13:30 and 13:30-16:00 ET -> group hourly bars by date & half
    import datetime
    out={k:[] for k in 'tohlcv'}; key=None; cur=None
    for i in range(len(b['t'])):
        dt=datetime.datetime.utcfromtimestamp(b['t'][i]-5*3600)  # ET (Dec/Nov EST; summer off by 1h ok for grouping)
        mins=dt.hour*60+dt.minute
        half=0 if mins< (13*60+30 if b['t'][i]<1793000000 and False else 13*60+30) else 1
        k=(dt.date(),half)
        if k!=key:
            if cur: [out[x].append(cur[x]) for x in 'tohlcv']
            cur=dict(t=b['t'][i],o=b['o'][i],h=b['h'][i],l=b['l'][i],c=b['c'][i],v=b['v'][i]); key=k
        else:
            cur['h']=max(cur['h'],b['h'][i]); cur['l']=min(cur['l'],b['l'][i]); cur['c']=b['c'][i]; cur['v']+=b['v'][i]
    [out[x].append(cur[x]) for x in 'tohlcv']
    return {k:np.array(v,float) for k,v in out.items()}
