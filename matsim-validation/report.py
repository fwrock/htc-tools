"""Current-only offline scientific charts and complete per-trip CSV exploration."""
from pathlib import Path
import html,json,math,statistics as st
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

COLORS={'MATSim':'#216cb1','HTC MESO':'#c85229'}
def fmt(x):return 'Unavailable' if x is None else str(x) if isinstance(x,int) else f'{x:,.3f}' if isinstance(x,float) else html.escape(str(x))

def render(root,result,rows,links,reference,candidate,lengths):
    root=Path(root);out=root/'report';out.mkdir(exist_ok=True);figdir=out/'figures';figdir.mkdir(exist_ok=True)
    plt.rcParams.update({'font.size':9,'axes.spines.top':False,'axes.spines.right':False,'axes.grid':True,'grid.alpha':.18})
    gallery=[]
    def save(fig,name,title,caption):
        fig.suptitle(title,fontsize=13);fig.tight_layout(rect=[0,0,1,.96])
        for ext in ('png','svg'):fig.savefig(figdir/f'{name}.{ext}',dpi=160,bbox_inches='tight')
        plt.close(fig);gallery.append((name,title,caption))
    paired=[r for r in rows if r['paired_complete']]
    a=np.array([r['matsim_journey_time_s'] for r in paired]);b=np.array([r['htc_journey_time_s'] for r in paired]);d=b-a
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    statuses=['completed','unfinished','failed','not_departed']
    for model,c in result['counts'].items():
        vals=[c.get(k,0) for k in statuses];axes[0].plot(statuses,vals,'o-',color=COLORS[model],label=model)
    axes[0].legend();axes[0].set_ylabel('Selected trips')
    for model,records in [('MATSim',reference),('HTC MESO',candidate)]:
        arrivals=sorted(r['arrival']/3600 for r in records.values() if r['arrival'] is not None)
        axes[1].step(arrivals,range(1,len(arrivals)+1),where='post',label=model,color=COLORS[model])
    axes[1].set(xlabel='Simulation clock (hours)',ylabel='Cumulative completed trips');axes[1].legend()
    save(fig,'completion','Completion and cumulative arrivals','Every selected ID remains in coverage. Arrival curves use all completed trips, so populations may differ when trips are censored.')
    fig,axes=plt.subplots(1,2,figsize=(11,4));axes[0].scatter(a,b,s=5,alpha=.25,color=COLORS['HTC MESO'])
    limit=max([1,*a,*b]);axes[0].plot([0,limit],[0,limit],'k--',lw=1);axes[0].set(xlabel='MATSim journey time (s)',ylabel='HTC MESO journey time (s)')
    axes[1].hist(d,bins=50,color=COLORS['HTC MESO']);axes[1].set(xlabel='HTC − MATSim journey time (s)',ylabel='Paired completed trips')
    save(fig,'travel-time','Paired journey-time agreement','Arrival minus the shared scheduled departure. Error statistics use only completed pairs; coverage is reported separately.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    for values,label,color in [(a,'MATSim',COLORS['MATSim']),(b,'HTC MESO',COLORS['HTC MESO'])]:
        v=np.sort(values);axes[0].plot(v,np.arange(1,len(v)+1)/max(1,len(v)),label=label,color=color)
    v=np.sort(abs(d));axes[1].plot(v,np.arange(1,len(v)+1)/max(1,len(v)),color='#263e4a')
    axes[0].set(xlabel='Journey time (s)',ylabel='Fraction of paired trips');axes[0].legend();axes[1].set(xlabel='Absolute journey-time error (s)',ylabel='Fraction of paired trips')
    save(fig,'duration-cdf','Journey duration and absolute-error distributions','Descriptive empirical distributions; these are not uncertainty or confidence bounds.')
    fig,axes=plt.subplots(1,2,figsize=(11,4));axes[0].scatter([r['scheduled_departure']/3600 for r in paired],d,s=5,alpha=.3,color='#b34d2b');axes[0].axhline(0,color='k',lw=.7)
    axes[0].set(xlabel='Scheduled departure (hours)',ylabel='Journey-time error (s)')
    axes[1].scatter([r['route_links'] for r in paired],d,s=5,alpha=.3,color='#216cb1');axes[1].set(xlabel='Traversed source links',ylabel='Journey-time error (s)')
    save(fig,'error-context','Error by departure time and road count','No causal attribution: road count, travel distance, congestion and geography can be related.')
    fig,axes=plt.subplots(1,2,figsize=(11,4));x=[r['matsim_distance_m']/1000 for r in paired];y=[r['htc_distance_m']/1000 for r in paired]
    axes[0].scatter(x,y,s=5,alpha=.3);lim=max([1,*x,*y]);axes[0].plot([0,lim],[0,lim],'k--');axes[0].set(xlabel='MATSim traversed distance (km)',ylabel='HTC traversed distance (km)')
    axes[1].hist([r['delta_distance_m'] for r in paired],bins=40,color='#426c7f');axes[1].set(xlabel='HTC − MATSim distance (m)',ylabel='Paired trips')
    save(fig,'distance','Physical distance accounting','The origin activity link is excluded from traversal in both models. The destination closes at MATSim vehicle-leaves-traffic; repeated intermediate roads remain counted.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    for model,prefix in [('MATSim','matsim'),('HTC MESO','htc')]:
        axes[0].hist([r[prefix+'_entry_delay_s'] for r in rows if r[prefix+'_entry_delay_s'] is not None],bins=40,alpha=.5,label=model,color=COLORS[model])
        axes[1].scatter([r[prefix+'_traffic_time_s'] for r in paired],[r[prefix+'_journey_time_s'] for r in paired],s=4,alpha=.2,label=model,color=COLORS[model])
    axes[0].set(xlabel='Traffic entry − scheduled departure (s)',ylabel='Trips with traffic entry');axes[0].legend()
    axes[1].set(xlabel='Traffic duration (s)',ylabel='Scheduled-departure-to-arrival duration (s)');axes[1].legend()
    save(fig,'departure-boundaries','Departure delay and traffic boundaries',('Traffic entry means vehicle-enters-traffic in MATSim and explicit zero-distance origin admission in HTC. Both traffic durations include their origin boundary interval.' if result['protocol'].get('native_capacity_model')=='separate' else 'Traffic entry means vehicle-enters-traffic in MATSim and first physical MESO link entry in HTC. The reference origin-link queue interval is retained in reference traffic duration.'))
    fig,axes=plt.subplots(1,2,figsize=(11,4));bins=np.arange(0,result['protocol']['horizon_seconds']+900,900)
    for model,records in [('MATSim',reference),('HTC MESO',candidate)]:
        enters=[r['traffic_entry'] for r in records.values() if r['traffic_entry'] is not None];arr=[r['arrival'] for r in records.values() if r['arrival'] is not None]
        for ax,values in zip(axes,(enters,arr)):
            hist,_=np.histogram(values,bins);ax.step(bins[:-1]/3600,hist,where='post',label=model,color=COLORS[model])
    for ax,title in zip(axes,('Traffic entries','Trip arrivals')):ax.set(title=title,xlabel='Simulation clock (hours)',ylabel='Trips per 15 minutes');ax.legend()
    save(fig,'throughput','Time-binned demand admission and trip completion','All observed vehicle traffic entries and trip arrivals. Bins cover the same fixed 36-hour horizon.')
    fig,axes=plt.subplots(1,2,figsize=(11,4));x=[l['matsim_entries'] for l in links];y=[l['htc_entries'] for l in links]
    axes[0].scatter(x,y,s=4,alpha=.2);lim=max([1,*x,*y]);axes[0].plot([0,lim],[0,lim],'k--');axes[0].set(xlabel='MATSim physical link entries',ylabel='HTC physical link entries')
    valid=[l for l in links if l['matsim_mean_time_s'] is not None and l['htc_mean_time_s'] is not None]
    axes[1].scatter([l['matsim_mean_time_s'] for l in valid],[l['htc_mean_time_s'] for l in valid],s=4,alpha=.2);lim=max([1,*[l[k] for l in valid for k in ('matsim_mean_time_s','htc_mean_time_s')]])
    axes[1].plot([0,lim],[0,lim],'k--');axes[1].set(xlabel='MATSim mean link time (s)',ylabel='HTC mean link time (s)')
    save(fig,'links','Link entry counts and travel times','Entry counts include pending traversals. Mean link times use only closed intervals, including completed segments of unfinished trips; different traversal populations can affect means.')
    busiest=[l['link'] for l in sorted(links,key=lambda l:-l['matsim_entries'])[:60]];index={k:i for i,k in enumerate(busiest)}
    histograms=[]
    for records in (reference,candidate):
        hist=np.zeros((len(busiest),len(bins)-1))
        for r in records.values():
            for e in r['entry_events']:
                bi=int(e['time']//900)
                if e['link'] in index and 0<=bi<hist.shape[1]:hist[index[e['link']],bi]+=1
        histograms.append(hist)
    fig,ax=plt.subplots(figsize=(11,4));diff=histograms[1]-histograms[0];lim=max(1,float(np.max(abs(diff))) if diff.size else 1)
    if diff.size:
        im=ax.imshow(diff,aspect='auto',cmap='RdBu_r',vmin=-lim,vmax=lim,extent=[0,bins[-1]/3600,len(busiest),0]);fig.colorbar(im,ax=ax,label='HTC − MATSim entries / 15 min')
    ax.set(xlabel='Simulation clock (hours)',ylabel='Busiest source links, sorted by MATSim entry count')
    save(fig,'flow-timing','Link-flow timing differences','Top 60 source links by total MATSim entries, chosen by reference volume rather than model error. All links are available in link-metrics.csv.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    for model,execution in result['execution'].items():
        axes[0].bar(model,execution['wall_seconds'],color=COLORS[model]);axes[1].bar(model,execution['measurement']['peakAggregateRssBytes']/1024**3,color=COLORS[model])
    axes[0].set_ylabel('Process wall time (s)');axes[1].set_ylabel('Peak sampled process RSS (GiB)')
    save(fig,'runtime','Fresh process wall time and memory','One JVM each; four visible logical processors and 4 GiB maximum heap. Startup, loading and reporting are included. Actual host load and different engine/reporting paths limit a general speed ranking.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    for model,records in [('MATSim',reference),('HTC MESO',candidate)]:
        xs=[];ys=[]
        for r in records.values():
            for t in r['intervals']:
                xs.append(lengths[t['link']]);ys.append(lengths[t['link']]/t['duration'] if t['duration']>0 else 0)
        axes[0].scatter(xs,ys,s=1,alpha=.05,label=model,color=COLORS[model]);axes[1].hist(ys,bins=50,alpha=.4,label=model,color=COLORS[model])
    axes[0].set(xlabel='Link length (m)',ylabel='Closed-interval effective speed (m/s)');axes[0].legend();axes[1].set(xlabel='Closed-interval effective speed (m/s)',ylabel='Traversals');axes[1].legend()
    save(fig,'link-speed','Effective traversal speeds','Distance divided by observed interval duration. These are link averages, not microscopic trajectories or independently validated driver speeds. Zero-duration intervals are shown at zero for diagnosis, not interpreted as physical zero speed.')
    # Systematic case coverage, selected by departure rank rather than prediction error.
    for idx in sorted(set(np.linspace(0,max(0,len(rows)-1),min(20,len(rows)),dtype=int))):
        ident=rows[idx]['id'];fig,ax=plt.subplots(figsize=(10,4))
        for model,records in [('MATSim',reference),('HTC MESO',candidate)]:
            r=records[ident];time=[0];distance=[0.0];total=0.0
            for event in r['intervals']:
                time.extend([event['entry']-r['scheduled_departure'],event['exit']-r['scheduled_departure']]);distance.extend([total,total+lengths[event['link']]])
                total+=lengths[event['link']]
            ax.plot(time,np.array(distance)/1000,label=model,color=COLORS[model])
        ax.set(xlabel='Time since scheduled departure (s)',ylabel='Completed-link progress (km)');ax.legend()
        save(fig,'case-'+ident,f'{ident}: matched-route progress',f'Systematic departure-rank example {idx+1}/{len(rows)}. Each segment joins link entry to exit; it is not an observed within-link trajectory. Only completed links are shown for censored trips.')
    def table(records,columns):
        return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+html.escape(label)+'</th>' for key,label in columns)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+fmt(r.get(k))+'</td>' for k,label in columns)+'</tr>' for r in records)+'</tbody></table></div>'
    m=result['metrics'];metricrows=[dict(metric=k,**v,matsim_mean=v['matsim']['mean'],htc_mean=v['htc']['mean']) for k,v in m.items()]
    countrows=[dict(model=k,**v) for k,v in result['counts'].items()]
    timings=[dict(model=k,wall_seconds=v['wall_seconds'],cpu_seconds=v['measurement']['cpuSeconds'],peak_rss_gib=v['measurement']['peakAggregateRssBytes']/1024**3) for k,v in result['execution'].items()]
    graph=''.join(f'<figure><h3>{html.escape(title)}</h3><img loading="lazy" src="figures/{name}.png" alt="{html.escape(title)}"><figcaption>{html.escape(caption)} <a href="figures/{name}.svg">SVG</a> · <a href="figures/{name}.png">PNG</a></figcaption></figure>' for name,title,caption in gallery)
    parity=json.loads((root/'htc-input/parity.json').read_text());limits=''.join('<li>'+html.escape(x)+'</li>' for x in [*parity['differences'],*result['protocol']['limitations']])
    linkshtml=' · '.join(f'<a href="{n}">{n}</a>' for n in ['results.json','trip-metrics.csv','link-metrics.csv','protocol.json','provenance.json','selection.json','selection-seal.json','model-gaps.json','trajectories.json.gz','REPORT.pdf'])
    data=json.dumps(rows,separators=(',',':'),allow_nan=False).replace('<','\\u003c')
    separate=result['protocol'].get('native_capacity_model')=='separate'
    capacity_text=("HTC now uses explicit source-scaled flow in vehicles/hour and separate integer storage from source length, lanes, cell size and storage factor (ceiling, minimum one). A shared fractional flow budget governs discharge and zero-distance origin-end admission. The existing density-speed law and its legacy capacity reference are retained. Native entry holding queues do not retain upstream spillback footprints; QSim kinematic-wave storage floors, exit-buffer processing and merge priorities remain different." if separate else 'Source hourly flow capacities are scaled by 0.01, then imported numerically into HTC with a minimum of one to keep native integer admission possible. This is an explicit adapter mapping: its occupancy threshold and density-speed law do not implement the same units or physical constraints as QSim flow and storage capacities. Counts of clamped capacities and rounded lane values are in model-gaps.json.')
    if separate:
        capacity_text += (" Final destination arrivals release storage without consuming through-flow credit." if result['protocol'].get('native_destination_arrivals')=='unmetered' else " This native version also meters final destination arrivals, unlike QSim's arrival-before-flow-check behavior.")
    boundary_text=("Both models retain an initial origin-end admission boundary without adding origin road distance. HTC records actual departure only on its admission acknowledgement; waiting vehicles can remain not departed at the horizon. The reference destination interval closes at vehicle-leaves-traffic. Primary journey time is arrival minus shared scheduled departure. Physical route/distance audits exclude only the initial origin boundary; later revisits of that road remain physical traversals." if separate else 'A real three-road preflight verified that QSim inserts at the end of the origin activity link and emits no final left-link event. HTC begins on the next source road; the reference destination interval closes at vehicle-leaves-traffic. Primary journey time is arrival minus scheduled departure, retaining entry/access and handoff effects. Distance sums closed physical road traversals. Every observed entry and exit is audited in order against the selected route; unfinished paths must remain valid prefixes.')
    text=f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>HTC MESO versus MATSim Berlin</title><style>body{{font:16px/1.6 system-ui;background:#edf2f4;color:#18313c;margin:0}}main{{max-width:1250px;margin:auto;padding:35px}}h1{{font-size:2.4rem;line-height:1.2}}h2{{margin-top:45px}}figure,.card{{background:white;padding:22px;border-radius:10px;margin:20px 0}}img{{width:100%}}a{{color:#216cb1}}figcaption{{font-size:14px;color:#48616e}}table{{border-collapse:collapse;background:white;width:100%;font-size:13px}}th,td{{padding:10px;text-align:left;border-bottom:1px solid #ddd;white-space:nowrap}}th{{background:#dfe8ed}}.scroll{{overflow:auto}}.notice{{border-left:5px solid #c85229;padding:18px;background:#fff5e9}}input{{padding:10px;font:inherit;width:300px}}</style><main>
<p>Current run · Berlin v6.4 · native MESO · MATSim 2025.0-PR3653</p><h1>HTC MESO versus MATSim Berlin</h1><p>{result['selected']:,} fixed source car trips · one-second clocks · 36-hour horizon · source 1% population · four visible logical processors per JVM</p>
<div class="notice"><b>Scope:</b> this is a derived fixed-route car-only comparison. It uses official source plans and a shared route-union graph, with one independent agent per trip. It does not reproduce the full calibrated multimodal Berlin scenario. MATSim is a simulator reference, not real-world ground truth. Native HTC capacity behavior differs from MATSim queue flow/storage behavior.</div>
<p><a href="#results">Results</a> · <a href="#charts">Charts</a> · <a href="#trips">Trip explorer</a> · <a href="#methods">Methods and gaps</a> · <a href="#files">Files</a></p>
<section id="results"><h2>Completion and paired results</h2><p><b>{result['paired_complete']:,}/{result['selected']:,} completed pairs.</b> Route and identity alignment: <b>{'passed' if result['route_alignment_passed'] else 'failed; inspect errors before interpreting paired scores'}</b>. Missing, failed and censored trips remain in the selected denominator.</p>{table(countrows,[('model','Simulator'),('selected','Selected'),('completed','Completed'),('unfinished','Unfinished'),('not_departed','Not departed'),('failed','Failed'),('alignment_errors','Alignment errors')])}<p>On completed pairs, journey-time MAE is <b>{fmt(m['journey_time_s']['mae'])} s</b>, RMSE <b>{fmt(m['journey_time_s']['rmse'])} s</b>, and mean HTC − MATSim bias <b>{fmt(m['journey_time_s']['bias'])} s</b>. Physical distance MAE is <b>{fmt(m['distance_m']['mae'])} m</b>. Results are descriptive; no equivalence threshold was fitted or declared.</p>{table(metricrows,[('metric','Metric / units in name'),('n','Paired n'),('matsim_mean','MATSim mean'),('htc_mean','HTC mean'),('bias','HTC − MATSim bias'),('mae','MAE'),('rmse','RMSE'),('p95_absolute','P95 absolute error')])}<h3>Measured resources</h3>{table(timings,[('model','Simulator'),('wall_seconds','Wall s'),('cpu_seconds','Sampled CPU s'),('peak_rss_gib','Peak RSS GiB')])}<p>Execution timings exclude source download, compilation, conversion and report generation. They include process startup, model loading and reporting. Host load is recorded in raw receipts; 0.25 s process sampling estimates CPU and peak RSS. These configurations have different output workloads and do not establish a general simulator scalability ranking.</p></section>
<section id="charts"><h2>{len(gallery)} current comparison figures</h2>{graph}</section>
<section id="trips"><h2>Every selected trip</h2><p>Search by derived trip ID or original person ID. Showing the first 100 matches in source departure order; download the CSV for every row.</p><input id="query" aria-label="Search trip or source person" placeholder="Trip or source person"><p id="matches"></p><div class="scroll"><table><thead><tr><th>Trip</th><th>Original person</th><th>MATSim status</th><th>HTC status</th><th>MATSim journey s</th><th>HTC journey s</th><th>Error s</th></tr></thead><tbody id="triprows"></tbody></table></div></section>
<section id="methods"><h2>Controls and remaining gaps</h2><div class="card"><p>The cohort comes from the first eligible source car legs sorted by departure, person ID and plan-element index. Each keeps its original departure and source road sequence; repeated intermediate roads are retained. Separate trip agents deliberately remove person/vehicle chain constraints in both models. Non-car modes, background agents and unused links are absent in both.</p><p>MATSim executes iteration zero only, with kinematicWaves/PassingQ, source car type, flowCapacityFactor=0.01, storageCapacityFactor=0.01 and stuck-vehicle removal disabled. HTC uses the frozen production engine with all road actors in MESO mode. There is no traffic-model fitting or outcome-based case exclusion.</p><p>{capacity_text}</p><p>{boundary_text}</p><p>The graph is the same reduced route-union cutout in both models. MATSim's automatic strong-component cleaner is disabled so it cannot prune or reroute this deliberate fixed-route graph; the adapter validates every selected path and the post-run audit checks every traversal. The scenario runner has one plan and one pre-routed car leg per derived agent.</p><ul>{limits}</ul></div><h3>Attribution</h3><p>Input scenario: Transport Systems Planning and Transport Telematics, Technische Universität Berlin, <a href="https://github.com/matsim-scenarios/matsim-berlin/tree/04d23cd1147228543282234befc98f2d0a683cb7">MATSim Open Berlin v6.4</a>. Scenario inputs and derived visualizations: <a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>. Please cite the <a href="https://doi.org/10.1016/j.procs.2019.04.120">Open Berlin scenario paper</a>. MATSim program code is GPL-2.0; dependency and executable receipts are retained. This is separate from the earlier SUMO BeST Berlin network and cohort.</p></section>
<section id="files"><h2>Reproducible files</h2><p>{linkshtml}</p><p>Exact simulator commands, process measurements, logs, effective MATSim configuration, source hashes and frozen executables are retained beside this report. PNG and SVG versions accompany every figure. The report works offline.</p></section></main><script>const rows={data};const query=document.getElementById('query'),body=document.getElementById('triprows');function draw(){{const q=query.value.toLowerCase(),found=rows.filter(r=>(r.id+' '+r.source_person).toLowerCase().includes(q));document.getElementById('matches').textContent=found.length+' matching trips';body.replaceChildren();for(const r of found.slice(0,100)){{const tr=document.createElement('tr');for(const key of ['id','source_person','matsim_status','htc_status','matsim_journey_time_s','htc_journey_time_s','delta_journey_time_s']){{const td=document.createElement('td');td.textContent=r[key]===null?'Unavailable':typeof r[key]==='number'?r[key].toFixed(3):r[key];tr.appendChild(td);}}body.appendChild(tr);}}}}query.addEventListener('input',draw);draw();</script></html>'''
    (out/'REPORT.html').write_text(text)
    from report_pdf import export_pdf
    export_pdf(out/'REPORT.html')
    (out/'figure-index.json').write_text(json.dumps(dict(figures=len(gallery),formats=['png','svg']),indent=2)+'\n')
