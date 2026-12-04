"""Comparação controlada: Heurística Estática vs. Monte Carlo sob Incerteza.

Avalia ambas as estratégias sobre EXATAMENTE as mesmas trajetórias estocásticas
de corrida (mesmas voltas de Safety Car/VSC, mesmo ruído de degradação de pneu,
mesmo ruído de pit stop e — no modo clima dinâmico — mesmas transições climáticas
de Markov), eliminando o viés de dessincronização de RNG entre execuções separadas.

Uso:
    PYTHONPATH=backend python3 backend/scripts/compare_dynamic_advantage.py
    PYTHONPATH=backend python3 backend/scripts/compare_dynamic_advantage.py --races 200
"""

from __future__ import annotations

import argparse
import random
import statistics

from sim.physics import tyre_time_loss
from sim.track import TrackMap
from sim.weather import (
    DEFAULT_TRANSITION_PROBABILITIES,
    WEATHER_COMPOUND_TIME_PENALTIES,
    WeatherSimulator,
    WeatherState,
)
from strategy.config import (
    DEFAULT_PIT_STOP_DURATION,
    DEFAULT_TEAM_AGGRESSION,
    DEFAULT_WARMUP_PENALTY,
    MC_DEG_NOISE_STD,
    MC_PIT_DURATION_STD,
    MC_SC_PROB_PER_LAP,
    SAFETY_CAR_COST_FACTOR,
)
from strategy.heuristic import PitStrategyHeuristic
from strategy.monte_carlo import MonteCarloStrategyOptimizer

WEATHER_TO_STRAT: dict[WeatherState, str] = {
    "seco": "dry",
    "umido": "damp",
    "molhado": "wet",
}


def _generate_race_scenario(
    rng: random.Random,
    *,
    total_laps: int,
    sc_prob: float,
    deg_noise_std: float,
    pit_noise_std: float,
    dynamic_weather: bool,
) -> tuple[list[str], list[float], list[float], list[WeatherState]]:
    """Gera uma trajetória fixa de pista (SC, ruído de deg/pit, clima) para 1 corrida."""
    track_statuses: list[str] = []
    sc_remaining = 0
    for _ in range(total_laps):
        if sc_remaining > 0:
            track_statuses.append("SAFETY_CAR")
            sc_remaining -= 1
        elif rng.random() < sc_prob:
            track_statuses.append("SAFETY_CAR")
            sc_remaining = rng.randint(1, 3)  # SC dura 2-4 voltas
        else:
            track_statuses.append("GREEN")

    deg_factors = [max(0.5, rng.gauss(1.0, deg_noise_std)) for _ in range(total_laps)]
    pit_noises = [rng.gauss(0.0, pit_noise_std) for _ in range(total_laps)]

    weathers: list[WeatherState] = []
    if dynamic_weather:
        wsim = WeatherSimulator(
            current_state="seco",
            transition_probs=DEFAULT_TRANSITION_PROBABILITIES,
        )
        for _ in range(total_laps):
            weathers.append(wsim.current_state)
            wsim.advance_lap(rng=rng)
    else:
        weathers = ["seco"] * total_laps

    return track_statuses, deg_factors, pit_noises, weathers


def _evaluate_strategy_on_scenario(
    strategy: PitStrategyHeuristic,
    *,
    team: str,
    start_compound: str,
    total_laps: int,
    pit_loss_s: float,
    track_temp: float,
    track_statuses: list[str],
    deg_factors: list[float],
    pit_noises: list[float],
    weathers: list[WeatherState],
) -> tuple[float, int]:
    """Retorna (tempo_perdido_total_s, num_pits) na trajetória dada."""
    compound = start_compound
    age = 0
    total_loss_s = 0.0
    pits = 0

    def calc_deg(comp: str, tyre_age: int) -> float:
        return tyre_time_loss(comp, tyre_age, track_temp)

    for idx in range(total_laps):
        lap = idx + 1
        age += 1
        status = track_statuses[idx]
        w_state = weathers[idx]
        w_str = WEATHER_TO_STRAT[w_state]

        race = {
            "current_lap": lap,
            "total_laps": total_laps,
            "track_status": status,
            "weather": w_str,
        }
        driver = {
            "team": team,
            "tyre_compound": compound,
            "tyre_age": age,
            "current_lap": lap,
        }
        decision = strategy.evaluate_driver(driver, race, pit_loss_s, calc_deg)

        if decision.should_pit:
            pits += 1
            pit_factor = SAFETY_CAR_COST_FACTOR if status == "SAFETY_CAR" else 1.0
            pit_cost = (
                pit_loss_s * pit_factor
                + max(1.5, DEFAULT_PIT_STOP_DURATION + pit_noises[idx])
                + DEFAULT_WARMUP_PENALTY
            )
            total_loss_s += pit_cost
            compound = decision.target_compound or compound
            age = 1

        # Perda na volta: degradação * fator estocástico + penalidade climática de composto
        deg_loss = calc_deg(compound, age) * deg_factors[idx]
        weather_pen = WEATHER_COMPOUND_TIME_PENALTIES.get(w_state, {}).get(compound, 0.0)
        if status == "SAFETY_CAR":
            # Sob SC o pelotão anda limitado e a diferença de ritmo se comprime
            deg_loss *= 0.25
            weather_pen *= 0.35
        total_loss_s += deg_loss + weather_pen

    return total_loss_s, pits


