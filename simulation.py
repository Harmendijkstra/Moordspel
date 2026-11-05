import random
import math
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import combinations


# ============================================================
# ELITES OF NOTTINGHAM - MONTE-CARLO / PARTICLE SIMULATIE
# ============================================================
#
# Deze simulator gebruikt per speler een steekproef van mogelijke complete
# spelwerelden. Een wereld bevat:
#
#   - alle gestolen voorwerpen;
#   - de echte locatie;
#   - alle dieven;
#   - de echte voorwerpkaart van iedere speler;
#   - de echte locatiekaart van iedere speler;
#   - het valse voorwerp van iedere dief.
#
# De speler houdt alleen werelden over die passen bij wat hij persoonlijk weet.
# Acties worden beoordeeld op verwachte informatiewinst en, voor dieven, op
# verwachte goudopbrengst. Dit blijft een heuristische simulatie en geen perfecte
# nabootsing van menselijke gesprekken.
#
# Standaard:
#   - 250 mogelijke werelden per speler;
#   - 10 spellen per spelersaantal;
#   - spelersaantallen 4, 5, 6 en 7.
#
# Verhoog WORLD_SAMPLES voor nauwkeuriger maar langzamer simuleren.
# ============================================================

WORLD_SAMPLES = 1500         # Betere dekking van mogelijke spelwerelden
TRIALS_PER_SIZE = 20
MAX_ROUNDS = 10
RANDOM_SEED = 123
CURRENT_TRUE_WORLD = None  # alleen voor hypothesedekking, niet als spelerskennis
CURRENT_ROUND = 0
CURRENT_GAME_ID = None
WORLD_REDUCTION_LOG = []
LOG_WORLD_REDUCTION = True
PRINT_WORLD_REDUCTION_SUMMARY = True
PRINT_LARGEST_REDUCTIONS = 15
DEBUG_FORCE_TRUE_WORLD = False
PLAYER_COUNTS = [4, 5, 6, 7, 8, 9]
REAL_ITEM_CARDS_OPTIONS = [1]  # Simuleer beide varianten

# Snelheidsinstellingen voor het kiezen van vragen.
# Alleen de meest onzekere kandidaten worden volledig doorgerekend.
TOP_ITEM_CANDIDATES = 5
TOP_LOCATION_CANDIDATES = 3
TOP_TARGET_CANDIDATES = 2
QUESTION_TOP_RANDOM_CHOICES = 3

# Performance en voortgang
SHOW_PROGRESS = False
FAST_PARTICLE_RESAMPLING = False
PARTICLE_INIT_ATTEMPT_FACTOR = 150
PARTICLE_RECOVERY_ATTEMPT_FACTOR = 30

# Betrouwbaarheid van overtuigingen
MIN_UNIQUE_SOLUTIONS_TO_GUESS = 3
CONFIDENCE_PRIOR_STRENGTH = 4
LOG_BELIEF_DETAILS = True
MIN_HARD_OBSERVATIONS_FOR_SINGLE_SOLUTION = 5
RECOVERY_MAX_ATTEMPTS = 15000
RECOVERY_NO_NEW_LIMIT = 1500


def rolcheck_cost(round_num):
    return {1: 5, 2: 4, 3: 3, 4: 2, 5: 1}.get(round_num, 0)


def unmask_rewards(number_of_thieves):
    """Beloning per volgorde van openbaar ontmaskeren.

    Iedere dief behalve de laatst ontmaskerde levert 4 digitaal goud op.
    De laatst ontmaskerde dief levert 3 digitaal goud op.

    Voorbeelden:
    - 2 dieven: [4, 3]
    - 3 dieven: [4, 4, 3]
    - 4 dieven: [4, 4, 4, 3]
    """
    if number_of_thieves <= 0:
        return []
    return [4] * (number_of_thieves - 1) + [3]


def weighted_choice(weight_map):
    """Kiest willekeurig een sleutel op basis van positieve gewichten."""
    choices = {
        key: weight
        for key, weight in weight_map.items()
        if weight > 0
    }

    if not choices:
        return None

    total_weight = sum(choices.values())
    draw = random.uniform(0, total_weight)
    cumulative = 0.0

    for key, weight in choices.items():
        cumulative += weight
        if draw <= cumulative:
            return key

    return next(reversed(choices))


def entropy_from_counts(counts):
    total = sum(counts.values())
    if total <= 0:
        return 0.0

    result = 0.0
    for count in counts.values():
        probability = count / total
        if probability > 0:
            result -= probability * math.log2(probability)
    return result


def make_rooms(order, max_room_size):
    """Verdeelt spelers zonder kamers van één persoon."""
    n = len(order)

    if max_room_size == 2:
        if n % 2:
            raise ValueError("Oneven spelerstal past niet in alleen kamers van 2.")
        return [order[index:index + 2] for index in range(0, n, 2)]

    sizes = []
    remaining = n

    while remaining > 0:
        if remaining == 2:
            sizes.append(2)
            break
        if remaining == 3:
            sizes.append(3)
            break
        if remaining == 4:
            sizes.extend([2, 2])
            break

        sizes.append(3)
        remaining -= 3

    rooms = []
    start = 0
    for size in sizes:
        rooms.append(order[start:start + size])
        start += size

    return rooms


@dataclass(frozen=True)
class World:
    stolen_items: frozenset
    true_location: int
    thieves: frozenset
    real_items: tuple
    real_locations: tuple
    false_items: tuple


@dataclass
class Observation:
    kind: str
    target_pid: int | None = None
    item: int | None = None
    location: int | None = None
    shown_kind: str | None = None
    shown_value: int | None = None
    role: str | None = None
    guessed_items: frozenset | None = None
    guessed_location: int | None = None
    guessed_thieves: frozenset | None = None
    certain: bool = True


