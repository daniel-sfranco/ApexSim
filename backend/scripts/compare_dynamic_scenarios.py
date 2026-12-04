"""Comparação Heurística Estática vs. Monte Carlo em Cenários Dinâmicos.

Roda corridas pareadas no `RaceEngine` (mesma seed, mesmo circuito, mesmo grid de
20 pilotos, 58 voltas em Interlagos) comparando `PitStrategyHeuristic` contra
`MonteCarloStrategyOptimizer` sob incidentes/Safety Car, variação de ritmo e
(opcionalmente) clima dinâmico de Markov.

Uso:
    PYTHONPATH=backend python3 backend/scripts/compare_dynamic_scenarios.py
    PYTHONPATH=backend python3 backend/scripts/compare_dynamic_scenarios.py --seeds 10
"""

from __future__ import annotations

import argparse
import statistics
from collections import defaultdict
from dataclasses import dataclass

from sim.engine import RaceEngine
from sim.run import montar_grid_inicial
from sim.track import TrackMap
from strategy.heuristic import PitStrategyHeuristic
from strategy.monte_carlo import MonteCarloStrategyOptimizer


@dataclass
class RaceSummary:
    driver_times: dict[str, tuple[int, float]]  # driver_id -> (laps_completed, total_time_s)
    total_pits: int
    sc_vsc_events: int
    weather_changes: int
    retirements: int
    winner_time_s: float


