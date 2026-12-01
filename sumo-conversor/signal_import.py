"""Translate source controllers to native, movement-specific ordered signal programs."""
from collections import defaultdict
import math
from detector_placement import DetectorPlacement


def native_signals(programs, connections, edges, nodes, roads, ids, issues, actor, identify, seconds_per_tick=1.0, statistics=None, detector_map=None,
                   source_lanes=None,source_connections=None,internal_placements=None,all_links=None):
    by_controller = defaultdict(list)
    lane_indices = {name: {lane['index']: i for i, lane in enumerate(edge['lanes'])}
                    for name, edge in edges.items()}
    for connection in connections:
        if (connection.get('tl') and connection['from'] in edges and connection['to'] in edges
                and connection['fromLane'] in lane_indices[connection['from']]
                and connection['toLane'] in lane_indices[connection['to']]):
            by_controller[connection['tl']].append(connection)
    placement = DetectorPlacement(connections,edges,lane_indices,source_lanes,source_connections)
    result = []
    for name, relevant in sorted(by_controller.items()):
        choices = programs.get(name, [])
        if len(choices) != 1 or choices[0].get('type') not in ('static', 'actuated'):
            raise ValueError(f'Controller {name}: requires one static or gap-actuated program')
        source = choices[0]
        phases = source.findall('phase')
        parameters={p.get('key'):p.get('value') for p in source.findall('param')}
        if not phases or set(parameters)-{'max-gap','detector-gap','passing-time'} or any(set(p.attrib)-{'duration','state','minDur','maxDur','name'} for p in phases):
            raise ValueError(f'Controller {name}: custom conditions, parameters or phase transitions require explicit translation')
        timing={key:float(parameters.get(key,default)) for key,default in
            (('max-gap',3.0),('detector-gap',2.0),('passing-time',1.9))}
        if any(not math.isfinite(value) or value<=0 for value in timing.values()):
            raise ValueError(f'Controller {name}: invalid actuated timing parameter')
        durations = [float(p.get('duration')) for p in phases]
        if any(not math.isfinite(d) or d <= 0 for d in durations):
            raise ValueError(f'Controller {name}: invalid phase duration')
        actuated = source.get('type') == 'actuated'
        offset = float(source.get('offset', '0'))
        if not math.isfinite(offset) or (actuated and offset != 0):
            raise ValueError(f'Controller {name}: nonzero actuated offset requires explicit initialization')
        controller_id = ids.get('signal', name)
        movements, patterns, lane_links = [], {}, defaultdict(list)
        for connection in connections:
            if connection.get('tl')==name:
                lane_links[(connection['from'],connection['fromLane'])].append(
                    tuple(p.get('state')[int(connection['linkIndex'])] for p in phases))
        touched = set()
        for connection in sorted(relevant, key=lambda c: (c['from'],c['to'],int(c['fromLane']),int(c['toLane']))):
            key = connection['from'], connection['to'], connection['fromLane']
            index = int(connection['linkIndex'])
            pattern = tuple(p.get('state')[index] for p in phases)
            if any(s not in 'rRuUyYgGoO' for s in pattern):
                raise ValueError(f'Controller {name}: unsupported signal aspect {pattern}')
            if key in patterns:
                aspect = lambda states: tuple('G' if s in 'Gg' else 'y' if s in 'yY' else 'O' if s in 'Oo' else 'r' for s in states)
                if aspect(patterns[key]) != aspect(pattern):
                    issues['destination_lane_signal_variants_use_selected_connection'] += 1
                continue
            patterns[key] = pattern
            incoming, outgoing = ids.get('link',key[0]), ids.get('link',key[1])
            lane = lane_indices[key[0]][key[2]]
            origin = ids.get('phase', f'{name}:{key[0]}:{key[1]}:{key[2]}')
            node_name = edges[key[0]]['to']
            touched.add(node_name)
            movement = dict(origin=origin,nodeId=ids.get('node',node_name),incomingLinkId=incoming,
                            outgoingLinkId=outgoing,laneIds=[lane])
            movements.append(movement)
            content = nodes[node_name]['data']['content']
            content.setdefault('movementSignals', []).append({k:v for k,v in movement.items() if k != 'nodeId'})
            content['signals'][str(origin)] = dict(state='Red',remainingTime=0,nextTick=0)
            roads[incoming]['data']['content'].setdefault('signalControls', []).append(dict(targetLinkId=outgoing,laneIds=[lane]))
        stages = []
        for i, phase in enumerate(phases):
            stage = dict(durationSeconds=durations[i],green=[],yellow=[],off=[],detectors=[])
            for movement, pattern in zip(movements,patterns.values()):
                if pattern[i] in 'Gg': stage['green'].append(movement['origin'])
                if pattern[i] in 'yY': stage['yellow'].append(movement['origin'])
                if pattern[i] in 'oO': stage['off'].append(movement['origin'])
            if actuated:
                stage['minDurationSeconds'] = float(phase.get('minDur',durations[i]))
                stage['maxDurationSeconds'] = float(phase.get('maxDur',durations[i]))
                if not (0 < stage['minDurationSeconds'] <= stage['maxDurationSeconds'] < math.inf):
                    raise ValueError(f'Controller {name}: invalid actuated bounds')
            stages.append(stage)
        if actuated:
            for (edge_name,source_lane), controlled in sorted(lane_links.items()):
                if edge_name not in lane_indices or source_lane not in lane_indices[edge_name]:
                    continue
                eligible = [i for i,s in enumerate(stages) if s['minDurationSeconds'] < s['maxDurationSeconds']
                            and all(pattern[i] == 'G' for pattern in controlled)]
                if not eligible:
                    continue
                edge = edges[edge_name]
                lane = lane_indices[edge_name][source_lane]
                speed = float(edge['lanes'][lane]['speed'])
                minimum = min(s['minDurationSeconds'] for i,s in enumerate(stages)
                    if s['minDurationSeconds'] < s['maxDurationSeconds'] and any(pattern[i] in 'Gg' for pattern in controlled))
                setback = min(timing['detector-gap']*speed,(minimum/timing['passing-time']+0.5)*7.5)
                detector = ids.get('detector',f'{name}:{edge_name}:{source_lane}')
                location = placement.locate(edge_name,source_lane,setback)
                evidence = dict(source_controller=name,source_program=source.get('programID','0'),
                    source_approach_lane=edge['lanes'][lane]['id'],setback_meters=setback,source_timing_parameters=timing,**location)
                if detector_map is not None:
                    detector_map[str(detector)] = evidence
                if not location['imported']:
                    issues['detector_predecessor_lane_not_imported'] += 1
                    continue
                if location['kind']=='internal':
                    placements=[dict(linkId=p['linkId'],laneId=p['laneId'],
                        positionMeters=p['offsetMeters']+location['position'])
                        for p in (internal_placements or {}).get(location['source_placement_lane'],[])]
                else:
                    placements=[dict(linkId=ids.get('link',location['edge']),laneId=location['lane'],positionMeters=location['position'])]
                if not placements:
                    evidence['imported']=False;evidence['reason']='internal_lane_not_in_selected_connectors'
                    issues['detector_internal_lane_not_in_selected_connectors'] += 1
                    continue
                evidence['native_placements']=placements
                if not math.isclose(location['source_position'],location['position'],abs_tol=1e-8):
                    issues['detector_position_clipped_to_native_lane_length'] += 1
                if statistics is not None:
                    if len(location['source_path']) > 1:statistics['htc_detectors_on_predecessor_lanes'] += 1
                    if location['kind']=='internal':statistics['htc_detectors_on_internal_lanes'] += 1
                    if location['clamped']:statistics['source_detectors_clamped_at_lane_entry'] += 1
                for native in placements:
                    (all_links or roads)[native['linkId']]['data']['content'].setdefault('detectors',[]).append(
                        dict(id=detector,controllerId=controller_id,laneId=native['laneId'],positionMeters=native['positionMeters']))
                for i in eligible:
                    stages[i]['detectors'].append(detector)
            issues['gap_actuated_controller_uses_native_detector_and_tick_semantics'] += 1
        if any('o' in p.get('state') for p in phases):
            issues['off_signal_yield_priority_not_reproduced'] += 1
        if any('g' in p.get('state') for p in phases):
            issues['permissive_green_conflict_priority_not_reproduced'] += 1
        initial, elapsed = 0, (-offset) % sum(durations)
        while elapsed >= durations[initial]:
            elapsed -= durations[initial]
            initial += 1
        program = dict(control='GapActuated' if actuated else 'Fixed',stages=stages,movements=movements,
                       maxGapSeconds=timing['max-gap'],extensionSeconds=timing['detector-gap'],checkIntervalSeconds=1.0,
                       initialStage=initial,initialElapsedSeconds=elapsed,reportMovementChanges=False)
        result.append(actor('TrafficSignal',controller_id,dict(startTick=0,cycleDuration=math.ceil(sum(durations)/seconds_per_tick-1e-9),
            offset=math.ceil((offset % sum(durations))/seconds_per_tick-1e-9),nodes=[ids.get('node',n) for n in sorted(touched)],
            phases=[],signalStates={},program=program),
            {str(ids.get('node',n)):identify(ids.get('node',n),'Node') for n in touched}))
    return result