@dataclass
class BeliefState:
    particles: list = field(default_factory=list)
    observations: list = field(default_factory=list)
    public_unmasked: set = field(default_factory=set)
    public_stolen_items: set = field(default_factory=set)
    public_true_location: int | None = None
    last_recovery_attempts: int = 0
    last_recovery_target_reached: bool = True

    def solution_counts(self):
        # Gebruik unieke werelden zodat resampling-kopieen geen kunstmatige
        # zekerheid veroorzaken.
        return Counter(
            (
                world.stolen_items,
                world.true_location,
                world.thieves,
            )
            for world in self.unique_worlds()
        )

    def unique_world_count(self):
        return len(set(self.particles))

    def unique_solution_count(self):
        return len(self.solution_counts())

    def effective_sample_size(self):
        """Effectief aantal onafhankelijke oplossingen na duplicerende resampling."""
        counts = self.solution_counts()
        total = sum(counts.values())
        if total <= 0:
            return 0.0
        squared_probabilities = sum((count / total) ** 2 for count in counts.values())
        return 1.0 / squared_probabilities if squared_probabilities > 0 else 0.0

    def best_solution(self):
        counts = self.solution_counts()
        if not counts:
            return None, 0.0

        solution, count = counts.most_common(1)[0]
        total = sum(counts.values())

        # Epistemische zekerheid binnen het huidige belief-model. Monte-Carlo-
        # kwaliteit wordt apart gelogd via unieke werelden, recovery en de vraag
        # of de ware oplossing nog vertegenwoordigd is.
        if len(counts) == 1:
            return solution, 1.0

        return solution, count / total

    def marginal_diagnostics(self, item_ids=None, location_ids=None, player_ids=None):
        item_ids = item_ids or []
        location_ids = location_ids or []
        player_ids = player_ids or []

        item_probabilities = {
            item: self.item_stolen_probability(item)
            for item in item_ids
        }
        location_probabilities = {
            location: self.location_probability(location)
            for location in location_ids
        }
        role_probabilities = {
            pid: self.role_probability(pid)
            for pid in player_ids
        }

        return {
            'item_probabilities': item_probabilities,
            'location_probabilities': location_probabilities,
            'role_probabilities': role_probabilities,
            'max_item_probability': max(item_probabilities.values(), default=0.0),
            'max_location_probability': max(location_probabilities.values(), default=0.0),
            'max_role_probability': max(role_probabilities.values(), default=0.0),
        }

    def belief_diagnostics(self):
        solution, confidence = self.best_solution()
        return {
            'particles': len(self.particles),
            'unique_worlds': self.unique_world_count(),
            'unique_solutions': self.unique_solution_count(),
            'effective_sample_size': self.effective_sample_size(),
            'best_solution': solution,
            'confidence': confidence,
            'entropy': self.solution_entropy(),
            'hard_observations': sum(1 for obs in self.observations if obs.certain),
            'recovery_attempts': self.last_recovery_attempts,
            'recovery_target_reached': self.last_recovery_target_reached,
            'recovery_limited': (
                self.unique_world_count() < 3
                and self.last_recovery_attempts >= RECOVERY_NO_NEW_LIMIT
            ),
        }

    def unique_worlds(self):
        # Kopieen uit snelle resampling tellen niet als onafhankelijke bewijzen.
        return list(set(self.particles))

    def role_probability(self, pid):
        worlds = self.unique_worlds()
        if not worlds:
            return 0.0
        return sum(pid in world.thieves for world in worlds) / len(worlds)

    def item_stolen_probability(self, item):
        worlds = self.unique_worlds()
        if not worlds:
            return 0.0
        return sum(item in world.stolen_items for world in worlds) / len(worlds)

    def location_probability(self, location):
        worlds = self.unique_worlds()
        if not worlds:
            return 0.0
        return sum(world.true_location == location for world in worlds) / len(worlds)

    def solution_entropy(self):
        return entropy_from_counts(self.solution_counts())


@dataclass
class Player:
    pid: int
    is_thief: bool
    gold: int
    digital_gold: int = 0
    real_items: tuple = field(default_factory=tuple)
    real_location: int | None = None
    false_item: int | None = None
    theft_count: int = 0
    stolen_from: set = field(default_factory=set)
    gold_intel: dict = field(default_factory=dict)
    claimed_location: bool = False
    claimed_items: set = field(default_factory=set)
    claimed_thieves: set = field(default_factory=set)
    belief: BeliefState = field(default_factory=BeliefState)

    @property
    def total_gold(self):
        return self.gold + self.digital_gold


def random_world(n, number_of_thieves, item_ids, location_ids, real_item_cards_per_player):
    thieves = frozenset(random.sample(range(n), number_of_thieves))
    stolen_items = frozenset(random.sample(item_ids, number_of_thieves))
    true_location = random.choice(location_ids)

    non_stolen = [item for item in item_ids if item not in stolen_items]
    non_locations = [loc for loc in location_ids if loc != true_location]
    random.shuffle(non_stolen)
    random.shuffle(non_locations)

    real_items = tuple(
        tuple(non_stolen[pid * real_item_cards_per_player:(pid + 1) * real_item_cards_per_player])
        for pid in range(n)
    )
    real_locations = tuple(non_locations[:n])

    false_items = [None] * n
    shuffled_stolen = list(stolen_items)
    random.shuffle(shuffled_stolen)

    for pid, item in zip(sorted(thieves), shuffled_stolen):
        false_items[pid] = item

    return World(
        stolen_items=stolen_items,
        true_location=true_location,
        thieves=thieves,
        real_items=real_items,
        real_locations=real_locations,
        false_items=tuple(false_items),
    )


def world_matches_private_info(world, player):
    if (player.pid in world.thieves) != player.is_thief:
        return False
    if tuple(world.real_items[player.pid]) != tuple(player.real_items):
        return False
    if world.real_locations[player.pid] != player.real_location:
        return False
    if player.is_thief and world.false_items[player.pid] != player.false_item:
        return False
    return True


def observation_consistent(world, observation):
    kind = observation.kind

    if kind == 'rolecheck':
        actual_role = 'dief' if observation.target_pid in world.thieves else 'elite'
        return actual_role == observation.role

    if kind == 'public_thief':
        return observation.target_pid in world.thieves

    if kind == 'public_item':
        return observation.item in world.stolen_items

    if kind == 'public_location':
        return world.true_location == observation.location

    if kind == 'shown_location':
        return world.real_locations[observation.target_pid] == observation.shown_value

    if kind == 'shown_true_item':
        return observation.shown_value in world.real_items[observation.target_pid]

    if kind == 'shown_plain_item':
        # Bij gewone ondervraging kan dit de echte of valse kaart zijn.
        return (
            observation.shown_value in world.real_items[observation.target_pid]
            or world.false_items[observation.target_pid] == observation.shown_value
        )

    if kind == 'no_card_plain':
        # Een echt passend kaartje had verplicht getoond moeten worden.
        # Alleen een passende valse kaart kan bewust verborgen zijn.
        return (
            observation.item not in world.real_items[observation.target_pid]
            and world.real_locations[observation.target_pid] != observation.location
        )

    if kind == 'no_card_forced':
        # Onder dwang telt de valse kaart niet.
        return (
            observation.item not in world.real_items[observation.target_pid]
            and world.real_locations[observation.target_pid] != observation.location
        )

    if kind == 'private_location_correct':
        return world.true_location == observation.location

    if kind == 'private_location_wrong':
        return world.true_location != observation.location

    if kind == 'private_item_correct':
        return observation.item in world.stolen_items

    if kind == 'private_item_wrong':
        return observation.item not in world.stolen_items

    if kind == 'private_thief_correct':
        return observation.target_pid in world.thieves

    if kind == 'private_thief_wrong':
        return observation.target_pid not in world.thieves

    if kind == 'wrong_full_guess':
        # De app heeft bevestigd dat deze complete combinatie niet klopt.
        return not (
            world.stolen_items == observation.guessed_items
            and world.true_location == observation.guessed_location
            and world.thieves == observation.guessed_thieves
        )

    return True


def solution_key(world):
    return (
        world.stolen_items,
        world.true_location,
        world.thieves,
    )


def count_unique_solutions(worlds):
    return len({solution_key(world) for world in worlds})


def true_solution_present(worlds):
    if CURRENT_TRUE_WORLD is None:
        return None
    true_key = solution_key(CURRENT_TRUE_WORLD)
    return any(solution_key(world) == true_key for world in worlds)


def summarize_world_reduction_log(records):
    """Vat reducties samen per observatietype."""
    grouped = defaultdict(list)
    for record in records:
        grouped[record['observation']].append(record)

    summary = []
    for observation, rows in grouped.items():
        summary.append({
            'observation': observation,
            'count': len(rows),
            'avg_worlds_before': statistics.mean(row['worlds_before'] for row in rows),
            'avg_worlds_after_filter': statistics.mean(row['worlds_after_filter'] for row in rows),
            'avg_worlds_after_recovery': statistics.mean(row['worlds_after_recovery'] for row in rows),
            'avg_solutions_before': statistics.mean(row['solutions_before'] for row in rows),
            'avg_solutions_after': statistics.mean(row['solutions_after_recovery'] for row in rows),
            'avg_filter_reduction': statistics.mean(row['world_filter_reduction'] for row in rows),
            'avg_solution_reduction': statistics.mean(row['solution_reduction'] for row in rows),
            'max_filter_reduction': max(row['world_filter_reduction'] for row in rows),
            'true_solution_lost_count': sum(
                row['true_solution_before'] is True
                and row['true_solution_after_recovery'] is False
                for row in rows
            ),
        })

    return sorted(
        summary,
        key=lambda row: (row['avg_solution_reduction'], row['avg_filter_reduction']),
        reverse=True,
    )


