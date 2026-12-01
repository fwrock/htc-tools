"""Expanded current-run diagnostics without synthesizing unobserved trajectories."""
from collections import Counter
import json,math,statistics
from pathlib import Path


def expanded_charts(out,rows):
    paired=[r for r in rows if r.get('delta_duration') is not None]
    if len(paired)<100:return []
    import numpy as np
    import matplotlib.pyplot as plt
    from comparison_report import percentile
    out=Path(out);directory=out/'figures';directory.mkdir(exist_ok=True);gallery=[]
    colors={'SUMO':'#216cb1','HTC':'#c85229'}
    def save(fig,name,title,caption):
        fig.suptitle(title,fontsize=13);fig.tight_layout(rect=[0,0,1,.96])
        for ext in ('png','svg'):fig.savefig(directory/f'{name}.{ext}',dpi=160,bbox_inches='tight')
        plt.close(fig);gallery.append(dict(png=f'figures/{name}.png',svg=f'figures/{name}.svg',title=title,caption=caption))
    def agreement(ax,items,key,label):
        valid=[r for r in items if r.get('reference_'+key) is not None and r.get('candidate_'+key) is not None]
        x=[r['reference_'+key] for r in valid];y=[r['candidate_'+key] for r in valid]
        ax.scatter(x,y,s=6,alpha=.35,color=colors['HTC'],rasterized=len(x)>10000)
        if x:
            low=min(0,*x,*y);high=max(1,*x,*y);ax.plot([low,high],[low,high],'k--',lw=.8)
        ax.set(xlabel='SUMO '+label,ylabel='HTC '+label)
        return valid
    def histogram(ax,items,key,label):
        values=[r['delta_'+key] for r in items if r.get('delta_'+key) is not None]
        ax.hist(values,bins=40,color=colors['HTC']);ax.axvline(0,color='k',lw=.7)
        ax.set(xlabel='HTC − SUMO '+label,ylabel='Paired completed trips')
    with plt.rc_context({'font.size':9,'axes.spines.top':False,'axes.spines.right':False,'axes.grid':True,'grid.alpha':.17}):
        fig,axes=plt.subplots(1,2,figsize=(11,4));statuses=['completed','unfinished','failed','not_departed','missing']
        for i,(side,label) in enumerate([('reference','SUMO'),('candidate','HTC')]):
            c=Counter(r[side+'_status'] for r in rows);axes[0].bar(np.arange(len(statuses))+(i-.5)*.35,[c[s] for s in statuses],.35,label=label,color=colors[label])
            values=sorted(r[side+'_arrival'] for r in rows if r[side+'_status']=='completed' and r.get(side+'_arrival') is not None)
            axes[1].step(np.array(values)/3600,np.arange(1,len(values)+1),where='post',label=label,color=colors[label])
        axes[0].set_xticks(range(len(statuses)),statuses,rotation=20);axes[0].set_ylabel('Cohort vehicles');axes[0].legend()
        axes[1].set(xlabel='Simulation clock (hours)',ylabel='Cumulative completed trips');axes[1].legend()
        save(fig,'coverage','Cohort coverage and cumulative completion','Coverage includes every expected or observed ID; completion curves use all completed trips in each simulator.')
        fig,axes=plt.subplots(1,2,figsize=(11,4))
        for side,label in [('reference','SUMO'),('candidate','HTC')]:
            v=sorted(r[side+'_duration'] for r in paired);axes[0].plot(v,np.arange(1,len(v)+1)/len(v),label=label,color=colors[label])
            axes[1].hist(v,bins=40,alpha=.45,label=label,color=colors[label])
        axes[0].set(xlabel='Trip duration (s)',ylabel='Fraction of paired trips');axes[1].set(xlabel='Trip duration (s)',ylabel='Paired trips')
        for ax in axes:ax.legend()
        save(fig,'duration-distributions','Trip-duration distributions','Both distributions use the same completed pairs; these empirical curves are not confidence intervals.')
        for key,label,title in [('routeLength','route distance (m)','Route-distance agreement'),('waitingTime','reported waiting (s)','Reported waiting-time agreement'),('timeLoss','reported time loss (s)','Reported time-loss agreement'),('departDelay','departure delay (s)','Initial admission-delay agreement'),('meanSpeed','trip mean speed (m/s)','Trip mean-speed agreement')]:
            fig,axes=plt.subplots(1,2,figsize=(11,4));valid=agreement(axes[0],paired,key,label);histogram(axes[1],valid,key,label)
            save(fig,'agreement-'+key,title,f'Usable completed pairs: {len(valid):,}. Measurement definitions can differ between simulators; these differences do not isolate a cause.')
        fig,axes=plt.subplots(1,2,figsize=(11,4))
        for side,label in [('reference','SUMO'),('candidate','HTC')]:
            for ax,key in zip(axes,('depart','arrival')):
                v=sorted(r[side+'_'+key] for r in rows if r.get(side+'_'+key) is not None and r[side+'_'+key]>=0)
                ax.step(np.array(v)/3600,np.arange(1,len(v)+1),where='post',label=label,color=colors[label])
        for ax,title in zip(axes,('Actual traffic entries','Actual arrivals')):ax.set(title=title,xlabel='Simulation clock (hours)',ylabel='Cumulative vehicles');ax.legend()
        save(fig,'departure-arrival-curves','Departure and arrival curves','Depart is actual traffic entry, which may follow scheduled departure. No actual departure was overwritten to match the reference.')
        fig,axes=plt.subplots(1,2,figsize=(11,4));upper=max([1,*[r[s+'_'+k] for r in rows for s in ('reference','candidate') for k in ('depart','arrival') if r.get(s+'_'+k) is not None and r[s+'_'+k]>=0]])
        bins=np.arange(0,math.ceil(upper/900)*900+901,900)
        for side,label in [('reference','SUMO'),('candidate','HTC')]:
            for ax,key in zip(axes,('depart','arrival')):
                vals=[r[side+'_'+key] for r in rows if r.get(side+'_'+key) is not None and r[side+'_'+key]>=0];hist,_=np.histogram(vals,bins)
                ax.step(bins[:-1]/3600,hist,where='post',label=label,color=colors[label])
        for ax,title in zip(axes,('Actual entries','Completions')):ax.set(title=title,xlabel='Simulation clock (hours)',ylabel='Vehicles / 15 minutes');ax.legend()
        save(fig,'throughput','Time-binned traffic admission and completion','Counts use fixed 15-minute bins and all records with valid event times. This is trip throughput, not per-link flow or a microscopic trajectory.')
        fig,axes=plt.subplots(1,2,figsize=(11,4))
        for ax,key,label in [(axes[0],'reference_routeLength','SUMO route distance (m)'),(axes[1],'delta_waitingTime','HTC − SUMO reported waiting (s)')]:
            valid=[r for r in paired if r.get(key) is not None];ax.scatter([r[key] for r in valid],[r['delta_duration'] for r in valid],s=5,alpha=.3,color=colors['HTC']);ax.axhline(0,color='k',lw=.7);ax.set(xlabel=label,ylabel='HTC − SUMO duration (s)')
        save(fig,'error-context','Duration differences by distance and waiting discrepancy','Associations are descriptive. Waiting definitions, congestion and path length may all contribute; the plots are not a causal decomposition.')
        fig,axes=plt.subplots(1,2,figsize=(11,4));agreement(axes[0],paired,'depart','actual departure (s)');histogram(axes[1],paired,'depart','actual departure (s)')
        save(fig,'actual-departure-differences','Actual departure-time differences','Shared scheduled departures can produce different actual entries because insertion conditions and traffic states differ. See departure delay separately.')
        ordered=sorted(paired,key=lambda r:(r['reference_depart'],r['vehicle_id']));groups=[list(g) for g in np.array_split(np.array(ordered,dtype=object),16) if len(g)]
        fig,axes=plt.subplots(1,2,figsize=(11,4));x=[statistics.fmean(r['reference_depart'] for r in g)/3600 for g in groups]
        for probability,label in [(.5,'Median'),(.9,'P90'),(.95,'P95')]:axes[0].plot(x,[percentile([abs(r['delta_duration']) for r in g],probability) for g in groups],'o-',label=label)
        axes[0].legend();axes[0].set(xlabel='Mean SUMO actual departure (hours)',ylabel='Absolute duration error (s)')
        axes[1].plot(x,[statistics.fmean(r['delta_duration'] for r in g) for g in groups],'o-',color=colors['HTC']);axes[1].axhline(0,color='k',lw=.7);axes[1].set(xlabel='Mean SUMO actual departure (hours)',ylabel='Mean signed duration error (s)')
        save(fig,'departure-error-bands','Error summaries across the departure stream','Sixteen consecutive equal-count groups ordered by reference departure; sample percentiles are descriptive, not confidence bounds.')
        fig,axes=plt.subplots(1,2,figsize=(11,4));native=out/'htc-execution.json';source=out/'sumo-execution.json'
        if not native.exists():native=out.parent/'htc/result.json'
        if not source.exists():source=out.parent/'scenario/sumo/reference_run.json'
        if native.exists() and source.exists():
            h=json.loads(native.read_text());s=json.loads(source.read_text());m=h.get('measurement',{})
            wall=m.get('completionSeconds');rss=m.get('peakAggregateRssBytes')
            axes[0].bar(['SUMO','HTC'],[s['wall_seconds'],wall if wall is not None else h.get('elapsedSeconds',0)],color=[colors['SUMO'],colors['HTC']]);axes[0].set_ylabel('Recorded wall time (s)')
            if rss is not None:axes[1].bar(['HTC'],[rss/1024**3],color=colors['HTC'])
            axes[1].set_ylabel('Peak sampled process RSS (GiB)');axes[1].text(.5,.95,'SUMO RSS was not sampled in this run',ha='center',va='top',transform=axes[1].transAxes,fontsize=8)
        else:
            for ax in axes:ax.text(.5,.5,'Execution measurements unavailable',ha='center',va='center',transform=ax.transAxes)
        save(fig,'execution-resources','Recorded execution resources','HTC wall time is its recorded stop time where available; SUMO wall time comes from reference_run.json. Output workloads and processor settings differ; this is an operational measurement, not an isolated speed benchmark. Missing RSS remains unavailable.')
        for key,group_name,unit in [('reference_depart','departure','s actual SUMO departure'),('reference_routeLength','distance','m SUMO route distance')]:
            valid=sorted([r for r in paired if r.get(key) is not None],key=lambda r:(r[key],r['vehicle_id']))
            groups=[list(g) for g in np.array_split(np.array(valid,dtype=object),8) if len(g)]
            for i,g in enumerate(groups,1):
                fig,axes=plt.subplots(2,2,figsize=(11,7));agreement(axes[0,0],g,'duration','duration (s)');histogram(axes[0,1],g,'duration','duration (s)');agreement(axes[1,0],g,'waitingTime','reported waiting (s)');histogram(axes[1,1],g,'routeLength','distance (m)')
                save(fig,f'{group_name}-group-{i:02d}',f'{group_name.capitalize()} group {i}/{len(groups)} · n={len(g):,}',f'Consecutive equal-count group selected by {unit}, range {g[0][key]:.3f}–{g[-1][key]:.3f}. Groups are chosen by reference characteristics, not HTC errors. Every usable pair belongs to one group in this partition.')
    return gallery
