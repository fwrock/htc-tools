package org.interscity.validation;

import org.matsim.api.core.v01.Scenario;
import org.matsim.api.core.v01.population.Leg;
import org.matsim.core.config.Config;
import org.matsim.core.config.ConfigUtils;
import org.matsim.core.controler.Controler;
import org.matsim.core.population.routes.NetworkRoute;
import org.matsim.core.scenario.ScenarioUtils;

/** Execute exactly one QSim iteration on preselected, fully routed car trips. */
public final class FixedRouteRunner {
    public static void main(String[] args) {
        if (args.length != 1) throw new IllegalArgumentException("Expected config.xml");
        long started = System.nanoTime();
        Config config = ConfigUtils.loadConfig(args[0]);
        if (config.controller().getFirstIteration() != 0 || config.controller().getLastIteration() != 0)
            throw new IllegalArgumentException("Fixed-route comparison requires iteration zero only");
        Scenario scenario = ScenarioUtils.loadScenario(config);
        long trips = 0;
        for (var person : scenario.getPopulation().getPersons().values()) {
            if (person.getPlans().size() != 1) throw new IllegalArgumentException("Multiple plans: " + person.getId());
            for (var element : person.getSelectedPlan().getPlanElements()) {
                if (element instanceof Leg leg) {
                    if (!leg.getMode().equals("car") || !(leg.getRoute() instanceof NetworkRoute))
                        throw new IllegalArgumentException("Unrouted or non-car leg: " + person.getId());
                    trips++;
                }
            }
        }
        if (trips != scenario.getPopulation().getPersons().size())
            throw new IllegalArgumentException("Each paired agent must have exactly one trip");
        System.out.printf("[COMPARISON-INPUT] persons=%d trips=%d links=%d loadSeconds=%.6f%n",
            scenario.getPopulation().getPersons().size(), trips, scenario.getNetwork().getLinks().size(),
            (System.nanoTime()-started)/1e9);
        new Controler(scenario).run();
    }
}