def print_world_reduction_debug(records, limit=15):
    if not records:
        print("Geen world-reduction records beschikbaar.")
        return

    print("\n--- GEMIDDELDE REDUCTIE PER OBSERVATIETYPE ---")
    print(
        f"{'Observatie':28} {'n':>4} {'werelden filter':>18} "
        f"{'werelden na recovery':>22} {'oplossingen':>16} {'waar verloren':>13}"
    )
    for row in summarize_world_reduction_log(records):
        print(
            f"{row['observation'][:28]:28} {row['count']:4d} "
            f"{row['avg_worlds_before']:6.1f}->{row['avg_worlds_after_filter']:<6.1f} "
            f"{row['avg_worlds_before']:6.1f}->{row['avg_worlds_after_recovery']:<6.1f} "
            f"{row['avg_solutions_before']:5.1f}->{row['avg_solutions_after']:<5.1f} "
            f"{row['true_solution_lost_count']:13d}"
        )


def filter_particles(
    player,
    observation,
    desired_samples,
    number_of_thieves,
    item_ids,
    location_ids,
    real_item_cards_per_player,
    mandatory_world=None,
):
    """Filtert particles en logt exact welke observatie hypotheses verwijdert."""
    global CURRENT_TRUE_WORLD

    if mandatory_world is None and DEBUG_FORCE_TRUE_WORLD:
        mandatory_world = CURRENT_TRUE_WORLD

    before_worlds_set = set(player.belief.particles)
    worlds_before = len(before_worlds_set)
    solutions_before = count_unique_solutions(before_worlds_set)
    true_before = true_solution_present(before_worlds_set)

    player.belief.observations.append(observation)

    survivor_set = {
        world
        for world in before_worlds_set
        if observation_consistent(world, observation)
    }

    worlds_after_filter = len(survivor_set)
    solutions_after_filter = count_unique_solutions(survivor_set)
    true_after_filter = true_solution_present(survivor_set)

    if mandatory_world is not None:
        if (
            world_matches_private_info(mandatory_world, player)
            and all(
                observation_consistent(mandatory_world, known)
                for known in player.belief.observations
            )
        ):
            survivor_set.add(mandatory_world)

    attempts = 0
    attempts_since_new = 0
    max_attempts = max(1000, min(RECOVERY_MAX_ATTEMPTS, desired_samples * 30))

    while (
        len(survivor_set) < desired_samples
        and attempts < max_attempts
        and attempts_since_new < RECOVERY_NO_NEW_LIMIT
    ):
        attempts += 1
        attempts_since_new += 1

        candidate = random_world(
            n=len(location_ids) - 1,
            number_of_thieves=number_of_thieves,
            item_ids=item_ids,
            location_ids=location_ids,
            real_item_cards_per_player=real_item_cards_per_player,
        )

        if candidate in survivor_set:
            continue
        if not world_matches_private_info(candidate, player):
            continue
        if not all(
            observation_consistent(candidate, known)
            for known in player.belief.observations
        ):
            continue

        survivor_set.add(candidate)
        attempts_since_new = 0

    player.belief.particles = list(survivor_set)
    player.belief.last_recovery_attempts = attempts
    player.belief.last_recovery_target_reached = len(survivor_set) >= desired_samples

    worlds_after_recovery = len(survivor_set)
    solutions_after_recovery = count_unique_solutions(survivor_set)
    true_after_recovery = true_solution_present(survivor_set)

    if LOG_WORLD_REDUCTION:
        WORLD_REDUCTION_LOG.append({
            'game_id': CURRENT_GAME_ID,
            'round': CURRENT_ROUND,
            'player': player.pid,
            'observation': observation.kind,
            'target_pid': observation.target_pid,
            'item': observation.item,
            'location': observation.location,
            'role': observation.role,
            'worlds_before': worlds_before,
            'worlds_after_filter': worlds_after_filter,
            'worlds_after_recovery': worlds_after_recovery,
            'solutions_before': solutions_before,
            'solutions_after_filter': solutions_after_filter,
            'solutions_after_recovery': solutions_after_recovery,
            'world_filter_reduction': worlds_before - worlds_after_filter,
            'solution_reduction': solutions_before - solutions_after_filter,
            'recovery_added_worlds': worlds_after_recovery - worlds_after_filter,
            'recovery_attempts': attempts,
            'true_solution_before': true_before,
            'true_solution_after_filter': true_after_filter,
            'true_solution_after_recovery': true_after_recovery,
        })


def initialize_particles(
    player,
    n,
    number_of_thieves,
    item_ids,
    location_ids,
    sample_count,
    real_item_cards_per_player,
    mandatory_world=None,
):
    particles = set()

    if (
        DEBUG_FORCE_TRUE_WORLD
        and mandatory_world is not None
        and world_matches_private_info(mandatory_world, player)
    ):
        particles.add(mandatory_world)

    attempts = 0
    max_attempts = max(1000, min(6000, sample_count * PARTICLE_INIT_ATTEMPT_FACTOR))

    while len(particles) < sample_count and attempts < max_attempts:
        attempts += 1
        world = random_world(
            n,
            number_of_thieves,
            item_ids,
            location_ids,
            real_item_cards_per_player,
        )
        if world_matches_private_info(world, player):
            particles.add(world)

    player.belief.particles = list(particles)
    player.belief.last_recovery_attempts = attempts
    player.belief.last_recovery_target_reached = len(particles) >= sample_count


def projected_answer_distribution(world, target_pid, item, location, forced_truth):
    """Geeft mogelijke antwoorden met kansen, gelijk aan de echte spelactie."""
    real_item = item in world.real_items[target_pid]
    real_location = world.real_locations[target_pid] == location
    false_item = world.false_items[target_pid] == item

    real_options = []
    if real_item:
        real_options.append(('item', item))
    if real_location:
        real_options.append(('location', location))

    if real_options:
        probability = 1.0 / len(real_options)
        return [(answer, probability) for answer in real_options]

    if false_item and not forced_truth:
        # De echte uitvoering toont de valse kaart in 70% van de gevallen.
        return [(('item', item), 0.70), (('none', None), 0.30)]

    return [(('none', None), 1.0)]


def expected_information_gain(
    player,
    target_pid,
    item,
    location,
    forced_truth,
    observer_multiplier=1.0,
):
    worlds = player.belief.unique_worlds()
    if not worlds:
        return 0.0

    prior_entropy = player.belief.solution_entropy()
    answer_solution_weights = defaultdict(Counter)
    answer_weights = defaultdict(float)

    base_world_weight = 1.0 / len(worlds)
    for world in worlds:
        solution = (
            world.stolen_items,
            world.true_location,
            world.thieves,
        )
        for answer, conditional_probability in projected_answer_distribution(
            world,
            target_pid,
            item,
            location,
            forced_truth,
        ):
            weight = base_world_weight * conditional_probability
            answer_weights[answer] += weight
            answer_solution_weights[answer][solution] += weight

    expected_posterior = 0.0
    for answer, total_answer_weight in answer_weights.items():
        if total_answer_weight <= 0:
            continue
        normalized = {
            solution: weight / total_answer_weight
            for solution, weight in answer_solution_weights[answer].items()
        }
        answer_entropy = 0.0
        for probability in normalized.values():
            if probability > 0:
                answer_entropy -= probability * math.log2(probability)
        expected_posterior += total_answer_weight * answer_entropy

    return max(0.0, prior_entropy - expected_posterior) * observer_multiplier


