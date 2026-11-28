#!/usr/bin/env python3
"""Rear lock-ups and wheel spins of one run located with the GoPro GPS (REPORT 4.9).

    python3 scripts/lockups_gps.py 2026-11-08 20
      -> reports/lockups_<date>_run<n>_gps.csv, reports/figures/lockups_<date>_run<n>_gps.png
The clip and its clock offset are found automatically (fe02can.gopro.align).
"""
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np,pandas as pd
from fe02can.runs import day_runs
from fe02can.gopro import read_clip
from fe02can.vehicle import RPM_TO_MS
from fe02can.gopro import load_clips, align
DATE, RUN = sys.argv[1], int(sys.argv[2])
r=[r for r in day_runs(str(ROOT)+'/out',DATE) if r.number==RUN][0]
_ts=r.ts
gp=None
for c in load_clips(ROOT/'data'/'gopro', ROOT/'gopro'):
    fit=align(c['gps'], _ts.t.to_numpy(), _ts.veh_speed_kmh.to_numpy()/3.6)
    if fit:
        gp=c['gps'].copy(); gp['t']+=fit[0]; CLIP=c['clip']; OFF=fit[0]; break
if gp is None: sys.exit('no GoPro clip overlaps this run')
gp=gp[(gp.t>=r.t0-5)&(gp.t<=r.t1+5)].reset_index(drop=True)
print(f'run {RUN} {DATE}: clip {CLIP}, offset {OFF} s, GPS vmax {gp.v_ms.max()*3.6:.1f} km/h')
ev=r.wheel_events().copy()
LAT0,LON0=44.83277,11.597589   # fixed origin: centre of the test area (run 20 of 08/11), so zones match across runs
k=np.cos(np.radians(LAT0))*111320
gp['x']=(gp.lon-LON0)*k; gp['y']=(gp.lat-LAT0)*111320
# heading & yaw rate from GPS track (smoothed)
xs=gp.x.rolling(9,center=True,min_periods=3).mean(); ys=gp.y.rolling(9,center=True,min_periods=3).mean()
hd=np.unwrap(np.arctan2(np.gradient(ys),np.gradient(xs)))
gp['yaw']=np.degrees(np.gradient(hd,gp.t)); gp.loc[gp.v_ms<3,'yaw']=0
vs=gp.v_ms.rolling(6,center=True,min_periods=2).mean(); gp['ax_g']=-np.gradient(vs,gp.t)/9.81
gp['ay_g']=np.radians(gp.yaw)*gp.v_ms/9.81
I=lambda c,t: np.interp(t,gp.t,gp[c])
for c in ['x','y','v_ms','yaw','ax_g','ay_g']: ev[c]=I(c,ev.t)
ev['v_kmh']=ev.v_ms*3.6
ev['zone']=np.where(ev.y>45,'N',np.where(ev.y<-45,'S','loop/mid'))
ev['slide_m']=ev.duration_s*ev.v_ms
lk=ev[ev.event=='lock'].copy(); sp=ev[ev.event=='spin'].copy()
print('y range of track',gp.y.min(),gp.y.max())
print(lk.groupby(['zone','wheel']).size().unstack(fill_value=0))
# turning direction: yaw>0 = left turn (CCW). inner rear = left when turning left
lk['turn']=np.where(lk.yaw>8,'left',np.where(lk.yaw<-8,'right','straight'))
print(lk.groupby(['turn','wheel']).size().unstack(fill_value=0))
print('lock stats by wheel:'); print(lk.groupby('wheel')[['v_kmh','duration_s','slide_m','ax_g']].describe().T.round(2).loc[(slice(None),['count','50%','max']),:])
# both rears locked simultaneously
L3=lk[lk.wheel==3]; L4=lk[lk.wheel==4]
both=sum(any((a.t< b.t+b.duration_s) and (b.t< a.t+a.duration_s) for b in L4.itertuples()) for a in L3.itertuples())
print('RL locks overlapping an RR lock:',both,'of',len(L3))
# spin after lock release (spin-up overshoot)
lk['end']=lk.t+lk.duration_s
f=lambda s: ((lk.wheel==s.wheel)&(s.t>=lk.end-0.05)&(s.t<=lk.end+0.6)).any()
sp['after_lock']=sp.apply(f,axis=1)
print('spins total',len(sp),'within 0.6 s after a lock of same wheel:',sp.after_lock.sum(), ' by wheel', sp.groupby('wheel').after_lock.agg(['count','sum']).to_dict())
print('spin peak wheel km/h vs ref median/max:',(sp.peak_wheel_kmh-sp.ref_speed_kmh).median().round(1),(sp.peak_wheel_kmh-sp.ref_speed_kmh).max().round(1))
# laps: count passes through north end (y>45 with v>... ) -> number laps by time of N-zone entry
north=(gp.y>60).astype(int); entries=gp.t[(north.diff()==1)].to_numpy()
lk['lap']=np.searchsorted(entries,lk.t)
per=lk.groupby('lap').wheel.agg(n='count',RL=lambda w:(w==3).sum(),RR=lambda w:(w==4).sum())
vmax_lap=[gp.v_ms[(gp.t>=a)&(gp.t<b)].max()*3.6 for a,b in zip(np.r_[gp.t.iloc[0],entries],np.r_[entries,gp.t.iloc[-1]])]
per['vmax']=[round(vmax_lap[i],0) if i<len(vmax_lap) else np.nan for i in per.index]
print('laps (north-end entries):',len(entries)); print(per.T)
lk.to_csv(str(ROOT)+f'/reports/lockups_{DATE}_run{RUN}_gps.csv',index=False,float_format='%.4f')
pd.set_option('display.width',250)
print(per.T.to_string())
sp['turn']=np.where(sp.yaw>8,'left',np.where(sp.yaw<-8,'right','straight'))
print('spins by turn/wheel'); print(sp.groupby(['turn','wheel']).size().unstack(fill_value=0))
print('spins by zone'); print(sp.groupby(['zone','wheel']).size().unstack(fill_value=0))
print('longest locks'); print(lk.sort_values('duration_s',ascending=False).head(6)[['wheel','v_kmh','duration_s','slide_m','zone','turn','ax_g']].round(2))
print('loop turn direction share (yaw while v>5 in loop):', (gp[(gp.y.abs()<45)&(gp.v_ms>5)].yaw>8).mean().round(2), (gp[(gp.y.abs()<45)&(gp.v_ms>5)].yaw<-8).mean().round(2))
print('N end turn dir:',(gp[(gp.y>60)&(gp.v_ms>3)].yaw>8).mean().round(2),(gp[(gp.y>60)&(gp.v_ms>3)].yaw<-8).mean().round(2),'S end:',(gp[(gp.y<-50)&(gp.v_ms>3)].yaw>8).mean().round(2),(gp[(gp.y<-50)&(gp.v_ms>3)].yaw<-8).mean().round(2))
print('lat g at locks in left turns median',np.round(lk[lk.turn=='left'].ay_g.median(),2))
import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
C={3:'#2a78d6',4:'#eb6834'}; NM={3:'post. SX (INV3)',4:'post. DX (INV4)'}
INK='#0b0b0b'; INK2='#52514e'; GRID='#e4e3df'
plt.rcParams.update({'font.size':9,'axes.edgecolor':GRID,'axes.labelcolor':INK2,'xtick.color':INK2,'ytick.color':INK2,'text.color':INK})
fig=plt.figure(figsize=(12,7.2),facecolor='#fcfcfb')
gs=fig.add_gridspec(2,3,width_ratios=[1.05,1,1],hspace=0.45,wspace=0.35)
for j,(df,title,mk) in enumerate(((lk,'Bloccaggi in frenata','o'),(sp,'Pattinamenti in accelerazione','^'))):
    ax=fig.add_subplot(gs[:,j]); ax.set_facecolor('#fcfcfb')
    ax.plot(gp.x,gp.y,color='#c9c8c3',lw=0.6,zorder=1)
    for w in (3,4):
        d=df[df.wheel==w]; ax.scatter(d.x,d.y,s=34,marker=mk,color=C[w],edgecolor='#fcfcfb',linewidth=1.2,zorder=3,label=f'{NM[w]} ({len(d)})')
    ax.set_aspect('equal'); ax.set_title(title+f' – run {RUN}, {DATE[8:]}/{DATE[5:7]}',loc='left',fontsize=10,fontweight='bold')
    ax.set_xticks([]); ax.set_yticks([]); [s.set_visible(False) for s in ax.spines.values()]
    x0,x1=gp.x.min(),gp.x.max()
    ax.set_xlim(x0-30,x1+40); ax.set_ylim(gp.y.min()-8,gp.y.max()+8)
    ax.legend(loc='center right',frameon=False,fontsize=8,bbox_to_anchor=(1.02,0.5))
    ax.text(x1+4,gp.y.max()-4,'tornante N\n(a sinistra)',fontsize=8,color=INK2,va='top')
    ax.text(x1+4,gp.y.min()+4,'tornante S\n(a sinistra)',fontsize=8,color=INK2,va='bottom')
    ax.plot([x0-26,x0-6],[0,0],color=INK2,lw=1.5); ax.text(x0-26,2.5,'20 m',fontsize=8,color=INK2)