def run_experiment(
    *,
    circuit: str,
    total_laps: int,
    num_races: int,
    num_scenarios: int,
    dynamic_weather: bool,
    seed: int,
) -> None:
    track_map = TrackMap.load(circuit)
    pit_loss_s = track_map.pit_time_loss_s()
    teams = list(DEFAULT_TEAM_AGGRESSION.keys())
    compounds = ("soft", "medium", "hard")

    rng = random.Random(seed)
    heuristic = PitStrategyHeuristic(team_aggression=DEFAULT_TEAM_AGGRESSION)

    all_gains_s: list[float] = []  # > 0 => Monte Carlo mais rápido
    sc_only_gains_s: list[float] = []
    rain_only_gains_s: list[float] = []
    pits_h_total = 0
    pits_mc_total = 0
    mc_wins = 0
    ties = 0
    h_wins = 0

    for r in range(num_races):
        statuses, deg_factors, pit_noises, weathers = _generate_race_scenario(
            rng,
            total_laps=total_laps,
            sc_prob=MC_SC_PROB_PER_LAP,
            deg_noise_std=MC_DEG_NOISE_STD,
            pit_noise_std=MC_PIT_DURATION_STD,
            dynamic_weather=dynamic_weather,
        )
        has_sc = "SAFETY_CAR" in statuses
        has_rain = any(w != "seco" for w in weathers)

        # Avalia um par representativo de equipe + composto por corrida (cobrindo todo o grid)
        team = teams[r % len(teams)]
        comp = compounds[r % len(compounds)]

        mc = MonteCarloStrategyOptimizer(
            team_aggression=DEFAULT_TEAM_AGGRESSION,
            num_scenarios=num_scenarios,
            seed=seed + 1000 + r,
            dynamic_weather=dynamic_weather,
        )

        loss_h, pits_h = _evaluate_strategy_on_scenario(
            heuristic,
            team=team,
            start_compound=comp,
            total_laps=total_laps,
            pit_loss_s=pit_loss_s,
            track_temp=32.0,
            track_statuses=statuses,
            deg_factors=deg_factors,
            pit_noises=pit_noises,
            weathers=weathers,
        )
        loss_mc, pits_mc = _evaluate_strategy_on_scenario(
            mc,
            team=team,
            start_compound=comp,
            total_laps=total_laps,
            pit_loss_s=pit_loss_s,
            track_temp=32.0,
            track_statuses=statuses,
            deg_factors=deg_factors,
            pit_noises=pit_noises,
            weathers=weathers,
        )

        gain = loss_h - loss_mc
        all_gains_s.append(gain)
        if has_sc:
            sc_only_gains_s.append(gain)
        if has_rain:
            rain_only_gains_s.append(gain)
        pits_h_total += pits_h
        pits_mc_total += pits_mc

        if gain > 0.05:
            mc_wins += 1
        elif gain < -0.05:
            h_wins += 1
        else:
            ties += 1

    mode_label = (
        "SC + Ruído + Clima Dinâmico (Markov)"
        if dynamic_weather
        else "SC + Ruído de Ritmo/Pit (Seco)"
    )
    print(
        f"\nCenário: {mode_label} | {num_races} corridas pareadas | "
        f"{circuit} ({total_laps}v) | K={num_scenarios}"
    )
    print("-" * 92)
    print(
        f"  Ganho médio do Monte Carlo (H - MC) : {statistics.mean(all_gains_s):+.2f}s "
        f"(mediana={statistics.median(all_gains_s):+.2f}s, "
        f"std={statistics.stdev(all_gains_s):.2f}s)"
    )
    if sc_only_gains_s:
        sc_med = statistics.median(sc_only_gains_s)
        print(
            f"  Apenas provas com Safety Car (n={len(sc_only_gains_s):3d}): "
            f"{statistics.mean(sc_only_gains_s):+.2f}s (mediana={sc_med:+.2f}s)"
        )
    if rain_only_gains_s:
        rain_med = statistics.median(rain_only_gains_s)
        print(
            f"  Apenas provas com chuva     (n={len(rain_only_gains_s):3d}): "
            f"{statistics.mean(rain_only_gains_s):+.2f}s (mediana={rain_med:+.2f}s)"
        )
    mc_pct = mc_wins / num_races * 100
    ties_pct = ties / num_races * 100
    h_pct = h_wins / num_races * 100
    print(
        f"  Vitórias MC / Empates / Heurística  : {mc_wins} / {ties} / {h_wins} "
        f"({mc_pct:.1f}% / {ties_pct:.1f}% / {h_pct:.1f}%)"
    )
    print(
        f"  Média de paradas por corrida        : Heurística={pits_h_total / num_races:.2f} vs "
        f"Monte Carlo={pits_mc_total / num_races:.2f}"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--circuit", default="interlagos")
    parser.add_argument("--laps", type=int, default=58)
    parser.add_argument("--races", type=int, default=120)
    parser.add_argument("--scenarios", type=int, default=64)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    run_experiment(
        circuit=args.circuit,
        total_laps=args.laps,
        num_races=args.races,
        num_scenarios=args.scenarios,
        dynamic_weather=False,
        seed=args.seed,
    )
    run_experiment(
        circuit=args.circuit,
        total_laps=args.laps,
        num_races=args.races,
        num_scenarios=args.scenarios,
        dynamic_weather=True,
        seed=args.seed,
    )


if __name__ == "__main__":
    main()
