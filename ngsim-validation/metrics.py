"""Paired trajectory measurements with strict coverage and episode-level uncertainty."""
from collections import defaultdict
import math
import random
import statistics as st

DT=.1


def mean(values):
    values=list(values)
    return st.fmean(values) if values else None


def rmse(a,b):
    if len(a)!=len(b) or not a:raise ValueError('Incomplete paired observations')
    return math.sqrt(mean((x-y)**2 for x,y in zip(a,b)))


def slope(values):
    x=[i*DT for i in range(len(values))];xm=mean(x);ym=mean(values)
    return sum((a-xm)*(b-ym) for a,b in zip(x,values))/sum((a-xm)**2 for a in x)


def measured_speed(prefix,positions):
    if len(prefix)!=11 or abs(prefix[-1]-positions[0])>1e-8:raise ValueError('Invalid shared initialization prefix')
    joined=[*prefix[:-1],*positions]
    return [max(0,slope(joined[t:t+11])) for t in range(len(positions))]


def crossing(positions,station):
    for tick,(a,b) in enumerate(zip(positions,positions[1:])):
        if a<station<=b:return (tick+(station-a)/(b-a))*DT
    return None


def validate_samples(episodes,samples):
    expected={(e['id'],f['id'],t) for e in episodes for f in e['followers'] for t in range(len(e['leader']))}
    found={}
    for row in samples:
        key=(row['episode'],row['vehicle'],row['tick'])
        if key in found or key not in expected:raise ValueError('Duplicate or unexpected prediction sample')
        if not all(math.isfinite(row[k]) for k in ('position','velocity','acceleration')):raise ValueError('Nonfinite prediction')
        found[key]=row
    if set(found)!=expected:raise ValueError('Missing prediction samples; never discard an incomplete case')
    return found


def baselines(episodes,kind):
    out=[]
    for e in episodes:
        for f in e['followers']:
            for t,head in enumerate(e['observations'][0]):
                position=(f['position']+f['velocity']*t*DT if kind=='Constant velocity' else
                          f['position']+head-e['observations'][0][0])
                out.append(dict(episode=e['id'],vehicle=f['id'],tick=t,position=position,
                    velocity=f['velocity'] if t==0 or kind=='Constant velocity' else e['observedSpeeds'][0][t],acceleration=0.0))
    return out


