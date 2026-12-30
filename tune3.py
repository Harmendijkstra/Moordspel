"""Zoekt per spelersaantal het startgoud en de ontsnapronde bij een gewenste
kans op een gelukte roof, bijvoorbeeld 15%, 20% en 25% voor drie niveaus.

Werkwijze:
1. Voorronde: alle combinaties van goud en ontsnapronde met weinig spellen.
2. Eindronde: per doel de beste combinaties opnieuw, met veel spellen en
   andere toevalsgetallen, zodat de uitkomst niet geflatteerd is.

Voorbeelden:
    python tune3.py
    python tune3.py --players 6 7 8 --targets 15 20 25
    python tune3.py --gold -6 10 --escape -1 2 --games 2000
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import statistics
import time
from multiprocessing import Pool

import simulation3 as sim

TACTICS = {"rustig": ("need", 0, 0), "blind": ("need", 9, 0)}
ENDINGS = ("gepakt", "voorkomen", "buit")


def play(task):
    """Speelt een instelling met een tactiek en geeft de uitkomsten in procenten."""
    players, gold, escape, wait, tactic, games, seed = task
    plan, guess, all_in = TACTICS[tactic]
    config = sim.GameConfig(
        players,
        elite_gold=gold,
        escape_round=escape,
        wrong_guess_wait=wait,
        steal_plan=plan,
        thief_guess=guess,
        thief_all_in=all_in,
    )
    thieves = sim.RULES[players][0]
    counts = dict.fromkeys(ENDINGS, 0)
    thief_points = elite_points = 0
    rounds = []
    for trial in range(games):
        result = sim.run_game(config, seed + players * 100_000 + trial)
        if result.ending in counts:
            counts[result.ending] += 1
        if result.decided_round:
            rounds.append(result.decided_round)
        thief, elite = sim.points(result, config)
        thief_points += thief
        elite_points += elite
    stats = {ending: round(100 * counts[ending] / games, 1) for ending in ENDINGS}
    stats["punten_dief"] = round(thief_points / thieves / games, 2)
    stats["punten_elite"] = round(elite_points / (players - thieves) / games, 2)
    stats["ronde"] = statistics.median(rounds) if rounds else None
    return task, stats


def measure(pool, cells, tactics, games, seed, label):
    tasks = [(*cell, tactic, games, seed) for cell in cells for tactic in tactics]
    tasks.sort(key=lambda task: -task[0])
    rows = {cell: {} for cell in cells}
    start = time.time()
    for done, (task, stats) in enumerate(pool.imap_unordered(play, tasks), 1):
        rows[task[:4]][task[4]] = stats
        print(
            f"\r{label}: {done}/{len(tasks)} runs van {games} spellen, "
            f"{time.time() - start:.0f} s",
            end="",
            flush=True,
        )
    print()
    return rows


def loot(row):
    """De kans op een gelukte roof bij de tactiek die de dieven het meest oplevert."""
    return max(stats["buit"] for stats in row.values())


def change(cell):
    players, gold, escape, _ = cell
    return abs(gold - sim.RULES[players][2]) + 3 * abs(escape - sim.ESCAPE_ROUND[players])


def closest(rows, players, target, top):
    cells = [cell for cell in rows if cell[0] == players]
    cells.sort(key=lambda cell: (abs(loot(rows[cell]) - target), change(cell)))
    return cells[:top]


def as_record(cell, row):
    players, gold, escape, wait = cell
    return {
        "spelers": players,
        "goud": gold,
        "ontsnapronde": escape,
        "wachten": wait,
        "gelukt": loot(row),
        "tactieken": row,
    }


def describe(cell, row):
    _, gold, escape, wait = cell
    parts = [
        f"{name} {stats['gepakt']:.0f}/{stats['voorkomen']:.0f}/{stats['buit']:.0f}"
        f" dief {stats['punten_dief']:.2f} elite {stats['punten_elite']:.2f}"
        for name, stats in row.items()
    ]
    best = max(row.values(), key=lambda stats: stats["buit"])
    return (
        f"goud {gold:2d}, ontsnapronde {escape}, wachten {wait} -> "
        f"gelukt {loot(row):4.1f}% | " + " | ".join(parts) + f" | ronde {best['ronde']}"
    )


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--players", type=int, nargs="+", default=list(sim.RULES))
    parser.add_argument("--targets", type=float, nargs="+", default=[15, 20, 25], help="Gewenste kans op een gelukte roof, in procenten.")
    parser.add_argument("--gold", type=int, nargs=2, default=[-4, 6], metavar=("VAN", "TOT"), help="Startgoud ten opzichte van de huidige regels.")
    parser.add_argument("--gold-step", type=int, default=1)
    parser.add_argument("--escape", type=int, nargs=2, default=[-1, 1], metavar=("VAN", "TOT"), help="Ontsnapronde ten opzichte van de huidige regels.")
    parser.add_argument("--wait", type=int, nargs="+", default=[2], help="Rondes wachten na een foute poging, bijvoorbeeld 2 3.")
    parser.add_argument("--tactic", choices=["beste", *TACTICS], default="beste", help="beste = de hoogste kans van rustig puzzelen en blind gokken.")
    parser.add_argument("--screen-games", type=int, default=200, help="Spellen per instelling in de voorronde; 0 slaat de voorronde over.")
    parser.add_argument("--games", type=int, default=1000, help="Spellen per instelling in de eindronde.")
    parser.add_argument("--top", type=int, default=3, help="Aantal instellingen per doel dat doorgaat en getoond wordt.")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--json", type=str, default="tune3-results.json", help="Een losse bestandsnaam komt in de map results.")
    return parser.parse_args()


def main():
    args = parse_args()
    tactics = list(TACTICS) if args.tactic == "beste" else [args.tactic]
    cells = []
    for players in args.players:
        base_gold, base_escape = sim.RULES[players][2], sim.ESCAPE_ROUND[players]
        golds = [gold for gold in range(base_gold + args.gold[0], base_gold + args.gold[1] + 1, args.gold_step) if gold >= 2]
        escapes = [escape for escape in range(base_escape + args.escape[0], base_escape + args.escape[1] + 1) if escape >= 2]
        cells += itertools.product([players], golds, escapes, args.wait)
    print(f"{len(cells)} instellingen, tactiek: {', '.join(tactics)}, {args.jobs} processen")

    report = {"instellingen": vars(args), "voorronde": [], "eindronde": [], "keuze": {}}
    with Pool(args.jobs) as pool:
        if args.screen_games > 0:
            screen = measure(pool, cells, tactics, args.screen_games, args.seed, "voorronde")
            report["voorronde"] = [as_record(cell, row) for cell, row in screen.items()]
            finalists = sorted(
                {cell for players in args.players for target in args.targets for cell in closest(screen, players, target, args.top)}
            )
        else:
            finalists = cells
        final = measure(pool, finalists, tactics, args.games, args.seed + 50_000_000, "eindronde")
    report["eindronde"] = [as_record(cell, row) for cell, row in final.items()]

    print("\nPer tactiek: gepakt/voorkomen/gelukt in procenten, punten per dief en per elite.")
    for players in args.players:
        print(f"\n{players} spelers (nu: {sim.RULES[players][2]} goud, ontsnapronde {sim.ESCAPE_ROUND[players]})")
        report["keuze"][str(players)] = {}
        for target in args.targets:
            best = closest(final, players, target, args.top)
            report["keuze"][str(players)][f"{target:g}"] = [as_record(cell, final[cell]) for cell in best]
            for index, cell in enumerate(best):
                label = f"doel {target:g}%:" if index == 0 else ""
                print(f"  {label:10s} {describe(cell, final[cell])}")
    target = sim.result_path(args.json)
    with open(target, "w", encoding="utf-8") as output:
        json.dump(report, output, indent=2, ensure_ascii=False)
    print(f"\nAlles staat in {target}")


if __name__ == "__main__":
    main()