def binary_uncertainty(probability):
    """Hoogste waarde rond 50%, laag bij bijna 0% of 100%."""
    return probability * (1.0 - probability)


def select_question_candidates(player, item_ids, location_ids):
    """Selecteert eerst een kleine set informatieve kandidaatkaarten.

    Hierdoor beoordelen we bijvoorbeeld 5 x 3 = 15 vragen in plaats van alle
    voorwerp-locatiecombinaties. Dit levert de grootste snelheidswinst op.
    """
    item_scores = []
    for item in item_ids:
        probability = player.belief.item_stolen_probability(item)
        item_scores.append((binary_uncertainty(probability), item))

    location_scores = []
    for location in location_ids:
        probability = player.belief.location_probability(location)
        location_scores.append((binary_uncertainty(probability), location))

    item_scores.sort(reverse=True)
    location_scores.sort(reverse=True)

    selected_items = [
        item for _, item in item_scores[:max(1, TOP_ITEM_CANDIDATES)]
    ]
    selected_locations = [
        location
        for _, location in location_scores[:max(1, TOP_LOCATION_CANDIDATES)]
    ]
    return selected_items, selected_locations


def choose_best_question(player, target_pid, item_ids, location_ids, forced_truth, room_size):
    observer_multiplier = 1.0 + 0.30 * max(0, room_size - 2)
    candidate_items, candidate_locations = select_question_candidates(
        player,
        item_ids,
        location_ids,
    )

    scored = []
    for item in candidate_items:
        for location in candidate_locations:
            gain = expected_information_gain(
                player,
                target_pid,
                item,
                location,
                forced_truth,
                observer_multiplier,
            )
            scored.append((gain, item, location))

    scored.sort(reverse=True)
    number_to_keep = max(1, min(QUESTION_TOP_RANDOM_CHOICES, len(scored)))
    return random.choice(scored[:number_to_keep])


def add_public_observation(players, observation, sample_count, number_of_thieves, item_ids, location_ids, real_item_cards_per_player):
    for player in players:
        filter_particles(
            player,
            observation,
            sample_count,
            number_of_thieves,
            item_ids,
            location_ids,
            real_item_cards_per_player,
        )


def perform_question(
    actor,
    target,
    room_players,
    true_world,
    item,
    location,
    forced_truth,
    sample_count,
    number_of_thieves,
    item_ids,
    location_ids,
    stats,
    real_item_cards_per_player,
):
    if forced_truth:
        actor.gold -= 1
        target.gold += 1
        stats['dwing_used'] += 1
    else:
        stats['ondervragen_used'] += 1

    real_item = item in target.real_items
    real_location = target.real_location == location
    false_item = target.is_thief and target.false_item == item and not forced_truth

    options = []
    if real_item:
        options.append(('item', item, True))
    if real_location:
        options.append(('location', location, True))

    shown = None
    if options:
        shown = random.choice(options)
    elif false_item and random.random() < 0.70:
        shown = ('item', item, False)

    if shown is None:
        observation = Observation(
            kind='no_card_forced' if forced_truth else 'no_card_plain',
            target_pid=target.pid,
            item=item,
            location=location,
        )

        observers = [player for player in room_players if player.pid != target.pid]
        for observer in observers:
            filter_particles(
                observer,
                observation,
                sample_count,
                number_of_thieves,
                item_ids,
                location_ids,
                real_item_cards_per_player,
            )

        stats['no_card_events'] += 1
        stats['no_card_observer_updates'] += len(observers)
        return

    shown_kind, shown_value, card_is_true = shown

    if shown_kind == 'location':
        observation = Observation(
            kind='shown_location',
            target_pid=target.pid,
            shown_kind='location',
            shown_value=shown_value,
        )
    elif forced_truth:
        observation = Observation(
            kind='shown_true_item',
            target_pid=target.pid,
            shown_kind='item',
            shown_value=shown_value,
        )
    else:
        observation = Observation(
            kind='shown_plain_item',
            target_pid=target.pid,
            shown_kind='item',
            shown_value=shown_value,
        )
        stats['tentative_item_claims'] += 1
        if not card_is_true:
            stats['false_cards_shown'] += 1

    # Alleen de ondervrager ziet het kaartje zelf.
    filter_particles(
        actor,
        observation,
        sample_count,
        number_of_thieves,
        item_ids,
        location_ids,
        real_item_cards_per_player,
    )


def estimate_target_gold(player, target, round_num):
    """Schat fysiek goud op basis van waarnemingen, niet geheime waarheid."""
    intel = player.gold_intel.get(target.pid)
    if intel is not None:
        observed_round, observed_amount = intel
        rounds_since = max(0, round_num - observed_round)
        decay = max(0.0, 1.0 - 0.25 * rounds_since)
        return observed_amount * decay + 1.5 * (1.0 - decay)

    thief_probability = player.belief.role_probability(target.pid)
    return 2.0 + 4.0 * (1.0 - thief_probability)


def choose_action(player, others, round_num, item_ids, location_ids, room_size):
    rc_cost = rolcheck_cost(round_num)
    best_solution, solution_confidence = player.belief.best_solution()

    weights = {'ondervragen': 0.45}

    # Dwing wordt aantrekkelijk als gewone vragen waarschijnlijk veel opleveren
    # of als er al redelijke zekerheid bestaat over de oplossing.
    if player.gold >= 1:
        weights['dwing'] = 0.20 + 0.30 * solution_confidence

    unknown_roles = [
        other
        for other in others
        if 0.02 < player.belief.role_probability(other.pid) < 0.98
    ]

    if unknown_roles and player.gold >= rc_cost:
        role_uncertainty = max(
            min(player.belief.role_probability(other.pid), 1 - player.belief.role_probability(other.pid))
            for other in unknown_roles
        )
        weights['rolcheck'] = 0.25 + 1.20 * role_uncertainty

    steal_candidates = []
    if player.is_thief and player.theft_count < 2:
        steal_candidates = [
            other for other in others
            if other.pid not in player.stolen_from
        ]
        if steal_candidates:
            best_guess = max(
                steal_candidates,
                key=lambda candidate: estimate_target_gold(player, candidate, round_num),
            )
            if estimate_target_gold(player, best_guess, round_num) > 0.5:
                # Stelen krijgt extra gewicht als de dief verwacht dat het spel snel eindigt.
                weights['stelen'] = 0.18 + 0.55 * solution_confidence

    if not player.is_thief and any(other.gold > 0 for other in others):
        weights['belasting'] = 0.10

    action = weighted_choice(weights)

    if action == 'rolcheck' and unknown_roles:
        target = max(
            unknown_roles,
            key=lambda candidate: min(
                player.belief.role_probability(candidate.pid),
                1 - player.belief.role_probability(candidate.pid),
            ),
        )
    elif action == 'stelen':
        target = max(
            steal_candidates,
            key=lambda candidate: estimate_target_gold(player, candidate, round_num),
        )
    else:
        # Kies als doelwit de speler waarbij een vraag waarschijnlijk het meeste
        # onderscheid tussen hypothesen maakt.
        # Beoordeel niet automatisch ieder mogelijk doelwit volledig. Kies eerst
        # de spelers met de grootste rolonzekerheid als goedkope voorselectie.
        target_candidates = sorted(
            others,
            key=lambda candidate: binary_uncertainty(
                player.belief.role_probability(candidate.pid)
            ),
            reverse=True,
        )[:max(1, TOP_TARGET_CANDIDATES)]

        target_scores = []
        for candidate in target_candidates:
            gain, _, _ = choose_best_question(
                player,
                candidate.pid,
                item_ids,
                location_ids,
                forced_truth=(action == 'dwing'),
                room_size=room_size,
            )
            target_scores.append((gain, candidate))
        target = max(target_scores, key=lambda entry: entry[0])[1]

    return action, target


