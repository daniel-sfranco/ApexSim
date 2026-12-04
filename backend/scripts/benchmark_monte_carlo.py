"""Benchmark de tempo de execução de corrida completa com Monte Carlo.

Uso:
    PYTHONPATH=backend python3 backend/scripts/benchmark_monte_carlo.py
    PYTHONPATH=backend python3 backend/scripts/benchmark_monte_carlo.py --runs 5 --dynamic-weather
"""

from __future__ import annotations

import argparse
import statistics
import time
from dataclasses import dataclass
from typing import Any

from sim.engine import RaceEngine
from sim.run import montar_grid_inicial
from sim.track import TrackMap
from strategy.monte_carlo import MonteCarloStrategyOptimizer


@dataclass
class RunMetrics:
    seed: int
    total_time_s: float
    mc_time_s: float
    engine_other_time_s: float
    mc_calls: int
    ticks: int
    laps_completed: int
    total_pit_stops: int
    retirements: int
    winner: str


def run_race_benchmark(
    *,
    circuit: str = "interlagos",
    total_laps: int = 58,
    num_scenarios: int = 64,
    seed: int = 42,
    weather: str = "DRY",
    dynamic_weather: bool = False,
    delta_time: float = 0.5,
) -> RunMetrics:
    track_map = TrackMap.load(circuit)
    race_state = montar_grid_inicial(track_length=track_map.length_m)
    race_state.total_laps = total_laps

    mc_optimizer = MonteCarloStrategyOptimizer(
        num_scenarios=num_scenarios,
        seed=seed,
        dynamic_weather=dynamic_weather,
    )

    mc_time_s = 0.0
    mc_calls = 0
    original_evaluate = mc_optimizer.evaluate_driver

    def timed_evaluate(*args: Any, **kwargs: Any) -> Any:
        nonlocal mc_time_s, mc_calls
        t0 = time.perf_counter()
        result = original_evaluate(*args, **kwargs)
        mc_time_s += time.perf_counter() - t0
        mc_calls += 1
        return result

    mc_optimizer.evaluate_driver = timed_evaluate  # type: ignore[method-assign]

    engine = RaceEngine(
        race_state=race_state,
        track_map=track_map,
        seed=seed,
        weather=weather,
        delta_time=delta_time,
        base_tick_delay=0.0,
        dynamic_weather=dynamic_weather,
        pit_heuristic=mc_optimizer,
    )

    ticks = 0
    t_start = time.perf_counter()
    while not engine.state.is_finished:
        engine.step_tick(delta_time)
        ticks += 1
    total_time_s = time.perf_counter() - t_start

    drivers = list(engine.state.drivers.values())
    total_pit_stops = sum(d.pit_stops_made for d in drivers)
    retirements = sum(1 for d in drivers if d.is_retired)
    winner_driver = min(drivers, key=lambda d: d.position)

    return RunMetrics(
        seed=seed,
        total_time_s=total_time_s,
        mc_time_s=mc_time_s,
        engine_other_time_s=max(0.0, total_time_s - mc_time_s),
        mc_calls=mc_calls,
        ticks=ticks,
        laps_completed=engine.state.current_lap,
        total_pit_stops=total_pit_stops,
        retirements=retirements,
        winner=f"{winner_driver.driver_id} ({winner_driver.team})",
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Mede o tempo de execução de uma corrida completa com estratégia Monte Carlo."
    )
    parser.add_argument(
        "--circuit", default="interlagos", help="Slug do circuito (default: interlagos)"
    )
    parser.add_argument("--laps", type=int, default=58, help="Número de voltas (default: 58)")
    parser.add_argument(
        "--scenarios", type=int, default=64, help="Cenários K do Monte Carlo (default: 64)"
    )
    parser.add_argument("--seed", type=int, default=42, help="Seed inicial (default: 42)")
    parser.add_argument("--runs", type=int, default=1, help="Quantidade de execuções (default: 1)")
    parser.add_argument(
        "--weather", default="DRY", help="Clima inicial: DRY, DAMP, WET (default: DRY)"
    )
    parser.add_argument(
        "--dynamic-weather",
        action="store_true",
        help="Ativa clima dinâmico (Markov) durante a corrida e nos rollouts de Monte Carlo",
    )
    parser.add_argument(
        "--delta-time", type=float, default=0.5, help="Passo de tick em segundos (default: 0.5)"
    )
    args = parser.parse_args()

    print(
        f"Benchmark Monte Carlo | circuito={args.circuit} | voltas={args.laps} | "
        f"pilotos=20 | K={args.scenarios} | clima={args.weather} "
        f"(dinâmico={args.dynamic_weather}) | dt={args.delta_time}s"
    )
    print("-" * 88)

    results: list[RunMetrics] = []
    for i in range(args.runs):
        seed = args.seed + i
        m = run_race_benchmark(
            circuit=args.circuit,
            total_laps=args.laps,
            num_scenarios=args.scenarios,
            seed=seed,
            weather=args.weather,
            dynamic_weather=args.dynamic_weather,
            delta_time=args.delta_time,
        )
        results.append(m)
        mc_pct = (m.mc_time_s / m.total_time_s * 100.0) if m.total_time_s > 0 else 0.0
        avg_call_ms = (m.mc_time_s / m.mc_calls * 1000.0) if m.mc_calls > 0 else 0.0
        print(
            f"Run {i + 1} (seed={m.seed}): "
            f"total={m.total_time_s:.3f}s | "
            f"monte_carlo={m.mc_time_s:.3f}s ({mc_pct:.1f}%) | "
            f"resto_motor={m.engine_other_time_s:.3f}s | "
            f"chamadas_mc={m.mc_calls} ({avg_call_ms:.3f}ms/chamada) | "
            f"ticks={m.ticks} | pits={m.total_pit_stops} | DNF={m.retirements} | "
            f"vencedor={m.winner}"
        )

    if len(results) > 1:
        totals = [r.total_time_s for r in results]
        mcs = [r.mc_time_s for r in results]
        print("-" * 88)
        print(
            f"Resumo ({len(results)} execuções): "
            f"total médio={statistics.mean(totals):.3f}s "
            f"(min={min(totals):.3f}s, max={max(totals):.3f}s, "
            f"std={statistics.stdev(totals):.3f}s) | "
            f"monte_carlo médio={statistics.mean(mcs):.3f}s"
        )


if __name__ == "__main__":
    main()
