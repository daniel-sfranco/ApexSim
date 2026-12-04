"""Script reproduzível do experimento de validação de Física, Clima e Eventos em Interlagos.

Executa 100 corridas completas em Interlagos (58 voltas, 20 pilotos, 35,0 °C, largada seca,
com uma semente determinística por corrida — de 2024 na primeira até 2123 na última) no `RaceEngine` integrado à física, ao clima dinâmico por cadeia de Markov
e ao otimizador de estratégia Monte Carlo, salvando automaticamente o resumo em
`resultados_experimento_interlagos.txt` e o gráfico em `validacao_mapa_calor_motor_completo.png`.

Uso (a partir da raiz do repositório):
    backend/.venv/bin/python notebooks/fisica-e-eventos/executar_experimentos_interlagos.py

Opções:
    --races N        Número de corridas simuladas (padrão: 100)
    --seed-start S   Semente inicial (padrão: 2024)
    --workers W      Número de processos paralelos (padrão: CPU count)
    --txt PATH       Caminho do arquivo .txt de resultados (padrão: resultados_experimento_interlagos.txt)
    --no-txt         Não salva o arquivo .txt de resultados
    --no-plot        Não regenera `validacao_mapa_calor_motor_completo.png`
    --json PATH      Salva o resumo agregado em JSON
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
TRACK_PATH = REPO_ROOT / "track_maps" / "interlagos.json"
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_HEATMAP_PATH = SCRIPT_DIR / "validacao_mapa_calor_motor_completo.png"
DEFAULT_TXT_PATH = SCRIPT_DIR / "resultados_experimento_interlagos.txt"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sim.engine import RaceEngine
from sim.events import (
    BASE_INCIDENT_INTENSITY_PER_M,
    RaceIncident,
    build_track_risk_profile,
)
from sim.run import montar_grid_inicial
from sim.track import TrackMap

N_LAPS = 58
N_DRIVERS = 20
TRACK_TEMP_C = 35.0


@dataclass(frozen=True)
class RaceMetrics:
    seed: int
    had_rain: bool
    wet_laps: int
    sc_deployments: int
    vsc_deployments: int
    pit_stops: int
    retirements: int
    incidents: list[dict[str, Any]]


def _run_single_race(seed: int) -> RaceMetrics:
    """Executa uma corrida completa no `RaceEngine` com clima dinâmico para uma semente fixa."""
    track = TrackMap.load(TRACK_PATH)
    state = montar_grid_inicial(track_length=track.length_m)
    state.total_laps = N_LAPS

    engine = RaceEngine(
        race_state=state,
        track_length=track.length_m,
        seed=seed,
        weather="DRY",
        track_temp=TRACK_TEMP_C,
        track_map=track,
        dynamic_weather=True,
    )

    recorded_incidents: list[dict[str, Any]] = []
    original_apply = engine._apply_incident

    def _capture_incident(incident: RaceIncident) -> None:
        recorded_incidents.append(
            {
                "distance_m": incident.distance_m,
                "is_braking_zone": incident.is_braking_zone,
                "severity": incident.severity,
                "runoff": incident.runoff,
                "corner_name": incident.corner_name,
                "consequence": incident.consequence,
                "caused_retirement": incident.caused_retirement,
                "weather": engine.incident_weather,
            }
        )
        original_apply(incident)

    engine._apply_incident = _capture_incident  # type: ignore[method-assign]

    had_rain = False
    wet_laps = 0
    last_lap = 0
    while not engine.state.is_finished:
        engine.step_tick()
        if engine.weather_simulator.current_state != "seco":
            had_rain = True
        if engine.state.current_lap > last_lap:
            last_lap = engine.state.current_lap
            if engine.weather_simulator.current_state != "seco":
                wet_laps += 1

    pit_stops = sum(
        1 for ev in engine.pending_events if ev.get("event_type") == "PIT_STOP"
    )
    retirements = sum(1 for d in engine.state.drivers.values() if d.is_retired)

    return RaceMetrics(
        seed=seed,
        had_rain=had_rain,
        wet_laps=wet_laps,
        sc_deployments=engine.race_control.sc_deployments,
        vsc_deployments=engine.race_control.vsc_deployments,
        pit_stops=pit_stops,
        retirements=retirements,
        incidents=recorded_incidents,
    )


def run_experiment(n_races: int, seed_start: int, *, workers: int) -> list[RaceMetrics]:
    """Executa `n_races` corridas determinísticas em Interlagos no motor integrado."""
    seeds = [seed_start + i for i in range(n_races)]
    if workers <= 1:
        return [_run_single_race(s) for s in seeds]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(_run_single_race, seeds))


def summarize(races: list[RaceMetrics]) -> dict[str, Any]:
    """Agrega as estatísticas consolidadas das corridas simuladas."""
    n = len(races)
    all_incs = [inc for r in races for inc in r.incidents]
    total_inc = len(all_incs)
    braking_inc = sum(1 for i in all_incs if i["is_braking_zone"])
    non_braking_inc = total_inc - braking_inc

    def _runoff_breakdown(runoff: str) -> dict[str, Any]:
        subset = [i for i in all_incs if i["runoff"] == runoff]
        cnt = len(subset)
        sc = sum(1 for i in subset if i["consequence"] == "SC")
        vsc = sum(1 for i in subset if i["consequence"] == "VSC")
        tl = sum(1 for i in subset if i["consequence"] == "TIME_LOSS")
        return {
            "total": cnt,
            "sc": sc,
            "vsc": vsc,
            "time_loss": tl,
            "pct_sc": (100.0 * sc / cnt) if cnt else 0.0,
            "pct_vsc": (100.0 * vsc / cnt) if cnt else 0.0,
            "pct_time_loss": (100.0 * tl / cnt) if cnt else 0.0,
            "pct_delay_or_vsc": (100.0 * (tl + vsc) / cnt) if cnt else 0.0,
        }

    corner_counts = Counter(
        i["corner_name"] for i in all_incs if i["is_braking_zone"] and i["corner_name"]
    )
    rainy_races = [r for r in races if r.had_rain]
    dry_races = [r for r in races if not r.had_rain]
    total_wet_laps = sum(r.wet_laps for r in races)
    total_dry_laps = n * N_LAPS - total_wet_laps
    wet_lap_incs = sum(1 for i in all_incs if i.get("weather", "seco") != "seco")
    dry_lap_incs = total_inc - wet_lap_incs

    return {
        "n_races": n,
        "dry_races": len(dry_races),
        "rainy_races": len(rainy_races),
        "total_dry_laps": total_dry_laps,
        "total_wet_laps": total_wet_laps,
        "dry_lap_incidents": dry_lap_incs,
        "wet_lap_incidents": wet_lap_incs,
        "incidents_per_dry_lap": dry_lap_incs / total_dry_laps
        if total_dry_laps
        else 0.0,
        "incidents_per_wet_lap": wet_lap_incs / total_wet_laps
        if total_wet_laps
        else 0.0,
        "total_incidents": total_inc,
        "incidents_per_race": total_inc / n if n else 0.0,
        "braking_incidents": braking_inc,
        "pct_braking": (100.0 * braking_inc / total_inc) if total_inc else 0.0,
        "non_braking_incidents": non_braking_inc,
        "pct_non_braking": (100.0 * non_braking_inc / total_inc) if total_inc else 0.0,
        "runoff_asfalto": _runoff_breakdown("asfalto"),
        "runoff_brita": _runoff_breakdown("brita"),
        "sc_per_race": sum(r.sc_deployments for r in races) / n if n else 0.0,
        "vsc_per_race": sum(r.vsc_deployments for r in races) / n if n else 0.0,
        "pit_stops_per_race": sum(r.pit_stops for r in races) / n if n else 0.0,
        "retirements_per_race": sum(r.retirements for r in races) / n if n else 0.0,
        "corners": dict(corner_counts),
        "dry_pit_stops_per_race": (
            sum(r.pit_stops for r in dry_races) / len(dry_races) if dry_races else 0.0
        ),
        "rainy_pit_stops_per_race": (
            sum(r.pit_stops for r in rainy_races) / len(rainy_races)
            if rainy_races
            else 0.0
        ),
    }


def generate_heatmap(races: list[RaceMetrics], output_path: Path) -> None:
    """Gera o mapa de calor espacial dos incidentes em Interlagos."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.collections import LineCollection

    track = TrackMap.load(TRACK_PATH)
    all_incs = [inc for r in races for inc in r.incidents]
    braking_ratio = (
        sum(1 for i in all_incs if i["is_braking_zone"]) / len(all_incs)
        if all_incs
        else 0.0
    )

    pts = track.points
    px = np.array([p["x"] for p in pts])
    py = np.array([p["y"] for p in pts])
    pd = np.array([p["distance_m"] for p in pts])

    px_loop = np.append(px, px[0])
    py_loop = np.append(py, py[0])
    pd_loop = np.append(pd, float(track.length_m))

    seg_mid_d = 0.5 * (pd_loop[:-1] + pd_loop[1:])
    inc_d = np.array([i["distance_m"] for i in all_incs])
    diff = np.abs(seg_mid_d[:, None] - inc_d[None, :])
    diff = np.minimum(diff, track.length_m - diff)
    density = np.sum(np.exp(-0.5 * (diff / 45.0) ** 2), axis=1)
    density_norm = density / density.max() if density.max() > 0 else density

    points_2d = np.array([px_loop, py_loop]).T.reshape(-1, 1, 2)
    segments_2d = np.concatenate([points_2d[:-1], points_2d[1:]], axis=1)

    fig, ax_heat = plt.subplots(figsize=(8.6, 6.4))
    ax_heat.plot(
        px_loop, py_loop, color="#222222", lw=9, solid_capstyle="round", zorder=1
    )
    lc = LineCollection(
        segments_2d, cmap="inferno", norm=plt.Normalize(0.0, 1.0), lw=6.5, zorder=2
    )
    lc.set_array(density_norm)
    ax_heat.add_collection(lc)

    cbar = fig.colorbar(lc, ax=ax_heat, location="left", fraction=0.045, pad=0.03)
    cbar.set_label("Frequência relativa de batidas (0 = baixa, 1 = pico)", fontsize=9.5)
    cbar.set_ticks([0.08, 0.45, 0.88])
    cbar.set_ticklabels(
        ["0,1\n(Retas)", "0,5\n(Freada média)", "0,9\n(Freada forte)"], fontsize=8.5
    )

    offsets = {
        "S do Senna": (55, -90),
        "Descida do Lago": (165, -25),
        "Pinheirinho": (-155, -25),
        "Bico de Pato": (-150, 48),
        "Junção": (125, 58),
    }
    for seg in build_track_risk_profile(track):
        if seg.is_braking_zone and seg.corner_name:
            mid_d = 0.5 * (seg.start_m + seg.end_m)
            cx = float(np.interp(mid_d, pd_loop, px_loop))
            cy = float(np.interp(mid_d, pd_loop, py_loop))
            dx, dy = offsets.get(seg.corner_name, (50, 30))
            if seg.severity == "alta":
                sub_txt = "Freada forte"
                fc_box, ec_box = "#fff0f0", "#c0392b"
            else:
                sub_txt = "Freada média"
                fc_box, ec_box = "#fff8e1", "#e67e22"
            ax_heat.annotate(
                f"{seg.corner_name}\n({sub_txt})",
                xy=(cx, cy),
                xytext=(cx + dx, cy + dy),
                fontsize=8.2,
                fontweight="bold",
                bbox={
                    "boxstyle": "round,pad=0.28",
                    "fc": fc_box,
                    "ec": ec_box,
                    "lw": 1.1,
                    "alpha": 0.95,
                },
                arrowprops={"arrowstyle": "->", "color": "black", "lw": 1.0},
                ha="center",
                zorder=5,
            )

    ax_heat.set_title(
        f"Onde Ocorrem os Incidentes em Interlagos — Motor Completo ({braking_ratio:.0%} nas curvas)",
        fontsize=11.5,
        fontweight="bold",
    )
    ax_heat.set_aspect("equal")
    ax_heat.margins(x=0.42, y=0.22)
    ax_heat.axis("off")

    plt.tight_layout()
    plt.savefig(output_path, dpi=130, bbox_inches="tight")
    plt.close(fig)