order=['left','straight','right']; lab={'left':'curva a\nsinistra','straight':'rettilineo','right':'curva a\ndestra'}
for j,(df,title) in enumerate(((lk,'Bloccaggi per traiettoria'),(sp,'Pattinamenti per traiettoria'))):
    ax=fig.add_subplot(gs[j,2]); ax.set_facecolor('#fcfcfb')
    tab=df.groupby(['turn','wheel']).size().unstack(fill_value=0).reindex(index=order,columns=[3,4]).fillna(0)
    x=np.arange(len(order)); wdt=0.36
    for k,w in enumerate((3,4)):
        b=ax.bar(x+(k-0.5)*(wdt+0.04),tab.get(w,0),wdt,color=C[w],label=NM[w])
        for xi,v in zip(x+(k-0.5)*(wdt+0.04),tab.get(w,0)): ax.text(xi,v+0.02*max(1,tab.values.max()),str(int(v)),ha='center',fontsize=8,color=INK2)
    ax.set_xticks(x,[lab[o] for o in order]); ax.set_title(title,loc='left',fontsize=10,fontweight='bold')
    ax.grid(axis='y',color=GRID,lw=0.8); ax.set_axisbelow(True); [ax.spines[s].set_visible(False) for s in ('top','right','left')]
    ax.tick_params(length=0)
    if j==0: ax.legend(frameon=False,fontsize=8,loc='upper right')
