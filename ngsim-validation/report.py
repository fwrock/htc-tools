"""Self-contained local HTML and exportable scientific figures for every retained case."""
import html
import json
from datetime import datetime
from pathlib import Path
import statistics as st
from collections import defaultdict
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from plotly.offline import get_plotlyjs

COLORS={'HTC':'#c64a22','SUMO':'#1267b0','Observed':'#162c36','Constant velocity':'#8c6ab0','Rigid spacing':'#77935e'}

def avg(values):return st.fmean(values)
def fmt(v):return 'Unavailable' if v is None else str(v) if isinstance(v,int) else f'{v:.3f}' if isinstance(v,float) else html.escape(str(v))

def render(root,result,episodes,series,export_figures=True):
    root=Path(root);figures=root/'figures';figures.mkdir(exist_ok=True)
    created_utc=json.loads((root/'provenance.json').read_text())['created_utc']
    run_date=datetime.fromisoformat(created_utc).strftime('%d %B %Y')
    plt.rcParams.update({'figure.dpi':120,'savefig.dpi':150,'font.size':9,'axes.spines.top':False,'axes.spines.right':False,'axes.grid':True,'grid.alpha':.18})
    gallery=[]
    def save(fig,name,title,caption,include=True):
        fig.suptitle(title,fontsize=13);fig.tight_layout(rect=[0,0,1,.96])
        for ext in ('png','svg'):
            target=figures/f'{name}.{ext}'
            if export_figures:fig.savefig(target,bbox_inches='tight')
        plt.close(fig)
        if include:gallery.append((name,title,caption))
    primary=[e for e in episodes if e['primary']];cases=result['cases']
    # Seed-averaged paired episode results, never average trajectories before scoring.
    for variant in ('deterministic','stochastic'):
        for key,label in [('position_rmse_m','Position RMSE (m)'),('speed_rmse_mps','Causal speed RMSE (m/s)'),('gap_rmse_m','Bumper gap RMSE (m)')]:
            fig,ax=plt.subplots(figsize=(11,4));x=np.arange(len(primary));width=.36
            for model,offset in [('HTC',-.18),('SUMO',.18)]:
                groups=[[c[key] for c in cases if c['episode']==e['id'] and c['model']==model and c['variant']==variant] for e in primary]
                values=[avg(g) for g in groups]
                ax.bar(x+offset,values,width,color=COLORS[model],label=model)
                if variant=='stochastic':ax.errorbar(x+offset,values,yerr=np.array([[v-min(g) for v,g in zip(values,groups)],[max(g)-v for v,g in zip(values,groups)]]),fmt='none',ecolor='#333',capsize=2,lw=.8)
            ax.set_xticks(x,[f'{i+1}: {e["kind"]}' for i,e in enumerate(primary)],rotation=40,ha='right');ax.set_ylabel(label);ax.legend()
            save(fig,f'{variant}-{key}',f'Primary cohort: {label} — {variant}','Each bar is one episode. Stochastic whiskers span all five seed scores; they are not confidence intervals.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    for ax,variant in zip(axes,('deterministic','stochastic')):
        for model in ('HTC','SUMO'):
            values=sorted(abs(v) for s in series if s['primary'] and s['model']==model and s['variant']==variant for v in s['error'][1:])
            ax.plot(values,np.arange(1,len(values)+1)/len(values),label=model,color=COLORS[model])
        ax.set(xlabel='Absolute position error (m)',ylabel='Fraction of scored samples',title=variant);ax.legend()
    save(fig,'position-error-cdf','Primary cohort: trajectory error distribution','Descriptive, sample-weighted distribution; longer episodes contribute more samples. Headline summaries give episodes equal weight.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    for ax,model in zip(axes,('HTC','SUMO')):
        rows=[next(s for s in series if s['episode']==e['id'] and s['model']==model and s['variant']=='deterministic') for e in primary]
        image=np.full((len(rows),max(len(s['error']) for s in rows)),np.nan)
        for i,s in enumerate(rows):image[i,:len(s['error'])]=s['error']
        limit=max(1,max(abs(float(np.nanmin(image))),abs(float(np.nanmax(image)))))
        im=ax.imshow(image,aspect='auto',cmap='RdBu_r',vmin=-limit,vmax=limit,extent=[0,image.shape[1]*.1,len(rows)+.5,.5]);fig.colorbar(im,ax=ax,label='Signed position error (m)')
        ax.set(xlabel='Forecast time (s)',ylabel='Primary episode index',title=model)
    save(fig,'error-horizon','Primary cohort: error over the prediction horizon','First follower in each episode, deterministic run. Blank cells are beyond the observed episode, not discarded predictions. Each panel uses its own labeled color scale.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    for ax,key,label in zip(axes,('position_rmse_m','headway_mae_s'),('Position RMSE (m)','Queue headway MAE (s)')):
        groups=[r for r in result['summary'] if r['primary'] and (r['kind']=='queue' if key=='headway_mae_s' else True)]
        labels=[f'{r["model"]}\n{r["kind"]}\n{r["variant"]}' for r in groups];values=[r[key] if r[key] is not None else np.nan for r in groups]
        ax.bar(range(len(values)),values,color=[COLORS[r['model']] for r in groups]);ax.set_xticks(range(len(values)),labels,rotation=60,ha='right');ax.set_ylabel(label)
    save(fig,'baseline-context','Primary cohort: model and simple baseline context','Constant velocity extrapolates initial follower speed; rigid spacing copies observed head displacement. Missing headways remain unavailable; see crossing coverage.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    queues=[e for e in primary if e['kind']=='queue']
    for ax,variant in zip(axes,('deterministic','stochastic')):
        for model in ('HTC','SUMO'):
            xs=[];ys=[]
            for c in cases:
                if c['primary'] and c['kind']=='queue' and c['model']==model and c['variant']==variant:
                    obs=c['observed_crossings_s'];pred=c['predicted_crossings_s']
                    for a,b,x,y in zip(obs,obs[1:],pred,pred[1:]):
                        if x is not None and y is not None:xs.append(b-a);ys.append(y-x)
            ax.scatter(xs,ys,label=model,alpha=.65,color=COLORS[model])
        bounds=ax.get_xlim();ax.plot(bounds,bounds,'k--',lw=1);ax.set(title=variant,xlabel='Observed headway (s)',ylabel='Predicted headway (s)');ax.legend()
    save(fig,'queue-headways','Primary cohort: station discharge headways','Only complete adjacent crossing pairs are plotted. All missing crossings remain in coverage tables and invalidate affected headline headway scores.')
    fig,ax=plt.subplots(figsize=(10,4));queuecases=[c for c in cases if c['kind']=='queue' and c['model'] in ('HTC','SUMO')]
    for model in ('HTC','SUMO'):
        group=[c for c in queuecases if c['model']==model];x=[i for i,c in enumerate(queuecases) if c['model']==model]
        ax.scatter(x,[100*c['crossing_coverage'] for c in group],label=model,color=COLORS[model],alpha=.65)
    ax.set(xlabel='Queue episode / mode / seed record',ylabel='Follower station crossings (%)',ylim=(-5,105));ax.legend()
    save(fig,'crossing-coverage','All cohorts: predicted queue crossing coverage','Every queue run is retained. This measures crossing within the observed horizon, not full-network trip completion.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    for ax,model in zip(axes,('HTC','SUMO')):
        rows=[s for s in series if s['primary'] and s['model']==model and s['variant']=='deterministic']
        x=[v for s in rows for v in s['observed_gap'][1:]];y=[v for s in rows for v in s['gap'][1:]]
        ax.scatter(x,y,s=2,alpha=.15,color=COLORS[model]);lo=min(x+y);hi=max(x+y);ax.plot([lo,hi],[lo,hi],'k--',lw=1)
        ax.set(xlabel='Observed bumper gap (m)',ylabel='Predicted bumper gap (m)',title=model)
    save(fig,'gap-scatter','Primary cohort: observed and simulated spacing','Sample-weighted diagnostic using the same measured leading-vehicle length in both simulators.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    observed=[s for s in series if s['primary'] and s['model']=='HTC' and s['variant']=='deterministic']
    x=[v for s in observed for v in s['observed_speed'][1:]];y=[v for s in observed for v in s['annotated_speed'][1:]]
    axes[0].scatter(x,y,s=2,alpha=.2,color='#162c36');limit=max(x+y);axes[0].plot([0,limit],[0,limit],'k--');axes[0].set(xlabel='Causal position-derived speed (m/s)',ylabel='NGSIM annotated speed (m/s)')
    axes[1].hist(np.array(y)-np.array(x),bins=45,color='#526b78');axes[1].set(xlabel='Annotated − causal derived speed (m/s)',ylabel='Samples')
    save(fig,'observation-speed-diagnostic','Observed data: two speed measurements differ','NGSIM annotations and a causal position derivative are different measurement operators. Primary speed scores apply the same causal operator to simulated and observed positions; neither is treated as noise-free truth.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    for ax,variant in zip(axes,('deterministic','stochastic')):
        for model in ('HTC','SUMO'):
            vals=[t['wall_seconds'] for t in result['timings'] if t['model']==model and t['variant']==variant]
            ax.scatter([model]*len(vals),vals,color=COLORS[model]);ax.bar([model],[avg(vals)],alpha=.2,color=COLORS[model])
        ax.set(title=variant,ylabel='Batch wall time (seconds)')
    save(fig,'execution-time','Fresh execution timings: all 28 episodes per batch','Single CPU for each simulator process. Includes JVM startup/JSON for HTC and SUMO startup/TraCI control for SUMO. Adapter costs differ; these are not a city-scale simulator speed ranking.')
    fig,ax=plt.subplots(figsize=(10,4))
    for variant,offset in [('deterministic',-.15),('stochastic',.15)]:
        for i,model in enumerate(('HTC','SUMO')):
            times=[t for t in result['timings'] if t['model']==model and t['variant']==variant]
            if model=='HTC':core=avg(t['replay_seconds'] for t in times);other=avg(t['wall_seconds']-t['replay_seconds'] for t in times)
            else:core=avg(t['simulation_step_rpc_seconds'] for t in times);other=avg(t['wall_seconds']-t['simulation_step_rpc_seconds'] for t in times)
            x=i*2+offset;ax.bar(x,core,.28,color=COLORS[model]);ax.bar(x,other,.28,bottom=core,color='#b8c3c9');ax.text(x,core+other,variant,ha='center',va='bottom',fontsize=8)
    ax.set_xticks([0,2],['HTC: replay function + other','SUMO: step RPC + other']);ax.set_ylabel('Seconds per batch')
    save(fig,'timing-breakdown','Execution timing components','HTC core wraps the production replay function; SUMO core wraps simulationStep RPC, including communication. Gray includes startup, control, output and setup. These component definitions are not equivalent CPU timers.')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    for ax,model in zip(axes,('HTC','SUMO')):
        for variant in ('deterministic','stochastic'):
            points=[c for c in cases if c['primary'] and c['model']==model and c['variant']==variant]
            durations={e['id']:(len(e['leader'])-1)*.1 for e in episodes}
            ax.scatter([durations[c['episode']] for c in points],[c['position_rmse_m'] for c in points],label=variant,alpha=.65)
        ax.set(title=model,xlabel='Observed forecast horizon (s)',ylabel='Position RMSE (m)');ax.legend()
    save(fig,'error-duration','Primary cohort: error versus forecast duration','All seed scores shown. This is descriptive; episode duration, congestion and vehicle identity are not independent experimental controls.')
    casecards=[]
    for number,e in enumerate(episodes,1):
        fig,axes=plt.subplots(2,2,figsize=(12,7));rows=[s for s in series if s['episode']==e['id'] and s['variant']=='deterministic' and s['model'] in ('HTC','SUMO')]
        t=np.arange(len(e['leader']))*.1
        axes[0,0].plot(t,e['observations'][0],'--',color='#8b969b',label='Observed head (input)')
        for i,f in enumerate(e['followers'],1):
            observed_row=next(s for s in rows if s['model']=='HTC' and s['vehicle']==f['id'])
            for ax,key,label in [(axes[0,0],'observed','Position (m)'),(axes[0,1],'observed_speed','Causal speed (m/s)'),(axes[1,0],'observed_gap','Bumper gap (m)')]:
                ax.plot(t,observed_row[key],color=COLORS['Observed'],alpha=.75,label=f'Observed follower {i}')
                ax.set_ylabel(label)
            for model in ('HTC','SUMO'):
                s=next(s for s in rows if s['model']==model and s['vehicle']==f['id'])
                for ax,key in [(axes[0,0],'position'),(axes[0,1],'speed'),(axes[1,0],'gap'),(axes[1,1],'error')]:
                    ax.plot(t,s[key],color=COLORS[model],alpha=.85,linestyle='-' if i==1 else '--',label=f'{model} follower {i}')
        axes[1,1].set_ylabel('Position error (m)')
        for ax in axes.flat:ax.set_xlabel('Forecast time (s)')
        axes[0,0].legend(fontsize=7,ncol=2)
        name=f'case-{number:02d}'
        save(fig,name,f'{e["cohort"]} / {e["source_episode_id"]} — {e["kind"]}','',False)
        casecards.append(f'<details><summary>{number}. {html.escape(e["id"])} · {len(e["followers"])} follower(s)</summary><img loading="lazy" src="figures/{name}.png" alt="Complete case trajectories"><a href="figures/{name}.svg">SVG</a></details>')
    (root/'plotly.min.js').write_text(get_plotlyjs())
    # Browser receives compact per-vehicle traces; observations appear once per selected trace.
    (root/'explorer-data.js').write_text('window.traces='+json.dumps([s for s in series if s['model'] in ('HTC','SUMO')],separators=(',',':'),allow_nan=False)+';\n')
    def table(rows,columns):
        return '<div class="scroll"><table><thead><tr>'+''.join(f'<th>{html.escape(label)}</th>' for key,label in columns)+'</tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{('—' if r.get('kind')=='following' and key in ('headway_mae_s','crossing_coverage') else fmt(r.get(key)))}</td>' for key,label in columns)+'</tr>' for r in rows)+'</tbody></table></div>'
    columns=[('cohort','Cohort'),('kind','Episode type'),('model','Model'),('variant','Mode'),('episodes','Episodes'),('position_rmse_m','Position RMSE m'),('speed_rmse_mps','Speed RMSE m/s'),('gap_rmse_m','Gap RMSE m'),('headway_mae_s','Headway MAE s'),('crossing_coverage','Crossing coverage')]
    primarysummary=[r for r in result['summary'] if r['primary']]
    summaries_html=table(primarysummary,columns)
    primary_results={(r['model'],r['variant'],r['kind']):r for r in primarysummary}
    verdict=[]
    for variant in ('deterministic','stochastic'):
        for kind,key,units in [('following','position_rmse_m','m position RMSE'),('queue','headway_mae_s','s headway MAE')]:
            h=primary_results[('HTC',variant,kind)][key];s=primary_results[('SUMO',variant,kind)][key]
            comparison='Cannot rank: incomplete crossing coverage.' if h is None or s is None else f'{"HTC" if h<s else "SUMO" if s<h else "Neither"} has lower error in this sample.'
            verdict.append(f'<li><b>{variant}, {kind}:</b> HTC {fmt(h)} versus SUMO {fmt(s)} {units}. {comparison}</li>')
    collision_runs=sum(bool(t.get('collisions')) for t in result['timings'] if t['model']=='SUMO')
    negative=sum(r['minimum_gap_m']<0 for r in result['followers'] if r['model'] in ('HTC','SUMO'))
    links=['protocol.json','provenance.json','analysis-provenance.json','data-receipts.json','results.json','episodes.json','summary.csv','case-metrics.csv','follower-metrics.csv','series.json']+[p.name for p in root.glob('*.zip')]
    links=[name for name in links if (root/name).is_file()]
    downloads=' · '.join(f'<a href="{name}">{name}</a>' for name in links)
    galleryhtml=''.join(f'<figure><h3>{html.escape(title)}</h3><a href="figures/{name}.svg"><img loading="lazy" src="figures/{name}.png" alt="{html.escape(title)}"></a><figcaption>{html.escape(caption)} <a href="figures/{name}.png">PNG</a> · <a href="figures/{name}.svg">SVG</a></figcaption></figure>' for name,title,caption in gallery)
    coverage=[dict(aspect='Following positions, causal speeds and gaps',status='Measured',detail='Autonomous followers, observed head boundary, all 28 episodes.'),dict(aspect='Queue release and station headways',status='Measured with coverage',detail='Seven retained queue episodes. Missing crossings stay failures, not exclusions.'),dict(aspect='Driver randomness',status='Sensitivity measured',detail='Sigma 0 versus 0.5; five fixed stochastic seeds. Native and SUMO random number algorithms differ.'),dict(aspect='Lane changing / LC2013 / MOBIL',status='Not tested',detail='This conditional experiment uses one lane; it does not establish lane-change equivalence.'),dict(aspect='Signals and intersection priority',status='Not tested',detail='No usable synchronized phase schedule. Primary v2 avoids recorded intersections; v1 context is less complete.'),dict(aspect='Routes, demand, whole-network completion',status='Not tested',detail='Virtual straight links, observed leader inputs and fixed cohorts do not reconstruct a complete corridor.'),dict(aspect='Full actor runtime / simulator scalability',status='Not tested',detail='Component CLI and TraCI timings have different adapters; no city-scale performance verdict.')]
    text=f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Fresh HTC · SUMO · NGSIM comparison</title><style>
body{{font:16px/1.6 system-ui,sans-serif;color:#162c36;background:#eef2f4;margin:0}}main{{max-width:1250px;margin:auto;padding:35px}}h1{{font-size:2.3rem;line-height:1.2}}h2{{margin-top:2.5rem}}a{{color:#1267b0}}.card,figure,details{{background:white;border-radius:10px;padding:22px;margin:18px 0}}.notice{{border-left:5px solid #c64a22;background:#fff6ed;padding:18px}}.scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;font-size:13px;background:white}}th,td{{text-align:left;padding:10px;border-bottom:1px solid #ddd;white-space:nowrap}}th{{background:#dfe8ed}}img{{width:100%;height:auto}}figcaption{{font-size:14px;color:#48606e}}summary{{cursor:pointer;font-weight:600}}select{{font:inherit;padding:8px;max-width:100%;margin:6px}}#explorer{{height:820px}}.tag{{font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#48606e}}code{{font-size:13px}}</style><main>
<p class="tag">Fresh executions · retained observations · {run_date}</p><h1>HTC, SUMO and observed NGSIM trajectories</h1>
<p>28 episodes · 35 simulated followers · 21 following episodes · 7 queue episodes · 0.1 s physics · 1 deterministic and 5 stochastic seeds per simulator.</p>
<div class="notice"><b>What this comparison establishes:</b> longitudinal prediction and queue-release behavior conditional on a measured head leader. This is a descriptive development benchmark on previously inspected observations. It does not validate a complete autonomous corridor, lane changes or signals. NGSIM is the observed reference, with measurement uncertainty.</div>
<nav><a href="#results">Results</a> · <a href="#explore">Interactive trajectories</a> · <a href="#charts">Charts</a> · <a href="#cases">All cases</a> · <a href="#methods">Methods and limitations</a> · <a href="#files">Files</a></nav>
<section id="results"><h2>Current primary results</h2><p>Primary v2 has 8 following and 4 queue episodes; original recruitment targets of 10 and 5 were not met. Supporting v1 cohorts are reported separately. Lower error is better.</p><ul>{''.join(verdict)}</ul>{summaries_html}
<p>Interpret model differences using the paired intervals below and the 0.1 s observation interval. Within-sample differences do not establish general simulator superiority.</p>
<h3>Paired uncertainty</h3><p>HTC error minus SUMO error; negative favors HTC. Exploratory 95% episode bootstrap, 10,000 resamples. Episodes share a site and may share vehicles, so these intervals do not establish broad population superiority. Missing queue crossings make headway intervals unavailable.</p>{table(result['intervals'],[('variant','Mode'),('kind','Type'),('metric','Metric'),('episodes','Episodes'),('missing_episodes','Missing episodes'),('mean_difference','Mean difference'),('lower95','Lower 95%'),('upper95','Upper 95%')])}
<p>Execution integrity: {len(result['repeats'])}/4 exact fixed-seed repeat checks passed. {collision_runs} SUMO batches reported collision events; {negative} follower-run records had a negative minimum bumper gap. See raw execution receipts for collision, teleport and actual-parameter evidence. SUMO registers a collision when a gap falls below the configured minGap, even if bumpers remain separated. Recorded minimum bumper gaps: HTC {min(r["minimum_gap_m"] for r in result["followers"] if r["model"]=="HTC"):.3f} m; SUMO {min(r["minimum_gap_m"] for r in result["followers"] if r["model"]=="SUMO"):.3f} m. The imposed observed head can introduce small spacing inconsistencies. These retained flags do not alone establish real-world safety.</p></section>
<section id="explore"><h2>Explore any follower</h2><p>Select an episode, follower and mode. Stochastic lines show the mean trajectory and the full five-seed range; the range is not a confidence interval. Scores above average separately scored runs, rather than scoring the mean trajectory.</p><select id="episode"></select><select id="vehicle"></select><select id="variant"><option value="deterministic">Deterministic σ=0</option><option value="stochastic">Stochastic σ=0.5 · seeds 42–46</option></select><div id="explorer" class="card"></div></section>
<section id="charts"><h2>Comparison charts</h2>{galleryhtml}</section>
<section id="cases"><h2>All 28 episode charts</h2><p>Every retained case is included, in cohort order. Static case panels use deterministic predictions; use the explorer for stochastic runs.</p>{''.join(casecards)}</section>
<section id="methods"><h2>Scope, controls and limitations</h2>{table(coverage,[('aspect','Aspect'),('status','Coverage'),('detail','Interpretation')])}
<div class="card"><h3>Common inputs and remaining physical differences</h3><p>Both use measured lengths and initial states, a 56.327 km/h (35 mph) cap, acceleration 2.6 m/s², normal deceleration 4.5 m/s², minimum gap 2 m, reaction time 1 s and semi-implicit 0.1 s steps. Driver speedFactor is fixed to 1. SUMO uses its Krauss implementation and emergencyDecel 9 m/s²; HTC uses its production native following and spacing guard. The same parameter values do not make the dynamics or random streams identical.</p>
<p>Only the head leader is externally controlled. For interval ending at t, both use its observed position and causal speed at t−0.1 s. SUMO has one unscored insertion step, then followers are placed once at the common initial state; followers are never repositioned during prediction. Future follower observations never enter dynamics. Positions use a shared normalized metre coordinate derived from NGSIM front-center local_y.</p>
<p>Position scores exclude initialization. Causal speed is the nonnegative least-squares position slope over the past 1 s, applied identically to predicted and observed positions using a shared initialization prefix. Gaps subtract measured leading-vehicle length. Queue crossings use a fixed retained station and linear interpolation; missing crossings are coverage failures. Episode metrics average followers equally; cohort metrics average episodes equally, after averaging seed scores within episode. No fitting, best-seed selection or error-based case exclusion was performed.</p>
<p>All observations were retained from earlier studies and have previously been inspected. Checksums, original selection seals, raw sources and original eligibility checks were verified before replay. The v1 development and v1 reserved groups have weaker road-context controls and are supporting diagnostics. Primary v2 requires matching nonzero sections and no recorded intersections, but still does not reconstruct all neighboring traffic. Original unmet recruitment targets are preserved.</p></div>
<h3>Supporting cohorts</h3>{table([r for r in result['summary'] if not r['primary']],columns)}
<h3>Timing interpretation</h3><p>Fresh timings cover all 28 episodes per batch on the same allowed CPU. HTC invokes production physics directly from a JVM CLI; SUMO uses TraCI to supply the observed head. Startup, JSON, insertion and control costs differ. These measurements describe this harness and cannot decide which complete network simulator is fastest. Network conversion and report generation are outside batch timings. Exact commands and timing components are in each execution folder.</p>
<h3>Sources and attribution</h3><p>Observed source: USDOT/FHWA Next Generation Simulation, Lankershim Boulevard; retained snapshots identify the license as CC BY-SA 3.0. Source receipts preserve attribution, selections and hashes. This report redistributes the retained observations with that attribution and license; derived observation figures are shared under <a href="https://creativecommons.org/licenses/by-sa/3.0/">CC BY-SA 3.0</a>.</p><p><a href="https://ops.fhwa.dot.gov/trafficanalysistools/ngsim.htm">FHWA NGSIM</a> · <a href="https://ops.fhwa.dot.gov/publications/fhwahop08054/sect7.htm">Lankershim geometry and speed limit</a> · <a href="https://ops.fhwa.dot.gov/publications/fhwahop20057/ch3.htm">FHWA trajectory-data quality assessment</a> · <a href="https://sumo.dlr.de/docs/TraCI/Change_Vehicle_State.html">SUMO vehicle control</a> · <a href="https://sumo.dlr.de/docs/Simulation/Output/StatisticOutput.html">SUMO timing definitions</a> · <a href="https://sumo.dlr.de/docs/Simulation/Safety.html">SUMO collision-warning definition</a></p></section>
<section id="files"><h2>Reproducible files</h2><p>{downloads}</p><p>Every figure is available as PNG and SVG. All interactive scripts and data are local, so this report opens offline. The frozen engine JAR, exact commands, source hashes, inputs, predictions and execution receipts are alongside this report.</p></section>
</main><script src="plotly.min.js"></script><script src="explorer-data.js"></script><script>
const es=document.getElementById('episode'),vs=document.getElementById('vehicle'),ms=document.getElementById('variant');
const ids=[...new Set(traces.map(s=>s.episode))];for(const id of ids)es.add(new Option(id,id));
function vehicles(){{vs.innerHTML='';for(const id of [...new Set(traces.filter(s=>s.episode===es.value).map(s=>s.vehicle))]){{const s=traces.find(s=>s.episode===es.value&&s.vehicle===id);vs.add(new Option('Source vehicle '+s.source_vehicle,String(id)));}}draw();}}
function draw(){{const rows=traces.filter(s=>s.episode===es.value&&String(s.vehicle)===vs.value&&s.variant===ms.value);if(!rows.length)return;const lines=[];const keys=['position','speed','gap','error'],obs=['observed','observed_speed','observed_gap',null],colors={{HTC:'#c64a22',SUMO:'#1267b0'}};
keys.forEach((key,i)=>{{const axis=i?'x'+(i+1):'x',yaxis=i?'y'+(i+1):'y';if(obs[i])lines.push({{x:rows[0].times,y:rows[0][obs[i]],name:'Observed',legendgroup:'Observed',showlegend:i===0,mode:'lines',line:{{color:'#162c36'}},xaxis:axis,yaxis}});
for(const model of ['HTC','SUMO']){{const group=rows.filter(s=>s.model===model),n=group[0].times.length,mean=Array.from({{length:n}},(_,t)=>group.reduce((a,s)=>a+s[key][t],0)/group.length),low=mean.map((_,t)=>Math.min(...group.map(s=>s[key][t]))),high=mean.map((_,t)=>Math.max(...group.map(s=>s[key][t])));if(group.length>1){{lines.push({{x:group[0].times,y:low,mode:'lines',line:{{width:0}},showlegend:false,hoverinfo:'skip',xaxis:axis,yaxis}});lines.push({{x:group[0].times,y:high,mode:'lines',line:{{width:0}},fill:'tonexty',fillcolor:model==='HTC'?'rgba(198,74,34,.16)':'rgba(18,103,176,.16)',showlegend:false,hoverinfo:'skip',xaxis:axis,yaxis}});}}lines.push({{x:group[0].times,y:mean,name:model,legendgroup:model,showlegend:i===0,mode:'lines',line:{{color:colors[model]}},xaxis:axis,yaxis}});}}}});
Plotly.react('explorer',lines,{{grid:{{rows:4,columns:1,pattern:'independent'}},height:800,margin:{{l:75,r:25,t:25,b:50}},legend:{{orientation:'h'}},yaxis:{{title:{{text:'Position (m)'}}}},yaxis2:{{title:{{text:'Speed (m/s)'}}}},yaxis3:{{title:{{text:'Gap (m)'}}}},yaxis4:{{title:{{text:'Error (m)'}}}},xaxis4:{{title:{{text:'Forecast time (s)'}}}},hovermode:'x unified'}},{{responsive:true,displaylogo:false}});}}
es.onchange=vehicles;vs.onchange=draw;ms.onchange=draw;vehicles();</script></html>'''
    (root/'report.html').write_text(text)
    (root/'figure-index.json').write_text(json.dumps(dict(comparison_figures=len(gallery),case_figures=len(episodes),formats=['png','svg']),indent=2)+'\n')
