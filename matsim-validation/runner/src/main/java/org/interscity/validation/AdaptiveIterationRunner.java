package org.interscity.validation;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.matsim.api.core.v01.Scenario;
import org.matsim.api.core.v01.events.*;
import org.matsim.api.core.v01.events.handler.*;
import org.matsim.api.core.v01.population.*;
import org.matsim.core.config.ConfigUtils;
import org.matsim.core.config.ConfigWriter;
import org.matsim.core.config.groups.ChangeModeConfigGroup;
import org.matsim.core.config.groups.ReplanningConfigGroup;
import org.matsim.core.controler.AbstractModule;
import org.matsim.core.controler.Controler;
import org.matsim.core.controler.events.*;
import org.matsim.core.controler.listener.*;
import org.matsim.core.population.routes.NetworkRoute;
import org.matsim.core.scenario.ScenarioUtils;
import org.matsim.vehicles.VehicleUtils;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.zip.GZIPOutputStream;

/** Stock MATSim replanning with per-iteration, all-person accounting and executed-route snapshots. */
public final class AdaptiveIterationRunner {
    private static final ObjectMapper JSON = new ObjectMapper();
    public static void main(String[] args) throws Exception {
        if (args.length != 3 && args.length != 4) throw new IllegalArgumentException("config.xml audit-directory expected-persons [--validate-only]");
        var config=ConfigUtils.loadConfig(args[0]);
        config.routing().removeTeleportedModeParams("bike");
        // Frozen adaptive protocol: utility units match HTC's declared prior coefficients.
        config.replanning().clearStrategySettings();
        config.replanning().setMaxAgentPlanMemorySize(5);
        config.replanning().setPlanSelectorForRemoval("WorstPlanSelector");
        config.replanning().setFractionOfIterationsToDisableInnovation(Double.POSITIVE_INFINITY);
        for (String name : List.of("ChangeExpBeta","ReRoute","ChangeSingleTripMode")) {
            var strategy=new ReplanningConfigGroup.StrategySettings();strategy.setStrategyName(name);strategy.setWeight(name.equals("ChangeExpBeta")?0.8:0.1);
            if(!name.equals("ChangeExpBeta"))strategy.setDisableAfter(14);
            config.replanning().addStrategySettings(strategy);
        }
        var changes=ConfigUtils.addOrGetModule(config,ChangeModeConfigGroup.class);
        changes.setModes(new String[]{"car","bike"});changes.setIgnoreCarAvailability(true);
        config.scoring().setBrainExpBeta(1);config.scoring().setLearningRate(1);
        config.scoring().setPerforming_utils_hr(0);config.scoring().setLateArrival_utils_hr(0);config.scoring().setEarlyDeparture_utils_hr(0);
        config.scoring().setMarginalUtlOfWaiting_utils_hr(0);config.scoring().setMarginalUtlOfWaitingPt_utils_hr(0);
        for(String mode:List.of("car","bike")) {
            var score=config.scoring().getOrCreateModeParams(mode);score.setMarginalUtilityOfTraveling(-9);
            score.setMarginalUtilityOfDistance(0);score.setMonetaryDistanceRate(0);score.setDailyUtilityConstant(0);
            score.setConstant(mode.equals("car")?3:1.5);
        }
        config.checkConsistency();
        if(config.controller().getFirstIteration()!=0 || config.controller().getLastIteration()<1)
            throw new IllegalArgumentException("Adaptive study requires iterations starting at zero and lastIteration >= 1");
        Scenario scenario=ScenarioUtils.loadScenario(config);
        if(scenario.getPopulation().getPersons().size()!=Integer.parseInt(args[2]))throw new IllegalArgumentException("Cohort changed");
        // Explicit vehicles for each permitted network mode; no accidental fallback to person IDs.
        for(Person p:scenario.getPopulation().getPersons().values()) {
            Map<String,org.matsim.api.core.v01.Id<org.matsim.vehicles.Vehicle>> ids=new LinkedHashMap<>();
            for(String mode:config.qsim().getMainModes()) {
                var id=org.matsim.api.core.v01.Id.createVehicleId(p.getId()+"_"+mode);
                if(scenario.getVehicles().getVehicles().containsKey(id))ids.put(mode,id);
            }
            VehicleUtils.insertVehicleIdsIntoPersonAttributes(p,ids);
        }
        Tracker tracker=new Tracker(scenario,Path.of(args[1]));
        new ConfigWriter(config).write(Path.of(args[1]).resolve("effective-config.xml").toString());
        if(args.length==4) {
            if(!args[3].equals("--validate-only"))throw new IllegalArgumentException(args[3]);
            tracker.notifyBeforeMobsim(new BeforeMobsimEvent(null,0,false));
            System.out.println("INPUT VALIDATION PASSED; no mobsim executed");return;
        }
        Controler controler=new Controler(scenario);
        controler.addOverridingModule(new AbstractModule(){public void install(){addEventHandlerBinding().toInstance(tracker);addControlerListenerBinding().toInstance(tracker);}});
        controler.run();
    }
    static final class Trip {
        Double entered,exited,arrived;String mode,origin,pending;boolean originLeft=false;double distance=0;
    }
    static final class Tracker implements BeforeMobsimListener,AfterMobsimListener,IterationEndsListener,
            VehicleEntersTrafficEventHandler,VehicleLeavesTrafficEventHandler,LinkEnterEventHandler,LinkLeaveEventHandler,PersonArrivalEventHandler {
        final Scenario scenario;final Path root;final List<Person> people;
        final Map<String,Double> departures=new TreeMap<>();
        final Map<String,String> startLinks=new TreeMap<>(),endLinks=new TreeMap<>(),previousRoutes=new TreeMap<>();
        final Map<String,Plan> executed=new TreeMap<>();
        final Map<String,String> vehiclePerson=new ConcurrentHashMap<>();final Map<String,Trip> trips=new ConcurrentHashMap<>();
        final Map<String,Long> flows=new ConcurrentHashMap<>();Map<String,Long> previousFlows=new TreeMap<>();
        int iteration,changedRoutes;long beforeNanos;double mobsimSeconds;
        Tracker(Scenario s,Path p)throws IOException {
            scenario=s;root=p;Files.createDirectories(root);people=new ArrayList<>(s.getPopulation().getPersons().values());people.sort(Comparator.comparing(x->x.getId().toString()));
            for(Person person:people){var elements=person.getSelectedPlan().getPlanElements();if(elements.size()!=3 || !(elements.get(0)instanceof Activity a) || !(elements.get(1)instanceof Leg l) || !(elements.get(2)instanceof Activity b))throw new IllegalArgumentException("Exactly one activity-leg-activity trip required");
                String id=person.getId().toString();departures.put(id,a.getEndTime().seconds());startLinks.put(id,a.getLinkId().toString());endLinks.put(id,b.getLinkId().toString());if(!(l.getRoute()instanceof NetworkRoute))throw new IllegalArgumentException("Initial network route missing");}
        }
        public void reset(int i){iteration=i;vehiclePerson.clear();trips.clear();flows.clear();}
        private static String hash(String text)throws Exception{return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8)));}
        static List<String> roads(NetworkRoute r){List<String> out=new ArrayList<>();out.add(r.getStartLinkId().toString());for(var id:r.getLinkIds())out.add(id.toString());out.add(r.getEndLinkId().toString());return out;}
        static BufferedWriter gzip(Path p)throws IOException{return new BufferedWriter(new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(p)),StandardCharsets.UTF_8));}
        public void notifyBeforeMobsim(BeforeMobsimEvent event) {
            try {
                reset(event.getIteration());executed.clear();changedRoutes=0;
                try(var writer=gzip(root.resolve(String.format("iteration-%03d-executed-plans.jsonl.gz",iteration)))) {
                    for(Person p:people){String id=p.getId().toString();Plan plan=p.getSelectedPlan();var elements=plan.getPlanElements();if(elements.size()!=3 || !(elements.get(0)instanceof Activity a) || !(elements.get(1)instanceof Leg leg) || !(elements.get(2)instanceof Activity b) || !(leg.getRoute()instanceof NetworkRoute route))throw new IllegalStateException("Unsupported selected plan: "+id);
                        if(a.getEndTime().seconds()!=departures.get(id)||!a.getLinkId().toString().equals(startLinks.get(id))||!b.getLinkId().toString().equals(endLinks.get(id)))throw new IllegalStateException("Demand schedule/endpoints changed: "+id);
                        List<String> roadIds=roads(route);String fingerprint=hash(leg.getMode()+"|"+String.join(" ",roadIds));String old=previousRoutes.put(id,fingerprint);boolean changed=old!=null&&!old.equals(fingerprint);if(changed)changedRoutes++;
                        for(int k=0;k<roadIds.size();k++){var link=scenario.getNetwork().getLinks().get(org.matsim.api.core.v01.Id.createLinkId(roadIds.get(k)));if(link==null||!link.getAllowedModes().contains(leg.getMode()))throw new IllegalStateException("Missing/forbidden road: "+id);if(k>0){var before=scenario.getNetwork().getLinks().get(org.matsim.api.core.v01.Id.createLinkId(roadIds.get(k-1)));if(!before.getToNode().getId().equals(link.getFromNode().getId()))throw new IllegalStateException("Disconnected selected route: "+id);}}
                        Map<String,Object> row=new LinkedHashMap<>();row.put("id",id);row.put("iteration",iteration);row.put("depart",departures.get(id));row.put("mode",leg.getMode());row.put("roads",roadIds);row.put("route_sha256",fingerprint);row.put("changed_from_previous",changed);row.put("plan_memory_size",p.getPlans().size());row.put("score_before",plan.getScore());writer.write(JSON.writeValueAsString(row));writer.newLine();executed.put(id,plan);
                    }
                }
                beforeNanos=System.nanoTime();mobsimSeconds=Double.NaN;
            }catch(Exception e){throw new RuntimeException(e);}
        }
        public void notifyAfterMobsim(AfterMobsimEvent event){mobsimSeconds=(System.nanoTime()-beforeNanos)/1e9;}
        public void handleEvent(VehicleEntersTrafficEvent e){String id=e.getPersonId().toString();if(!departures.containsKey(id))throw new IllegalStateException("Unexpected person "+id);Trip t=trips.computeIfAbsent(id,x->new Trip());if(t.entered!=null)throw new IllegalStateException("Duplicate admission "+id);t.entered=e.getTime();t.mode=e.getNetworkMode();t.origin=e.getLinkId().toString();t.pending=t.origin;vehiclePerson.put(e.getVehicleId().toString(),id);}
        private Trip trip(String vehicle){String p=vehiclePerson.get(vehicle);return p==null?null:trips.get(p);}
        public void handleEvent(LinkEnterEvent e){Trip t=trip(e.getVehicleId().toString());if(t==null)return;t.pending=e.getLinkId().toString();flows.merge(t.pending,1L,Long::sum);}
        private double length(String id){return scenario.getNetwork().getLinks().get(org.matsim.api.core.v01.Id.createLinkId(id)).getLength();}
        public void handleEvent(LinkLeaveEvent e){Trip t=trip(e.getVehicleId().toString());if(t==null)return;String link=e.getLinkId().toString();if(!t.originLeft&&link.equals(t.origin))t.originLeft=true;else t.distance+=length(link);t.pending=null;}
        public void handleEvent(VehicleLeavesTrafficEvent e){Trip t=trip(e.getVehicleId().toString());if(t==null)throw new IllegalStateException("Exit without admission");if(t.exited!=null)throw new IllegalStateException("Duplicate traffic exit");if(t.pending!=null&&!(!t.originLeft&&t.pending.equals(t.origin)))t.distance+=length(t.pending);t.pending=null;t.exited=e.getTime();}
        public void handleEvent(PersonArrivalEvent e){Trip t=trips.get(e.getPersonId().toString());if(t==null||t.exited==null)throw new IllegalStateException("Person arrival without traffic exit");if(t.arrived!=null)throw new IllegalStateException("Duplicate person arrival");t.arrived=e.getTime();}
        public void notifyIterationEnds(IterationEndsEvent event) {
            try {
                int complete=0,started=0,scoreCount=0;double journey=0,traffic=0,delay=0,distance=0,scores=0;
                Map<String,Integer> modes=new TreeMap<>();
                try(var writer=gzip(root.resolve(String.format("iteration-%03d-trip-results.csv.gz",iteration)))) {
                    writer.write("id,mode,status,scheduled_departure,traffic_entry,arrival,journey_seconds,traffic_seconds,entry_delay_seconds,distance_m,executed_score,traffic_exit\n");
                    for(Person p:people){String id=p.getId().toString();Trip t=trips.get(id);String mode=((Leg)executed.get(id).getPlanElements().get(1)).getMode();modes.merge(mode,1,Integer::sum);Double score=executed.get(id).getScore();if(score!=null&&Double.isFinite(score)){scores+=score;scoreCount++;}
                        if(t!=null&&t.entered!=null)started++;boolean done=t!=null&&t.arrived!=null;if(done){complete++;journey+=t.arrived-departures.get(id);traffic+=t.exited-t.entered;delay+=t.entered-departures.get(id);distance+=t.distance;}
                        writer.write(id+","+mode+","+(done?"completed":t==null?"not_departed":"unfinished")+","+departures.get(id)+","+(t==null||t.entered==null?"":t.entered)+","+(done?t.arrived:"")+","+(done?t.arrived-departures.get(id):"")+","+(done?t.exited-t.entered:"")+","+(t==null||t.entered==null?"":t.entered-departures.get(id))+","+(t==null?0:t.distance)+","+(score==null?"":score)+","+(t==null||t.exited==null?"":t.exited)+"\n");
                    }
                }
                try(var writer=gzip(root.resolve(String.format("iteration-%03d-link-entry-counts.csv.gz",iteration)))){writer.write("link,entries\n");for(String link:new TreeSet<>(flows.keySet()))writer.write(link+","+flows.get(link)+"\n");}
                Set<String> keys=new TreeSet<>(previousFlows.keySet());keys.addAll(flows.keySet());double l1=0,den=previousFlows.values().stream().mapToLong(x->x).sum();for(String k:keys)l1+=Math.abs(flows.getOrDefault(k,0L)-previousFlows.getOrDefault(k,0L));
                Map<String,Object> result=new LinkedHashMap<>();result.put("iteration",iteration);result.put("selected",people.size());result.put("traffic_started",started);result.put("completed",complete);result.put("unfinished_or_not_departed",people.size()-complete);result.put("mean_journey_seconds",complete==0?null:journey/complete);result.put("mean_traffic_seconds",complete==0?null:traffic/complete);result.put("mean_entry_delay_seconds",complete==0?null:delay/complete);result.put("mean_completed_distance_m",complete==0?null:distance/complete);result.put("executed_score_count",scoreCount);result.put("mean_executed_score",scoreCount==0?null:scores/scoreCount);result.put("mode_counts",modes);result.put("route_or_mode_changes",changedRoutes);result.put("route_or_mode_change_fraction",iteration==0?null:(double)changedRoutes/people.size());result.put("normalized_link_flow_l1_change",den==0?null:l1/den);result.put("mobsim_hook_wall_seconds",mobsimSeconds);result.put("before_mobsim_to_iteration_end_seconds",(System.nanoTime()-beforeNanos)/1e9);
                Files.writeString(root.resolve(String.format("iteration-%03d-summary.json",iteration)),JSON.writerWithDefaultPrettyPrinter().writeValueAsString(result));previousFlows=new TreeMap<>(flows);System.out.println("[ADAPTIVE-ITERATION] "+JSON.writeValueAsString(result));
            }catch(Exception e){throw new RuntimeException(e);}
        }
    }
}
