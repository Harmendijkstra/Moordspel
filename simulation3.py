"""Event-driven Monte Carlo simulation for Elites of Nottingham.

The simulator models the rules from
``Elites_of_Nottingham_spelregels_v3.docx``. Every bot keeps the
notebook described in that rulebook and only acts on facts that are certain.
It deliberately does not simulate unrestricted human conversation or deception:
players can only learn from actions, public app information, and explicit card
responses. This makes the balance report reproducible and exposes assumptions.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable


# players: thieves, items, locations, thief gold, elite gold, max room size
RULES = {
    4: (2, 6, 5, 2, 13, 2),
    5: (2, 7, 6, 2, 14, 3),
    6: (2, 8, 7, 2, 14, 3),
    7: (2, 9, 8, 2, 15, 3),
    8: (2, 10, 9, 2, 15, 3),
    9: (3, 12, 10, 3, 17, 3),
    10: (3, 13, 11, 3, 18, 3),
    11: (3, 14, 12, 3, 18, 3),
    12: (3, 15, 13, 3, 20, 3),
}

UNMASK_REWARDS = {
    2: (5, 3),
    3: (7, 5, 3),
}

ACTION_QUESTION = "ondervragen"
ACTION_SEARCH = "fouilleren"
ACTION_ROLECHECK = "rolcheck"
ACTION_STEAL = "stelen"
ACTION_TAX = "belasting"

SEARCH_COST = 2
ROOM_ACTIONS_PER_ROUND = 2
# From this many players the town crier never repeats a card (app default).
CRIER_MEMORY_FROM = 7


def winning_bids(bids: list[tuple], slots: int) -> list[tuple]:
    """The highest bids win; lots decide a tie for the last places.

    Each bid is ``(amount, lot, ...)`` with a random ``lot``. Only when nobody
    bid more than the tied players do they all win.
    """
    ranked = sorted(bids, reverse=True)
    if len(ranked) > slots and ranked[0][0] == ranked[slots][0]:
        return [bid for bid in ranked if bid[0] == ranked[0][0]]
    return ranked[:slots]


@dataclass
class GameConfig:
    number_of_players: int
    max_rounds: int | None = None
    real_item_cards_per_player: int = 1
    real_location_cards_per_player: int = 1
    suspect_cards: bool = True
    thief_aggression: float = 0.55
    false_card_frequency: float = 0.70
    communication_rate: float = 0.0
    crier_remembers: bool | None = None
    verbose: bool = False

    def __post_init__(self) -> None:
        if self.number_of_players not in RULES:
            raise ValueError("spelerstal moet tussen 4 en 12 liggen")
        if self.max_rounds is not None and self.max_rounds < 1:
            raise ValueError("max_rounds moet positief zijn of None")
        if self.real_item_cards_per_player < 1:
            raise ValueError("real_item_cards_per_player moet minimaal 1 zijn")
        if self.real_location_cards_per_player < 1:
            raise ValueError("real_location_cards_per_player moet minimaal 1 zijn")
        for name, value in (
            ("thief_aggression", self.thief_aggression),
            ("false_card_frequency", self.false_card_frequency),
            ("communication_rate", self.communication_rate),
        ):
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} moet tussen 0 en 1 liggen")

    @property
    def thieves(self) -> int:
        return RULES[self.number_of_players][0]

    @property
    def item_count(self) -> int:
        return (
            self.number_of_players * self.real_item_cards_per_player
            + self.thieves
        )

    @property
    def location_count(self) -> int:
        return (
            self.number_of_players * self.real_location_cards_per_player
            + 1
        )

    @property
    def thief_start_gold(self) -> int:
        return RULES[self.number_of_players][3]

    @property
    def elite_start_gold(self) -> int:
        return RULES[self.number_of_players][4]

    @property
    def max_room_size(self) -> int:
        return RULES[self.number_of_players][5]

    @property
    def crier_memory(self) -> bool:
        if self.crier_remembers is not None:
            return self.crier_remembers
        return self.number_of_players >= CRIER_MEMORY_FROM

    @property
    def crier_slots(self) -> int:
        return math.ceil(self.number_of_players / 2)


@dataclass
class KnowledgeState:
    """One player's notebook: a card grid per category plus the known roles.

    Every ``record_*`` method stores one observation. ``_deduce`` then applies
    the note-taking rules from the rulebook until nothing changes. Only facts
    that are certain are stored, so a bot never acts on a guess.
    """

    player_count: int
    item_count: int
    location_count: int
    thief_count: int
    suspect_cards_enabled: bool = False
    item_cards_per_player: int = 1
    location_cards_per_player: int = 1
    item_owner: dict[int, int] = field(default_factory=dict)
    item_not_owned: set[tuple[int, int]] = field(default_factory=set)
    location_owner: dict[int, int] = field(default_factory=dict)
    location_not_owned: set[tuple[int, int]] = field(default_factory=set)
    role_known: dict[int, str] = field(default_factory=dict)
    # (item, pid): pid showed this item card after a plain question, so it is
    # either his real card or his false card.
    tentative_cards: set[tuple[int, int]] = field(default_factory=set)
    # (pid, item, location, suspect): pid showed an unseen card after a question
    # about these three things.
    plain_disjunctions: set[tuple[int, int, int, int | None]] = field(
        default_factory=set
    )
    suspect_card_owner: dict[int, int] = field(default_factory=dict)
    suspect_card_not_owned: set[tuple[int, int]] = field(default_factory=set)
    public_stolen_items: set[int] = field(default_factory=set)
    deduced_stolen_items: set[int] = field(default_factory=set)
    public_location: int | None = None
    deduced_location: int | None = None
    # Announced by the town crier without an owner: these things have a real
    # card, and an announced item belongs to an elite.
    public_real_items: set[int] = field(default_factory=set)
    public_real_locations: set[int] = field(default_factory=set)

    def record_own_cards(
        self,
        pid: int,
        items: Iterable[int],
        locations: Iterable[int],
        suspect: int | None = None,
    ) -> None:
        for item in items:
            self.item_owner[item] = pid
        for location in locations:
            self.location_owner[location] = pid
        if suspect is not None:
            self.suspect_card_owner[suspect] = pid
        self._deduce()

    def record_own_false_item(self, item: int) -> None:
        self.deduced_stolen_items.add(item)
        self._deduce()

    def record_exact_item(self, pid: int, item: int) -> None:
        self._assign(self.item_owner, self.item_not_owned, item, pid)
        self._deduce()

    def record_exact_location(self, pid: int, location: int) -> None:
        self._assign(self.location_owner, self.location_not_owned, location, pid)
        self._deduce()

    def record_exact_suspect(self, pid: int, suspect: int) -> None:
        self._assign(
            self.suspect_card_owner, self.suspect_card_not_owned, suspect, pid
        )
        self._deduce()

    def record_not_owned(
        self,
        pid: int,
        item: int,
        location: int,
        suspect: int | None = None,
    ) -> None:
        self.item_not_owned.add((item, pid))
        self.location_not_owned.add((location, pid))
        if suspect is not None:
            self.suspect_card_not_owned.add((suspect, pid))
        self._deduce()

    def record_plain_witness(
        self,
        pid: int,
        item: int,
        location: int,
        suspect: int | None = None,
    ) -> None:
        self.plain_disjunctions.add((pid, item, location, suspect))
        self._deduce()

    def record_plain_item_seen(self, pid: int, item: int) -> None:
        self.tentative_cards.add((item, pid))
        self._deduce()

    def record_role(self, pid: int, role: str) -> None:
        self._set_role(pid, role)
        self._deduce()

    def record_public_item(self, item: int) -> None:
        self.public_stolen_items.add(item)
        self._deduce()

    def record_public_location(self, location: int) -> None:
        self.public_location = location
        self._deduce()

    def record_public_real_item(self, item: int) -> None:
        self.public_real_items.add(item)
        self._deduce()

    def record_public_real_location(self, location: int) -> None:
        self.public_real_locations.add(location)
        self._deduce()

    def exact_solution(self) -> tuple[frozenset[int], int, frozenset[int]] | None:
        self._deduce()
        stolen = self.proven_stolen_items()
        locations = self.proven_true_locations()
        thieves = self.proven_thieves()
        if (
            len(stolen) != self.thief_count
            or len(locations) != 1
            or len(thieves) != self.thief_count
        ):
            return None
        return frozenset(stolen), next(iter(locations)), frozenset(thieves)

    def proven_stolen_items(self) -> set[int]:
        return self.public_stolen_items | self.deduced_stolen_items

    def proven_true_locations(self) -> set[int]:
        return {
            location
            for location in (self.public_location, self.deduced_location)
            if location is not None
        }

    def proven_thieves(self) -> set[int]:
        return {pid for pid, role in self.role_known.items() if role == "dief"}

    def _deduce(self) -> None:
        changed = True
        while changed:
            changed = self._deduce_roles()
            changed |= self._deduce_items()
            changed |= self._deduce_locations()
            if self.suspect_cards_enabled:
                changed |= self._deduce_person_cards()
            changed |= self._deduce_shown_cards()

    def _deduce_roles(self) -> bool:
        changed = False
        # Only elites hold person cards, and only elites are named on them.
        for suspect, holder in self.suspect_card_owner.items():
            changed |= self._set_role(suspect, "elite")
            changed |= self._set_role(holder, "elite")
        thieves = sum(role == "dief" for role in self.role_known.values())
        elites = len(self.role_known) - thieves
        elite_count = self.player_count - self.thief_count
        if thieves > self.thief_count or elites > elite_count:
            raise AssertionError("rolkennis bevat te veel dieven of elites")
        remaining_role = None
        if thieves == self.thief_count:
            remaining_role = "elite"
        elif elites == elite_count:
            remaining_role = "dief"
        if remaining_role is not None:
            for pid in range(self.player_count):
                if pid not in self.role_known:
                    self.role_known[pid] = remaining_role
                    changed = True
        return changed

    def _deduce_items(self) -> bool:
        changed = False
        # The town crier never announces a thief's item card.
        for item in self.public_real_items:
            owner = self.item_owner.get(item)
            if owner is not None:
                changed |= self._set_role(owner, "elite")
            for pid, role in self.role_known.items():
                if role == "dief":
                    changed |= self._add((item, pid), self.item_not_owned)
        stolen = self.proven_stolen_items()
        changed |= self._propagate_grid(
            self.item_owner,
            self.item_not_owned,
            self.item_count,
            lambda pid: self.item_cards_per_player,
            stolen,
            self.thief_count,
            self.public_real_items,
        )
        self.deduced_stolen_items |= stolen - self.public_stolen_items
        return changed

    def _deduce_locations(self) -> bool:
        true_locations = self.proven_true_locations()
        changed = self._propagate_grid(
            self.location_owner,
            self.location_not_owned,
            self.location_count,
            lambda pid: self.location_cards_per_player,
            true_locations,
            1,
            self.public_real_locations,
        )
        deduced = true_locations - {self.public_location}
        if deduced:
            self.deduced_location = next(iter(deduced))
        return changed

    def _deduce_person_cards(self) -> bool:
        thieves = self.proven_thieves()
        elites = {pid for pid, role in self.role_known.items() if role == "elite"}
        cards_per_role = {"elite": 1, "dief": 0}
        changed = self._propagate_grid(
            self.suspect_card_owner,
            self.suspect_card_not_owned,
            self.player_count,
            lambda pid: cards_per_role.get(self.role_known.get(pid)),
            thieves,
            self.thief_count,
            elites,
        )
        for pid in thieves:
            changed |= self._set_role(pid, "dief")
        # Every elite holds a person card, so a player who can hold none is a thief.
        holders = set(self.suspect_card_owner.values())
        for pid in range(self.player_count):
            if pid in self.role_known or pid in holders:
                continue
            if all(
                (suspect, pid) in self.suspect_card_not_owned
                for suspect in range(self.player_count)
            ):
                changed |= self._set_role(pid, "dief")
        return changed

    def _propagate_grid(
        self,
        owner: dict[int, int],
        not_owned: set[tuple[int, int]],
        thing_count: int,
        cards_of: Any,
        answers: set[int],
        answer_total: int,
        known_real: Iterable[int],
    ) -> bool:
        """Apply the row, column and counting rules to one card grid.

        ``answers`` are the things without a real card (stolen items, the true
        location, thieves). ``cards_of(pid)`` is the number of real cards pid
        holds in this grid, or None when that depends on an unknown role.
        """
        changed = False
        players = range(self.player_count)

        # Row rule: one owner per thing, and an answer has no owner at all.
        for thing, holder in list(owner.items()):
            for pid in players:
                if pid != holder:
                    changed |= self._add((thing, pid), not_owned)
        for thing in list(answers):
            for pid in players:
                changed |= self._add((thing, pid), not_owned)

        # A thing nobody can own is an answer.
        for thing in range(thing_count):
            if thing in owner or thing in answers:
                continue
            if all((thing, pid) in not_owned for pid in players):
                answers.add(thing)
                changed = True
        if len(answers) > answer_total:
            raise AssertionError("te veel oplossingen in één categorie")

        # Column rule: a player holds an exact number of real cards.
        held = Counter(owner.values())
        for pid in players:
            needed = cards_of(pid)
            if needed is None:
                continue
            open_things = [
                thing
                for thing in range(thing_count)
                if thing not in owner
                and thing not in answers
                and (thing, pid) not in not_owned
            ]
            missing = needed - held[pid]
            if missing < 0 or len(open_things) < missing:
                raise AssertionError(f"kaarttelling klopt niet voor speler {pid}")
            if missing == 0:
                for thing in open_things:
                    not_owned.add((thing, pid))
                    changed = True
            elif len(open_things) == missing:
                for thing in open_things:
                    owner[thing] = pid
                held[pid] = needed
                changed = True

        # A thing that certainly has a real card and only one possible holder.
        all_answers_known = len(answers) == answer_total
        for thing in range(thing_count):
            if thing in owner or thing in answers:
                continue
            if not all_answers_known and thing not in known_real:
                continue
            candidates = [pid for pid in players if (thing, pid) not in not_owned]
            if len(candidates) == 1:
                owner[thing] = candidates[0]
                changed = True

        # Counting: once every real card is accounted for, the rest are answers.
        real = set(owner) | set(known_real)
        if len(real) == thing_count - answer_total and not all_answers_known:
            answers.update(set(range(thing_count)) - real)
            changed = True
        return changed

    def _deduce_shown_cards(self) -> bool:
        changed = False
        shown_by: dict[int, set[int]] = {}
        for item, pid in list(self.tentative_cards):
            shown_by.setdefault(pid, set()).add(item)
            for other in range(self.player_count):
                if other != pid:
                    changed |= self._add((item, other), self.item_not_owned)
            if self.item_owner.get(item) == pid:
                continue
            stolen = self.proven_stolen_items()
            if item in stolen:
                changed |= self._set_role(pid, "dief")
            elif (item, pid) in self.item_not_owned:
                # Caught: it is not his real card, so it was his false card.
                self.deduced_stolen_items.add(item)
                self._set_role(pid, "dief")
                changed = True
            elif (
                self.role_known.get(pid) == "elite"
                or len(stolen) == self.thief_count
                or item in self.public_real_items
            ):
                changed |= self._assign(
                    self.item_owner, self.item_not_owned, item, pid
                )
        for pid, items in shown_by.items():
            if len(items) > self.item_cards_per_player:
                changed |= self._set_role(pid, "dief")
        for entry in list(self.plain_disjunctions):
            changed |= self._resolve_shown(*entry)
        return changed

    def _resolve_shown(
        self,
        pid: int,
        item: int,
        location: int,
        suspect: int | None,
    ) -> bool:
        """Work out which unseen card pid showed, once only one fits."""
        if (
            self.item_owner.get(item) == pid
            or self.location_owner.get(location) == pid
            or (suspect is not None and self.suspect_card_owner.get(suspect) == pid)
            or (item, pid) in self.tentative_cards
        ):
            return False
        stolen = self.proven_stolen_items()
        real_item = (
            item not in self.item_owner
            and item not in stolen
            and (item, pid) not in self.item_not_owned
        )
        real_location = (
            location not in self.location_owner
            and (location, pid) not in self.location_not_owned
        )
        person_card = (
            suspect is not None
            and suspect not in self.suspect_card_owner
            and (suspect, pid) not in self.suspect_card_not_owned
        )
        false_card = (
            self.role_known.get(pid) != "elite"
            and item not in self.item_owner
            and item not in self.public_real_items
            and (item in stolen or len(stolen) < self.thief_count)
        )
        options = real_item + real_location + person_card + false_card
        if options == 0:
            raise AssertionError("getoonde kaart past bij geen enkele mogelijkheid")
        if real_location or person_card:
            if options > 1:
                return False
            if real_location:
                return self._assign(
                    self.location_owner, self.location_not_owned, location, pid
                )
            return self._assign(
                self.suspect_card_owner, self.suspect_card_not_owned, suspect, pid
            )
        if real_item and false_card:
            self.tentative_cards.add((item, pid))
            return True
        if real_item:
            return self._assign(self.item_owner, self.item_not_owned, item, pid)
        newly_stolen = item not in stolen
        self.deduced_stolen_items.add(item)
        return self._set_role(pid, "dief") or newly_stolen

    @staticmethod
    def _add(value: tuple[int, int], target: set[tuple[int, int]]) -> bool:
        before = len(target)
        target.add(value)
        return len(target) != before

    @staticmethod
    def _assign(
        owner: dict[int, int],
        not_owned: set[tuple[int, int]],
        thing: int,
        pid: int,
    ) -> bool:
        previous = owner.get(thing)
        if previous == pid:
            return False
        if previous is not None or (thing, pid) in not_owned:
            raise AssertionError(f"tegenstrijdige kaartkennis: {thing} bij speler {pid}")
        owner[thing] = pid
        return True

    def _set_role(self, pid: int, role: str) -> bool:
        previous = self.role_known.get(pid)
        if previous == role:
            return False
        if previous is not None:
            raise AssertionError(f"tegenstrijdige rolkennis voor speler {pid}")
        self.role_known[pid] = role
        return True

    def candidate_items_for(self, pid: int) -> list[int]:
        stolen = self.proven_stolen_items()
        return [
            item
            for item in range(self.item_count)
            if item not in self.item_owner
            and item not in stolen
            and (item, pid) not in self.item_not_owned
        ]

    def candidate_locations_for(self, pid: int) -> list[int]:
        return [
            location
            for location in range(self.location_count)
            if location not in self.location_owner
            and (location, pid) not in self.location_not_owned
        ]

    def candidate_suspects_for(self, pid: int) -> list[int]:
        return [
            suspect
            for suspect in range(self.player_count)
            if suspect not in self.suspect_card_owner
            and (suspect, pid) not in self.suspect_card_not_owned
        ]

    def unverified_items_of(self, pid: int) -> list[int]:
        """Item cards pid showed that may still be his false card."""
        stolen = self.proven_stolen_items()
        return [
            item
            for item, shown_by in self.tentative_cards
            if shown_by == pid and item not in self.item_owner and item not in stolen
        ]

    def open_questions_about(self, pid: int) -> int:
        """How much there is still to learn from questioning pid."""
        open_cells = len(self.candidate_items_for(pid)) + len(
            self.candidate_locations_for(pid)
        )
        if self.suspect_cards_enabled:
            open_cells += len(self.candidate_suspects_for(pid))
        return open_cells + 3 * len(self.unverified_items_of(pid))

    def completion(self) -> float:
        placed = (
            len(self.item_owner)
            + len(self.proven_stolen_items())
            + len(self.location_owner)
            + len(self.proven_true_locations())
            + len(self.role_known)
        )
        return placed / (self.item_count + self.location_count + self.player_count)


@dataclass
class Player:
    pid: int
    role: str
    real_items: frozenset[int]
    real_locations: frozenset[int]
    real_suspect: int | None
    false_item: int | None
    physical_gold: int
    knowledge: KnowledgeState
    digital_gold: int = 0
    theft_used: bool = False
    claimed_location: bool = False
    claimed_items: set[int] = field(default_factory=set)
    claimed_thieves: set[int] = field(default_factory=set)
    public_round: int | None = None

    @property
    def is_thief(self) -> bool:
        return self.role == "dief"

    @property
    def total_gold(self) -> int:
        return self.physical_gold + self.digital_gold


@dataclass(frozen=True)
class Declaration:
    actor: int
    action: str
    target: int
    item: int | None = None
    location: int | None = None
    suspect: int | None = None


@dataclass
class GameResult:
    player_count: int
    seed: int
    rounds: int
    winner: str
    elite_winner: int | None
    thief_winner: tuple[int, ...]
    true_solution: tuple[list[int], int, list[int]]
    public_thieves: list[int]
    first_unmasked_round: int | None
    final_gold: dict[int, dict[str, Any]]
    action_counts: Counter[str]
    tip_counts: Counter[str]
    wrong_guess_count: int
    no_card_observation_count: int
    final_knowledge_completion: float
    events: list[dict[str, Any]]
    milestones: dict[str, int | None]
    crier_gold: int
    facts_public_round: int | None
    max_knowledge_contradictions: int = 0

    def summary_dict(self) -> dict[str, Any]:
        return {
            "players": self.player_count,
            "seed": self.seed,
            "rounds": self.rounds,
            "winner": self.winner,
            "elite_winner": self.elite_winner,
            "thief_winner": list(self.thief_winner),
            "public_thieves": self.public_thieves,
            "first_unmasked_round": self.first_unmasked_round,
            "wrong_guess_count": self.wrong_guess_count,
            "no_card_observation_count": self.no_card_observation_count,
            "final_knowledge_completion": self.final_knowledge_completion,
            "action_counts": dict(self.action_counts),
            "tip_counts": dict(self.tip_counts),
            "milestones": self.milestones,
            "crier_gold": self.crier_gold,
            "facts_public_round": self.facts_public_round,
            "final_gold": self.final_gold,
        }


class Game:
    def __init__(self, config: GameConfig, seed: int) -> None:
        self.config = config
        self.seed = seed
        self.rng = random.Random(seed)
        self.players: list[Player] = []
        self.seating: list[int] = []
        self.sheriff: int | None = None
        self.round_number = 0
        self.public_unmasked: set[int] = set()
        self.public_unmasked_round: dict[int, int] = {}
        self.public_facts_released = False
        self.secret_tips: set[tuple[str, int, int]] = set()
        self.action_counts: Counter[str] = Counter()
        self.tip_counts: Counter[str] = Counter()
        self.wrong_guess_count = 0
        self.no_card_observation_count = 0
        self.events: list[dict[str, Any]] = []
        self.initial_physical_gold = 0
        self.physical_gold_spent_on_information = 0
        self.elite_winner: int | None = None
        self.stolen_items: frozenset[int] = frozenset()
        self.true_location = -1
        self.thief_ids: frozenset[int] = frozenset()
        self.crier_cards: dict[int, list[tuple[str, int]]] = {}
        self.crier_announced: set[tuple[int, tuple[str, int]]] = set()
        self.crier_exhausted: dict[int, set[int]] = {}
        self.crier_gold = 0
        self.milestones: dict[str, int | None] = {
            "locatie": None,
            "dieven": None,
            "voorwerpen": None,
        }
        self.facts_public_round: int | None = None
        self._setup()

    def _setup(self) -> None:
        count = self.config.number_of_players
        self.thief_ids = frozenset(
            self.rng.sample(range(count), self.config.thieves)
        )
        self.stolen_items = frozenset(
            self.rng.sample(range(self.config.item_count), self.config.thieves)
        )
        self.true_location = self.rng.randrange(self.config.location_count)

        real_items = list(set(range(self.config.item_count)) - self.stolen_items)
        real_locations = list(
            set(range(self.config.location_count)) - {self.true_location}
        )
        elite_ids = sorted(set(range(count)) - self.thief_ids)
        role_card_subjects = elite_ids[:]
        self.rng.shuffle(real_items)
        self.rng.shuffle(real_locations)
        self.rng.shuffle(role_card_subjects)
        false_items = list(self.stolen_items)
        self.rng.shuffle(false_items)
        false_by_pid = dict(zip(sorted(self.thief_ids), false_items))

        for pid in range(count):
            is_thief = pid in self.thief_ids
            knowledge = KnowledgeState(
                count,
                self.config.item_count,
                self.config.location_count,
                self.config.thieves,
                self.config.suspect_cards,
                self.config.real_item_cards_per_player,
                self.config.real_location_cards_per_player,
            )
            item_start = pid * self.config.real_item_cards_per_player
            location_start = pid * self.config.real_location_cards_per_player
            player_items = frozenset(
                real_items[
                    item_start:
                    item_start + self.config.real_item_cards_per_player
                ]
            )
            player_locations = frozenset(
                real_locations[
                    location_start:
                    location_start + self.config.real_location_cards_per_player
                ]
            )
            # The person cards are shuffled among the elites, so an elite may
            # hold his own name or that of another elite.
            real_suspect = (
                role_card_subjects[elite_ids.index(pid)]
                if self.config.suspect_cards and not is_thief
                else None
            )
            knowledge.record_own_cards(
                pid, player_items, player_locations, real_suspect
            )
            knowledge.record_role(pid, "dief" if is_thief else "elite")
            player = Player(
                pid=pid,
                role="dief" if is_thief else "elite",
                real_items=player_items,
                real_locations=player_locations,
                real_suspect=real_suspect,
                false_item=false_by_pid.get(pid),
                physical_gold=(
                    self.config.thief_start_gold
                    if is_thief
                    else self.config.elite_start_gold
                ),
                knowledge=knowledge,
            )
            if player.is_thief and player.false_item is not None:
                knowledge.record_own_false_item(player.false_item)
            self.players.append(player)

        # The town crier can announce every real card, except a thief's item.
        self.crier_cards = {
            player.pid: (
                []
                if player.is_thief
                else [("item", item) for item in sorted(player.real_items)]
            )
            + [("location", location) for location in sorted(player.real_locations)]
            + (
                [("suspect", player.real_suspect)]
                if player.real_suspect is not None
                else []
            )
            for player in self.players
        }
        self.crier_exhausted = {pid: set() for pid in range(count)}

        self.seating = list(range(count))
        self.rng.shuffle(self.seating)
        self.sheriff = self.rng.choice(self.seating)
        self.initial_physical_gold = sum(
            player.physical_gold for player in self.players
        )
        self._assert_setup()

    def _assert_setup(self) -> None:
        actual_real_items = {
            item for player in self.players for item in player.real_items
        }
        expected_real_items = set(range(self.config.item_count)) - self.stolen_items
        assert actual_real_items == expected_real_items
        assert len(actual_real_items) == (
            self.config.number_of_players * self.config.real_item_cards_per_player
        )
        actual_real_locations = {
            location
            for player in self.players
            for location in player.real_locations
        }
        assert actual_real_locations == (
            set(range(self.config.location_count)) - {self.true_location}
        )
        assert len(actual_real_locations) == (
            self.config.number_of_players
            * self.config.real_location_cards_per_player
        )
        elites = set(range(self.config.number_of_players)) - set(self.thief_ids)
        named = [
            player.real_suspect
            for player in self.players
            if player.real_suspect is not None
        ]
        if self.config.suspect_cards:
            assert sorted(named) == sorted(elites)
            assert all(
                (player.real_suspect is not None) == (player.pid in elites)
                for player in self.players
            )
        else:
            assert not named
        assert len(self.thief_ids) == self.config.thieves
        assert {p.false_item for p in self.players if p.is_thief} == set(self.stolen_items)

    def run(self) -> GameResult:
        round_numbers = (
            range(1, self.config.max_rounds + 1)
            if self.config.max_rounds is not None
            else self._unlimited_rounds()
        )
        for round_number in round_numbers:
            self.round_number = round_number
            if round_number > 1:
                self._elect_sheriff()
            rooms = self._form_rooms()
            self._play_rooms(rooms)
            self._talk_at_table()
            self._town_crier()
            self._send_information()
            self._note_milestones()
            self._assert_invariants()
            if self.elite_winner is not None:
                break

        winner = "elite" if self.elite_winner is not None else "timeout"
        thief_winner = self._thief_winners()
        completion = statistics.mean(
            player.knowledge.completion() for player in self.players
        )
        final_gold = {
            player.pid: {
                "role": player.role,
                "physical": player.physical_gold,
                "digital": player.digital_gold,
                "total": player.total_gold,
            }
            for player in self.players
        }
        first_unmasked = (
            min(self.public_unmasked_round.values())
            if self.public_unmasked_round
            else None
        )
        return GameResult(
            player_count=self.config.number_of_players,
            seed=self.seed,
            rounds=self.round_number,
            winner=winner,
            elite_winner=self.elite_winner,
            thief_winner=tuple(thief_winner),
            true_solution=(
                sorted(self.stolen_items),
                self.true_location,
                sorted(self.thief_ids),
            ),
            public_thieves=sorted(self.public_unmasked),
            first_unmasked_round=first_unmasked,
            final_gold=final_gold,
            action_counts=self.action_counts.copy(),
            tip_counts=self.tip_counts.copy(),
            wrong_guess_count=self.wrong_guess_count,
            no_card_observation_count=self.no_card_observation_count,
            final_knowledge_completion=completion,
            events=self.events,
            milestones=dict(self.milestones),
            crier_gold=self.crier_gold,
            facts_public_round=self.facts_public_round,
        )

    @staticmethod
    def _unlimited_rounds():
        round_number = 1
        while True:
            yield round_number
            round_number += 1

    def _table_order(self) -> list[int]:
        assert self.sheriff is not None
        position = self.seating.index(self.sheriff)
        return self.seating[position:] + self.seating[:position]

    def _elect_sheriff(self) -> None:
        votes = Counter()
        for player in self.players:
            eligible = [pid for pid in range(len(self.players)) if pid != player.pid]
            known_elites = [
                pid
                for pid in eligible
                if player.knowledge.role_known.get(pid) == "elite"
            ]
            pool = known_elites if known_elites and self.rng.random() < 0.65 else eligible
            votes[self.rng.choice(pool)] += 1
        leaders = [pid for pid, count in votes.items() if count == max(votes.values())]
        self.sheriff = self.rng.choice(leaders) if len(leaders) > 1 else leaders[0]
        assert self.sheriff in range(self.config.number_of_players)

    def _form_rooms(self) -> list[list[int]]:
        assert self.sheriff is not None
        order = self._table_order()
        remaining = set(order)
        rooms: list[list[int]] = []

        # Players choose to sit with whoever they still have most to ask.
        companion = self._most_interesting(
            self.players[self.sheriff],
            [
                pid
                for pid in sorted(remaining - {self.sheriff})
                if self._can_finish_rooms(
                    rooms + [[self.sheriff, pid]],
                    remaining - {self.sheriff, pid},
                )
            ],
        )
        rooms.append([self.sheriff, companion])
        remaining.difference_update((self.sheriff, companion))

        for pid in order:
            if pid not in remaining:
                continue
            notebook = self.players[pid].knowledge
            options: list[tuple[int, str, int]] = []
            for room_index, room in enumerate(rooms):
                if len(room) < self.config.max_room_size:
                    joined = [members[:] for members in rooms]
                    joined[room_index].append(pid)
                    if self._can_finish_rooms(joined, remaining - {pid}):
                        interest = max(
                            notebook.open_questions_about(member) for member in room
                        )
                        options.append((interest, "join", room_index))
            for partner in sorted(remaining - {pid}):
                started = rooms + [[pid, partner]]
                if self._can_finish_rooms(started, remaining - {pid, partner}):
                    options.append(
                        (notebook.open_questions_about(partner), "start", partner)
                    )
            if not options:
                raise AssertionError("geen geldige kamerkeuze")
            best = max(interest for interest, _, _ in options)
            _, action, value = self.rng.choice(
                [option for option in options if option[0] == best]
            )
            if action == "join":
                rooms[value].append(pid)
                remaining.remove(pid)
            else:
                rooms.append([pid, value])
                remaining.difference_update((pid, value))

        assert not remaining
        assert all(2 <= len(room) <= self.config.max_room_size for room in rooms)
        assert sorted(pid for room in rooms for pid in room) == list(
            range(self.config.number_of_players)
        )
        return rooms

    def _can_finish_rooms(
        self, rooms: list[list[int]], unplaced: set[int]
    ) -> bool:
        room_sizes = [max(0, self.config.max_room_size - len(room)) for room in rooms]
        remaining = len(unplaced)

        # Small dynamic program over room sizes, removing the unnecessary
        # distinction between player identities.
        def assign(count: int, capacities: tuple[int, ...]) -> bool:
            if count == 0:
                return True
            ordered = tuple(sorted(capacities, reverse=True))
            key = (count, ordered)
            if key in memo:
                return memo[key]
            if ordered and ordered[0] > 0:
                for index, capacity in enumerate(ordered):
                    if capacity == 0:
                        continue
                    next_capacities = list(ordered)
                    next_capacities[index] -= 1
                    if assign(count - 1, tuple(next_capacities)):
                        memo[key] = True
                        return True
            for size in (2, 3):
                if size <= self.config.max_room_size and size <= count:
                    if assign(count - size, ordered):
                        memo[key] = True
                        return True
            memo[key] = False
            return False

        memo: dict[tuple[int, tuple[int, ...]], bool] = {}
        return assign(remaining, tuple(room_sizes))

    def _play_rooms(self, rooms: list[list[int]]) -> None:
        for room in rooms:
            # Every action is announced and then carried out, twice per round.
            for _ in range(ROOM_ACTIONS_PER_ROUND):
                declarations = [
                    self._choose_action(self.players[pid], room) for pid in room
                ]
                for declaration in declarations:
                    self._execute_action(declaration, room)
                self.events.append(
                    {
                        "round": self.round_number,
                        "type": "room",
                        "room": room,
                        "declarations": [
                            declaration.action for declaration in declarations
                        ],
                    }
                )

    def _choose_action(self, actor: Player, room: list[int]) -> Declaration:
        others = [pid for pid in room if pid != actor.pid]
        knowledge = actor.knowledge
        # Sending information costs 2 gold, so bots never spend below that.
        spare_gold = actor.physical_gold - 2
        if (
            not actor.is_thief
            and spare_gold < 0
            and knowledge.exact_solution() is not None
        ):
            return Declaration(actor.pid, ACTION_TAX, self.rng.choice(others))

        # Searching shows the real item card. It is expensive, so bots only use
        # it on a known thief or to settle a card that may have been false.
        if spare_gold >= SEARCH_COST:
            worth_searching = [
                pid
                for pid in others
                if knowledge.unverified_items_of(pid)
                or (
                    knowledge.role_known.get(pid) == "dief"
                    and pid not in knowledge.item_owner.values()
                )
            ]
            if worth_searching:
                return Declaration(
                    actor.pid, ACTION_SEARCH, self.rng.choice(worth_searching)
                )

        weights: dict[str, float] = {ACTION_QUESTION: 0.55}
        role_cost = self._rolecheck_cost()
        unknown_roles = [pid for pid in others if pid not in knowledge.role_known]
        if unknown_roles and (role_cost == 0 or spare_gold >= role_cost):
            weights[ACTION_ROLECHECK] = 0.10 if self.round_number < 4 else 0.75
        if actor.is_thief:
            if not actor.theft_used:
                weights[ACTION_STEAL] = 0.08 + 0.45 * self.config.thief_aggression
        else:
            weights[ACTION_TAX] = 0.10

        action = self._weighted_choice(weights)
        if action == ACTION_ROLECHECK:
            return Declaration(actor.pid, action, self.rng.choice(unknown_roles))
        if action in (ACTION_STEAL, ACTION_TAX):
            # Gold is hidden; elites are the best bet because they start richer.
            known_elites = [
                pid for pid in others if knowledge.role_known.get(pid) == "elite"
            ]
            return Declaration(
                actor.pid, action, self.rng.choice(known_elites or others)
            )

        target = self._most_interesting(actor, others)
        item, location, suspect = self._best_question(actor, target)
        return Declaration(actor.pid, action, target, item, location, suspect)

    def _most_interesting(self, actor: Player, candidates: Iterable[int]) -> int:
        """The candidate the actor's notebook has the most open questions about."""
        scores = {
            pid: actor.knowledge.open_questions_about(pid) for pid in candidates
        }
        best = max(scores.values())
        return self.rng.choice([pid for pid, score in scores.items() if score == best])

    def _best_question(
        self, actor: Player, target_pid: int
    ) -> tuple[int, int, int | None]:
        knowledge = actor.knowledge
        unverified = knowledge.unverified_items_of(target_pid)
        stolen = knowledge.proven_stolen_items()

        # Name something the target may hold. If nothing is open in a category,
        # name something he certainly lacks, so that "niets" stays informative.
        def pick(candidates: list[int], excluded: list[int], total: int) -> int:
            if candidates:
                return self.rng.choice(candidates)
            if excluded:
                return self.rng.choice(excluded)
            return self.rng.randrange(total)

        item = pick(
            [
                candidate
                for candidate in knowledge.candidate_items_for(target_pid)
                if candidate not in unverified
            ],
            [
                candidate
                for candidate in range(self.config.item_count)
                if (candidate, target_pid) in knowledge.item_not_owned
                and candidate not in stolen
            ],
            self.config.item_count,
        )
        location = pick(
            knowledge.candidate_locations_for(target_pid),
            [
                candidate
                for candidate in range(self.config.location_count)
                if (candidate, target_pid) in knowledge.location_not_owned
            ],
            self.config.location_count,
        )
        suspect = None
        if self.config.suspect_cards:
            suspect = pick(
                knowledge.candidate_suspects_for(target_pid),
                [
                    candidate
                    for candidate in range(self.config.number_of_players)
                    if (candidate, target_pid) in knowledge.suspect_card_not_owned
                ],
                self.config.number_of_players,
            )
        return item, location, suspect

    def _execute_action(self, declaration: Declaration, room: list[int]) -> None:
        actor = self.players[declaration.actor]
        target = self.players[declaration.target]
        cost = self._action_cost(declaration)
        self.action_counts[declaration.action] += 1
        if actor.physical_gold < cost:
            self.action_counts["vervallen_om_goud"] += 1
            self._log(
                "action_failed",
                actor=actor.pid,
                target=target.pid,
                action=declaration.action,
            )
            return
        if declaration.action == ACTION_TAX:
            amount = min(1, target.physical_gold)
            actor.physical_gold += amount
            target.physical_gold -= amount
            self._expose_role(room, actor.pid, "elite")
        elif declaration.action == ACTION_STEAL:
            amount = min(2, target.physical_gold)
            actor.physical_gold += amount
            target.physical_gold -= amount
            actor.theft_used = True
            self._expose_role(room, actor.pid, "dief")
        elif declaration.action == ACTION_ROLECHECK:
            actor.physical_gold -= cost
            target.physical_gold += cost
            actor.knowledge.record_role(target.pid, target.role)
        elif declaration.action == ACTION_SEARCH:
            # The target shows his real item card, never his false one.
            actor.physical_gold -= cost
            target.physical_gold += cost
            for item in target.real_items:
                actor.knowledge.record_exact_item(target.pid, item)
        elif declaration.action == ACTION_QUESTION:
            assert declaration.item is not None
            assert declaration.location is not None
            self._ask_card(
                actor,
                target,
                declaration.item,
                declaration.location,
                declaration.suspect,
                room,
            )
        else:
            raise AssertionError(f"onbekende actie {declaration.action}")

    def _action_cost(self, declaration: Declaration) -> int:
        if declaration.action == ACTION_SEARCH:
            return SEARCH_COST
        if declaration.action == ACTION_ROLECHECK:
            return self._rolecheck_cost()
        return 0

    def _rolecheck_cost(self) -> int:
        return {1: 3, 2: 2, 3: 1}.get(self.round_number, 0)

    def _ask_card(
        self,
        actor: Player,
        target: Player,
        item: int,
        location: int,
        suspect: int | None,
        room: list[int],
    ) -> None:
        real_options: list[tuple[str, int]] = []
        if item in target.real_items:
            real_options.append(("item", item))
        if location in target.real_locations:
            real_options.append(("location", location))
        if suspect is not None and target.real_suspect == suspect:
            real_options.append(("suspect", suspect))

        shown: tuple[str, int, bool] | None = None
        false_matches = target.is_thief and target.false_item == item
        shows_false = (
            false_matches and self.rng.random() < self.config.false_card_frequency
        )
        if shows_false:
            shown = ("item", item, False)
        elif real_options:
            kind, value = self.rng.choice(real_options)
            shown = (kind, value, True)

        witnesses = [self.players[pid] for pid in room if pid != target.pid]
        if shown is None:
            self.action_counts["geen_kaart"] += 1
            for observer in witnesses:
                observer.knowledge.record_not_owned(
                    target.pid, item, location, suspect
                )
                self.no_card_observation_count += 1
            self._log(
                "no_card",
                actor=actor.pid,
                target=target.pid,
                item=item,
                location=location,
                suspect=suspect,
                observers=[observer.pid for observer in witnesses],
            )
            return

        kind, value, is_true = shown
        if kind == "location":
            actor.knowledge.record_exact_location(target.pid, value)
        elif kind == "suspect":
            actor.knowledge.record_exact_suspect(target.pid, value)
        else:
            actor.knowledge.record_plain_item_seen(target.pid, value)

        # A third player in the room sees that a card was shown, not which one.
        for observer in witnesses:
            if observer.pid != actor.pid:
                observer.knowledge.record_plain_witness(
                    target.pid, item, location, suspect
                )
        self._log(
            "card_shown",
            actor=actor.pid,
            target=target.pid,
            item=item,
            location=location,
            suspect=suspect,
            shown_kind=kind,
            true_card=is_true,
            observers=[pid for pid in room if pid != target.pid],
        )

    def _expose_role(self, room: list[int], pid: int, role: str) -> None:
        for observer_pid in room:
            if observer_pid != pid:
                self.players[observer_pid].knowledge.record_role(pid, role)
        if role == "dief" and pid not in self.public_unmasked:
            # Theft exposes a thief only to the room, not to the entire table.
            pass

    def _town_crier(self) -> None:
        """Blind auction: the winning bidders each have one real card announced."""
        bids = [
            bid for bid in map(self._crier_bid, self.players) if bid is not None
        ]
        announcements: list[tuple[str, int]] = []
        for amount, _, pid, targets in winning_bids(bids, self.config.crier_slots):
            buyer = self.players[pid]
            target = self._most_interesting(buyer, targets)
            cards = self.crier_cards[target]
            if self.config.crier_memory:
                cards = [
                    card
                    for card in cards
                    if (target, card) not in self.crier_announced
                ]
                if not cards:
                    # "Geen kaartje meer": the buyer keeps his bid.
                    self.crier_exhausted[pid].add(target)
                    continue
            card = self.rng.choice(cards)
            kind, value = card
            buyer.physical_gold -= amount
            self.physical_gold_spent_on_information += amount
            self.crier_gold += amount
            self.action_counts["omroep"] += 1
            if (target, card) in self.crier_announced:
                self.action_counts["omroep_herhaling"] += 1
            self.crier_announced.add((target, card))
            # Only the buyer learns whose card it is.
            if kind == "item":
                buyer.knowledge.record_exact_item(target, value)
            elif kind == "location":
                buyer.knowledge.record_exact_location(target, value)
            else:
                buyer.knowledge.record_exact_suspect(target, value)
            announcements.append(card)
            self._log(
                "omroep", buyer=pid, target=target, kind=kind, value=value, bid=amount
            )
        # Announced together at the end of the step, without owner or buyer.
        for kind, value in announcements:
            for player in self.players:
                if kind == "item":
                    player.knowledge.record_public_real_item(value)
                elif kind == "location":
                    player.knowledge.record_public_real_location(value)
                else:
                    player.knowledge.record_role(value, "elite")

    def _crier_bid(
        self, actor: Player
    ) -> tuple[int, float, int, list[int]] | None:
        """An elite's bid: gold is worth nothing to him once the game is over."""
        knowledge = actor.knowledge
        if actor.is_thief or knowledge.exact_solution() is not None:
            return None
        # Keep 2 gold to send the solution and enough to search every thief
        # whose real item is still unknown. Everything else is there to bid.
        unsearched = self.config.thieves - sum(
            pid in knowledge.item_owner.values()
            for pid in knowledge.proven_thieves()
        )
        budget = actor.physical_gold - 2 - SEARCH_COST * unsearched
        if budget < 1:
            return None
        location_cards = self.config.real_location_cards_per_player
        elite_cards = (
            self.config.real_item_cards_per_player
            + location_cards
            + int(self.config.suspect_cards)
        )
        chances: dict[int, float] = {}
        for pid in range(self.config.number_of_players):
            if (
                pid == actor.pid
                or pid in self.crier_exhausted[actor.pid]
                or knowledge.open_questions_about(pid) == 0
            ):
                continue
            known = sum(owner == pid for owner in knowledge.location_owner.values())
            if knowledge.role_known.get(pid) == "dief":
                # Only a thief's location can be announced.
                pool = location_cards
            else:
                known += sum(owner == pid for owner in knowledge.item_owner.values())
                known += sum(
                    owner == pid for owner in knowledge.suspect_card_owner.values()
                )
                pool = elite_cards
            if pool > known:
                chances[pid] = (pool - known) / pool
        if not chances:
            return None
        # Choose whoever most likely yields a new card, and bid a larger share
        # of the budget the closer the notebook is to the full solution.
        best_chance = max(chances.values())
        return (
            max(1, math.ceil(budget * knowledge.completion())),
            self.rng.random(),
            actor.pid,
            [pid for pid, chance in chances.items() if chance == best_chance],
        )

    def _note_milestones(self) -> None:
        thieves = self.config.thieves
        checks = {
            "locatie": lambda notes: len(notes.proven_true_locations()) == 1,
            "dieven": lambda notes: len(notes.proven_thieves()) == thieves,
            "voorwerpen": lambda notes: len(notes.proven_stolen_items()) == thieves,
        }
        for name, known in checks.items():
            if self.milestones[name] is None and any(
                known(player.knowledge)
                for player in self.players
                if not player.is_thief
            ):
                self.milestones[name] = self.round_number

    def _send_information(self) -> None:
        assert self.sheriff is not None
        for pid in self._table_order():
            player = self.players[pid]
            if player.physical_gold < 2:
                continue
            if player.is_thief:
                self._thief_tip(player)
            else:
                self._elite_guess(player)
            if self.elite_winner is not None:
                return

    def _talk_at_table(self) -> None:
        for source in self.players:
            # Optional model of honest table talk. A thief has no reason to hand
            # out true facts, so only elites share.
            if source.is_thief:
                continue
            if self.rng.random() >= self.config.communication_rate:
                continue
            targets = [player.pid for player in self.players if player.pid != source.pid]
            target = self.players[self.rng.choice(targets)]
            facts: list[tuple[str, int, int | str]] = []
            for item, owner in source.knowledge.item_owner.items():
                if target.knowledge.item_owner.get(item) != owner:
                    facts.append(("item", item, owner))
            for location, owner in source.knowledge.location_owner.items():
                if target.knowledge.location_owner.get(location) != owner:
                    facts.append(("location", location, owner))
            for pid, role in source.knowledge.role_known.items():
                # "I am an elite" proves nothing: a thief would say the same.
                if pid != source.pid and target.knowledge.role_known.get(pid) != role:
                    facts.append(("role", pid, role))
            if not facts:
                continue
            kind, value, evidence = self.rng.choice(facts)
            if kind == "item":
                target.knowledge.record_exact_item(int(evidence), value)
            elif kind == "location":
                target.knowledge.record_exact_location(int(evidence), value)
            else:
                target.knowledge.record_role(value, str(evidence))
            self.action_counts["informatie_delen"] += 1
            self._log(
                "trusted_information",
                source=source.pid,
                target=target.pid,
                kind=kind,
                value=value,
                evidence=evidence,
            )

    def _elite_guess(self, player: Player) -> None:
        solution = player.knowledge.exact_solution()
        if solution is None:
            return
        confidence = 1.0
        player.physical_gold -= 2
        self.physical_gold_spent_on_information += 2
        stolen, location, thieves = solution
        correct = (
            stolen == self.stolen_items
            and location == self.true_location
            and thieves == self.thief_ids
        )
        if correct:
            self.elite_winner = player.pid
            self._log(
                "elite_win",
                actor=player.pid,
                confidence=confidence,
            )
        else:
            self.wrong_guess_count += 1
            self._log(
                "wrong_guess",
                actor=player.pid,
                guessed_items=sorted(stolen),
                guessed_location=location,
                guessed_thieves=sorted(thieves),
            )

    def _thief_tip(self, player: Player) -> None:
        # Like the elites, a thief only sends what his notebook proves.
        knowledge = player.knowledge
        choices: list[tuple[int, str, int]] = []
        for thief in sorted(
            knowledge.proven_thieves()
            - {player.pid}
            - self.public_unmasked
            - player.claimed_thieves
        ):
            reward = UNMASK_REWARDS[self.config.thieves][len(self.public_unmasked)]
            choices.append((reward, "dief", thief))
        if not player.claimed_location and knowledge.public_location is None:
            for location in knowledge.proven_true_locations():
                choices.append((4, "locatie", location))
        for item in sorted(
            knowledge.proven_stolen_items()
            - knowledge.public_stolen_items
            - {player.false_item}
            - player.claimed_items
        ):
            choices.append((4, "voorwerp", item))

        if not choices:
            return
        best_reward = max(reward for reward, _, _ in choices)
        best = [choice for choice in choices if choice[0] == best_reward]
        _, kind, value = self.rng.choice(best)
        player.physical_gold -= 2
        self.physical_gold_spent_on_information += 2
        self.tip_counts[f"{kind}_poging"] += 1

        correct = False
        reward = 0
        if kind == "dief":
            player.claimed_thieves.add(value)
            correct = value in self.thief_ids
            if correct:
                self._unmask(value)
                reward = UNMASK_REWARDS[self.config.thieves][
                    len(self.public_unmasked) - 1
                ]
        elif kind == "locatie":
            player.claimed_location = True
            correct = value == self.true_location
            reward = 4
        elif kind == "voorwerp":
            player.claimed_items.add(value)
            correct = value in self.stolen_items
            reward = 4

        if correct:
            player.digital_gold += reward
            self.tip_counts[f"{kind}_juist"] += 1
            if kind != "dief":
                self.secret_tips.add((kind, value, player.pid))
                if self.public_facts_released:
                    self._publish_fact(kind, value)
        self._log(
            "thief_tip",
            actor=player.pid,
            kind=kind,
            value=value,
            correct=correct,
            reward=reward if correct else 0,
            public=self.public_facts_released and correct,
        )

    def _unmask(self, pid: int) -> None:
        if pid in self.public_unmasked:
            raise AssertionError("een dief kan niet tweemaal openbaar worden")
        self.public_unmasked.add(pid)
        self.public_unmasked_round[pid] = self.round_number
        self.players[pid].public_round = self.round_number
        observation = {"type": "public_thief", "pid": pid, "round": self.round_number}
        self.events.append(observation)
        for player in self.players:
            player.knowledge.record_role(pid, "dief")
        if len(self.public_unmasked) == self.config.thieves:
            self.public_facts_released = True
            self.facts_public_round = self.round_number
            for kind, value, _ in sorted(self.secret_tips):
                self._publish_fact(kind, value)

    def _publish_fact(self, kind: str, value: int) -> None:
        for player in self.players:
            if kind == "locatie":
                player.knowledge.record_public_location(value)
            elif kind == "voorwerp":
                player.knowledge.record_public_item(value)
        self.events.append(
            {"round": self.round_number, "type": f"public_{kind}", "value": value}
        )

    def _thief_winners(self) -> list[int]:
        thieves = [self.players[pid] for pid in self.thief_ids]
        maximum = max(player.total_gold for player in thieves)
        tied = [player for player in thieves if player.total_gold == maximum]
        digital_max = max(player.digital_gold for player in tied)
        tied = [player for player in tied if player.digital_gold == digital_max]
        unmasked_keys = [
            (
                self.round_number + 1
                if player.public_round is None
                else player.public_round
            )
            for player in tied
        ]
        latest_unmasked = max(unmasked_keys)
        return sorted(
            player.pid
            for player, key in zip(tied, unmasked_keys)
            if key == latest_unmasked
        )

    def _assert_invariants(self) -> None:
        for player in self.players:
            assert player.physical_gold >= 0
            assert player.digital_gold >= 0
        expected_physical = (
            self.initial_physical_gold - self.physical_gold_spent_on_information
        )
        actual_physical = sum(player.physical_gold for player in self.players)
        assert expected_physical == actual_physical
        # Soundness: everything a notebook claims must be true in this game.
        elite_items = {
            item
            for player in self.players
            if not player.is_thief
            for item in player.real_items
        }
        real_locations = {
            location for player in self.players for location in player.real_locations
        }
        for player in self.players:
            knowledge = player.knowledge
            assert knowledge.public_real_items <= elite_items
            assert knowledge.public_real_locations <= real_locations
            for item, owner in knowledge.item_owner.items():
                assert item in self.players[owner].real_items
            for item, pid in knowledge.item_not_owned:
                assert item not in self.players[pid].real_items
            for location, owner in knowledge.location_owner.items():
                assert location in self.players[owner].real_locations
            for location, pid in knowledge.location_not_owned:
                assert location not in self.players[pid].real_locations
            for suspect, holder in knowledge.suspect_card_owner.items():
                assert self.players[holder].real_suspect == suspect
            for suspect, pid in knowledge.suspect_card_not_owned:
                assert self.players[pid].real_suspect != suspect
            for pid, role in knowledge.role_known.items():
                assert self.players[pid].role == role
            assert knowledge.proven_stolen_items() <= self.stolen_items
            assert knowledge.proven_true_locations() <= {self.true_location}

    def _weighted_choice(self, weights: dict[str, float]) -> str:
        options = [(name, max(0.0, weight)) for name, weight in weights.items()]
        choices = [name for name, weight in options if weight > 0]
        total = sum(weight for _, weight in options)
        draw = self.rng.random() * total
        cumulative = 0.0
        for name, weight in options:
            cumulative += weight
            if weight > 0 and draw <= cumulative:
                return name
        return choices[-1]

    def _log(self, event_type: str, **values: Any) -> None:
        if not self.config.verbose:
            return
        self.events.append({"round": self.round_number, "type": event_type, **values})