def thief_expected_unmask_value(player, target_pid, number_of_thieves, public_unmasked_count):
    probability = player.belief.role_probability(target_pid)
    rewards = unmask_rewards(number_of_thieves)
    reward = rewards[min(public_unmasked_count, len(rewards) - 1)]
    return probability * reward - 2


def choose_thief_digital_action(
    player,
    players,
    number_of_thieves,
    item_ids,
    location_ids,
    public_unmasked,
    secret_claimed_items,
    secret_claimed_location,
    public_facts_released,
):
    """Kiest de digitale actie met hoogste verwachte goudwaarde.

    De heuristiek houdt rekening met:
    - kans dat een speler dief is;
    - aflopende ontmaskerbeloning;
    - fysieke kosten van 2 goud;
    - potentiële voorwerp- en locatiebeloning;
    - mogelijkheid om eerst te stelen wordt eerder bij kameractie gewogen.
    """
    candidates = []

    for target in players:
        if target.pid == player.pid:
            continue
        if target.pid in public_unmasked or target.pid in player.claimed_thieves:
            continue

        expected_value = thief_expected_unmask_value(
            player,
            target.pid,
            number_of_thieves,
            len(public_unmasked),
        )
        candidates.append((expected_value, 'thief', target.pid))

    if not player.claimed_location and not public_facts_released:
        for location in location_ids:
            probability = player.belief.location_probability(location)
            expected_value = probability * 3 - 2
            candidates.append((expected_value, 'location', location))

    if not public_facts_released:
        for item in item_ids:
            if item == player.false_item:
                continue
            if item in player.claimed_items or item in secret_claimed_items:
                continue

            probability = player.belief.item_stolen_probability(item)
            expected_value = probability * 3 - 2
            candidates.append((expected_value, 'item', item))

    if not candidates:
        return None

    best = max(candidates, key=lambda entry: entry[0])

    # Alleen insturen als de verwachte goudwaarde positief genoeg is.
    if best[0] < 0.35:
        return None

    return best


def elite_guess_decision(player, round_num):
    diagnostics = player.belief.belief_diagnostics()
    solution = diagnostics['best_solution']
    confidence = diagnostics['confidence']
    unique_solutions = diagnostics['unique_solutions']
    hard_observations = diagnostics['hard_observations']

    if solution is None:
        return None, 0.0, 'geen consistente hypotheses', diagnostics

    hard_single_solution = (
        unique_solutions == 1
        and hard_observations >= MIN_HARD_OBSERVATIONS_FOR_SINGLE_SOLUTION
        and not diagnostics['recovery_limited']
    )

    if hard_single_solution:
        return (
            solution,
            1.0,
            'exact één consistente oplossing na voldoende harde observaties',
            diagnostics,
        )

    threshold = 0.93
    if round_num >= 3:
        threshold = 0.80
    if round_num >= 5:
        threshold = 0.65

    enough_diversity = unique_solutions >= MIN_UNIQUE_SOLUTIONS_TO_GUESS
    reliable_sample = diagnostics['effective_sample_size'] >= 3.0

    if confidence >= threshold and enough_diversity and reliable_sample:
        reason = (
            f'beste complete oplossing heeft kans {confidence:.1%}; '
            f'drempel in ronde {round_num} is {threshold:.1%}; '
            f'{diagnostics["particles"]} particles, '
            f'{diagnostics["unique_worlds"]} unieke werelden, '
            f'{unique_solutions} unieke oplossingen, '
            f'effectieve samplegrootte {diagnostics["effective_sample_size"]:.1f}, '
            f'entropie {diagnostics["entropy"]:.2f} bit, '
            f'{hard_observations} harde observaties'
        )
        return solution, confidence, reason, diagnostics

    reason = (
        f'niet gegokt: kans {confidence:.1%} tegenover drempel {threshold:.1%}; '
        f'{diagnostics["particles"]} particles, '
        f'{diagnostics["unique_worlds"]} unieke werelden, '
        f'{unique_solutions} unieke oplossingen, '
        f'effectieve samplegrootte {diagnostics["effective_sample_size"]:.1f}, '
        f'{hard_observations} harde observaties'
    )
    return None, confidence, reason, diagnostics


def note_discovery_rounds(
    players,
    round_num,
    number_of_thieves,
    stats,
    true_world,
    item_ids,
    location_ids,
):
    """Meet locatie, voorwerpen en dieven onafhankelijk van elkaar."""
    for player in players:
        diagnostics = player.belief.belief_diagnostics()
        reliable = (
            diagnostics['unique_worlds'] >= 3
            and diagnostics['effective_sample_size'] >= 3.0
        ) or (
            diagnostics['unique_solutions'] == 1
            and diagnostics['hard_observations']
            >= MIN_HARD_OBSERVATIONS_FOR_SINGLE_SOLUTION
            and not diagnostics['recovery_limited']
        )

        if not reliable:
            continue

        location_probs = {
            location: player.belief.location_probability(location)
            for location in location_ids
        }
        best_location, best_location_prob = max(
            location_probs.items(), key=lambda entry: entry[1]
        )

        if best_location_prob >= 0.95:
            if stats.get('round_location_believed_first') is None:
                stats['round_location_believed_first'] = round_num
            if (
                best_location == true_world.true_location
                and stats.get('round_location_known_first') is None
            ):
                stats['round_location_known_first'] = round_num
                stats['location_known_by_pid'] = player.pid

        item_probs = {
            item: player.belief.item_stolen_probability(item)
            for item in item_ids
        }
        best_items = frozenset(
            sorted(item_ids, key=lambda item: item_probs[item], reverse=True)
            [:number_of_thieves]
        )
        all_item_probabilities_high = all(
            item_probs[item] >= 0.95 for item in best_items
        )

        if all_item_probabilities_high:
            if stats.get('round_all_items_believed_first') is None:
                stats['round_all_items_believed_first'] = round_num
            if (
                best_items == true_world.stolen_items
                and stats.get('round_all_items_known_first') is None
            ):
                stats['round_all_items_known_first'] = round_num
                stats['items_known_by_pid'] = player.pid

        role_probs = {
            pid: player.belief.role_probability(pid)
            for pid in range(len(players))
        }
        best_thieves = frozenset(
            sorted(role_probs, key=lambda pid: role_probs[pid], reverse=True)
            [:number_of_thieves]
        )
        all_role_probabilities_high = all(
            role_probs[pid] >= 0.95 for pid in best_thieves
        )

        if all_role_probabilities_high:
            if stats.get('round_all_thieves_believed_first') is None:
                stats['round_all_thieves_believed_first'] = round_num
            if (
                best_thieves == true_world.thieves
                and stats.get('round_all_thieves_known_first') is None
            ):
                stats['round_all_thieves_known_first'] = round_num
                stats['thieves_known_by_pid'] = player.pid


