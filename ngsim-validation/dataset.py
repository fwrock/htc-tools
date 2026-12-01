"""Verify retained NGSIM selections and prepare a common, outcome-independent replay input."""
import copy
import hashlib
import importlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile

WORKSPACE=Path(__file__).resolve().parents[2]
SCRIPTS=WORKSPACE/'htc-scenarios/scripts/scenario'


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def read_archive(path,stage):
    with ZipFile(path) as archive:
        selection_bytes=archive.read(f'{stage}/selection.json')
        seal=json.loads(archive.read(f'{stage}/selection-seal.json'))
        if hashlib.sha256(selection_bytes).hexdigest()!=seal['selectionSha256']:
            raise ValueError('Selection seal mismatch')
        selection=json.loads(selection_bytes)
        sources={}
        for source in [selection['metadataSource'],*selection['sources']]:
            name=source['file']
            if Path(name).name!=name:raise ValueError('Unsafe source filename')
            body=archive.read(f'{stage}/{name}')
            if hashlib.sha256(body).hexdigest()!=source['sha256']:
                raise ValueError(f'Source hash mismatch: {name}')
            sources[name]=json.loads(body)
        protocol=json.loads(archive.read(f'{stage}/protocol.json'))
        frozen=SCRIPTS/f'micro_field_protocol_v{protocol["version"]}.json'
        if sha(frozen)!=selection['protocolSha256'] or json.loads(frozen.read_text())!=protocol:
            raise ValueError('Retained protocol hash mismatch')
    return selection,protocol,sources


def prepare(protocol):
    sys.path.insert(0,str(SCRIPTS))
    legacy=importlib.import_module('validate_micro_field')
    v2=importlib.import_module('validate_micro_field_v2')
    episodes=[];receipts=[];native_identities={}
    for cohort in protocol['cohorts']:
        archive=WORKSPACE/cohort['archive']
        if sha(archive)!=cohort['sha256']:raise ValueError('Retained archive has changed')
        selection,old_protocol,sources=read_archive(archive,cohort['stage'])
        if len(selection['selected'])!=cohort['expected_episodes']:raise ValueError('Unexpected cohort size')
        receipts.append(dict(cohort=cohort['id'],archive=str(archive),sha256=sha(archive),
            selected=len(selection['selected']),rejected=len(selection['rejected']),
            original_targets=selection['targets'],original_targets_met=selection['targetsMet'],
            license=selection['licenseId'],attribution=selection['attribution']))
        for original in selection['selected']:
            rows=sources[original['source']['file']]
            if cohort['id']=='v2-primary' and original['kind']=='queue':
                recomputed=v2.queue_release(rows,original['ids'],original['initialCandidateMilliseconds'],old_protocol)
            else:
                recomputed=legacy.quality(rows,original['ids'],original['startMilliseconds'],original['kind'],old_protocol)
            for key,value in recomputed.items():
                if key in original and original[key]!=value:raise ValueError(f'Retained eligibility changed: {original["id"]}/{key}')
            origin={int(r['global_time'])-100*int(r['frame_id']) for r in rows}
            if len(origin)!=1:raise ValueError('Mixed recording identity')
            origin=next(iter(origin))
            e=copy.deepcopy(original)
            e.update(source_episode_id=e['id'],id=cohort['id']+'__'+e['id'],cohort=cohort['id'],
                primary=cohort['primary'],source_ids=list(e['ids']),recording_origin_ms=origin,
                speedLimitKmh=protocol['physics']['speedLimitKmh'])
            record={(int(r['vehicle_id']),int(r['global_time'])):r for r in rows}
            offset=e['observations'][0][0]-float(record[(e['ids'][0],e['startMilliseconds']+1000)]['local_y'])*.3048
            e['prefix_positions']=[[float(record[(identity,e['startMilliseconds']+100*i)]['local_y'])*.3048+offset
                                   for i in range(11)] for identity in e['ids']]
            e['annotated_speeds']=[[float(record[(identity,e['startMilliseconds']+1000+100*i)]['v_vel'])*.3048
                                   for i in range(len(e['leader']))] for identity in e['ids']]
            e['sections']=sorted({r['section_id'] for r in rows})
            e['intersections']=sorted({r['int_id'] for r in rows})
            mapped=[]
            for identity in e['ids']:
                key=f'{origin}:{identity}'
                native=int.from_bytes(hashlib.sha256(key.encode()).digest()[:8],'big')&((1<<52)-1)
                if native in native_identities and native_identities[native]!=key:raise ValueError('Identity collision')
                native_identities[native]=key;mapped.append(native)
            e['ids']=mapped
            for index,follower in enumerate(e['followers'],1):follower['id']=mapped[index]
            if any(f['velocity']>e['speedLimitKmh']/3.6 for f in e['followers']):
                raise ValueError('Initial speed exceeds the predeclared cap')
            episodes.append(e)
    if len({e['id'] for e in episodes})!=len(episodes):raise ValueError('Duplicate episode')
    return episodes,receipts


def replay_input(episodes,sigma,seed,physics):
    return {'episodes':[dict(id=e['id'],followers=e['followers'],leader=e['leader'],
        speedLimitKmh=e['speedLimitKmh'],sigma=sigma,randomSeed=seed,
        **{key:physics[key] for key in ('maxAcceleration','maxDeceleration','minGap','reactionTime')}) for e in episodes]}
