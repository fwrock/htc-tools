"""Source-lane detector geometry, including internal lanes and controlled boundaries."""
from collections import defaultdict, deque
import math


def read_lane_graph(records):
    lanes,connections={},[]
    for element in records:
        if element.tag=='edge':
            for index,lane in enumerate(element.findall('lane')):
                lanes[lane.get('id')]=dict(lane.attrib,edge=element.get('id'),
                    index=lane.get('index',str(index)),kind=element.get('function','normal'))
        elif element.tag=='connection':
            connections.append(dict(element.attrib))
    return lanes,connections


class DetectorPlacement:
    def __init__(self,connections,edges,lane_indices,source_lanes=None,source_connections=None):
        self.edges,self.indices=edges,lane_indices
        self.lanes=source_lanes if source_lanes is not None else {
            lane['id']:dict(lane,edge=edge,kind='normal') for edge,data in edges.items() for lane in data['lanes']}
        by_pair={(lane['edge'],lane['index']):name for name,lane in self.lanes.items()}
        arrows=[]
        for connection in source_connections if source_connections is not None else connections:
            source=by_pair.get((connection['from'],connection['fromLane']),connection['from']+'_'+connection['fromLane'])
            target=connection.get('via') or by_pair.get((connection['to'],connection['toLane']),connection['to']+'_'+connection['toLane'])
            arrows.append((source,target,bool(connection.get('tl'))))
        internal=lambda name:self.lanes.get(name,{}).get('kind')=='internal'
        onward=defaultdict(list)
        controlled=set()
        for source,target,signal in arrows:
            if internal(target):
                onward[source].append(target)
                if signal:controlled.add(target)
        queue=deque(controlled)
        while queue:
            for target in onward[queue.popleft()]:
                if target not in controlled:
                    controlled.add(target);queue.append(target)
        self.incoming=defaultdict(list)
        # A connection out of an internal lane retains the control of its entry link.
        for source,target,signal in arrows:
            self.incoming[target].append((source,signal or source in controlled))

    def locate(self,edge_name,source_lane,setback):
        original=self.edges[edge_name]['lanes'][self.indices[edge_name][source_lane]]
        current=original['id'];position=float(original['length'])-setback
        path=[current];stop=None
        if not math.isfinite(position):raise ValueError('Detector geometry must be finite')
        while position < 0:
            incoming=self.incoming[current]
            if len(incoming)!=1:
                stop='nonunique_or_missing_predecessor';break
            parent,controlled=incoming[0]
            if controlled:
                stop='controlled_predecessor';break
            if parent not in self.lanes:
                return dict(imported=False,reason='excluded_predecessor_lane',source_path=path)
            length=float(self.lanes[parent]['length'])
            if not math.isfinite(length) or length<=0 or position+length<=position:
                raise ValueError('Detector predecessor has invalid or unresolvable lane length')
            position+=length;current=parent;path.append(current)
        source=self.lanes[current];edge=source['edge'];lane=source['index'];internal=source.get('kind')=='internal'
        if not internal and (edge not in self.indices or lane not in self.indices[edge]):
            return dict(imported=False,reason='excluded_placement_lane',source_path=path,
                source_placement_lane=current,source_position=max(0,position))
        native_length=float(source['length']) if internal else self.edges[edge]['length']
        return dict(imported=True,kind='internal' if internal else 'road',edge=edge,source_lane=lane,
            lane=0 if internal else self.indices[edge][lane],position=max(0,min(native_length,position)),
            source_placement_lane=current,source_position=max(0,position),source_path=path,
            clamped=position<0,stop_reason=stop)


def connector_placements(junction_sources,source_lanes):
    placements=defaultdict(list)
    for native_id,movement in junction_sources.items():
        offset=0.0
        for source_id in movement['source_lanes']:
            placements[source_id].append(dict(linkId=int(native_id),laneId=0,offsetMeters=offset))
            offset+=float(source_lanes[source_id]['length'])
    return placements
