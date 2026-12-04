"""Comparação Heurística Determinística vs. Monte Carlo em Ambiente Nominal.

Avalia, sob condições ideais de pista seca e sem incidentes (bandeira verde do
início ao fim), a divergência das janelas de pit stop escolhidas por
`PitStrategyHeuristic` e `MonteCarloStrategyOptimizer` para todas as 10 equipes
e os 3 compostos secos iniciais (soft, medium, hard) em Interlagos (58 voltas).

Uso:
    PYTHONPATH=backend python3 backend/scripts/compare_heuristic_vs_mc.py
    PYTHONPATH=backend python3 backend/scripts/compare_heuristic_vs_mc.py --seeds 20
"""

from __future__ import annotations

import argparse
import statistics

from sim.physics import tyre_time_loss
from sim.track import TrackMap
from strategy.config import DEFAULT_TEAM_AGGRESSION
from strategy.heuristic import PitStrategyHeuristic
from strategy.monte_carlo import MonteCarloStrategyOptimizer


def _simulate_nominal_stints(
    strategy: PitStrategyHeuristic,
    *,
    team: str,
    start_compound: str,
    total_laps: int,
    pit_loss_s: float,
    track_temp: float,
) -> list[tuple[int, str]]:
    """Simula um piloto em ambiente nominal (seco, bandeira verde, sem incidentes)."""
    compound = start_compound
    age = 0
    pits: list[tuple[int, str]] = []

    def calc_deg(comp: str, tyre_age: int) -> float:
        return tyre_time_loss(comp, tyre_age, track_temp)

    for lap in range(1, total_laps + 1):
        age += 1
        race = {
            "current_lap": lap,
            "total_laps": total_laps,
            "track_status": "GREEN",
            "weather": "dry",
        }
        driver = {
            "team": team,
            "tyre_compound": compound,
            "tyre_age": age,
            "current_lap": lap,
        }
        decision = strategy.evaluate_driver(driver, race, pit_loss_s, calc_deg)
        if decision.should_pit:
            target = decision.target_compound or compound
            pits.append((lap, target))
            compound = target
            age = 0

    return pits


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compara janelas de pit stop: Heurística vs. Monte Carlo (ambiente nominal)."
    )
    parser.add_argument("--circuit", default="interlagos", help="Circuito (default: interlagos)")
    parser.add_argument("--laps", type=int, default=58, help="Total de voltas (default: 58)")
    parser.add_argument(
        "--temp", type=float, default=32.0, help="Temperatura da pista °C (default: 32.0)"
    )
    parser.add_argument("--scenarios", type=int, default=64, help="Cenários K do MC (default: 64)")
    parser.add_argument(
        "--seeds", type=int, default=10, help="Quantidade de seeds do MC (default: 10)"
    )
    args = parser.parse_args()

    track_map = TrackMap.load(args.circuit)
    pit_loss_s = track_map.pit_time_loss_s()
    teams = dict(DEFAULT_TEAM_AGGRESSION)
    compounds = ("soft", "medium", "hard")

    heuristic = PitStrategyHeuristic(team_aggression=teams)

    # 1. Verificação com incerteza zerada (convergência exata)
    mc_det = MonteCarloStrategyOptimizer(
        team_aggression=teams,
        num_scenarios=16,
        sc_prob_per_lap=0.0,
        deg_noise_std=0.0,
        pit_duration_std=0.0,
        seed=42,
    )
    det_diffs: list[int] = []
    for comp in compounds:
        for team in teams:
            h_pits = _simulate_nominal_stints(
                heuristic,
                team=team,
                start_compound=comp,
                total_laps=args.laps,
                pit_loss_s=pit_loss_s,
                track_temp=args.temp,
            )
            m_pits = _simulate_nominal_stints(
                mc_det,
                team=team,
                start_compound=comp,
                total_laps=args.laps,
                pit_loss_s=pit_loss_s,
                track_temp=args.temp,
            )
            if h_pits and m_pits:
                det_diffs.append(abs(m_pits[0][0] - h_pits[0][0]))

    # 2. Comparação com Monte Carlo padrão (K=64, incerteza estocástica ativa) em ambiente nominal
    abs_diffs_first: list[int] = []
    signed_diffs_first: list[int] = []
    abs_diffs_all: list[int] = []
    diffs_by_compound: dict[str, list[int]] = {c: [] for c in compounds}
    same_stop_count = 0
    total_cases = 0

    print(
        f"Teste de Sanidade (Ambiente Nominal) | circuito={args.circuit} "
        f"(pit_loss={pit_loss_s:.2f}s) | voltas={args.laps} | temp={args.temp}°C | "
        f"K={args.scenarios} | seeds={args.seeds}"
    )
    print("=" * 96)
    print(
        "Convergência com ruído zerado (deg/pit/SC=0): "
        f"divergência média = {statistics.mean(det_diffs):.2f} voltas"
    )
    print("=" * 96)

    for comp in compounds:
        print(f"\nComposto inicial: {comp.upper()}")
        print(
            f"{'Equipe':<14} {'Aggr':>5} {'Heurística (voltas)':<24} "
            f"{'MC médio 1ª parada':>19} {'|Diff| média':>14}"
        )
        print("-" * 82)

        for team, aggr in sorted(teams.items(), key=lambda x: -x[1]):
            h_pits = _simulate_nominal_stints(
                heuristic,
                team=team,
                start_compound=comp,
                total_laps=args.laps,
                pit_loss_s=pit_loss_s,
                track_temp=args.temp,
            )
            mc_first_laps: list[int] = []
            team_abs_diffs: list[int] = []

            for s in range(args.seeds):
                mc = MonteCarloStrategyOptimizer(
                    team_aggression=teams,
                    num_scenarios=args.scenarios,
                    seed=42 + s,
                )
                m_pits = _simulate_nominal_stints(
                    mc,
                    team=team,
                    start_compound=comp,
                    total_laps=args.laps,
                    pit_loss_s=pit_loss_s,
                    track_temp=args.temp,
                )
                total_cases += 1
                if len(m_pits) == len(h_pits):
                    same_stop_count += 1
                if h_pits and m_pits:
                    diff = m_pits[0][0] - h_pits[0][0]
                    mc_first_laps.append(m_pits[0][0])
                    team_abs_diffs.append(abs(diff))
                    abs_diffs_first.append(abs(diff))
                    signed_diffs_first.append(diff)
                    diffs_by_compound[comp].append(abs(diff))

                    for (hl, _), (ml, _) in zip(h_pits, m_pits, strict=False):
                        abs_diffs_all.append(abs(ml - hl))

            h_str = ", ".join(f"L{lap}->{c[0].upper()}" for lap, c in h_pits) or "nenhuma"
            mc_mean = statistics.mean(mc_first_laps) if mc_first_laps else float("nan")
            diff_mean = statistics.mean(team_abs_diffs) if team_abs_diffs else float("nan")
            print(f"{team:<14} {aggr:>5.2f} {h_str:<24} {mc_mean:>19.2f} {diff_mean:>13.2f}v")

    print("\n" + "=" * 96)
    print("RESUMO GERAL (1ª parada — todas as 10 equipes x 3 compostos x seeds):")
    print(f"  Divergência absoluta média : {statistics.mean(abs_diffs_first):.2f} voltas")
    print(f"  Desvio-padrão (|diff|)     : {statistics.stdev(abs_diffs_first):.2f} voltas")
    print(f"  Mediana (|diff|)           : {statistics.median(abs_diffs_first):.2f} voltas")
    print(f"  Mín / Máx (|diff|)         : {min(abs_diffs_first)} / {max(abs_diffs_first)} voltas")
    print(f"  Viés médio com sinal (MC-H): {statistics.mean(signed_diffs_first):+.2f} voltas")
    same_pct = same_stop_count / total_cases * 100
    print(f"  Mesma qtde de paradas      : {same_stop_count}/{total_cases} ({same_pct:.1f}%)")
    print(
        f"  Divergência média (todas paradas pareadas): {statistics.mean(abs_diffs_all):.2f} voltas"
    )
    print("\nPor composto inicial (|diff| média da 1ª parada):")
    for comp in compounds:
        vals = diffs_by_compound[comp]
        print(f"  {comp.upper():<7}: {statistics.mean(vals):.2f} voltas (max={max(vals)})")


if __name__ == "__main__":
    main()