def _run_race(
    *,
    circuit: str,
    total_laps: int,
    seed: int,
    use_monte_carlo: bool,
    num_scenarios: int,
    dynamic_weather: bool,
) -> RaceSummary:
    track_map = TrackMap.load(circuit)
    race_state = montar_grid_inicial(track_length=track_map.length_m)
    race_state.total_laps = total_laps

    strategy: PitStrategyHeuristic
    if use_monte_carlo:
        strategy = MonteCarloStrategyOptimizer(
            num_scenarios=num_scenarios,
            seed=seed,
            dynamic_weather=dynamic_weather,
        )
    else:
        strategy = PitStrategyHeuristic()

    sc_vsc_events = 0
    weather_changes = 0

    engine = RaceEngine(
        race_state=race_state,
        track_map=track_map,
        seed=seed,
        weather="DRY",
        delta_time=0.5,
        base_tick_delay=0.0,
        dynamic_weather=dynamic_weather,
        pit_heuristic=strategy,
    )

    while not engine.state.is_finished:
        engine.step_tick(0.5)
        while engine.pending_events:
            ev = engine.pending_events.pop(0)
            ev_type = str(ev.get("event_type", "")).upper()
            if ev_type in ("SAFETY_CAR", "VSC"):
                sc_vsc_events += 1
            elif ev_type == "WEATHER_CHANGE":
                weather_changes += 1

    lap_times_by_driver: dict[str, list[float]] = defaultdict(list)
    for lap in engine.state.lap_history:
        lap_times_by_driver[lap.driver_id].append(lap.lap_time)

    driver_times: dict[str, tuple[int, float]] = {}
    for driver_id, d in engine.state.drivers.items():
        if not d.is_retired:
            laps = lap_times_by_driver[driver_id]
            driver_times[driver_id] = (len(laps), sum(laps))

    drivers = list(engine.state.drivers.values())
    winner = min(drivers, key=lambda d: d.position)
    winner_time = sum(lap_times_by_driver[winner.driver_id])

    return RaceSummary(
        driver_times=driver_times,
        total_pits=sum(d.pit_stops_made for d in drivers),
        sc_vsc_events=sc_vsc_events,
        weather_changes=weather_changes,
        retirements=sum(1 for d in drivers if d.is_retired),
        winner_time_s=winner_time,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Compara tempo total de corrida: Heurística vs. Monte Carlo em cenários dinâmicos."
        )
    )
    parser.add_argument("--circuit", default="interlagos")
    parser.add_argument("--laps", type=int, default=58)
    parser.add_argument("--scenarios", type=int, default=64)
    parser.add_argument("--seeds", type=int, default=8)
    parser.add_argument("--seed-start", type=int, default=42)
    parser.add_argument("--dynamic-weather", action="store_true")
    args = parser.parse_args()

    print(
        f"Cenários Dinâmicos (Heurística vs. Monte Carlo) | circuito={args.circuit} | "
        f"voltas={args.laps} | K={args.scenarios} | seeds={args.seeds} | "
        f"clima_dinâmico={args.dynamic_weather}"
    )
    print("=" * 102)

    all_paired_gains_s: list[float] = []  # > 0 => MC mais rápido
    sc_race_gains_s: list[float] = []
    winner_gains_s: list[float] = []
    pits_h_list: list[int] = []
    pits_mc_list: list[int] = []

    for i in range(args.seeds):
        seed = args.seed_start + i
        res_h = _run_race(
            circuit=args.circuit,
            total_laps=args.laps,
            seed=seed,
            use_monte_carlo=False,
            num_scenarios=args.scenarios,
            dynamic_weather=args.dynamic_weather,
        )
        res_mc = _run_race(
            circuit=args.circuit,
            total_laps=args.laps,
            seed=seed,
            use_monte_carlo=True,
            num_scenarios=args.scenarios,
            dynamic_weather=args.dynamic_weather,
        )

        race_gains: list[float] = []
        for drv, (laps_h, time_h) in res_h.driver_times.items():
            if drv in res_mc.driver_times:
                laps_mc, time_mc = res_mc.driver_times[drv]
                if laps_h == laps_mc == args.laps:
                    race_gains.append(time_h - time_mc)

        mean_gain = statistics.mean(race_gains) if race_gains else 0.0
        win_gain = res_h.winner_time_s - res_mc.winner_time_s
        has_sc = (res_h.sc_vsc_events > 0) or (res_mc.sc_vsc_events > 0)

        all_paired_gains_s.extend(race_gains)
        if has_sc:
            sc_race_gains_s.extend(race_gains)
        winner_gains_s.append(win_gain)
        pits_h_list.append(res_h.total_pits)
        pits_mc_list.append(res_mc.total_pits)

        print(
            f"Seed {seed}: ganho médio MC = {mean_gain:+6.2f}s "
            f"(n={len(race_gains):2d} pilotos em {args.laps}v) | "
            f"vencedor={win_gain:+6.2f}s | "
            f"SC/VSC(H/MC)={res_h.sc_vsc_events}/{res_mc.sc_vsc_events} | "
            f"clima(H/MC)={res_h.weather_changes}/{res_mc.weather_changes} | "
            f"pits(H/MC)={res_h.total_pits}/{res_mc.total_pits}"
        )

    print("=" * 102)
    if all_paired_gains_s:
        print(
            f"Média geral (todos os pilotos pareados, n={len(all_paired_gains_s)}): "
            f"{statistics.mean(all_paired_gains_s):+.2f}s "
            f"(mediana={statistics.median(all_paired_gains_s):+.2f}s, "
            f"std={statistics.stdev(all_paired_gains_s):.2f}s)"
        )
    if sc_race_gains_s:
        print(
            f"Apenas corridas com SC/VSC (n={len(sc_race_gains_s)}): "
            f"{statistics.mean(sc_race_gains_s):+.2f}s "
            f"(mediana={statistics.median(sc_race_gains_s):+.2f}s)"
        )
    pits_h_avg = statistics.mean(pits_h_list)
    pits_mc_avg = statistics.mean(pits_mc_list)
    print(
        f"Diferença média no tempo do vencedor (H - MC): "
        f"{statistics.mean(winner_gains_s):+.2f}s | "
        f"Pits médios H={pits_h_avg:.1f} vs MC={pits_mc_avg:.1f}"
    )


if __name__ == "__main__":
    main()