def format_summary(s: dict[str, Any], *, seed_start: int) -> str:
    """Formata o resumo consolidado para exibição no terminal e gravação em `.txt`."""
    seed_end = seed_start + s["n_races"] - 1
    lines = [
        "Experimento de Validação — Física, Clima e Eventos (Interlagos)",
        (
            f"Configuração: {s['n_races']} corridas | {N_LAPS} voltas | {N_DRIVERS} pilotos | "
            f"track_temp={TRACK_TEMP_C:.1f} °C | dynamic_weather=True | "
            f"sementes sequenciais: {seed_start} (1ª) a {seed_end} (última)"
        ),
        f"Parâmetro ativo em sim/events.py: BASE_INCIDENT_INTENSITY_PER_M = {BASE_INCIDENT_INTENSITY_PER_M:.1e} /m",
        "",
    ]
    rows = [
        ("Corridas com transição de chuva", f"{s['rainy_races']} / {s['n_races']}"),
        (
            "Total de incidentes (média/corrida)",
            f"{s['total_incidents']} ({s['incidents_per_race']:.2f})",
        ),
        (
            "Incidentes nas 5 zonas de frenagem",
            f"{s['braking_incidents']} ({s['pct_braking']:.1f}%)",
        ),
        (
            "Incidentes fora de frenagem",
            f"{s['non_braking_incidents']} ({s['pct_non_braking']:.1f}%)",
        ),
        (
            "Escape de asfalto -> Atraso ou VSC",
            f"{s['runoff_asfalto']['pct_delay_or_vsc']:.1f}%",
        ),
        ("Escape de asfalto -> Safety Car", f"{s['runoff_asfalto']['pct_sc']:.1f}%"),
        ("Escape de brita -> Safety Car", f"{s['runoff_brita']['pct_sc']:.1f}%"),
        (
            "Média de Safety Car / VSC por corrida",
            f"{s['sc_per_race']:.2f} / {s['vsc_per_race']:.2f}",
        ),
        (
            "Média de pit stops / corrida",
            f"{s['pit_stops_per_race']:.1f} ({s['pit_stops_per_race'] / N_DRIVERS:.2f}/piloto)",
        ),
        ("Média de abandonos (DNF) / corrida", f"{s['retirements_per_race']:.2f}"),
    ]
    for label, value in rows:
        lines.append(f"  {label:<40}: {value}")

    lines.append("")
    lines.append("Distribuição por zona de frenagem em Interlagos:")
    for corner in [
        "S do Senna",
        "Descida do Lago",
        "Bico de Pato",
        "Pinheirinho",
        "Junção",
    ]:
        cnt = s["corners"].get(corner, 0)
        pct = 100.0 * cnt / s["total_incidents"] if s["total_incidents"] else 0.0
        lines.append(f"  - {corner:<18}: {cnt:3d} ({pct:4.1f}%)")

    lines.append("")
    lines.append("Efeito da chuva (seco vs. úmido/molhado):")
    if s["total_wet_laps"] > 0 and s["incidents_per_dry_lap"] > 0:
        ratio = s["incidents_per_wet_lap"] / s["incidents_per_dry_lap"]
        lines.append(
            f"  - Taxa por volta    : {s['incidents_per_dry_lap']:.3f} inc/volta seca "
            f"({s['dry_lap_incidents']}/{s['total_dry_laps']}) vs. "
            f"{s['incidents_per_wet_lap']:.3f} inc/volta molhada "
            f"({s['wet_lap_incidents']}/{s['total_wet_laps']}) [{ratio:.2f}x]"
        )
    lines.append(
        f"  - Pit stops/corrida : {s['dry_pit_stops_per_race']:.1f} (secas, n={s['dry_races']}) "
        f"vs. {s['rainy_pit_stops_per_race']:.1f} (chuva, n={s['rainy_races']})"
    )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Executa o experimento de 100 corridas no motor integrado em Interlagos."
    )
    parser.add_argument(
        "--races", type=int, default=100, help="Número de corridas (padrão: 100)"
    )
    parser.add_argument(
        "--seed-start", type=int, default=2024, help="Semente inicial (padrão: 2024)"
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=min(8, os.cpu_count() or 1),
        help="Processos paralelos",
    )
    parser.add_argument(
        "--txt",
        type=Path,
        default=DEFAULT_TXT_PATH,
        help="Caminho do arquivo .txt de resultados (padrão: resultados_experimento_interlagos.txt)",
    )
    parser.add_argument(
        "--no-txt",
        action="store_true",
        help="Não salva o arquivo .txt de resultados",
    )
    parser.add_argument(
        "--no-plot",
        action="store_true",
        help="Não regenera validacao_mapa_calor_motor_completo.png",
    )
    parser.add_argument(
        "--json", type=Path, default=None, help="Salva resumo JSON no caminho dado"
    )
    args = parser.parse_args()

    t0 = time.perf_counter()
    print(
        f"Executando {args.races} corridas em Interlagos no motor completo com clima dinâmico "
        f"({args.workers} workers)..."
    )
    races = run_experiment(args.races, args.seed_start, workers=args.workers)
    summary = summarize(races)
    report_txt = format_summary(summary, seed_start=args.seed_start)
    print("\n" + report_txt, end="")

    if not args.no_txt:
        args.txt.write_text(report_txt, encoding="utf-8")
        print(f"\nResumo salvo em: {args.txt}")

    if not args.no_plot:
        generate_heatmap(races, DEFAULT_HEATMAP_PATH)
        print(f"\nMapa de calor salvo em: {DEFAULT_HEATMAP_PATH}")

    if args.json is not None:
        payload = {
            "config": {
                "circuit": "interlagos",
                "n_races": args.races,
                "n_laps": N_LAPS,
                "n_drivers": N_DRIVERS,
                "track_temp_c": TRACK_TEMP_C,
                "seed_start": args.seed_start,
                "dynamic_weather": True,
                "base_incident_intensity_per_m": BASE_INCIDENT_INTENSITY_PER_M,
            },
            "results": summary,
        }
        args.json.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"Resumo JSON salvo em: {args.json}")

    print(f"\nTempo total de execução: {time.perf_counter() - t0:.1f} s")


if __name__ == "__main__":
    main()