MARKS={('2026-11-14',8):[(pd.Timestamp('2026-11-14 12:33:57.25',tz='Europe/Rome').timestamp(),'blocco riduttore post. SX\n12:33:57.25')]}
for tm,label in MARKS.get((DATE,RUN),[]):
    for axm in fig.axes[:2]:
        xm,ym=I('x',tm),I('y',tm)
        axm.scatter([xm],[ym],marker='X',s=110,color=INK,edgecolor='#fcfcfb',linewidth=1.2,zorder=5)
        axm.annotate(label,xy=(xm,ym),xytext=(xm-28,ym-14),fontsize=8,color=INK,arrowprops=dict(arrowstyle='-',color=INK2,lw=0.8))
fig.text(0.01,0.01,f'Posizione e curvatura dalla GPS GoPro ({CLIP}, 18 Hz, allineata al CAN {OFF:+.2f} s). Curva = velocità di imbardata GPS > 8 °/s. Bloccaggio: ruota < 15 % della più veloce per ≥ 50 ms; pattinamento: posteriore > 30 % sopra l\'anteriore.',fontsize=7.5,color=INK2)
fig.savefig(str(ROOT)+f'/reports/figures/lockups_{DATE}_run{RUN}_gps.png',dpi=130,facecolor='#fcfcfb')
print('fig ok')