def run_game(config: GameConfig, seed: int) -> GameResult:
    return Game(config, seed).run()


def percentile(values: list[float], percentage: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = min(len(ordered) - 1, math.ceil(len(ordered) * percentage / 100) - 1)
    return ordered[rank]


def _mean(values: Iterable[float]) -> float:
    values = list(values)
    return statistics.mean(values) if values else 0.0


def summarize(results: list[GameResult]) -> dict[str, Any]:
    games = len(results)
    rounds = [float(result.rounds) for result in results]
    won = [result.rounds for result in results if result.winner == "elite"]
    gold = [values for result in results for values in result.final_gold.values()]
    elite_gold = [values["physical"] for values in gold if values["role"] == "elite"]
    thief_gold = [values for values in gold if values["role"] == "dief"]

    def per_game(counts: str, key: str) -> float:
        return _mean(getattr(result, counts)[key] for result in results)

    def milestone(name: str) -> float:
        return _mean(
            result.milestones[name]
            for result in results
            if result.milestones[name] is not None
        )

    return {
        "games": games,
        "elite_win_rate": len(won) / games,
        "mean_rounds": statistics.mean(rounds),
        "median_rounds": statistics.median(rounds),
        "rounds_p90": percentile(rounds, 90),
        "within_6_rounds": sum(value <= 6 for value in won) / games,
        "within_8_rounds": sum(value <= 8 for value in won) / games,
        "within_10_rounds": sum(value <= 10 for value in won) / games,
        "location_known_round": milestone("locatie"),
        "thieves_known_round": milestone("dieven"),
        "items_known_round": milestone("voorwerpen"),
        "mean_first_unmasked_round": _mean(
            result.first_unmasked_round
            for result in results
            if result.first_unmasked_round is not None
        ),
        "all_thieves_public_rate": sum(
            result.facts_public_round is not None for result in results
        )
        / games,
        "public_thief_rate": statistics.mean(
            len(result.public_thieves) / RULES[result.player_count][0]
            for result in results
        ),
        "mean_knowledge_completion": statistics.mean(
            result.final_knowledge_completion for result in results
        ),
        "mean_wrong_guesses": statistics.mean(
            result.wrong_guess_count for result in results
        ),
        "mean_no_card_observations": statistics.mean(
            result.no_card_observation_count for result in results
        ),
        "elite_gold_mean": _mean(elite_gold),
        "elite_broke_rate": sum(value < 2 for value in elite_gold) / len(elite_gold),
        "thief_physical_mean": _mean(values["physical"] for values in thief_gold),
        "thief_digital_mean": _mean(values["digital"] for values in thief_gold),
        "mean_thief_winner_gold": _mean(
            max(result.final_gold[pid]["total"] for pid in result.thief_winner)
            for result in results
        ),
        "crier_gold_per_game": _mean(result.crier_gold for result in results),
        "actions_per_game": {
            name: per_game("action_counts", name)
            for name in (
                ACTION_QUESTION,
                ACTION_SEARCH,
                ACTION_ROLECHECK,
                ACTION_STEAL,
                ACTION_TAX,
                "omroep",
                "omroep_herhaling",
            )
        },
        "tips_per_game": {
            kind: per_game("tip_counts", f"{kind}_juist")
            for kind in ("dief", "locatie", "voorwerp")
        },
    }


def _print_report(report: dict[str, dict[str, Any]]) -> None:
    print("\nTEMPO - rondes tot een elite de juiste oplossing verstuurt")
    print(
        "spelers | gewonnen | mediaan | p90 | <=6 | <=8 | <=10 | "
        "eerste elite kent locatie / dieven / voorwerpen (gem. ronde)"
    )
    for players, row in report.items():
        print(
            f"{players:>7} | {row['elite_win_rate']:>8.0%} | "
            f"{row['median_rounds']:>7.0f} | {row['rounds_p90']:>3.0f} | "
            f"{row['within_6_rounds']:>4.0%} | {row['within_8_rounds']:>4.0%} | "
            f"{row['within_10_rounds']:>4.0%} | {row['location_known_round']:>5.1f} / "
            f"{row['thieves_known_round']:>4.1f} / {row['items_known_round']:>4.1f}"
        )

    print("\nGOUD - gemiddeld aan het eind van het spel")
    print(
        "spelers | elite fysiek | elites <2 goud | dief fysiek | dief digitaal | "
        "rijkste dief | geboden bij omroeper (per spel)"
    )
    for players, row in report.items():
        print(
            f"{players:>7} | {row['elite_gold_mean']:>12.1f} | "
            f"{row['elite_broke_rate']:>14.0%} | {row['thief_physical_mean']:>11.1f} | "
            f"{row['thief_digital_mean']:>13.1f} | "
            f"{row['mean_thief_winner_gold']:>12.1f} | {row['crier_gold_per_game']:>6.1f}"
        )

    print("\nACTIES - gemiddeld per spel")
    print(
        "spelers | vragen | fouilleren | rolcheck | stelen | belasting | "
        "omroepen (herhaald) | verklikt dief / locatie / voorwerp | "
        "1e dief openbaar (ronde) | alle dieven openbaar"
    )
    for players, row in report.items():
        actions = row["actions_per_game"]
        tips = row["tips_per_game"]
        print(
            f"{players:>7} | {actions[ACTION_QUESTION]:>6.1f} | "
            f"{actions[ACTION_SEARCH]:>10.1f} | {actions[ACTION_ROLECHECK]:>8.1f} | "
            f"{actions[ACTION_STEAL]:>6.1f} | {actions[ACTION_TAX]:>9.1f} | "
            f"{actions['omroep']:>8.1f} ({actions['omroep_herhaling']:>4.1f}) | "
            f"{tips['dief']:>4.1f} / {tips['locatie']:>4.1f} / {tips['voorwerp']:>4.1f} | "
            f"{row['mean_first_unmasked_round']:>6.1f} | "
            f"{row['all_thieves_public_rate']:>5.0%}"
        )


def _self_test() -> None:
    for player_count, rule in RULES.items():
        thieves, items, locations, thief_gold, elite_gold, room_size = rule
        assert thieves == min(3, max(2, player_count // 3))
        assert items == player_count + thieves
        assert locations == player_count + 1
        assert room_size in (2, 3)
        assert thief_gold > 0 and elite_gold > thief_gold
        for reward_index in range(thieves):
            assert UNMASK_REWARDS[thieves][reward_index] >= 3
    # Lots decide a tie for the last places, unless nobody bid more.
    assert winning_bids([(3, 0.5, "a"), (2, 0.5, "b"), (1, 0.5, "c")], 2) == [
        (3, 0.5, "a"),
        (2, 0.5, "b"),
    ]
    assert winning_bids(
        [(3, 0.1, "a"), (1, 0.2, "b"), (1, 0.9, "c"), (1, 0.5, "d")], 2
    ) == [(3, 0.1, "a"), (1, 0.9, "c")]
    assert winning_bids(
        [(2, 0.1, "a"), (2, 0.2, "b"), (2, 0.3, "c"), (1, 0.9, "d")], 2
    ) == [(2, 0.3, "c"), (2, 0.2, "b"), (2, 0.1, "a")]
    knowledge = KnowledgeState(4, 6, 5, 2)
    knowledge.record_not_owned(1, 3, 4)
    assert (3, 1) in knowledge.item_not_owned
    assert (4, 1) in knowledge.location_not_owned
    knowledge.record_exact_item(2, 3)
    try:
        knowledge.record_exact_item(1, 3)
    except AssertionError:
        pass
    else:
        raise AssertionError("tegenstrijdige itemeigenaar werd niet afgewezen")

    # Three "niets" answers prove the answer, because I know my own cards.
    # My person card names player 1, so both elites are known from the start.
    notes = KnowledgeState(4, 6, 5, 2, suspect_cards_enabled=True)
    notes.record_own_cards(0, [0], [0], 1)
    assert notes.proven_thieves() == {2, 3}
    for other in (1, 2, 3):
        notes.record_not_owned(other, 5, 4, 3)
    assert notes.proven_stolen_items() == {5}
    assert notes.proven_true_locations() == {4}

    # Caught: a second item card from a player whose real item is known.
    caught = KnowledgeState(5, 7, 6, 2, suspect_cards_enabled=True)
    caught.record_own_cards(0, [0], [0], 0)
    caught.record_exact_item(1, 1)
    caught.record_plain_item_seen(1, 2)
    assert caught.proven_stolen_items() == {2}
    assert caught.role_known[1] == "dief"

    # A third player works out which unseen card was shown.
    witness = KnowledgeState(5, 7, 6, 2, suspect_cards_enabled=True)
    witness.record_own_cards(0, [0], [0], 0)
    witness.record_not_owned(1, 6, 2, 4)
    witness.record_plain_witness(1, 3, 2, 4)
    assert (3, 1) in witness.tentative_cards
    assert (3, 2) in witness.item_not_owned
    witness.record_role(1, "elite")
    assert witness.item_owner[3] == 1

    # Showing a person card proves that the holder is an elite as well.
    holder = KnowledgeState(6, 8, 7, 2, suspect_cards_enabled=True)
    holder.record_own_cards(0, [0], [0], 0)
    holder.record_exact_suspect(1, 2)
    assert holder.role_known[1] == "elite" and holder.role_known[2] == "elite"

    # Town crier: an announced item is never a thief's, and once every real
    # item is accounted for the rest is stolen.
    crier = KnowledgeState(4, 6, 5, 2, suspect_cards_enabled=True)
    crier.record_own_cards(0, [0], [0], 0)
    crier.record_role(2, "dief")
    crier.record_public_real_item(1)
    assert (1, 2) in crier.item_not_owned
    crier.record_exact_item(2, 2)
    crier.record_exact_item(3, 3)
    assert crier.proven_stolen_items() == {4, 5}
    assert crier.item_owner[1] == 1
    assert crier.proven_thieves() == {2, 3}

    assert not GameConfig(6).crier_memory and GameConfig(7).crier_memory
    for seed in range(5):
        result = run_game(GameConfig(12, max_rounds=3), seed)
        assert result.rounds <= 3
        assert all(
            values["physical"] >= 0
            for values in result.final_gold.values()
        )
    for remembers in (False, True):
        played = run_game(
            GameConfig(7, max_rounds=8, crier_remembers=remembers, verbose=True), 123
        )
        assert played.action_counts[ACTION_QUESTION] and played.action_counts["omroep"]
        assert remembers == (played.action_counts["omroep_herhaling"] == 0)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Simuleer Elites of Nottingham volgens de actuele spelregels."
    )
    parser.add_argument("--players", type=int, nargs="+", default=list(RULES))
    parser.add_argument("--games", type=int, default=100)
    parser.add_argument(
        "--rounds",
        type=int,
        default=0,
        help=(
            "Optionele meetcut-off. 0 is de standaard: speel door tot een elite "
            "de exacte oplossing heeft."
        ),
    )
    parser.add_argument(
        "--item-cards",
        type=int,
        default=1,
        help="Aantal echte voorwerpkaarten per speler.",
    )
    parser.add_argument(
        "--location-cards",
        type=int,
        default=1,
        help="Aantal echte locatiekaarten per speler.",
    )
    parser.add_argument(
        "--suspect-cards",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "Persoonskaarten en vragen over voorwerp, locatie en verdachte. "
            "Gebruik --no-suspect-cards alleen voor de oude variant."
        ),
    )
    parser.add_argument(
        "--omroeper-onthoudt",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "De omroeper herhaalt geen kaartje. Standaard automatisch: uit tot en "
            f"met {CRIER_MEMORY_FROM - 1} spelers, aan vanaf {CRIER_MEMORY_FROM} spelers."
        ),
    )
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument(
        "--thief-aggression",
        type=float,
        default=0.55,
    )
    parser.add_argument("--false-card-frequency", type=float, default=0.70)
    parser.add_argument(
        "--communication-rate",
        type=float,
        default=0.0,
        help=(
            "Optioneel botmodel voor eerlijk overleg buiten de kaartacties: de "
            "kans per ronde dat een elite één zeker feit aan een andere speler "
            "vertelt. Standaard 0: alleen informatie uit officiële acties."
        ),
    )
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument(
        "--progress",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Toon voortgang terwijl de spellen worden gesimuleerd.",
    )
    parser.add_argument("--json", type=str, help="Schrijf de volledige samenvatting als JSON.")
    parser.add_argument("--self-test", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    if args.self_test:
        _self_test()
        print("self-test: ok")
        return

    report: dict[str, Any] = {}
    sharing_profile = {
        0.0: "geen extra overleg, alleen de kaartacties en het eigen schema",
        1.0: "iedere elite deelt elke ronde één zeker feit",
    }.get(
        args.communication_rate,
        f"iedere elite deelt met kans {args.communication_rate:.0%} één zeker feit",
    )
    crier_profile = {
        None: f"automatisch (vanaf {CRIER_MEMORY_FROM} spelers)",
        True: "altijd",
        False: "nooit",
    }[args.omroeper_onthoudt]
    print(
        f"Simulatieprofiel: exacte oplossingen, persoonskaarten="
        f"{'aan' if args.suspect_cards else 'uit'}, omroeper onthoudt: "
        f"{crier_profile}, {sharing_profile}.",
        file=sys.stderr,
        flush=True,
    )
    for player_count in args.players:
        config = GameConfig(
            player_count,
            max_rounds=None if args.rounds == 0 else args.rounds,
            real_item_cards_per_player=args.item_cards,
            real_location_cards_per_player=args.location_cards,
            suspect_cards=args.suspect_cards,
            thief_aggression=args.thief_aggression,
            false_card_frequency=args.false_card_frequency,
            communication_rate=args.communication_rate,
            crier_remembers=args.omroeper_onthoudt,
            verbose=args.verbose,
        )
        if args.progress:
            print(
                f"Simuleer {args.games} spellen met {player_count} spelers...",
                file=sys.stderr,
                flush=True,
            )
        results = []
        progress_interval = max(1, args.games // 10)
        for trial in range(args.games):
            results.append(
                run_game(
                    config,
                    args.seed + player_count * 100_000 + trial,
                )
            )
            completed = trial + 1
            if (
                args.progress
                and (completed % progress_interval == 0 or completed == args.games)
            ):
                print(
                    f"  {player_count} spelers: {completed}/{args.games} spellen",
                    file=sys.stderr,
                    flush=True,
                )
        report[str(player_count)] = summarize(results)
        if args.verbose and results:
            print(json.dumps(results[0].summary_dict(), indent=2, ensure_ascii=False))

    _print_report(report)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as output:
            json.dump(report, output, indent=2, ensure_ascii=False)
        print(f"\nJSON geschreven naar {args.json}")


if __name__ == "__main__":
    main()