def evaluate(episodes,samples,model,variant,seed):
    lookup=validate_samples(episodes,samples)
    followers=[];cases=[];series=[]
    for e in episodes:
        positions=[e['observations'][0]];times=[crossing(positions[0],e['station'])]
        local=[]
        for index,f in enumerate(e['followers'],1):
            data=[lookup[(e['id'],f['id'],t)] for t in range(len(e['leader']))]
            pred=[s['position'] for s in data];obs=e['observations'][index]
            if abs(pred[0]-obs[0])>1e-8 or abs(data[0]['velocity']-f['velocity'])>1e-8:
                raise ValueError('Prediction initialization differs from common field input')
            pv=measured_speed(e['prefix_positions'][index],pred);ov=e['observedSpeeds'][index]
            length=e['leader'][0]['length'] if index==1 else e['followers'][index-2]['length']
            gaps=[a-length-b for a,b in zip(positions[-1],pred)]
            obs_gaps=[a-length-b for a,b in zip(e['observations'][index-1],obs)]
            errors=[a-b for a,b in zip(pred[1:],obs[1:])]
            actual_cross=crossing(pred,e['station']);observed_cross=crossing(obs,e['station'])
            row=dict(model=model,variant=variant,seed=seed,episode=e['id'],kind=e['kind'],cohort=e['cohort'],primary=e['primary'],
                vehicle=f['id'],source_vehicle=e['source_ids'][index],samples=len(errors),
                position_rmse_m=rmse(pred[1:],obs[1:]),position_mae_m=mean(abs(x) for x in errors),
                position_bias_m=mean(errors),maximum_position_error_m=max(abs(x) for x in errors),
                speed_rmse_mps=rmse(pv[1:],ov[1:]),gap_rmse_m=rmse(gaps[1:],obs_gaps[1:]),minimum_gap_m=min(gaps),
                displacement_error_m=pred[-1]-obs[-1],stopped_time_s=sum(v<.1 for v in pv[1:])*DT,
                observed_stopped_time_s=sum(v<.1 for v in ov[1:])*DT,
                instant_speed_annotation_rmse_mps=rmse([s['velocity'] for s in data[1:]],e['annotated_speeds'][index][1:]),
                predicted_crossing_s=actual_cross,observed_crossing_s=observed_cross)
            followers.append(row);local.append(row);positions.append(pred);times.append(actual_cross)
            series.append(dict(**{k:row[k] for k in ('model','variant','seed','episode','kind','cohort','primary','vehicle','source_vehicle')},
                times=[t*DT for t in range(len(pred))],observed=obs,position=pred,
                observed_speed=ov,speed=pv,instant_speed=[s['velocity'] for s in data],
                acceleration=[s['acceleration'] for s in data],gap=gaps,observed_gap=obs_gaps,
                annotated_speed=e['annotated_speeds'][index],error=[a-b for a,b in zip(pred,obs)]))
        observed_times=[crossing(p,e['station']) for p in e['observations']]
        coverage=sum(t is not None for t in times[1:])/len(e['followers'])
        headway=None
        if e['kind']=='queue' and coverage==1:
            headway=mean(abs((b-a)-(y-x)) for a,b,x,y in zip(times,times[1:],observed_times,observed_times[1:]))
        cases.append(dict(model=model,variant=variant,seed=seed,episode=e['id'],kind=e['kind'],cohort=e['cohort'],primary=e['primary'],
            followers=len(local),position_rmse_m=mean(r['position_rmse_m'] for r in local),
            speed_rmse_mps=mean(r['speed_rmse_mps'] for r in local),gap_rmse_m=mean(r['gap_rmse_m'] for r in local),
            position_bias_m=mean(r['position_bias_m'] for r in local),minimum_gap_m=min(r['minimum_gap_m'] for r in local),
            crossing_coverage=coverage if e['kind']=='queue' else None,headway_mae_s=headway,
            predicted_crossings_s=times,observed_crossings_s=observed_times))
    return followers,cases,series


def summaries(cases):
    groups=defaultdict(list)
    for r in cases:groups[(r['cohort'],r['kind'],r['model'],r['variant'])].append(r)
    rows=[]
    for (cohort,kind,model,variant),items in sorted(groups.items()):
        per_episode=defaultdict(list)
        for r in items:per_episode[r['episode']].append(r)
        row=dict(cohort=cohort,kind=kind,model=model,variant=variant,episodes=len(per_episode),runs=len(items),
            primary=items[0]['primary'],minimum_gap_m=min(r['minimum_gap_m'] for r in items))
        for key in ('position_rmse_m','speed_rmse_mps','gap_rmse_m','position_bias_m','headway_mae_s'):
            # Missing queue crossings invalidate the headline headway score, not the episode.
            row[key]=None if any(r[key] is None for r in items) else mean(mean(r[key] for r in group) for group in per_episode.values())
        row['crossing_coverage']=None if kind!='queue' else mean(r['crossing_coverage'] for r in items)
        rows.append(row)
    return rows


def paired_intervals(cases,draws=10000,seed=20261116):
    out=[]
    for variant in ('deterministic','stochastic'):
        for kind in ('following','queue'):
            key='headway_mae_s' if kind=='queue' else 'position_rmse_m'
            grouped=defaultdict(lambda:defaultdict(list))
            for r in cases:
                if r['primary'] and r['variant']==variant and r['kind']==kind and r['model'] in ('HTC','SUMO'):
                    grouped[r['episode']][r['model']].append(r[key])
            values=[];missing=0
            for group in grouped.values():
                if set(group)!=set(('HTC','SUMO')) or any(x is None for v in group.values() for x in v):missing+=1;continue
                values.append(mean(group['HTC'])-mean(group['SUMO']))
            row=dict(variant=variant,kind=kind,metric=key,episodes=len(grouped),missing_episodes=missing)
            if values and not missing:
                rng=random.Random(seed)
                boot=sorted(mean(rng.choices(values,k=len(values))) for _ in range(draws))
                row.update(mean_difference=mean(values),lower95=boot[int(.025*(draws-1))],upper95=boot[int(.975*(draws-1))])
            out.append(row)
    return out