def run_game(
    number_of_players,
    seed=None,
    sample_count=WORLD_SAMPLES,
    max_rounds=MAX_ROUNDS,
    verbose=False,
    real_item_cards_per_player=1,
):
    if seed is not None:
        random.seed(seed)

    number_of_thieves = max(2, number_of_players // 3)
    number_of_elites = number_of_players - number_of_thieves
    max_room_size = 2 if number_of_players == 4 else 3

    if real_item_cards_per_player < 1:
        raise ValueError('real_item_cards_per_player moet minimaal 1 zijn')

    item_ids = list(range(number_of_players * real_item_cards_per_player + number_of_thieves))
    location_ids = list(range(number_of_players + 1))

    true_world = random_world(
        number_of_players,
        number_of_thieves,
        item_ids,
        location_ids,
        real_item_cards_per_player,
    )

    global CURRENT_TRUE_WORLD
    CURRENT_TRUE_WORLD = true_world

    start_gold_thief = 1
    start_gold_elite = (
        2 * number_of_thieves
        + -(-number_of_elites // 2)  # = math.ceil(number_of_elites / 2)
        + 2
    )

    players = []
    for pid in range(number_of_players):
        is_thief = pid in true_world.thieves
        player = Player(
            pid=pid,
            is_thief=is_thief,
            gold=start_gold_thief if is_thief else start_gold_elite,
            real_items=true_world.real_items[pid],
            real_location=true_world.real_locations[pid],
            false_item=true_world.false_items[pid],
        )
        initialize_particles(
            player,
            number_of_players,
            number_of_thieves,
            item_ids,
            location_ids,
            sample_count,
            real_item_cards_per_player,
            mandatory_world=true_world,
        )
        players.append(player)

    public_unmasked = set()
    secret_claimed_items = set()
    secret_claimed_location = None
    public_facts_released = False

    stats = defaultdict(int)
    stats.update({
        'n': number_of_players,
        'D': number_of_thieves,
        'E': number_of_elites,
        'real_item_cards_per_player': real_item_cards_per_player,
        'rounds': 0,
        'winner': None,
        'winner_pid': None,
        'first_unmasked_thief': None,
        'first_unmasked_round': None,
        'round_location_known_first': None,
        'round_all_items_known_first': None,
        'round_all_thieves_known_first': None,
        'round_location_believed_first': None,
        'round_all_items_believed_first': None,
        'round_all_thieves_believed_first': None,
        'guess_log': [],
        'round_log': [],
        'elite_actions': defaultdict(int),
        'thief_actions': defaultdict(int),
        'digital_tips_attempted': defaultdict(int),
        'digital_tips_successful': defaultdict(int),
    })

    sheriff_pid = random.randrange(number_of_players)

    for round_num in range(1, max_rounds + 1):
        global CURRENT_ROUND
        CURRENT_ROUND = round_num
        stats['rounds'] = round_num

        if round_num > 1:
            sheriff_pid = random.randrange(number_of_players)

        fixed_order = [
            (sheriff_pid + offset) % number_of_players
            for offset in range(number_of_players)
        ]

        remaining = fixed_order[1:]
        random.shuffle(remaining)
        room_order = [fixed_order[0]] + remaining
        rooms = make_rooms(room_order, max_room_size)

        for room_ids in rooms:
            room_players = [players[pid] for pid in room_ids]
            declarations = []

            for pid in room_ids:
                actor = players[pid]
                others = [target for target in room_players if target.pid != actor.pid]
                action, target = choose_action(
                    actor,
                    others,
                    round_num,
                    item_ids,
                    location_ids,
                    len(room_players),
                )
                declarations.append((actor, action, target))

            for actor, action, target in declarations:
                stats['total_actions'] += 1
                if actor.is_thief: stats['thief_actions'][action]+=1
                else: stats['elite_actions'][action]+=1

                if action == 'stelen':
                    amount = min(2, target.gold)
                    target.gold -= amount
                    actor.gold += amount
                    actor.theft_count += 1
                    actor.stolen_from.add(target.pid)
                    stats['stolen_gold'] += amount
                    stats['theft_actions'] += 1

                    # Iedereen in de kamer ziet het gestolen bedrag en de
                    # resulterende fysieke goudstanden van actor en doelwit.
                    for observer in room_players:
                        observer.gold_intel[target.pid] = (round_num, target.gold)
                        observer.gold_intel[actor.pid] = (round_num, actor.gold)

                elif action == 'belasting':
                    amount = min(1, target.gold)
                    target.gold -= amount
                    actor.gold += amount
                    stats['tax_actions'] += 1
                    stats['taxed_gold'] += amount

                    # Iedereen in de kamer ziet het geinde bedrag en de
                    # resulterende fysieke goudstanden van actor en doelwit.
                    for observer in room_players:
                        observer.gold_intel[target.pid] = (round_num, target.gold)
                        observer.gold_intel[actor.pid] = (round_num, actor.gold)

                elif action == 'rolcheck':
                    cost = rolcheck_cost(round_num)
                    if actor.gold < cost:
                        stats['blocked_actions'] += 1
                        continue

                    actor.gold -= cost
                    target.gold += cost
                    role = 'dief' if target.is_thief else 'elite'
                    observation = Observation(
                        kind='rolecheck',
                        target_pid=target.pid,
                        role=role,
                    )
                    filter_particles(
                        actor,
                        observation,
                        sample_count,
                        number_of_thieves,
                        item_ids,
                        location_ids,
                        real_item_cards_per_player,
                    )
                    stats['rolechecks'] += 1
                    if role == 'dief':
                        stats['correct_rolechecks'] += 1

                else:
                    forced_truth = action == 'dwing'
                    if forced_truth and actor.gold < 1:
                        stats['blocked_actions'] += 1
                        continue

                    _, item, location = choose_best_question(
                        actor,
                        target.pid,
                        item_ids,
                        location_ids,
                        forced_truth,
                        len(room_players),
                    )
                    perform_question(
                        actor,
                        target,
                        room_players,
                        true_world,
                        item,
                        location,
                        forced_truth,
                        sample_count,
                        number_of_thieves,
                        item_ids,
                        location_ids,
                        stats,
                        real_item_cards_per_player,
                    )

        note_discovery_rounds(
            players, round_num, number_of_thieves, stats, true_world,
            item_ids, location_ids
        )

        # Digitale fase, sheriff eerst.
        for pid in fixed_order:
            player = players[pid]

            if player.gold < 2:
                continue

            if not player.is_thief:
                guess, confidence, reason, diagnostics = elite_guess_decision(player, round_num)
                if guess is None:
                    continue

                guessed_items, guessed_location, guessed_thieves = guess
                player.gold -= 2
                stats['elite_guess_attempts'] += 1

                correct = (
                    guessed_items == true_world.stolen_items
                    and guessed_location == true_world.true_location
                    and guessed_thieves == true_world.thieves
                )

                stats['guess_log'].append({
                    'round': round_num,
                    'pid': player.pid,
                    'confidence': confidence,
                    'correct': correct,
                    'reason': reason,
                    'guessed_items': sorted(guessed_items),
                    'guessed_location': guessed_location,
                    'guessed_thieves': sorted(guessed_thieves),
                    'particles': diagnostics['particles'],
                    'unique_worlds': diagnostics['unique_worlds'],
                    'unique_solutions': diagnostics['unique_solutions'],
                    'effective_sample_size': diagnostics['effective_sample_size'],
                    'entropy': diagnostics['entropy'],
                    'hard_observations': diagnostics['hard_observations'],
                })

                if correct:
                    stats['winner'] = 'elite'
                    stats['winner_pid'] = player.pid
                    break

                stats['wrong_end_guesses'] += 1

                # Een foute app-uitkomst is nieuwe, zekere informatie voor alleen
                # deze elite: exact deze complete combinatie is onmogelijk.
                wrong_guess_observation = Observation(
                    kind='wrong_full_guess',
                    guessed_items=frozenset(guessed_items),
                    guessed_location=guessed_location,
                    guessed_thieves=frozenset(guessed_thieves),
                )
                filter_particles(
                    player,
                    wrong_guess_observation,
                    sample_count,
                    number_of_thieves,
                    item_ids,
                    location_ids,
                    real_item_cards_per_player,
                )

            else:
                decision = choose_thief_digital_action(
                    player,
                    players,
                    number_of_thieves,
                    item_ids,
                    location_ids,
                    public_unmasked,
                    secret_claimed_items,
                    secret_claimed_location,
                    public_facts_released,
                )

                if decision is None:
                    continue

                expected_value, action_type, value = decision
                player.gold -= 2
                stats['thief_tip_attempts'] += 1
                stats['digital_tips_attempted'][action_type]+=1

                if action_type == 'thief':
                    player.claimed_thieves.add(value)
                    thief_tip_correct = value in true_world.thieves
                    filter_particles(
                        player,
                        Observation(
                            kind=(
                                'private_thief_correct'
                                if thief_tip_correct
                                else 'private_thief_wrong'
                            ),
                            target_pid=value,
                        ),
                        sample_count,
                        number_of_thieves,
                        item_ids,
                        location_ids,
                        real_item_cards_per_player,
                    )

                    if thief_tip_correct:
                        rank = len(public_unmasked)
                        reward = unmask_rewards(number_of_thieves)[rank]
                        player.digital_gold += reward
                        public_unmasked.add(value)
                        stats['correct_tips'] += 1
                        stats['correct_thief_tips'] += 1
                        stats['digital_tips_successful']['thief'] += 1

                        if stats['first_unmasked_thief'] is None:
                            stats['first_unmasked_thief'] = value
                            stats['first_unmasked_round'] = round_num

                        observation = Observation(
                            kind='public_thief',
                            target_pid=value,
                        )
                        add_public_observation(
                            players,
                            observation,
                            sample_count,
                            number_of_thieves,
                            item_ids,
                            location_ids,
                            real_item_cards_per_player,
                        )

                elif action_type == 'location':
                    player.claimed_location = True
                    location_tip_correct = value == true_world.true_location
                    filter_particles(
                        player,
                        Observation(
                            kind=(
                                'private_location_correct'
                                if location_tip_correct
                                else 'private_location_wrong'
                            ),
                            location=value,
                        ),
                        sample_count,
                        number_of_thieves,
                        item_ids,
                        location_ids,
                        real_item_cards_per_player,
                    )

                    if location_tip_correct:
                        player.digital_gold += 3
                        secret_claimed_location = value
                        stats['correct_tips'] += 1
                        stats['correct_location_tips'] += 1
                        stats['digital_tips_successful']['location'] += 1

                elif action_type == 'item':
                    player.claimed_items.add(value)
                    item_tip_correct = value in true_world.stolen_items
                    filter_particles(
                        player,
                        Observation(
                            kind=(
                                'private_item_correct'
                                if item_tip_correct
                                else 'private_item_wrong'
                            ),
                            item=value,
                        ),
                        sample_count,
                        number_of_thieves,
                        item_ids,
                        location_ids,
                        real_item_cards_per_player,
                    )

                    if item_tip_correct:
                        player.digital_gold += 3
                        secret_claimed_items.add(value)
                        stats['correct_tips'] += 1
                        stats['correct_item_tips'] += 1
                        stats['digital_tips_successful']['item'] += 1

                if len(public_unmasked) == number_of_thieves and not public_facts_released:
                    public_facts_released = True

                    for item in secret_claimed_items:
                        add_public_observation(
                            players,
                            Observation(kind='public_item', item=item),
                            sample_count,
                            number_of_thieves,
                            item_ids,
                            location_ids,
                            real_item_cards_per_player,
                        )

                    if secret_claimed_location is not None:
                        add_public_observation(
                            players,
                            Observation(
                                kind='public_location',
                                location=secret_claimed_location,
                            ),
                            sample_count,
                            number_of_thieves,
                            item_ids,
                            location_ids,
                            real_item_cards_per_player,
                        )

        stats['round_log'].append({
            'round': round_num,
            'rolechecks_total': stats['rolechecks'],
            'correct_tips_total': stats['correct_tips'],
            'public_unmasked': sorted(public_unmasked),
            'physical_gold': {player.pid: player.gold for player in players},
            'digital_gold': {player.pid: player.digital_gold for player in players},
            'belief_diagnostics': {
                player.pid: {
                    **player.belief.belief_diagnostics(),
                    'true_world_present': true_world in set(player.belief.particles),
                    'true_solution_present': any(
                        world.stolen_items == true_world.stolen_items
                        and world.true_location == true_world.true_location
                        and world.thieves == true_world.thieves
                        for world in player.belief.unique_worlds()
                    ),
                }
                for player in players
            },
        })

        if verbose:
            snapshot = stats['round_log'][-1]
            print(
                f"ronde={round_num} "
                f"openbaar={snapshot['public_unmasked']} "
                f"beliefs={snapshot['belief_diagnostics']}"
            )

        if stats['winner'] == 'elite':
            break

    if stats['winner'] is None:
        stats['winner'] = 'timeout'

    stats['final_gold'] = {
        player.pid: {
            'role': 'dief' if player.is_thief else 'elite',
            'physical': player.gold,
            'digital': player.digital_gold,
            'total': player.total_gold,
        }
        for player in players
    }

    thief_totals = [
        player.total_gold
        for player in players
        if player.is_thief
    ]
    stats['thief_winner_gold'] = max(thief_totals) if thief_totals else 0
    stats['thief_gold_details']=[{'pid':p.pid,'physical':p.gold,'digital':p.digital_gold,'total':p.total_gold} for p in players if p.is_thief]
    stats['final_belief_diagnostics'] = {
        player.pid: {
            **player.belief.belief_diagnostics(),
            'true_world_present': true_world in set(player.belief.particles),
            'true_solution_present': any(
                world.stolen_items == true_world.stolen_items
                and world.true_location == true_world.true_location
                and world.thieves == true_world.thieves
                for world in player.belief.unique_worlds()
            ),
        }
        for player in players
    }

    stats['true_solution'] = {
        'stolen_items': sorted(true_world.stolen_items),
        'true_location': true_world.true_location,
        'thieves': sorted(true_world.thieves),
    }

    return dict(stats)


def safe_mean(values):
    values = list(values)
    return statistics.mean(values) if values else 0.0


def summarize(results):
    return {
        'games': len(results),
        'elite_wins': sum(result['winner'] == 'elite' for result in results),
        'timeouts': sum(result['winner'] == 'timeout' for result in results),
        'rounds_mean': safe_mean(result['rounds'] for result in results),
        'rounds_median': statistics.median(result['rounds'] for result in results),
        'rolechecks_mean': safe_mean(result.get('rolechecks', 0) for result in results),
        'correct_rolechecks_mean': safe_mean(
            result.get('correct_rolechecks', 0) for result in results
        ),
        'wrong_guesses_mean': safe_mean(
            result.get('wrong_end_guesses', 0) for result in results
        ),
        'stolen_gold_mean': safe_mean(result.get('stolen_gold', 0) for result in results),
        'tax_actions_mean': safe_mean(result.get('tax_actions', 0) for result in results),
        'correct_tips_mean': safe_mean(result.get('correct_tips', 0) for result in results),
        'first_unmasked_round_mean': safe_mean(
            result.get('first_unmasked_round', 0)
            for result in results
            if result.get('first_unmasked_round', 0) is not None
        ),
        'location_known_round_mean': safe_mean(
            result.get('round_location_known_first', 0)
            for result in results
            if result.get('round_location_known_first', 0) is not None
        ),
        'items_known_round_mean': safe_mean(
            result.get('round_all_items_known_first', 0)
            for result in results
            if result.get('round_all_items_known_first', 0) is not None
        ),
        'thieves_known_round_mean': safe_mean(
            result.get('round_all_thieves_known_first', 0)
            for result in results
            if result.get('round_all_thieves_known_first', 0) is not None
        ),
        'thief_winner_gold_mean': safe_mean(
            result.get('thief_winner_gold', 0) for result in results
        ),
    }


def print_game_details(result, game_number):
    print(f"\n--- Spel {game_number} ---")
    print(f"Rondes: {result['rounds']} | winnaar: {result['winner']}")
    print(f"Rolchecks: {result.get('rolechecks', 0)}")
    print(f"Correcte rolchecks op dieven: {result.get('correct_rolechecks', 0)}")
    print(f"Foute eindgokken: {result.get('wrong_end_guesses', 0)}")
    print(f"Gestolen goud: {result.get('stolen_gold', 0)}")
    print(f"Belastingacties: {result.get('tax_actions', 0)}")
    print(f"Correcte verklikkingen: {result.get('correct_tips', 0)}")
    print(
        f"Eerste ontmaskerde dief: {result.get('first_unmasked_thief', None)} "
        f"in ronde {result.get('first_unmasked_round', 0)}"
    )
    print(f"Locatie voor het eerst vrijwel zeker: {result.get('round_location_known_first', 0)}")
    print(f"Alle gestolen objecten voor het eerst vrijwel zeker: {result.get('round_all_items_known_first', 0)}")
    print(f"Alle dieven voor het eerst vrijwel zeker: {result.get('round_all_thieves_known_first', 0)}")
    print(f"Eindgoud per speler: {result.get('final_gold', {})}")


    if result.get('guess_log', []):
        print("Goklog:")
        for event in result.get('guess_log', []):
            print(
                f"  ronde {event['round']}, elite {event['pid']}, "
                f"correct={event['correct']}, vertrouwen={event['confidence']:.1%}"
            )
            print(
                f"    particles={event.get('particles', 0)}, "
                f"unieke werelden={event.get('unique_worlds', 0)}, "
                f"unieke oplossingen={event.get('unique_solutions', 0)}, "
                f"effectieve samplegrootte={event.get('effective_sample_size', 0):.1f}, "
                f"entropie={event.get('entropy', 0):.2f} bit, "
                f"harde observaties={event.get('hard_observations', 0)}"
            )
            print(f"    reden: {event['reason']}")
    else:
        print("Goklog: geen elite heeft een eindgok gedaan.")


def main():
    global CURRENT_GAME_ID, WORLD_REDUCTION_LOG
    WORLD_REDUCTION_LOG.clear()

    if RANDOM_SEED is not None:
        random.seed(RANDOM_SEED)

    for real_item_cards_per_player in REAL_ITEM_CARDS_OPTIONS:
        print("\n" + "=" * 72)
        print(
            f"VARIANT: {real_item_cards_per_player} echte voorwerpkaart(en) "
            f"per speler, plus 1 locatiekaart en voor dieven 1 valse kaart"
        )
        print("=" * 72)

        for number_of_players in PLAYER_COUNTS:
            results = []
            for trial_number in range(1, TRIALS_PER_SIZE + 1):
                CURRENT_GAME_ID = (
                    f"cards{real_item_cards_per_player}_"
                    f"players{number_of_players}_trial{trial_number}"
                )
                if SHOW_PROGRESS:
                    print(
                        f"  Start spel {trial_number}/{TRIALS_PER_SIZE}: "
                        f"spelers={number_of_players}, "
                        f"echte voorwerpkaarten={real_item_cards_per_player}",
                        flush=True,
                    )

                result = run_game(
                    number_of_players,
                    sample_count=WORLD_SAMPLES,
                    max_rounds=MAX_ROUNDS,
                    real_item_cards_per_player=real_item_cards_per_player,
                )
                results.append(result)

                if SHOW_PROGRESS:
                    print(
                        f"  Klaar spel {trial_number}/{TRIALS_PER_SIZE}: "
                        f"rondes={result.get('rounds', 0)}, "
                        f"winnaar={result.get('winner', 'onbekend')}",
                        flush=True,
                    )

            summary = summarize(results)

            print(
                f"\n=== {number_of_players} spelers, "
                f"{real_item_cards_per_player} echte voorwerpkaart(en) p.p. ==="
            )
            print(
                f"Elitewinsten: {summary['elite_wins']}/{summary['games']} | "
                f"timeouts: {summary['timeouts']}"
            )
            print(
                f"Rondes gemiddeld/mediaan: "
                f"{summary['rounds_mean']:.1f}/{summary['rounds_median']:.1f}"
            )
            print(
                f"Rolchecks gemiddeld: {summary['rolechecks_mean']:.1f} | "
                f"correct op dief: {summary['correct_rolechecks_mean']:.1f}"
            )
            print(
                f"Foute eindgokken gemiddeld: {summary['wrong_guesses_mean']:.1f} | "
                f"gestolen goud gemiddeld: {summary['stolen_gold_mean']:.1f} | "
                f"belastingacties gemiddeld: {summary['tax_actions_mean']:.1f}"
            )
            print(
                f"Correcte verklikkingen gemiddeld: {summary['correct_tips_mean']:.1f} | "
                f"eerste dief gevonden rond: {summary['first_unmasked_round_mean']:.1f}"
            )
            print(
                f"Locatie bekend rond: {summary['location_known_round_mean']:.1f} | "
                f"alle objecten bekend rond: {summary['items_known_round_mean']:.1f} | "
                f"alle dieven bekend rond: {summary['thieves_known_round_mean']:.1f}"
            )
            print(
                f"Gemiddeld goud rijkste dief: "
                f"{summary['thief_winner_gold_mean']:.1f}"
            )

            print_game_details(results[0], game_number=1)

            if PRINT_WORLD_REDUCTION_SUMMARY:
                prefix = (
                    f"cards{real_item_cards_per_player}_"
                    f"players{number_of_players}_"
                )
                matching_records = [
                    row for row in WORLD_REDUCTION_LOG
                    if str(row.get('game_id', '')).startswith(prefix)
                ]
                print_world_reduction_debug(
                    matching_records,
                    limit=PRINT_LARGEST_REDUCTIONS,
                )


if __name__ == '__main__':
    main()
