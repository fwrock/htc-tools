#!/usr/bin/env python3
"""Audit destination identity and zero discharge wait in saved reporting experiments."""
import argparse
import json
import math
from pathlib import Path
from prepare import WORKSPACE
import sys
sys.path.insert(0,str(WORKSPACE/'tools/sumo-conversor'))
from compare_outputs import input_files,event_records


def verify(root):
    root=Path(root).resolve();record=json.loads((root/'results.json').read_text())
    case=Path(record['case']);mapping=json.loads((case/'htc-input/vehicle-map.json').read_text())
    links=json.loads((case/'htc-input/id-map.json').read_text())['links']
    targets={str(v['htc_id']):links[v['htc_roads'][-1]] for v in mapping}
    results=[]
    for attempt in record['attempts']:
        directory=root/attempt['label'];files,fmt=input_files(directory/'reports','auto')
        ready={};left={};arrivals=set()
        for row in event_records(files,fmt,parquet_event_types={'enter_link','leave_link','meso_capacity_released'}):
            d=json.loads(row['data']) if isinstance(row['data'],str) else row['data'];kind=row['event_type']
            if kind=='meso_capacity_released':
                if d['destination_arrival']:
                    ident=str(d['vehicle_id'])
                    if ident in arrivals or d['link_id']!=targets[ident] or d['flow_debit']:
                        raise ValueError('Duplicate or invalid destination audit: '+attempt['label'])
                    arrivals.add(ident)
            else:
                ident=str(d['car_id'])
                if d['link_id']==targets[ident]:
                    if kind=='enter_link':ready[ident]=max(ready.get(ident,-1),d['tick']+math.ceil(d['travel_time']))
                    else:left[ident]=max(left.get(ident,-1),d['tick'])
        if arrivals!=targets.keys() or ready.keys()!=targets.keys() or left.keys()!=targets.keys():
            raise ValueError('Missing destination identities: '+attempt['label'])
        waits={ident:left[ident]-ready[ident] for ident in targets}
        if any(waits.values()):raise ValueError('Destination discharge wait changed: '+attempt['label'])
        log=(directory/'runtime.log').read_text()
        import re
        accounting=re.findall(r'\[DIRECT-ACCOUNTING\] callbacks=(\d+) children=(\d+) forwarded=(\d+) pending=(\d+)',log)
        if not accounting or any(int(values[3]) for values in accounting):raise ValueError('Outstanding direct work')
        results.append(dict(label=attempt['label'],passed=True,destinationIdentities=len(arrivals),
                            destinationFlowDebits=0,maxDestinationWaitSeconds=0,directAccounting=accounting))
        print('PASS',attempt['label'],flush=True)
    result=dict(passed=True,attempts=results)
    (root/'verification.json').write_text(json.dumps(result,indent=2)+'\n')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('experiment',type=Path)
    verify(parser.parse_args().experiment)
