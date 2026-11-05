import random, math, statistics
from collections import defaultdict

def rolcheck_cost(round_num):
    return {1:3, 2:2, 3:1}.get(round_num, 0)

def unmask_rewards(D):
    return [3 + 2*(D-k) for k in range(1, D+1)]

class Player:
    def __init__(self, pid, is_dief):
        self.pid = pid
        self.is_dief = is_dief
        self.gold = 0
        self.digital = 0
        self.real_items = set()
        self.real_loc = None
        self.own_stolen_item = None
        self.stolen_used = False
        # personal knowledge, only really used for dieven (elites share a pool instead)
        self.resolved_excluded = set()
        self.resolved_stolen = set()
        self.tentative = {}          # item_id -> source_pid (unverified, from plain ondervragen)
        self.known_locs = set()      # locations are never lied about -> always confirmed
        self.known_roles = {}
        self.claimed_location = False
        self.claimed_items = set()


def run_game(n, verbose=False, max_rounds=80):
    D = max(2, n // 3)
    E = n - D
    kamer_max = 2 if n == 4 else 3
    total_items = n + D
    total_locs = n + 1
    item_ids = list(range(total_items))
    loc_ids = list(range(total_locs))
    stolen_items = set(random.sample(item_ids, D))
    non_stolen = [i for i in item_ids if i not in stolen_items]
    random.shuffle(non_stolen)
    true_location = random.choice(loc_ids)
    non_locs = [l for l in loc_ids if l != true_location]
    random.shuffle(non_locs)

    startgoud_dief = D
    startgoud_elite = 2*D + math.ceil(E/2) + 2

    players = []
    dief_ids = random.sample(range(n), D)
    for pid in range(n):
        p = Player(pid, pid in dief_ids)
        p.gold = startgoud_dief if p.is_dief else startgoud_elite
        players.append(p)

    it_pool = non_stolen[:]
    for p in players:
        p.real_items = {it_pool.pop()}
    loc_pool = non_locs[:]
    for p in players:
        p.real_loc = loc_pool.pop()

    stolen_list = list(stolen_items)
    random.shuffle(stolen_list)
    for i, pid in enumerate(dief_ids):
        players[pid].own_stolen_item = stolen_list[i]

    # shared elite pool (elites honestly pool everything with each other)
    e_resolved_excl = set()
    e_resolved_stolen = set()
    e_tentative = {}
    e_locs = set()
    e_roles = {}

    for p in players:
        if p.is_dief:
            p.resolved_excluded |= p.real_items
            p.known_locs.add(p.real_loc)
        else:
            e_resolved_excl |= p.real_items
            e_locs.add(p.real_loc)

    public_unmasked = set()
    public_facts_released = False

    stats = {
        'blocked_actions': 0, 'total_actions': 0,
        'rolchecks_early_on_elite': 0, 'rolchecks_early_total': 0,
        'rolchecks_total': 0,
        'dief_verklik_attempts': 0, 'dief_verklik_success': 0,
        'dieven_unmasked_attempts': 0, 'dieven_unmask_success': 0,
        'elite_guess_attempts': 0, 'elite_guess_fail': 0,
        'dwing_used': 0, 'ondervragen_used': 0, 'lies_caught': 0,
        'min_gold_ever': min(p.gold for p in players),
        'winner': None, 'rounds': 0,
    }

    def resolved_excl(p):
        return e_resolved_excl if not p.is_dief else p.resolved_excluded
    def resolved_stolen(p):
        return e_resolved_stolen if not p.is_dief else p.resolved_stolen
    def tentative(p):
        return e_tentative if not p.is_dief else p.tentative
    def loc_known(p):
        return e_locs if not p.is_dief else p.known_locs
    def roles_known(p):
        return e_roles if not p.is_dief else p.known_roles

    def auto_complete(r_excl, r_stolen):
        """Zodra alle echte kaarten of alle gestolen voorwerpen gevonden zijn,
        volgt de rest vanzelf (geen aparte bezit-toewijzing per kaart nodig)."""
        if len(r_excl) >= n and len(r_stolen) < D:
            for it in item_ids:
                if it not in r_excl:
                    r_stolen.add(it)
        elif len(r_stolen) >= D and len(r_excl) < n:
            for it in item_ids:
                if it not in r_stolen:
                    r_excl.add(it)

    round_num = 0
    game_over = False
    seating = list(range(n))
    random.shuffle(seating)  # vaste stoelvolgorde voor het hele spel

    def compute_preferred(p):
        """Met wie wil deze speler het liefst in een kamer zitten deze ronde?"""
        tent = tentative(p)
        if tent:
            return random.choice(list(tent.values()))
        known_roles = roles_known(p)
        unidentified = [o for o in range(n) if o != p.pid and o not in known_roles]
        rc_cost = rolcheck_cost(round_num + 1)
        if unidentified and (rc_cost == 0 or p.gold >= rc_cost):
            return random.choice(unidentified)
        return None

    def form_rooms(preferred):
        order = seating[:]
        random.shuffle(order)
        placed = set()
        rooms = []
        for pid in order:
            if pid in placed:
                continue
            room = [pid]
            placed.add(pid)
            pref = preferred.get(pid)
            if pref is not None and pref not in placed:
                room.append(pref)
                placed.add(pref)
                while len(room) < kamer_max:
                    extra = preferred.get(pref)
                    if extra is not None and extra not in placed:
                        room.append(extra)
                        placed.add(extra)
                    else:
                        break
            rooms.append(room)
        # kleine kamers (van 1 persoon) samenvoegen met een kamer die nog plek heeft
        i = 0
        while i < len(rooms):
            if len(rooms[i]) < 2:
                merged = False
                for j in range(len(rooms)):
                    if j != i and len(rooms[j]) < kamer_max:
                        rooms[j].extend(rooms[i])
                        rooms.pop(i)
                        merged = True
                        break
                if not merged:
                    i += 1
            else:
                i += 1
        return rooms

    while not game_over and round_num < max_rounds:
        round_num += 1
        preferred = {p.pid: compute_preferred(p) for p in players}
        rooms = form_rooms(preferred)

        for room in rooms:
            if len(room) < 2:
                continue
            for pid in room:
                p = players[pid]
                others = [o for o in room if o != pid]
                stats['total_actions'] += 1

                if p.is_dief and not p.stolen_used:
                    action, target = 'stelen', random.choice(others)
                else:
                    tent = tentative(p)
                    verify_candidates = [(it, src) for it, src in tent.items() if src in others]
                    known_roles = roles_known(p)
                    unidentified_here = [o for o in others if o not in known_roles]
                    r_excl, r_stolen = resolved_excl(p), resolved_stolen(p)
                    total_known = len(r_excl) + len(r_stolen) + len(tent)
                    remaining_unknown = total_items - total_known
                    rc_cost = rolcheck_cost(round_num)

                    if verify_candidates and p.gold >= 1:
                        item, src = random.choice(verify_candidates)
                        action, target = 'dwing_verify', src
                        _verify_item = item
                    else:
                        w = {}
                        if unidentified_here and (rc_cost == 0 or p.gold >= rc_cost):
                            w['rolcheck'] = 0.02 if round_num < 4 else 0.55
                        going_all_in = remaining_unknown <= 3 and p.gold >= remaining_unknown + 2
                        w['dwing_fresh'] = 0.55 if going_all_in else 0.05
                        if (not p.is_dief):
                            target_has_gold = any(players[o].gold > 0 for o in others)
                            if target_has_gold:
                                w['belasting'] = 0.10
                        w['ondervragen'] = 0.15 if going_all_in else 0.55
                        if p.gold < 1:
                            w.pop('dwing_fresh', None)
                        total_w = sum(w.values())
                        r = random.uniform(0, total_w)
                        acc = 0
                        action = 'ondervragen'
                        for k, v in w.items():
                            acc += v
                            if r <= acc:
                                action = k
                                break
                        target = random.choice(others)

                if action == 'stelen':
                    amt = min(2, players[target].gold)
                    players[target].gold -= amt
                    p.gold += amt
                    p.stolen_used = True
                    # stelen is voor iedereen in de kamer zichtbaar -> de steler is nu bekend als dief
                    for witness_pid in room:
                        if witness_pid == p.pid:
                            continue
                        w = players[witness_pid]
                        roles_known(w)[p.pid] = 'dief'

                elif action == 'belasting':
                    amt = min(1, players[target].gold)
                    players[target].gold -= amt
                    p.gold += amt

                elif action == 'rolcheck':
                    cost = rolcheck_cost(round_num)
                    if p.gold >= cost:
                        p.gold -= cost
                        players[target].gold += cost
                        role = 'dief' if players[target].is_dief else 'elite'
                        roles_known(p)[target] = role
                        stats['rolchecks_total'] += 1
                        if round_num <= 3:
                            stats['rolchecks_early_total'] += 1
                            if role == 'elite':
                                stats['rolchecks_early_on_elite'] += 1
                    else:
                        stats['blocked_actions'] += 1

                elif action == 'dwing_verify':
                    tgt = players[target]
                    p.gold -= 1
                    tgt.gold += 1
                    real_match = _verify_item in tgt.real_items
                    tent = tentative(p)
                    del tent[_verify_item]
                    if real_match:
                        resolved_excl(p).add(_verify_item)
                    else:
                        resolved_stolen(p).add(_verify_item)
                        stats['lies_caught'] += 1
                    auto_complete(resolved_excl(p), resolved_stolen(p))
                    stats['dwing_used'] += 1

                elif action in ('dwing_fresh', 'ondervragen'):
                    tgt = players[target]
                    r_excl, r_stolen, tent = resolved_excl(p), resolved_stolen(p), tentative(p)
                    known_items_set = r_excl | r_stolen | set(tent.keys())
                    unknown_items = [x for x in item_ids if x not in known_items_set]
                    known_lc = loc_known(p)
                    unknown_locs = [x for x in loc_ids if x not in known_lc]
                    ask_item = random.choice(unknown_items) if unknown_items else random.choice(item_ids)
                    ask_loc = random.choice(unknown_locs) if unknown_locs else random.choice(loc_ids)

                    if action == 'dwing_fresh':
                        p.gold -= 1
                        tgt.gold += 1
                        stats['dwing_used'] += 1
                    else:
                        stats['ondervragen_used'] += 1

                    real_item_match = ask_item in tgt.real_items
                    real_loc_match = (ask_loc == tgt.real_loc)
                    vals_match = tgt.is_dief and (ask_item == tgt.own_stolen_item) and action == 'ondervragen'

                    shown = None
                    if real_item_match or real_loc_match:
                        opts = []
                        if real_item_match: opts.append(('item', ask_item, True))
                        if real_loc_match: opts.append(('loc', ask_loc, True))
                        shown = random.choice(opts)
                    elif vals_match:
                        if random.random() < 0.85:
                            shown = ('item', ask_item, False)

                    if shown:
                        kind, val, truth = shown
                        if kind == 'loc':
                            loc_known(p).add(val)
                        else:
                            if action == 'dwing_fresh':
                                # dwing can't be lied to: only shown if real
                                r_excl.add(val)
                                auto_complete(r_excl, r_stolen)
                            else:
                                tent[val] = target

        if game_over:
            break

        info_order = list(range(n))
        random.shuffle(info_order)
        for pid in info_order:
            p = players[pid]
            if p.gold < 2:
                continue
            r_excl, r_stolen = resolved_excl(p), resolved_stolen(p)
            locs = loc_known(p)
            roles = roles_known(p)

            if not p.is_dief:
                fully_resolved = (len(r_excl) + len(r_stolen)) >= total_items
                known_dieven = {k for k, v in roles.items() if v == 'dief'}
                ready = fully_resolved and len(locs) >= n and known_dieven == set(dief_ids)
                if ready:
                    p.gold -= 2
                    stats['elite_guess_attempts'] += 1
                    guess_ok = (r_stolen == stolen_items) and (set(loc_ids) - locs == {true_location}) \
                               and (known_dieven == set(dief_ids))
                    if guess_ok:
                        game_over = True
                        stats['winner'] = 'elite'
                        stats['winner_pid'] = pid
                        break
                    else:
                        stats['elite_guess_fail'] += 1
            else:
                did_action = False
                candidates_unmask = [k for k in roles if roles[k] == 'dief' and k not in public_unmasked and k != pid]
                if candidates_unmask and not public_facts_released:
                    tgt = random.choice(candidates_unmask)
                    p.gold -= 2
                    stats['dief_verklik_attempts'] += 1
                    stats['dieven_unmasked_attempts'] += 1
                    stats['dief_verklik_success'] += 1
                    stats['dieven_unmask_success'] += 1
                    rank = len(public_unmasked)
                    rewards = unmask_rewards(D)
                    reward = rewards[rank] if rank < len(rewards) else rewards[-1]
                    p.digital += reward
                    public_unmasked.add(tgt)
                    if len(public_unmasked) == D:
                        public_facts_released = True
                    did_action = True
                if not did_action and not p.claimed_location and len(locs) >= n and not public_facts_released:
                    p.gold -= 2
                    stats['dief_verklik_attempts'] += 1
                    derived_loc = set(loc_ids) - locs
                    if derived_loc == {true_location}:
                        p.digital += 4
                        p.claimed_location = True
                        stats['dief_verklik_success'] += 1
                    did_action = True
                if not did_action and not public_facts_released:
                    if (len(r_excl) + len(r_stolen)) >= total_items:
                        candidates = [x for x in r_stolen if x != p.own_stolen_item and x not in p.claimed_items]
                        if candidates:
                            tgt_item = candidates[0]
                            p.gold -= 2
                            stats['dief_verklik_attempts'] += 1
                            p.digital += 4
                            p.claimed_items.add(tgt_item)
                            stats['dief_verklik_success'] += 1
                            did_action = True

        stats['min_gold_ever'] = min(stats['min_gold_ever'], min(pl.gold for pl in players))
        if verbose and (round_num <= 15 or round_num % 10 == 0):
            print(f"  r{round_num}: e_excl={len(e_resolved_excl)} e_stolen={len(e_resolved_stolen)} "
                  f"e_tent={len(e_tentative)} e_locs={len(e_locs)}/{n} e_roles_dief_known={sum(1 for v in e_roles.values() if v=='dief')}/{D}")

    stats['rounds'] = round_num
    if stats['winner'] != 'elite':
        stats['winner'] = 'dieven_by_timeout' if round_num >= max_rounds else 'none'

    final_dief_gold = {pid: players[pid].gold + players[pid].digital for pid in dief_ids}
    final_elite_gold = {pid: players[pid].gold for pid in range(n) if pid not in dief_ids}
    stats['final_dief_gold'] = final_dief_gold
    stats['final_elite_gold'] = final_elite_gold
    stats['dief_winner_gold'] = max(final_dief_gold.values()) if final_dief_gold else 0
    stats['n'], stats['D'], stats['E'] = n, D, E
    return stats


def main():
    random.seed(123)
    results = defaultdict(list)
    for n in [4, 5, 6, 7]:
        for trial in range(5):
            r = run_game(n)
            results[n].append(r)

    for n in [4, 5, 6, 7]:
        print(f"\n=== n={n} (D={results[n][0]['D']}, E={results[n][0]['E']}) ===")
        for i, r in enumerate(results[n]):
            print(f" game{i+1}: rounds={r['rounds']} winner={r['winner']} dief_winner_gold={r['dief_winner_gold']} "
                  f"elite_gold={list(r['final_elite_gold'].values())} min_gold_ever={r['min_gold_ever']} "
                  f"blocked={r['blocked_actions']} rolcheck_early(tot/op_elite)={r['rolchecks_early_total']}/{r['rolchecks_early_on_elite']} "
                  f"rolchecks_totaal={r['rolchecks_total']} leugens_betrapt={r['lies_caught']} "
                  f"verklik(att/succ)={r['dief_verklik_attempts']}/{r['dief_verklik_success']} "
                  f"elite_guess(att/fail)={r['elite_guess_attempts']}/{r['elite_guess_fail']}")

    print("\n=== SAMENVATTING ===")
    for n in [4, 5, 6, 7]:
        rs = results[n]
        rounds = [r['rounds'] for r in rs]
        min_golds = [r['min_gold_ever'] for r in rs]
        dief_winner_golds = [r['dief_winner_gold'] for r in rs]
        elite_all_golds = [g for r in rs for g in r['final_elite_gold'].values()]
        early_total = sum(r['rolchecks_early_total'] for r in rs)
        early_on_elite = sum(r['rolchecks_early_on_elite'] for r in rs)
        rolchecks_total = sum(r['rolchecks_total'] for r in rs)
        lies_caught = sum(r['lies_caught'] for r in rs)
        n_elite_win = sum(1 for r in rs if r['winner'] == 'elite')
        print(f"n={n}: elite-winst {n_elite_win}/5, rondes gem={statistics.mean(rounds):.1f} (min{min(rounds)}/max{max(rounds)}), "
              f"min_goud_ooit gem={statistics.mean(min_golds):.2f}, dief-winnaar goud gem={statistics.mean(dief_winner_golds):.1f}, "
              f"elite eindgoud gem={statistics.mean(elite_all_golds):.1f}, totaal rolchecks={rolchecks_total} (vroeg {early_total}, op elite {early_on_elite}), "
              f"leugens betrapt={lies_caught}")

if __name__ == "__main__":
    main()