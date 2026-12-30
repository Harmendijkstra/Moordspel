"""Monte Carlo simulation for Elites of Nottingham.

The rules it plays by default:

* A round is: sheriff, rooms, two room actions each. There is no town crier.
* The treasury everybody looks for is one room of a castle of three wings by
  three floors. A location card names a wing or a floor where it is not.
  There are four such cards and every player holds one of them. A question
  names a room; a location card that rules that room out must be shown.
* Every real item of the elites is on two cards, held by two elites. A
  thief's real item is on one card, and so is his false (stolen) item.
* The race. There are two thieves, or four from ten players. They work in
  gangs of two that know each other from the start and look for the room as
  well. From seven players all thieves hold the same location card. When both
  thieves of a gang have sent the
  room, the alarm sounds: the elites then have one more round to send the full
  solution, and at least until the end of the escape round of the table. If
  none does, the thieves win.
* A thief starts without gold. Sending a room costs him nothing, but after a
  wrong room he may not send in the next two rounds. Searching costs him
  nothing either, so that searching does not give an elite away.
* A thief may steal twice, or once when there are four thieves, whenever he
  wants, each time as much gold as there are players. Gold is secret.

The command line switches turn each of these rules on or off, and bring the
town crier back. Every bot keeps a notebook and only acts on facts that are
certain.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# Result files with a bare name go into this folder next to the script.
RESULTS_DIR = Path(__file__).resolve().parent / "results"


# players: thieves, thief gold, elite gold, max room size
RULES = {
    4: (2, 0, 14, 2),
    5: (2, 0, 12, 3),
    6: (2, 0, 14, 3),
    7: (2, 0, 11, 3),
    8: (2, 0, 14, 3),
    9: (2, 0, 14, 3),
    10: (4, 0, 20, 3),
    11: (4, 0, 20, 3),
    12: (4, 0, 36, 3),
}
# Rounds the elites still get after every thief has sent the room.
ALARM_ROUNDS = {4: 1, 5: 1, 6: 1, 7: 1, 8: 1, 9: 1, 10: 1, 11: 1, 12: 1}
SEARCH_COST = 2
SEND_COST = 2
# All thieves hold the same location card when there are this many elites.
SAME_LINE_ELITES = 5
# The thieves cannot escape before the end of this round.
ESCAPE_ROUND = {4: 4, 5: 5, 6: 5, 7: 5, 8: 5, 9: 5, 10: 6, 11: 6, 12: 6}
# Elite gold and escape round per level. RULES and ESCAPE_ROUND hold the
# beginner level, the default in the app. Chosen from tune3.py so that the
# prevented heist stays the most common ending, while a thief scores clearly
# fewer points than an elite for beginners and about as many for advanced
# players (quietly puzzling thieves, see points()).
LEVELS = {
    "beginner": {players: (RULES[players][2], ESCAPE_ROUND[players]) for players in RULES},
    "gemiddeld": {
        4: (14, 3), 5: (9, 5), 6: (12, 5), 7: (9, 5), 8: (20, 4),
        9: (13, 5), 10: (30, 5), 11: (22, 5), 12: (30, 6),
    },
    "gevorderd": {
        4: (12, 4), 5: (9, 4), 6: (14, 4), 7: (8, 5), 8: (16, 4),
        9: (14, 4), 10: (22, 5), 11: (20, 5), 12: (25, 6),
    },
}
# How the thief bots play: when they steal ("asap" or "need"), with how many
# rooms left they try one, and with how many they stake their last chance.
# Quiet puzzling: the levels are tuned on it. Blind guessing ("need", 9, 0)
# gave a thief more points with 9, 11 and 12 players in 100 games.
THIEF_TACTIC = {
    4: ("need", 0, 0),
    5: ("need", 0, 0),
    6: ("need", 0, 0),
    7: ("need", 0, 0),
    8: ("need", 0, 0),
    9: ("need", 0, 0),
    10: ("need", 0, 0),
    11: ("need", 0, 0),
    12: ("need", 0, 0),
}
# Gold an elite bot keeps on top of the 2 to send, in case he is robbed.
THEFT_RESERVE = {players: 0 for players in range(4, 13)}
TWO_ROOM_ACTIONS_FROM = 4
DOUBLE_ITEMS_FROM = 4

# The castle: lines 0-2 are the wings, lines 3-5 the floors.
WINGS = (0, 1, 2)
FLOORS = (3, 4, 5)
LINES = WINGS + FLOORS

ELITE = "elite"
THIEF = "dief"


@dataclass
class GameConfig:
    players: int
    # The round in which the thieves steal: the last round of the banquet.
    round_limit: int = 6
    # Rounds that are played, to see when the elites would have solved it.
    horizon: int = 16
    double_from: int = DOUBLE_ITEMS_FROM
    # On how many cards every item of the elites is.
    item_copies: int = 2
    # Searching a player also shows his location card.
    search_shows_location: bool = False
    room_actions: int | None = None
    elite_gold: int | None = None
    thief_gold: int | None = None
    thief_count: int | None = None
    # "line": a question names one wing or floor. "room": it names a room, and
    # a location card that rules that room out must be shown.
    location_question: str = "room"
    own_name: bool = False
    # How often a thief may steal. In the race he steals once the alarm sounds.
    # None: twice with two thieves, once with four, so four thefts a game.
    steals: int | None = None
    # Gold a thief takes at once. None: as much as there are players.
    steal_amount: int | None = None
    # "alarm": a thief may only steal once the alarm has sounded. "always":
    # he may steal from the first round, and does.
    steal_when: str = "always"
    # When a thief who may always steal does so. "asap": at once. "need": only
    # when he lacks the gold to send, and after the alarm. None: the best
    # tactic that was found for this number of players.
    steal_plan: str | None = None
    # The thieves of a gang hold the same real item, like a pair of elites, so
    # that searching a player does not tell whether he is a thief.
    thief_real_pair: bool = False
    # A thief keeps the gold he steals. If not, it leaves the game.
    loot_kept: bool = False
    # The false item cards. "own": every thief has one of his own. "shared":
    # the thieves of a gang hold the same one, so that they can pass for a pair
    # of elites; there is then one stolen item for each gang. "both": every
    # thief of a gang holds all false cards of the gang, and shows the first.
    false_items: str = "own"
    # Searching costs a thief nothing, so that a player who searches does not
    # prove that he is an elite. Nobody sees the difference.
    thief_search_free: bool = True
    # A room that a thief tried in vain is made public, with his name.
    wrong_guess_public: bool = False
    # After a room tried in vain he may not send for this many more rounds.
    wrong_guess_wait: int = 2
    # Every room tried in vain gives the elites this many more alarm rounds.
    wrong_guess_alarm: int = 0
    # A thief tries a room when no more than this many rooms are left and he
    # keeps enough gold to send the right one. 0: he only sends what is certain.
    # None: the best tactic that was found for this number of players.
    thief_guess: int | None = None
    # He even stakes his last gold on it when no more than this many are left.
    thief_all_in: int | None = None
    # What sending the room costs a thief once his free one is used. None:
    # nothing.
    thief_send_cost: int | None = None
    # When allies and gang mates tell each other what they know. "always":
    # at any moment. "round": between two rounds, or when they share a room;
    # players in different rooms cannot confer.
    talk: str = "round"
    # The first round in which a thief may send a room.
    thief_send_from: int = 1
    # How many times a thief may send a room for nothing before he pays.
    thief_free_sends: int = 1
    # "open": everybody sees how much gold everybody has. "hidden": nobody
    # does. "report": hidden, but a thief can buy a list of everybody's gold
    # for as much gold as there are players.
    gold_info: str = "hidden"
    # Gold an elite keeps on top of the 2 to send, in case he is robbed.
    # None: the tuned amount for this number of players.
    theft_reserve: int | None = None
    # With a town crier every round ends with the blind auction of real cards.
    crier: bool = False
    # The race: the thieves look for the room as well and win when they send
    # it first. "any": one thief is enough. "all": every thief has to send it.
    # "gang": the two thieves of one gang are enough.
    race: str = "gang"
    # The alarm: once the thieves have sent the room, the elites get this many
    # more rounds to send the solution. None: the tuned number for this game.
    alarm_rounds: int | None = None
    # The thieves cannot escape before the end of this round, however early
    # the alarm sounds. None: the tuned round for this number of players.
    escape_round: int | None = None
    # The thieves are told who the other thieves are when the game starts.
    thieves_know: bool = False
    # How thieves team up. "": through their person cards. "none": never.
    # "pairs": in fixed gangs of two (three thieves form one gang) that know
    # each other from the start.
    thief_teams: str = "pairs"
    # Every thief holds the same location card, so that the thieves have to
    # get the other three from the elites. Needs at least three elites.
    thieves_same_line: bool = True
    false_card_frequency: float = 0.70
    verbose: bool = False

    def __post_init__(self) -> None:
        if self.players not in RULES:
            raise ValueError("spelerstal moet tussen 4 en 12 liggen")
        if self.steal_plan not in (None, "asap", "need"):
            raise ValueError("steal_plan moet asap of need zijn")
        if self.false_items not in ("own", "shared", "both"):
            raise ValueError("false_items moet own, shared of both zijn")
        if self.talk not in ("always", "round"):
            raise ValueError("talk moet always of round zijn")
        if self.steal_when not in ("alarm", "always"):
            raise ValueError("steal_when moet alarm of always zijn")
        if self.gold_info not in ("open", "hidden", "report"):
            raise ValueError("gold_info moet open, hidden of report zijn")
        if self.location_question not in ("line", "room"):
            raise ValueError("location_question moet line of room zijn")
        if self.race not in ("", "any", "all", "gang"):
            raise ValueError("race moet leeg, any, all of gang zijn")

    @property
    def thief_send(self) -> int:
        return self.thief_send_cost or 0

    @property
    def escape(self) -> int:
        if self.escape_round is not None:
            return self.escape_round
        return ESCAPE_ROUND[self.players]

    @property
    def plan(self) -> str:
        return self.steal_plan or THIEF_TACTIC[self.players][0]

    @property
    def guess(self) -> int:
        if self.thief_guess is not None:
            return self.thief_guess
        return THIEF_TACTIC[self.players][1]

    @property
    def all_in(self) -> int:
        if self.thief_all_in is not None:
            return self.thief_all_in
        return THIEF_TACTIC[self.players][2]

    @property
    def loot(self) -> int:
        return self.players if self.steal_amount is None else self.steal_amount

    @property
    def reserve(self) -> int:
        if self.theft_reserve is not None:
            return self.theft_reserve
        return THEFT_RESERVE[self.players] if self.max_steals else 0

    @property
    def max_steals(self) -> int:
        if self.steals is not None:
            return self.steals
        return 2 if self.thieves <= 2 else 1

    @property
    def thieves(self) -> int:
        if self.thief_count is not None:
            return self.thief_count
        return RULES[self.players][0]

    @property
    def elites(self) -> int:
        return self.players - self.thieves

    @property
    def doubled(self) -> bool:
        return self.players >= self.double_from

    @property
    def real_labels(self) -> int:
        """How many different items are on a real card."""
        if self.doubled:
            own = self.gangs if self.thief_real_pair else self.thieves
            return max(1, self.elites // self.item_copies) + own
        return self.players

    @property
    def gangs(self) -> int:
        if self.thieves_know:
            return 1
        if self.thief_teams == "pairs":
            return max(1, self.thieves // 2)
        return self.thieves

    @property
    def stolen_count(self) -> int:
        return self.gangs if self.false_items == "shared" else self.thieves

    @property
    def items(self) -> int:
        return self.real_labels + self.stolen_count

    @property
    def thief_start_gold(self) -> int:
        return self.thief_gold if self.thief_gold is not None else RULES[self.players][1]

    @property
    def elite_start_gold(self) -> int:
        return self.elite_gold if self.elite_gold is not None else RULES[self.players][2]

    @property
    def max_room(self) -> int:
        return RULES[self.players][3]

    @property
    def actions(self) -> int:
        if self.room_actions is not None:
            return self.room_actions
        return 2 if self.players >= TWO_ROOM_ACTIONS_FROM else 1

    @property
    def trio_allowed(self) -> bool:
        return self.elites % 2 == 1

    @property
    def crier_places(self) -> int:
        return math.ceil(self.players / 2)

    @property
    def alarm(self) -> int:
        if self.alarm_rounds is not None:
            return self.alarm_rounds
        return ALARM_ROUNDS[self.players]


@dataclass
class Notebook:
    """What one player knows for certain."""

    players: int
    thieves: int
    items: int
    real_labels: int
    doubled: bool
    # On how many cards an item of the elites is.
    copies: int = 2
    # Every thief holds the same location card.
    same_line: bool = False
    # A stolen item is on the false cards of both thieves of a gang.
    shared_false: bool = False
    # How many items are stolen. None: one for every thief.
    stolen_count: int | None = None
    # The thieves of a gang hold the same real item.
    pair_thieves: bool = False
    role: dict[int, str] = field(default_factory=dict)
    # pid -> the item on his real card.
    real_item: dict[int, int] = field(default_factory=dict)
    # (pid, item): he showed this item card after a question. It is his real
    # card or, if he is a thief, his false one.
    shown: set[tuple[int, int]] = field(default_factory=set)
    # (item, pid): this item is not on his real card.
    item_not: set[tuple[int, int]] = field(default_factory=set)
    stolen: set[int] = field(default_factory=set)
    # pid -> the wing or floor on his location card.
    kind: dict[int, int] = field(default_factory=dict)
    line_not: set[tuple[int, int]] = field(default_factory=set)
    true_lines: set[int] = field(default_factory=set)
    # Rooms a thief tried in vain: the treasury is not there.
    not_rooms: set[tuple[int, int]] = field(default_factory=set)
    # name -> who holds the person card with that name.
    name_holder: dict[int, int] = field(default_factory=dict)
    name_not: set[tuple[int, int]] = field(default_factory=set)
    # (name, pid): he said "niets" about this name. That only binds an elite.
    silence: set[tuple[int, int]] = field(default_factory=set)
    # (pid, item, lines, name): he showed someone else a card after a question
    # about these things.
    witness: set[tuple[int, int, tuple[int, ...], int | None]] = field(
        default_factory=set
    )
    # Items the town crier announced: they are real and belong to an elite.
    public_real: set[int] = field(default_factory=set)
    # Players of whom the town crier has nothing left to announce.
    announced_out: set[int] = field(default_factory=set)

    # ------------------------------------------------------------ records
    def own(
        self,
        pid: int,
        role: str,
        item: int,
        line: int,
        name: int,
        false_items: Iterable[int] | None = (),
    ) -> None:
        self.role[pid] = role
        self.real_item[pid] = item
        self.kind[pid] = line
        self.name_holder[name] = pid
        self.stolen.update(false_items or ())
        self._deduce()

    def saw_real_item(self, pid: int, item: int) -> None:
        self._set_item(pid, item)
        self._deduce()

    def saw_shown_item(self, pid: int, item: int) -> None:
        if self.real_item.get(pid) != item:
            self.shown.add((pid, item))
        self._deduce()

    def saw_line(self, pid: int, line: int) -> None:
        self._set_kind(pid, line)
        self._deduce()

    def saw_name(self, pid: int, name: int) -> None:
        self._set_name(name, pid)
        self._deduce()

    def saw_role(self, pid: int, role: str) -> None:
        self._set_role(pid, role)
        self._deduce()

    def heard_item(self, item: int) -> None:
        self.public_real.add(item)
        self._deduce()

    def heard_line(self, line: int) -> None:
        self.true_lines.add(line)
        self._deduce()

    def heard_not_room(self, room: tuple[int, int]) -> None:
        self.not_rooms.add(room)
        self._deduce()

    def heard_nothing(
        self, pid: int, item: int, lines: tuple[int, ...], name: int | None
    ) -> None:
        self.item_not.add((item, pid))
        for line in lines:
            self.line_not.add((line, pid))
        if name is not None:
            self.silence.add((name, pid))
        self._deduce()

    def saw_witness(
        self, pid: int, item: int, lines: tuple[int, ...], name: int | None
    ) -> None:
        self.witness.add((pid, item, lines, name))
        self._deduce()

    def absorb(self, other: "Notebook") -> None:
        """Take over every certain fact from an ally's notebook."""
        for pid, role in other.role.items():
            self._set_role(pid, role)
        for pid, item in other.real_item.items():
            self._set_item(pid, item)
        for pid, line in other.kind.items():
            self._set_kind(pid, line)
        for name, pid in other.name_holder.items():
            self._set_name(name, pid)
        self.shown |= other.shown
        self.item_not |= other.item_not
        self.stolen |= other.stolen
        self.line_not |= other.line_not
        self.true_lines |= other.true_lines
        self.not_rooms |= other.not_rooms
        self.name_not |= other.name_not
        self.silence |= other.silence
        self.witness |= other.witness
        self.public_real |= other.public_real
        self.announced_out |= other.announced_out
        self._deduce()

    # ------------------------------------------------------------ answers
    def open_rooms(self) -> list[tuple[int, int]]:
        """The rooms that can still be the treasury."""
        return [
            (wing, floor)
            for wing in WINGS
            for floor in FLOORS
            if wing not in self.true_lines
            and floor not in self.true_lines
            and (wing, floor) not in self.not_rooms
        ]

    def room(self) -> tuple[int, int] | None:
        """The treasury, once only one room is left."""
        rooms = self.open_rooms()
        return rooms[0] if len(rooms) == 1 else None

    def known_thieves(self) -> set[int]:
        return {pid for pid, role in self.role.items() if role == THIEF}

    def thieves_known(self) -> bool:
        return len(self.known_thieves()) == self.thieves

    @property
    def stolen_total(self) -> int:
        return self.thieves if self.stolen_count is None else self.stolen_count

    def items_known(self) -> bool:
        return len(self.stolen) == self.stolen_total

    def solution(self) -> tuple[frozenset[int], tuple[int, int], frozenset[int]] | None:
        room = self.room()
        if room is None or not self.thieves_known() or not self.items_known():
            return None
        return frozenset(self.stolen), room, frozenset(self.known_thieves())

    def false_lines(self) -> set[int]:
        """The wing and floor of the theft: they are on no card."""
        rooms = self.open_rooms()
        result = set()
        for index in (0, 1):
            lines = {room[index] for room in rooms}
            if len(lines) == 1:
                result |= lines
        return result

    def holders(self) -> dict[int, list[int]]:
        result: dict[int, list[int]] = defaultdict(list)
        for pid, item in self.real_item.items():
            result[item].append(pid)
        return result

    def proven_real(self) -> set[int]:
        """Items that are certainly on a real card."""
        real = set(self.real_item.values()) | self.public_real
        # A stolen item is on one false card only (or on the two of a gang),
        # so an item that more players showed is real.
        showers: dict[int, set[int]] = defaultdict(set)
        for pid, item in self.shown:
            showers[item].add(pid)
        most = 2 if self.shared_false else 1
        real |= {item for item, pids in showers.items() if len(pids) > most}
        if len(self.stolen) == self.stolen_total:
            real |= set(range(self.items)) - self.stolen
        return real

    def item_candidates(self, pid: int) -> list[int]:
        """The items that can be on his real card."""
        if pid in self.real_item:
            return [self.real_item[pid]]
        role = self.role.get(pid)
        holders = self.holders()
        exact = (self.players - self.thieves) % self.copies == 0
        result = []
        for item in range(self.items):
            if item in self.stolen or (item, pid) in self.item_not:
                continue
            if role == THIEF and item in self.public_real:
                continue
            known = holders.get(item)
            if known:
                # Only players with the same role share an item: two elites,
                # or the two thieves of a gang if those hold a pair as well.
                if not self.doubled:
                    continue
                roles = {self.role[holder] for holder in known if holder in self.role}
                if role is not None and roles and role not in roles:
                    continue
                if not self.pair_thieves and (role == THIEF or THIEF in roles):
                    continue
                # A pair of elites is full; a gang can be larger than a pair.
                elite_item = not self.pair_thieves or role == ELITE or ELITE in roles
                if exact and elite_item and len(known) >= self.copies:
                    continue
            result.append(item)
        return result

    def interest(self, pid: int) -> int:
        """How much there is still to learn from this player."""
        score = 0
        if not self.items_known():
            if pid not in self.real_item:
                score += 2
            score += 2 * sum(shower == pid for shower, _ in self.shown)
        if pid not in self.kind and self.room() is None:
            score += 1
        if not self.thieves_known() and pid not in self.name_holder.values():
            score += 1
        return score

    def completion(self) -> float:
        """The share of the solution that is certain."""
        known = len(self.role) + len(self.stolen) + min(4, len(self.true_lines))
        return known / (self.players + self.thieves + 4)

    # ---------------------------------------------------------- deduction
    def _set_role(self, pid: int, role: str) -> bool:
        previous = self.role.get(pid)
        if previous == role:
            return False
        if previous is not None:
            raise AssertionError(f"tegenstrijdige rol voor speler {pid}")
        self.role[pid] = role
        return True

    def _set_item(self, pid: int, item: int) -> bool:
        previous = self.real_item.get(pid)
        if previous == item:
            return False
        if previous is not None or (item, pid) in self.item_not or item in self.stolen:
            raise AssertionError(f"tegenstrijdig voorwerp {item} bij speler {pid}")
        self.real_item[pid] = item
        return True

    def _set_kind(self, pid: int, line: int) -> bool:
        previous = self.kind.get(pid)
        if previous == line:
            return False
        if previous is not None or (line, pid) in self.line_not:
            raise AssertionError(f"tegenstrijdige locatie {line} bij speler {pid}")
        self.kind[pid] = line
        return True

    def _set_name(self, name: int, pid: int) -> bool:
        previous = self.name_holder.get(name)
        if previous == pid:
            return False
        if previous is not None or (name, pid) in self.name_not:
            raise AssertionError(f"tegenstrijdig persoonskaartje {name} bij {pid}")
        self.name_holder[name] = pid
        return True

    def _add_stolen(self, item: int) -> bool:
        if item in self.stolen:
            return False
        self.stolen.add(item)
        if len(self.stolen) > self.stolen_total:
            raise AssertionError("te veel gestolen voorwerpen")
        return True

    def _deduce(self) -> None:
        changed = True
        while changed:
            changed = self._deduce_roles()
            changed |= self._deduce_items()
            changed |= self._deduce_names()
            changed |= self._deduce_lines()
            changed |= self._deduce_witnesses()

    def _deduce_roles(self) -> bool:
        changed = False
        # The holder of a person card and the named player have the same role.
        for name, holder in list(self.name_holder.items()):
            for known, other in ((name, holder), (holder, name)):
                role = self.role.get(known)
                if role is not None:
                    changed |= self._set_role(other, role)
        thieves = sum(role == THIEF for role in self.role.values())
        elites = len(self.role) - thieves
        elite_count = self.players - self.thieves
        if thieves > self.thieves or elites > elite_count:
            raise AssertionError("te veel dieven of elites")
        rest = None
        if thieves == self.thieves:
            rest = ELITE
        elif elites == elite_count:
            rest = THIEF
        if rest is not None:
            for pid in range(self.players):
                if pid not in self.role:
                    self.role[pid] = rest
                    changed = True
        return changed

    def _deduce_items(self) -> bool:
        changed = False
        real = self.proven_real()
        shown_by: dict[int, set[int]] = defaultdict(set)
        for pid, item in self.shown:
            shown_by[pid].add(item)
        for pid, item in list(self.shown):
            known = self.real_item.get(pid)
            if known == item:
                self.shown.discard((pid, item))
                changed = True
            elif known is not None or item in self.stolen or (item, pid) in self.item_not:
                # It was not his real card, so it was his false one.
                changed |= self._add_stolen(item)
                changed |= self._set_role(pid, THIEF)
                self.item_not.add((item, pid))
                self.shown.discard((pid, item))
                changed = True
            elif self.role.get(pid) == ELITE or item in real:
                changed |= self._set_item(pid, item)
                self.shown.discard((pid, item))
                changed = True
            elif len(shown_by[pid]) > 1:
                # Two different items from one player: one of them is false.
                changed |= self._set_role(pid, THIEF)

        holders = self.holders()
        # The town crier never announces a thief's item.
        for pid, item in list(self.real_item.items()):
            if item in self.public_real:
                changed |= self._set_role(pid, ELITE)
        if self.doubled:
            for pids in holders.values():
                if len(pids) < 2:
                    continue
                if not self.pair_thieves:
                    # Only elites share an item.
                    for pid in pids:
                        changed |= self._set_role(pid, ELITE)
                    continue
                # Whoever shares an item has the same role.
                roles = {self.role[pid] for pid in pids if pid in self.role}
                for role in roles:
                    for pid in pids:
                        changed |= self._set_role(pid, role)
        for pid in range(self.players):
            if pid in self.real_item:
                continue
            candidates = self.item_candidates(pid)
            if not candidates:
                raise AssertionError(f"geen voorwerp mogelijk voor speler {pid}")
            if len(candidates) == 1:
                changed |= self._set_item(pid, candidates[0])
        if self.doubled and (self.players - self.thieves) % self.copies == 0:
            # An elite's item is on a fixed number of cards, all held by elites.
            for item, pids in list(self.holders().items()):
                missing = self.copies - len(pids)
                if missing <= 0 or not any(self.role.get(pid) == ELITE for pid in pids):
                    continue
                twins = [
                    other
                    for other in range(self.players)
                    if other not in self.real_item
                    and self.role.get(other) != THIEF
                    and item in self.item_candidates(other)
                ]
                if len(twins) < missing:
                    raise AssertionError(f"te weinig houders voor voorwerp {item}")
                if len(twins) == missing:
                    for twin in twins:
                        changed |= self._set_item(twin, item)
                        changed |= self._set_role(twin, ELITE)
        # Once every real item is found, the rest is stolen.
        located = set(self.real_item.values())
        if len(located) == self.real_labels:
            for item in range(self.items):
                if item not in located:
                    changed |= self._add_stolen(item)
        return changed

    def _deduce_names(self) -> bool:
        changed = False
        for name, pid in self.silence:
            if self.role.get(pid) == ELITE:
                changed |= self._add((name, pid), self.name_not)
            elif self.name_holder.get(name) == pid:
                # He held the card and hid it, so it is a false one.
                changed |= self._set_role(pid, THIEF)
        # An elite never holds a thief's name, and a thief never an elite's.
        for name, role in list(self.role.items()):
            for pid, other in list(self.role.items()):
                if role != other:
                    changed |= self._add((name, pid), self.name_not)
        # Everyone holds one person card and every name is on one card.
        holding = set(self.name_holder.values())
        for name in range(self.players):
            if name in self.name_holder:
                continue
            possible = [
                pid
                for pid in range(self.players)
                if pid not in holding and (name, pid) not in self.name_not
            ]
            if len(possible) == 1:
                changed |= self._set_name(name, possible[0])
                holding.add(possible[0])
        for pid in range(self.players):
            if pid in holding:
                continue
            possible = [
                name
                for name in range(self.players)
                if name not in self.name_holder and (name, pid) not in self.name_not
            ]
            if len(possible) == 1:
                changed |= self._set_name(possible[0], pid)
                holding.add(pid)
        return changed

    def _deduce_lines(self) -> bool:
        changed = False
        if self.same_line:
            changed |= self._deduce_thief_line()
        for line in self.kind.values():
            changed |= self._add(line, self.true_lines)
        false = self.false_lines()
        for pid in range(self.players):
            if pid in self.kind:
                continue
            possible = [
                line
                for line in LINES
                if line not in false and (line, pid) not in self.line_not
            ]
            if len(possible) == 1:
                changed |= self._set_kind(pid, possible[0])
        return changed

    def _deduce_thief_line(self) -> bool:
        """Every thief holds the same location card.

        Each of the other three cards is with one elite at least; the elites
        that are left over hold any of the four. So the thieves' card is with
        at most that many elites, and another card with at most one more.
        """
        changed = False
        spare = self.players - self.thieves - 3
        false = self.false_lines()
        thieves = self.known_thieves()
        holders: dict[int, list[int]] = defaultdict(list)
        for pid, line in self.kind.items():
            holders[line].append(pid)
        crowded = [line for line, pids in holders.items() if len(pids) > spare + 1]
        suspects: set[int] = set()
        options = []
        for line in LINES:
            if line in false or (crowded and line not in crowded):
                continue
            if any(
                self.kind.get(pid, line) != line or (line, pid) in self.line_not
                for pid in thieves
            ):
                continue
            if sum(self.role.get(pid) == ELITE for pid in holders[line]) > spare:
                continue
            able = [
                pid
                for pid in range(self.players)
                if self.role.get(pid) != ELITE
                and self.kind.get(pid, line) == line
                and (line, pid) not in self.line_not
            ]
            if len(able) < self.thieves:
                continue
            options.append((line, able))
            suspects.update(able)
        if not options:
            raise AssertionError("geen locatiekaartje mogelijk voor de dieven")
        # Whoever cannot hold a card the thieves can hold is no thief.
        for pid in range(self.players):
            if pid not in suspects:
                changed |= self._set_role(pid, ELITE)
        if len(options) == 1:
            line, able = options[0]
            if len(able) == self.thieves:
                for pid in able:
                    changed |= self._set_role(pid, THIEF)
            for pid in self.known_thieves():
                changed |= self._set_kind(pid, line)
        return changed

    def _deduce_witnesses(self) -> bool:
        changed = False
        real = self.proven_real()
        false = self.false_lines()
        for entry in list(self.witness):
            pid, item, lines, name = entry
            holding = {holder: held for held, holder in self.name_holder.items()}
            known_item = self.real_item.get(pid)
            # Already explained by something that is certain: no information.
            if (
                known_item == item
                or self.kind.get(pid) in lines
                or (name is not None and holding.get(pid) == name)
            ):
                self.witness.discard(entry)
                continue
            item_possible = (pid not in self.real_item and item in self.item_candidates(pid)) or (
                self.role.get(pid) != ELITE and item not in real
            )
            open_lines = (
                []
                if pid in self.kind
                else [
                    line
                    for line in lines
                    if line not in false and (line, pid) not in self.line_not
                ]
            )
            name_possible = (
                name is not None
                and name not in self.name_holder
                and pid not in holding
                and (name, pid) not in self.name_not
            )
            options = int(item_possible) + int(bool(open_lines)) + int(name_possible)
            if options == 0:
                raise AssertionError("getoond kaartje kan niet bestaan")
            if options > 1:
                continue
            if item_possible:
                self.shown.add((pid, item))
            elif name_possible:
                assert name is not None
                self._set_name(name, pid)
            elif len(open_lines) == 1:
                self._set_kind(pid, open_lines[0])
            else:
                continue
            self.witness.discard(entry)
            changed = True
        return changed

    @staticmethod
    def _add(value: Any, target: set) -> bool:
        before = len(target)
        target.add(value)
        return len(target) != before


@dataclass
class Player:
    pid: int
    role: str
    item: int
    line: int
    name: int
    false_items: tuple[int, ...]
    gold: int
    book: Notebook
    alliance: int | None = None
    sent_round: int = 0
    thefts: int = 0
    sends: int = 0
    # The last round in which he may not send a room.
    wait_until: int = 0

    @property
    def is_thief(self) -> bool:
        return self.role == THIEF


@dataclass
class GameResult:
    players: int
    solved_round: int | None
    # Rooms of round r are step 2r - 1, the town crier of round r is step 2r.
    solved_step: int | None
    # "elite" or "dieven" once the race is decided.
    outcome: str | None
    decided_round: int | None
    winners: tuple[int, ...]
    alliances: list[list[int]]
    first_alliance_round: int | None
    milestones: dict[str, int | None]
    actions: Counter[str]
    elite_gold: list[int]
    events: list[dict[str, Any]]
    # "gepakt": an elite solved it before the alarm. "voorkomen": after the
    # alarm, so the gang got away without the loot. "buit": nobody did in time.
    ending: str | None = None
    alarm_round: int | None = None
    # How many gangs there are, and how many sent the room before the end.
    gangs: int = 1
    gangs_inside: int = 0


class Game:
    def __init__(self, config: GameConfig, seed: int) -> None:
        self.config = config
        self.rng = random.Random(seed)
        self.players: list[Player] = []
        self.round = 0
        self.step = 0
        self.solved_step: int | None = None
        self.announced: set[tuple[int, tuple[str, int]]] = set()
        # Thieves who found each other share everything they know.
        self.thief_groups: list[set[int]] = []
        self.thief_sent: set[int] = set()
        self.blocked: set[int] = set()
        # What every thief believes about the gold of the others.
        self.gold_notes: dict[int, dict[int, int]] = {}
        self.gold_reports: set[int] = set()

        self.alarm_round: int | None = None
        self.escaped = False
        self.sheriff: int | None = None
        self.alliances: list[list[int]] = []
        self.first_alliance_round: int | None = None
        self.winner: int | None = None
        self.winners: tuple[int, ...] = ()
        self.actions: Counter[str] = Counter()
        self.events: list[dict[str, Any]] = []
        self.milestones: dict[str, int | None] = {
            "kamer": None,
            "dieven": None,
            "voorwerpen": None,
        }
        self._setup()

    # -------------------------------------------------------------- setup
    def _setup(self) -> None:
        config = self.config
        count = config.players
        self.thief_ids = frozenset(self.rng.sample(range(count), config.thieves))
        elite_ids = sorted(set(range(count)) - self.thief_ids)
        thief_ids = sorted(self.thief_ids)

        # Items. The labels are shuffled so that a number says nothing.
        labels = list(range(config.items))
        self.rng.shuffle(labels)
        item_of: dict[int, int] = {}
        if config.doubled:
            order = elite_ids[:]
            self.rng.shuffle(order)
            groups = max(1, len(order) // config.item_copies)
            for index, pid in enumerate(order):
                # Elites that are left over join one of the groups.
                slot = index // config.item_copies
                item_of[pid] = labels[slot if slot < groups else self.rng.randrange(groups)]
            if not config.thief_real_pair:
                for index, pid in enumerate(thief_ids):
                    item_of[pid] = labels[groups + index]
        else:
            order = list(range(count))
            self.rng.shuffle(order)
            for index, pid in enumerate(order):
                item_of[pid] = labels[index]
        stolen = labels[config.real_labels:]
        assert len(stolen) == config.stolen_count
        self.stolen_items = frozenset(stolen)
        false_of: dict[int, tuple[int, ...]] = {}
        if config.false_items == "own":
            mixed = self.rng.sample(stolen, len(stolen))
            false_of = {pid: (item,) for pid, item in zip(thief_ids, mixed)}

        # The room of the theft and the four location cards.
        self.true_room = (self.rng.choice(WINGS), self.rng.choice(FLOORS))
        kinds = [line for line in LINES if line not in self.true_room]
        if config.thieves_same_line and len(elite_ids) >= SAME_LINE_ELITES:
            self.rng.shuffle(kinds)
            # The elites hold the other three kinds at least once.
            spread = kinds[1:] + [
                self.rng.choice(kinds) for _ in range(len(elite_ids) - 3)
            ]
            self.rng.shuffle(spread)
            by_pid = dict(zip(elite_ids, spread))
            by_pid.update({pid: kinds[0] for pid in thief_ids})
            cards = [by_pid[pid] for pid in range(count)]
        else:
            cards = kinds * (count // len(kinds)) + self.rng.sample(
                kinds, count % len(kinds)
            )
            self.rng.shuffle(cards)

        if config.thieves_know:
            self.thief_groups = [set(thief_ids)]
        elif config.thief_teams == "pairs":
            order = thief_ids[:]
            self.rng.shuffle(order)
            self.thief_groups = [set(order[index:index + 2]) for index in range(0, len(order), 2)]
            if len(self.thief_groups) > 1 and len(self.thief_groups[-1]) == 1:
                # Nobody works alone: the odd thief joins the last gang.
                loner = self.thief_groups.pop()
                self.thief_groups[-1] |= loner
        else:
            self.thief_groups = [{pid} for pid in thief_ids]

        if config.thief_real_pair and config.doubled:
            for index, group in enumerate(self.thief_groups):
                for pid in group:
                    item_of[pid] = labels[groups + index]
        if config.false_items != "own":
            start = 0
            for group in self.thief_groups:
                size = 1 if config.false_items == "shared" else len(group)
                for pid in group:
                    false_of[pid] = tuple(stolen[start:start + size])
                start += size

        # Person cards: the elites' names among the elites, the thieves' names
        # among the thieves. A thief's card is false. In a gang the names stay
        # inside the gang, so that a card never gives another gang away.
        elite_names = elite_ids[:]
        self.rng.shuffle(elite_names)
        name_of = dict(zip(elite_ids, elite_names))
        circles = (
            [sorted(group) for group in self.thief_groups]
            if config.thief_teams == "pairs" and not config.thieves_know
            else [thief_ids]
        )
        for circle in circles:
            names = circle[:]
            self.rng.shuffle(names)
            name_of.update(zip(circle, names))
        same_line = config.thieves_same_line and len(elite_ids) >= SAME_LINE_ELITES

        for pid in range(count):
            thief = pid in self.thief_ids
            book = Notebook(
                count,
                config.thieves,
                config.items,
                config.real_labels,
                config.doubled,
                config.item_copies,
                same_line,
                config.false_items != "own",
                config.stolen_count,
                config.thief_real_pair and config.doubled,
            )
            book.own(
                pid,
                THIEF if thief else ELITE,
                item_of[pid],
                cards[pid],
                name_of[pid],
                false_of.get(pid, ()),
            )
            self.players.append(
                Player(
                    pid=pid,
                    role=THIEF if thief else ELITE,
                    item=item_of[pid],
                    line=cards[pid],
                    name=name_of[pid],
                    false_items=false_of.get(pid, ()),
                    gold=config.thief_start_gold if thief else config.elite_start_gold,
                    book=book,
                )
            )
        # The town crier announces real cards only: of a thief just his location.
        self.crier_cards = {
            player.pid: ([] if player.is_thief else [("item", player.item)])
            + [("line", player.line)]
            + ([] if player.is_thief else [("name", player.name)])
            for player in self.players
        }
        for group in self.thief_groups:
            for first in group:
                for second in group:
                    if first != second:
                        self.players[first].book.saw_role(second, THIEF)
        self.seating = list(range(count))
        self.rng.shuffle(self.seating)
        self.sheriff = self.rng.choice(self.seating)

    @property
    def over(self) -> bool:
        return self.winner is not None or self.escaped

    # --------------------------------------------------------------- flow
    def run(self) -> GameResult:
        solved_round = None
        for number in range(1, self.config.horizon + 1):
            self.round = number
            self.step = 2 * number - 1
            if number > 1:
                self._elect_sheriff()
            rooms = self._form_rooms()
            self._play_rooms(rooms)
            self._send(table=True)
            if self.config.crier and not self.over:
                self.step = 2 * number
                self._town_crier()
                self._send()
            self._note_milestones()
            self._assert_sound()
            if (
                self.winner is None
                and self.alarm_round is not None
                and number >= self.alarm_round + self._alarm_rounds()
                and number >= self.config.escape
            ):
                self.escaped = True
            if self.winner is not None:
                solved_round = number
            if self.over:
                break
        return GameResult(
            players=self.config.players,
            solved_round=solved_round,
            solved_step=self.solved_step,
            outcome="elite" if self.winner is not None else "dieven" if self.escaped else None,
            decided_round=self.round if self.over else None,
            winners=self.winners,
            alliances=[sorted(members) for members in self.alliances],
            first_alliance_round=self.first_alliance_round,
            milestones=dict(self.milestones),
            actions=self.actions + Counter(geblokkeerd=len(self.blocked)),
            elite_gold=[player.gold for player in self.players if not player.is_thief],
            events=self.events,
            ending=(
                None
                if not self.over
                else "buit"
                if self.winner is None
                else "gepakt"
                if self.alarm_round is None
                else "voorkomen"
            ),
            alarm_round=self.alarm_round,
            gangs=len(self.thief_groups),
            gangs_inside=sum(group <= self.thief_sent for group in self.thief_groups),
        )

    def _elect_sheriff(self) -> None:
        votes: Counter[int] = Counter()
        for player in self.players:
            eligible = [pid for pid in range(len(self.players)) if pid != player.pid]
            trusted = [pid for pid in eligible if player.book.role.get(pid) == ELITE]
            pool = trusted if trusted and self.rng.random() < 0.65 else eligible
            votes[self.rng.choice(pool)] += 1
        best = max(votes.values())
        self.sheriff = self.rng.choice(
            sorted(pid for pid, count in votes.items() if count == best)
        )

    def _form_rooms(self) -> list[list[int]]:
        assert self.sheriff is not None
        position = self.seating.index(self.sheriff)
        order = self.seating[position:] + self.seating[:position]
        remaining = set(order)
        rooms: list[list[int]] = []
        sheriff = self.players[self.sheriff]
        scores = {
            pid: self._room_score(sheriff, pid)
            for pid in sorted(remaining - {self.sheriff})
            if self._can_finish(rooms + [[self.sheriff, pid]], len(remaining) - 2)
        }
        companion = self.rng.choice(
            [pid for pid, score in scores.items() if score == max(scores.values())]
        )
        rooms.append([self.sheriff, companion])
        remaining.difference_update((self.sheriff, companion))
        for pid in order:
            if pid not in remaining:
                continue
            book = self.players[pid].book
            options: list[tuple[float, str, int]] = []
            chooser = self.players[pid]
            for index, room in enumerate(rooms):
                if len(room) < self.config.max_room:
                    joined = [members[:] for members in rooms]
                    joined[index].append(pid)
                    if self._can_finish(joined, len(remaining) - 1):
                        scores = [self._room_score(chooser, member) for member in room]
                        avoided = any(
                            score < self._interest(chooser, member)
                            for score, member in zip(scores, room)
                        )
                        options.append(
                            (max(scores) - (0.5 if avoided else 0), "join", index)
                        )
            for partner in sorted(remaining - {pid}):
                if self._can_finish(rooms + [[pid, partner]], len(remaining) - 2):
                    options.append((self._room_score(chooser, partner), "start", partner))
            best = max(score for score, _, _ in options)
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
        assert all(2 <= len(room) <= self.config.max_room for room in rooms)
        return rooms

    def _can_finish(self, rooms: list[list[int]], unplaced: int) -> bool:
        """Whether the players that are left can all get a room of two or three."""
        space = sum(self.config.max_room - len(room) for room in rooms)
        for joining in range(min(space, unplaced) + 1):
            rest = unplaced - joining
            if rest == 0 or (rest >= 2 and (self.config.max_room >= 3 or rest % 2 == 0)):
                return True
        return False

    def _play_rooms(self, rooms: list[list[int]]) -> None:
        if self.config.race:
            for room in rooms:
                self._thieves_meet(room)
        for _ in range(self.config.actions):
            for room in rooms:
                choices = [self._choose(self.players[pid], room) for pid in room]
                for choice in choices:
                    self._execute(choice, room)
                self._send(room=room)
                if self.over:
                    return

    def _thieves_meet(self, room: list[int]) -> None:
        """Two thieves in one room join forces when one knows the other.

        A thief whose person card names the other can prove it with that card.
        """
        if self.config.thief_teams:
            return
        thieves = [pid for pid in room if self.players[pid].is_thief]
        for first in thieves:
            for second in thieves:
                if first == second or self.players[first].book.role.get(second) != THIEF:
                    continue
                mine = next(group for group in self.thief_groups if first in group)
                theirs = next(group for group in self.thief_groups if second in group)
                if mine is not theirs:
                    mine |= theirs
                    self.thief_groups.remove(theirs)

    def _share_thieves(self) -> None:
        for group in self.thief_groups:
            for _ in range(2):
                for first in group:
                    for second in group:
                        if first != second:
                            self.players[first].book.absorb(self.players[second].book)

    # ------------------------------------------------------------ actions
    def _may_steal(self) -> bool:
        if not self.config.race:
            return self.round >= self.config.round_limit
        return self.alarm_round is not None or self.config.steal_when == "always"

    def _guess_limit(self, thief: Player) -> int:
        """He tries a room when no more than this many rooms are left."""
        config = self.config
        # Free as long as he can still pay for the right room afterwards,
        # with the gold he has and the gold he can still steal.
        reach = thief.gold
        if self._may_steal():
            reach += config.loot * (config.max_steals - thief.thefts)
        spare = reach >= self._send_price(thief) + self._send_price(thief, 1)
        return max(1, config.guess if spare else config.all_in)

    def _send_price(self, thief: Player, ahead: int = 0) -> int:
        """What his next room costs him, or the one after that."""
        if thief.sends + ahead < self.config.thief_free_sends:
            return 0
        return self.config.thief_send

    def _wants_loot(self, thief: Player) -> bool:
        config = self.config
        if not self._may_steal() or thief.thefts >= config.max_steals:
            return False
        if not config.race or self.alarm_round is not None or config.plan == "asap":
            return True
        if thief.pid in self.thief_sent or thief.gold >= self._send_price(thief):
            return False
        return len(thief.book.open_rooms()) <= self._guess_limit(thief)

    def _gold_view(self, actor: Player) -> dict[int, int]:
        """The gold of the others as far as this thief knows it."""
        if self.config.gold_info == "open":
            return {player.pid: player.gold for player in self.players}
        return self.gold_notes.get(actor.pid, {})

    def _loot_value(self, actor: Player, pid: int) -> int:
        """How much a thief wants to rob this player: 0 is not at all."""
        if actor.book.role.get(pid) == THIEF:
            return 0
        gold = self._gold_view(actor).get(pid)
        if gold is None:
            return 2
        if gold < SEND_COST:
            return 0
        # Best is someone who cannot send any more after the theft.
        return 3 if gold - self.config.loot < SEND_COST else 1

    def _interest(self, actor: Player, pid: int) -> int:
        if actor.is_thief and self.config.race:
            # A thief in the race only wants location cards, and someone to rob.
            card = int(pid not in actor.book.kind and actor.book.room() is None)
            if self._wants_loot(actor):
                return self._loot_value(actor, pid) + card
            # After the alarm a gang that is not in yet still looks for the room.
            return card
        return actor.book.interest(pid)

    def _room_score(self, chooser: Player, pid: int) -> float:
        """How much the chooser wants to share a room with this player."""
        score: float = self._interest(chooser, pid)
        book = chooser.book
        if self.config.race and not chooser.is_thief and book.role.get(pid) == THIEF:
            # A known thief is after his location card. An elite goes to him
            # to search him, or when nobody else has anything left to tell.
            must_search = (
                pid not in book.real_item
                and not book.items_known()
                and chooser.gold >= SEND_COST + SEARCH_COST
            )
            if not must_search:
                score -= 0.5
        return score

    def _most_interesting(self, actor: Player, candidates: Iterable[int]) -> int:
        scores = {pid: self._interest(actor, pid) for pid in candidates}
        best = max(scores.values())
        return self.rng.choice(sorted(pid for pid, score in scores.items() if score == best))

    def _choose(self, actor: Player, room: list[int]) -> tuple:
        book = actor.book
        others = [pid for pid in room if pid != actor.pid]
        shows_line = self.config.search_shows_location
        if actor.is_thief:
            if (
                self.config.race
                and shows_line
                and book.room() is None
                and (
                    self.config.thief_search_free
                    or actor.gold - self._send_price(actor) >= SEARCH_COST
                )
            ):
                # A thief with gold to spare buys a look at a location card.
                unseen = [pid for pid in others if pid not in book.kind]
                if unseen:
                    return ("fouilleren", actor.pid, self.rng.choice(unseen))
            # Stealing gives him away to the room, so he waits until it no
            # longer matters: the last round, or in the race the alarm. An
            # elite without gold can then no longer send.
            if self._wants_loot(actor):
                values = {pid: self._loot_value(actor, pid) for pid in others}
                best = max(values.values(), default=0)
                if best:
                    victims = sorted(pid for pid, value in values.items() if value == best)
                    return ("stelen", actor.pid, self.rng.choice(victims))
        elif not book.items_known() or (shows_line and book.room() is None):
            # With a town crier the gold that is left over is for bidding.
            free_search = not self.config.crier
            spare = actor.gold - SEND_COST - self.config.reserve
            need_item = [
                pid for pid in others if pid not in book.real_item and not book.items_known()
            ]
            need_line = [
                pid
                for pid in others
                if shows_line and pid not in book.kind and book.room() is None
            ]
            unknown = sorted(set(need_item) | set(need_line))
            # A known thief, or a card that may have been false: always worth it.
            urgent = [
                pid
                for pid in need_item
                if book.role.get(pid) == THIEF
                or any(shower == pid for shower, _ in book.shown)
            ]
            if urgent and spare >= SEARCH_COST:
                return ("fouilleren", actor.pid, self.rng.choice(urgent))
            # Keep enough to search every thief whose item is still unknown.
            unsearched = self.config.thieves - sum(
                pid in book.real_item for pid in book.known_thieves()
            )
            if (
                free_search
                and unknown
                and spare - SEARCH_COST * unsearched >= SEARCH_COST
            ):
                return ("fouilleren", actor.pid, self._most_interesting(actor, unknown))
        target = self._most_interesting(actor, others)
        return ("ondervragen", actor.pid, target, *self._question(actor, target))

    def _question(
        self, actor: Player, target: int
    ) -> tuple[int, tuple[int, ...], int]:
        book = actor.book
        config = self.config

        candidates = []
        if target not in book.real_item:
            candidates = [
                item
                for item in book.item_candidates(target)
                if (target, item) not in book.shown
            ]
        if config.doubled and candidates:
            # An item with one known holder: he may be the second.
            holders = book.holders()
            half = [
                item
                for item in candidates
                if 0 < len(holders.get(item, ())) < config.item_copies
            ]
            candidates = half or candidates
        item = self.rng.choice(candidates or range(config.items))

        false = book.false_lines()

        def open_line(group: tuple[int, ...]) -> int:
            useful = [
                line
                for line in group
                if target not in book.kind
                and line not in book.true_lines
                and line not in false
                and (line, target) not in book.line_not
            ]
            return self.rng.choice(useful or group)

        if config.location_question == "room":
            lines: tuple[int, ...] = (open_line(WINGS), open_line(FLOORS))
        else:
            useful = [
                line
                for line in LINES
                if target not in book.kind
                and line not in book.true_lines
                and line not in false
                and (line, target) not in book.line_not
            ]
            lines = (self.rng.choice(useful or LINES),)

        allowed = [
            name for name in range(config.players) if config.own_name or name != actor.pid
        ]
        names = [
            name
            for name in allowed
            if name not in book.name_holder
            and target not in book.name_holder.values()
            and (name, target) not in book.name_not
        ]
        if config.own_name and actor.pid in names:
            # The holder of his own name has the same role as he has.
            name = actor.pid
        else:
            name = self.rng.choice(names or allowed)
        return item, lines, name

    def _execute(self, choice: tuple, room: list[int]) -> None:
        action, actor_pid, target_pid = choice[:3]
        actor = self.players[actor_pid]
        target = self.players[target_pid]
        self.actions[action] += 1
        if action == "stelen":
            amount = min(self.config.loot, target.gold)
            if self.config.loot_kept:
                actor.gold += amount
            target.gold -= amount
            actor.thefts += 1
            self.actions["gestolen_goud"] += amount
            gang = next(
                (group for group in self.thief_groups if actor.pid in group),
                {actor.pid},
            )
            for member in gang:
                notes = self.gold_notes.setdefault(member, {})
                if amount < self.config.loot:
                    notes[target.pid] = 0
                elif target.pid in notes:
                    notes[target.pid] = max(0, notes[target.pid] - amount)
            if (
                self.config.gold_info == "report"
                and actor.gold >= self.config.players
                and actor.pid not in self.gold_reports
                and actor.pid in self.thief_sent
            ):
                # The loot pays for the list of everybody's gold.
                actor.gold -= self.config.players
                self.actions["overzicht"] += 1
                self.gold_reports |= gang
                for member in gang:
                    self.gold_notes[member] = {
                        player.pid: player.gold for player in self.players
                    }
            for pid in room:
                if pid != actor.pid:
                    self.players[pid].book.saw_role(actor.pid, THIEF)
            self._log("stelen", actor=actor.pid, target=target.pid)
        elif action == "fouilleren":
            free = actor.is_thief and self.config.thief_search_free
            cost = 0 if free else SEARCH_COST
            if actor.gold < cost:
                self.actions["vervallen"] += 1
                return
            actor.gold -= cost
            actor.book.saw_real_item(target.pid, target.item)
            if self.config.search_shows_location:
                actor.book.saw_line(target.pid, target.line)
            self._log("fouilleren", actor=actor.pid, target=target.pid)
        else:
            self._ask(actor, target, choice[3], choice[4], choice[5], room)

    def _ask(
        self,
        actor: Player,
        target: Player,
        item: int,
        lines: tuple[int, ...],
        name: int,
        room: list[int],
    ) -> None:
        real: list[tuple[str, int]] = []
        if target.item == item:
            real.append(("item", item))
        if target.line in lines:
            real.append(("line", target.line))
        if not target.is_thief and target.name == name:
            real.append(("name", name))
        false: list[tuple[str, int]] = []
        # Of the false cards of his gang a thief only shows the first.
        if target.is_thief and item in target.false_items[:1]:
            false.append(("item", item))
        if target.is_thief and target.name == name:
            false.append(("name", name))

        shown = None
        # A thief may show a false card that fits, or keep it hidden.
        if false and self.rng.random() < self.config.false_card_frequency:
            shown = self.rng.choice(false)
        elif real:
            shown = self.rng.choice(real)

        witnesses = [self.players[pid] for pid in room if pid != target.pid]
        if shown is None:
            self.actions["niets"] += 1
            for observer in witnesses:
                observer.book.heard_nothing(target.pid, item, lines, name)
            self._log("niets", actor=actor.pid, target=target.pid, item=item, name=name)
            return
        kind, value = shown
        if kind == "item":
            actor.book.saw_shown_item(target.pid, value)
        elif kind == "line":
            actor.book.saw_line(target.pid, value)
        else:
            actor.book.saw_name(target.pid, value)
        for observer in witnesses:
            if observer.pid != actor.pid:
                observer.book.saw_witness(target.pid, item, lines, name)
        self._log(
            "getoond", actor=actor.pid, target=target.pid, item=item, name=name, shown=kind
        )

    # --------------------------------------------------------- town crier
    def _town_crier(self) -> None:
        """Blind auction: the highest bids each have one real card announced."""
        bids = []
        # Allies agree who bids on whom.
        claimed: dict[int, Counter[int]] = {}
        for player in self.players:
            if player.is_thief:
                bid = self._thief_bid(player)
            else:
                claims = (
                    Counter()
                    if player.alliance is None
                    else claimed.setdefault(player.alliance, Counter())
                )
                bid = self._elite_bid(player, claims)
                if bid is not None:
                    claims[bid[3]] += 1
            if bid is not None:
                bids.append(bid)
        announcements: list[tuple[str, int]] = []
        announced_out: list[tuple[Player, int]] = []
        for amount, _, pid, target in sorted(bids, reverse=True)[: self.config.crier_places]:
            buyer = self.players[pid]
            # Every winner pays, also when there is no card left for him.
            buyer.gold -= amount
            cards = [
                card
                for card in self.crier_cards[target]
                if (target, card) not in self.announced
            ]
            if not cards:
                self.actions["omroep_op"] += 1
                announced_out.append((buyer, target))
                continue
            card = self.rng.choice(cards)
            self.announced.add((target, card))
            self.actions["omroep"] += 1
            kind, value = card
            # Only the buyer learns whose card it is.
            if kind == "item":
                buyer.book.saw_real_item(target, value)
                buyer.book.saw_role(target, ELITE)
            elif kind == "line":
                buyer.book.saw_line(target, value)
            else:
                buyer.book.saw_name(target, value)
                buyer.book.saw_role(target, ELITE)
            announcements.append(card)
        # Announced together, without owner or buyer.
        for kind, value in announcements:
            for player in self.players:
                if kind == "item":
                    player.book.heard_item(value)
                elif kind == "line":
                    player.book.heard_line(value)
                else:
                    player.book.saw_role(value, ELITE)
        for buyer, target in announced_out:
            buyer.book.announced_out.add(target)

    def _elite_bid(
        self, actor: Player, claimed: Counter[int]
    ) -> tuple[int, float, int, int] | None:
        book = actor.book
        if book.solution() is not None:
            return None
        # Keep gold to send and to search every thief whose item is unknown.
        unsearched = self.config.thieves - sum(
            pid in book.real_item for pid in book.known_thieves()
        )
        budget = actor.gold - SEND_COST - SEARCH_COST * unsearched
        if budget < 1:
            return None
        holding = set(book.name_holder.values())
        chances: dict[int, float] = {}
        for pid in range(self.config.players):
            if pid == actor.pid or pid in book.announced_out:
                continue
            known = int(pid in book.kind)
            if book.role.get(pid) == THIEF:
                pool = 1
            else:
                known += int(pid in book.real_item) + int(pid in holding)
                pool = 3
            remaining = pool - known - claimed[pid]
            if remaining > 0:
                chances[pid] = remaining / pool
        if not chances:
            return None
        best = max(chances.values())
        return (
            max(1, math.ceil(budget * book.completion())),
            self.rng.random(),
            actor.pid,
            self._most_interesting(
                actor, [pid for pid, chance in chances.items() if chance == best]
            ),
        )

    def _thief_bid(self, actor: Player) -> tuple[int, float, int, int] | None:
        """A thief bids on a player of whom everything has been announced.

        That costs him his bid, uses up a place and announces nothing.
        """
        if actor.gold < 1:
            return None
        book = actor.book
        spent = {
            pid
            for pid in book.known_thieves()
            if pid != actor.pid
            and all((pid, card) in self.announced for card in self.crier_cards[pid])
        }
        targets = sorted(spent | (book.announced_out - {actor.pid}))
        if not targets:
            return None
        criers_left = max(1, self.config.round_limit - self.round + 1)
        return (
            max(1, actor.gold // criers_left),
            self.rng.random(),
            actor.pid,
            self.rng.choice(targets),
        )

    # --------------------------------------------------- allies and ending
    def _form_alliances(self) -> None:
        """Elites join forces once they are certain of each other."""
        players = self.players

        def share(members: list[int]) -> None:
            for _ in range(2):
                for first in members:
                    for second in members:
                        if first != second:
                            players[first].book.absorb(players[second].book)

        def trust(first: int, second: int) -> bool:
            return (
                players[first].book.role.get(second) == ELITE
                and players[second].book.role.get(first) == ELITE
            )

        def has_room(members: list[int]) -> bool:
            if len(members) < 2:
                return True
            return (
                len(members) == 2
                and self.config.trio_allowed
                and all(len(other) <= 2 for other in self.alliances)
            )

        for members in self.alliances:
            share(members)
        changed = True
        while changed:
            changed = False
            free = [p.pid for p in players if not p.is_thief and p.alliance is None]
            for pid in free:
                if players[pid].alliance is not None:
                    continue
                index = next(
                    (
                        index
                        for index, members in enumerate(self.alliances)
                        if has_room(members)
                        and all(trust(pid, member) for member in members)
                    ),
                    None,
                )
                if index is None:
                    other = next(
                        (
                            other
                            for other in free
                            if other != pid
                            and players[other].alliance is None
                            and trust(pid, other)
                        ),
                        None,
                    )
                    if other is None:
                        continue
                    index = len(self.alliances)
                    self.alliances.append([other])
                    players[other].alliance = index
                self.alliances[index].append(pid)
                players[pid].alliance = index
                if self.first_alliance_round is None:
                    self.first_alliance_round = self.round
                share(self.alliances[index])
                changed = True

    def _share_room(self, room: list[int]) -> None:
        """Allies and gang mates who sit in the same room compare notes."""
        groups = [set(members) for members in self.alliances]
        if self.config.race:
            groups += [set(group) for group in self.thief_groups]
        for group in groups:
            together = sorted(group & set(room))
            for _ in range(2):
                for first in together:
                    for second in together:
                        if first != second:
                            self.players[first].book.absorb(self.players[second].book)

    def _send(self, table: bool = False, room: list[int] | None = None) -> None:
        if self.over:
            return
        if table or self.config.talk == "always":
            self._form_alliances()
            if self.config.race:
                self._share_thieves()
        elif room is not None:
            self._share_room(room)
        position = self.seating.index(self.sheriff) if self.sheriff is not None else 0
        for pid in self.seating[position:] + self.seating[:position]:
            player = self.players[pid]
            if player.is_thief:
                if self.config.race and pid not in self.thief_sent:
                    self._thief_sends(player)
                    if self.escaped:
                        return
                continue
            if player.sent_round == self.round:
                continue
            solution = player.book.solution()
            if solution is None:
                continue
            if player.gold < SEND_COST:
                # He knows it all but cannot pay for sending.
                self.blocked.add(pid)
                continue
            player.gold -= SEND_COST
            player.sent_round = self.round
            assert solution == (self.stolen_items, self.true_room, self.thief_ids)
            self.winner = pid
            self.solved_step = self.step
            allies = [pid] if player.alliance is None else self.alliances[player.alliance]
            self.winners = tuple(sorted(allies))
            return

    def _alarm_rounds(self) -> int:
        return self.config.alarm + self.config.wrong_guess_alarm * self.actions["mis"]

    def _thief_sends(self, player: Player) -> None:
        """A thief sends the room as soon as he knows it, or tries one."""
        config = self.config
        cost = self._send_price(player)
        if player.gold < cost or self.round <= max(player.sent_round, player.wait_until):
            return
        if self.round < config.thief_send_from:
            return
        book = player.book
        gang = next(group for group in self.thief_groups if player.pid in group)
        room = book.room()
        if room is None:
            left = book.open_rooms()
            if len(left) > self._guess_limit(player):
                return
            room = self.rng.choice(left)
            self.actions["gok"] += 1
        else:
            assert room == self.true_room
        player.gold -= cost
        player.sends += 1
        player.sent_round = self.round
        if room != self.true_room:
            self.actions["mis"] += 1
            player.wait_until = self.round + config.wrong_guess_wait
            if config.wrong_guess_public:
                for other in self.players:
                    other.book.heard_not_room(room)
                    if other.pid != player.pid:
                        other.book.saw_role(player.pid, THIEF)
            else:
                for member in gang:
                    self.players[member].book.heard_not_room(room)
            return
        self.thief_sent.add(player.pid)
        for member in gang:
            for line in LINES:
                if line not in room:
                    self.players[member].book.heard_line(line)
        done = (
            config.race == "any"
            or self.thief_sent == self.thief_ids
            or (
                config.race == "gang"
                and any(group <= self.thief_sent for group in self.thief_groups)
            )
        )
        if self.alarm_round is None and done:
            self.alarm_round = self.round
            if self._alarm_rounds() == 0 and self.round >= config.escape:
                self.escaped = True

    def _note_milestones(self) -> None:
        checks = {
            "kamer": lambda book: book.room() is not None,
            "dieven": lambda book: book.thieves_known(),
            "voorwerpen": lambda book: book.items_known(),
        }
        for name, known in checks.items():
            if self.milestones[name] is None and any(
                known(player.book) for player in self.players if not player.is_thief
            ):
                self.milestones[name] = self.round

    def _assert_sound(self) -> None:
        """Everything a notebook claims must be true in this game."""
        true_lines = {player.line for player in self.players}
        for player in self.players:
            assert player.gold >= 0
            book = player.book
            for pid, role in book.role.items():
                assert self.players[pid].role == role
            for pid, item in book.real_item.items():
                assert self.players[pid].item == item
            for item, pid in book.item_not:
                assert self.players[pid].item != item
            assert book.stolen <= self.stolen_items
            for pid, line in book.kind.items():
                assert self.players[pid].line == line
            for line, pid in book.line_not:
                assert self.players[pid].line != line
            assert book.true_lines <= true_lines
            assert book.public_real <= {p.item for p in self.players if not p.is_thief}
            for name, pid in book.name_holder.items():
                assert self.players[pid].name == name
            for name, pid in book.name_not:
                assert self.players[pid].name != name
        for members in self.alliances:
            assert not any(self.players[pid].is_thief for pid in members)

    def _log(self, kind: str, **values: Any) -> None:
        if self.config.verbose:
            self.events.append({"round": self.round, "type": kind, **values})


def run_game(config: GameConfig, seed: int) -> GameResult:
    return Game(config, seed).run()


def points(result: GameResult, config: GameConfig) -> tuple[int, int]:
    """Points of all thieves and of all elites together in one game.

    A win is 2 points and half a win 1. Thieves caught: the elite who solved
    it and his elite allies win, the other elites win half. Heist prevented:
    every elite and both thieves of the alarm gang win half. Heist succeeded:
    the alarm gang wins and a second gang that also got in wins half.
    """
    elites = config.players - config.thieves
    if result.ending == "gepakt":
        return 0, elites + len(result.winners)
    if result.ending == "voorkomen":
        return 2, elites
    if result.ending == "buit":
        return 4 + (2 if result.gangs_inside > 1 else 0), 0
    return 0, 0


def result_path(name: str) -> Path:
    """Where a result file is written: a bare file name lands in RESULTS_DIR."""
    path = Path(name)
    if path.parent == Path("."):
        path = RESULTS_DIR / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def summarize(results: list[GameResult], config: GameConfig) -> dict[str, Any]:
    games = len(results)
    solved = [result.solved_round for result in results if result.solved_round]

    def mean(values: Iterable[float]) -> float | None:
        values = list(values)
        return statistics.mean(values) if values else None

    def milestone(name: str) -> float | None:
        return mean(
            result.milestones[name]
            for result in results
            if result.milestones[name] is not None
        )

    elites = config.elites
    allied = [sum(len(members) for members in result.alliances) for result in results]
    return {
        "games": games,
        "thieves": config.thieves,
        "items": config.items,
        "doubled": config.doubled,
        "room_actions": config.actions,
        "elite_gold": config.elite_start_gold,
        "median_solved_round": statistics.median(solved) if solved else None,
        "unsolved_rate": 1 - len(solved) / games,
        "crier": config.crier,
        "race": config.race,
        "alarm_rounds": config.alarm,
        "elite_win_rate": sum(result.outcome == "elite" for result in results) / games,
        "thief_escape_rate": sum(result.outcome == "dieven" for result in results) / games,
        "caught_rate": sum(result.ending == "gepakt" for result in results) / games,
        "prevented_rate": sum(result.ending == "voorkomen" for result in results) / games,
        "thief_points": sum(points(result, config)[0] for result in results)
        / (games * config.thieves),
        "elite_points": sum(points(result, config)[1] for result in results)
        / (games * (config.players - config.thieves)),
        "second_gang_rate": (
            sum(result.gangs_inside > 1 for result in results if result.ending == "buit")
            / max(1, sum(result.ending == "buit" for result in results))
        ),
        "median_decided_round": (
            statistics.median(
                result.decided_round for result in results if result.decided_round
            )
            if any(result.decided_round for result in results)
            else None
        ),
        # The thieves win when the banquet ends after this round. With a town
        # crier "3-" means: after the rooms of round 3, without its town crier.
        "thief_win_rate_by_rounds": {
            f"{limit}{suffix}": sum(
                result.solved_step is None or result.solved_step > 2 * limit - back
                for result in results
            )
            / games
            for limit in range(1, config.horizon + 1)
            for suffix, back in (
                (("-", 1), ("", 0)) if config.crier else (("", 1),)
            )
        },
        "room_known_round": milestone("kamer"),
        "thieves_known_round": milestone("dieven"),
        "items_known_round": milestone("voorwerpen"),
        "first_alliance_round": mean(
            result.first_alliance_round
            for result in results
            if result.first_alliance_round is not None
        ),
        "elites_in_alliance_rate": statistics.mean(allied) / elites,
        "elite_gold_end": mean(gold for result in results for gold in result.elite_gold),
        "actions_per_game": {
            name: sum(result.actions[name] for result in results) / games
            for name in (
                "ondervragen",
                "niets",
                "fouilleren",
                "stelen",
                "gestolen_goud",
                "overzicht",
                "gok",
                "geblokkeerd",
                "omroep",
                "omroep_op",
            )
        },
    }


def print_report(report: dict[str, dict[str, Any]], limits: range) -> None:
    def rate(value: float) -> str:
        return f"{value:>4.0%}"

    def number(value: float | None) -> str:
        return "   -" if value is None else f"{value:>4.1f}"

    racing = any(row["race"] for row in report.values())
    if not racing:
        print("\nDIEVEN WINNEN als het banket na zoveel rondes eindigt")
        print(
            "spelers | acties | voorwerpen | mediaan | "
            + " | ".join(f"{r:>3}r" for r in limits)
        )
    for players, row in report.items():
        if racing:
            break
        median = row["median_solved_round"]
        wins = row["thief_win_rate_by_rounds"]
        print(
            f"{players:>7} | {row['room_actions']:>6} | "
            f"{row['items']:>3}{' dubbel' if row['doubled'] else ' enkel '} | "
            f"{'   -' if median is None else f'{median:>4.0f}'}    | "
            + " | ".join(
                (f"{wins[f'{r}-']:>3.0%}/" if row["crier"] else "") + rate(wins[str(r)]).strip().rjust(3)
                for r in limits
            )
        )
    if any(row["race"] for row in report.values()):
        print("\nRACE - wie is het eerst klaar")
        print(
            "spelers | dieven | alarmrondes | elitegoud | voorwerpen | elite wint | "
            "dieven winnen | geen van beide | beslist in ronde (mediaan)"
        )
        for players, row in report.items():
            open_rate = abs(1 - row["elite_win_rate"] - row["thief_escape_rate"])
            decided = row["median_decided_round"]
            print(
                f"{players:>7} | {row['thieves']:>6} | {row['alarm_rounds']:>11} | "
                f"{row['elite_gold']:>9} | {row['items']:>10} | {row['elite_win_rate']:>10.0%} | "
                f"{row['thief_escape_rate']:>13.0%} | {open_rate:>14.0%} | "
                f"{'-' if decided is None else f'{decided:.0f}'}"
            )
    if any(row["race"] for row in report.values()):
        print("\nAFLOOP")
        print(
            "spelers | dieven gepakt | roof voorkomen (bende ontsnapt zonder buit) | "
            "roof gelukt | waarvan tweede bende ook weg | punten per dief | punten per elite"
        )
        for players, row in report.items():
            print(
                f"{players:>7} | {row['caught_rate']:>13.0%} | {row['prevented_rate']:>43.0%} | "
                f"{row['thief_escape_rate']:>11.0%} | {row['second_gang_rate']:>27.0%} | "
                f"{row['thief_points']:>15.2f} | {row['elite_points']:>16.2f}"
            )
    print("\nTEMPO - gemiddelde ronde waarin de eerste elite dit weet")
    print("spelers | kamer | dieven | voorwerpen | eerste bondgenootschap | elites met bondgenoot")
    for players, row in report.items():
        print(
            f"{players:>7} | {number(row['room_known_round'])}  | "
            f"{number(row['thieves_known_round'])}   | {number(row['items_known_round'])}       | "
            f"{number(row['first_alliance_round'])}                   | "
            f"{row['elites_in_alliance_rate']:>4.0%}"
        )
    print("\nACTIES - gemiddeld per spel")
    print(
        "spelers | vragen | waarvan niets | fouilleren | stelen | omroepen (+ niets over) | "
        "elitegoud start -> eind"
    )
    for players, row in report.items():
        actions = row["actions_per_game"]
        print(
            f"{players:>7} | {actions['ondervragen']:>6.1f} | {actions['niets']:>13.1f} | "
            f"{actions['fouilleren']:>10.1f} | {actions['stelen']:>6.1f} | "
            f"{actions['omroep']:>8.1f} (+{actions['omroep_op']:>4.1f})        | "
            f"{row['elite_gold']:>3} -> {number(row['elite_gold_end'])}"
        )


def _self_test() -> None:
    # Two players with the same item are elites, and the item is real.
    book = Notebook(8, 2, 7, 5, True)
    book.own(0, ELITE, 0, 0, 1, None)
    book.saw_shown_item(3, 0)
    assert book.real_item[3] == 0 and book.role[3] == ELITE
    # An elite's item is on exactly two cards.
    assert (0, 5) not in book.item_not and 0 not in book.item_candidates(5)

    # A second item from the same player is his false card.
    book = Notebook(6, 2, 8, 6, False)
    book.own(0, ELITE, 0, 0, 1, None)
    book.saw_real_item(4, 3)
    book.saw_shown_item(4, 5)
    assert book.role[4] == THIEF and book.stolen == {5}

    # Two wings and two floors that are on a card leave one room.
    book = Notebook(6, 2, 8, 6, False)
    book.own(0, ELITE, 0, 0, 1, None)
    book.saw_line(1, 2)
    assert book.room() is None
    book.saw_line(2, 3)
    book.saw_line(3, 5)
    assert book.room() == (1, 4)

    # "Niets" about a name only binds an elite; a thief may hide his card.
    book = Notebook(6, 2, 8, 6, False)
    book.own(0, ELITE, 0, 0, 1, None)
    book.heard_nothing(2, 4, (1,), 3)
    assert (4, 2) in book.item_not and (1, 2) in book.line_not
    assert (3, 2) not in book.name_not
    book.saw_name(2, 3)
    assert book.role[2] == THIEF and book.role[3] == THIEF

    # The person card of an elite names an elite.
    assert book.role[1] == ELITE

    for players in RULES:
        for doubled in (99, 4):
            for question in ("line", "room"):
                for seed in range(6):
                    config = GameConfig(
                        players,
                        double_from=doubled,
                        location_question=question,
                        own_name=seed % 2 == 0,
                        crier=seed % 3 == 0,
                        race=("", "any", "all")[seed % 3] if seed < 3 else "",
                        alarm_rounds=seed % 2,
                        thieves_know=seed == 1,
                        thieves_same_line=seed in (1, 4),
                        thief_teams=("", "none", "pairs")[seed % 3] if seed != 1 else "",
                        item_copies=2 + seed % 2,
                        steals=seed % 3,
                        steal_amount=(None, 2, 5)[seed % 3],
                        gold_info=("open", "hidden", "report")[seed % 3],
                        steal_when=("alarm", "always")[seed % 2],
                        steal_plan=("asap", "need")[seed % 3 % 2],
                        wrong_guess_public=seed % 3 == 0,
                        thief_search_free=seed % 2 == 0,
                        false_items=("own", "shared", "both")[seed % 3],
                        thief_real_pair=seed % 2 == 1,
                        loot_kept=seed % 3 == 0,
                        wrong_guess_wait=seed % 2,
                        escape_round=(None, 4)[seed % 2],
                        wrong_guess_alarm=seed % 3 % 2,
                        thief_guess=(0, 3, 9)[seed % 3],
                        thief_all_in=(0, 2)[seed % 2],
                        thief_free_sends=seed % 2,
                        thief_send_from=1 + seed % 2,
                        talk=("always", "round")[seed % 2],
                        thief_send_cost=(None, 4)[seed % 2],
                        theft_reserve=(None, 2, 6)[seed % 3],
                        search_shows_location=seed in (2, 5),
                        verbose=True,
                    )
                    game = Game(config, seed)
                    kinds = Counter(player.line for player in game.players)
                    assert len(kinds) == 4
                    if config.thieves_same_line and config.elites >= SAME_LINE_ELITES:
                        assert len({p.line for p in game.players if p.is_thief}) == 1
                    else:
                        assert max(kinds.values()) - min(kinds.values()) <= 1
                    assert not set(kinds) & set(game.true_room)
                    items = Counter(player.item for player in game.players)
                    if config.doubled:
                        for player in game.players:
                            if player.is_thief and config.thief_real_pair:
                                continue
                            assert (items[player.item] == 1) == player.is_thief
                    else:
                        assert set(items.values()) == {1}
                    assert len(items) == config.real_labels
                    result = game.run()
                    if result.solved_round is not None:
                        assert not any(game.players[pid].is_thief for pid in result.winners)
                    assert result.outcome != "dieven" or config.race
                    if not config.own_name:
                        assert all(
                            event["name"] != event["actor"]
                            for event in result.events
                            if event["type"] in ("niets", "getoond")
                        )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Simulatie van de plattegrondvariant van Elites of Nottingham."
    )
    parser.add_argument("--players", type=int, nargs="+", default=list(RULES))
    parser.add_argument("--games", type=int, default=300)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument(
        "--double-from",
        type=int,
        default=DOUBLE_ITEMS_FROM,
        help="Vanaf dit aantal spelers staan de voorwerpen van elites op twee kaartjes.",
    )
    parser.add_argument(
        "--actions", type=int, choices=(1, 2), help="Kameracties per ronde (standaard 2 vanaf 8 spelers)."
    )
    parser.add_argument("--elite-gold", type=int, help="Startgoud voor elke elite.")
    parser.add_argument(
        "--level",
        choices=list(LEVELS),
        default="beginner",
        help="Niveau: bepaalt het startgoud van de elites en de ontsnapronde.",
    )
    parser.add_argument("--thief-gold", type=int, help="Startgoud voor elke dief.")
    parser.add_argument("--thieves", type=int, help="Aantal dieven.")
    parser.add_argument(
        "--steals",
        type=int,
        help=(
            "Hoe vaak een dief mag stelen. Standaard twee keer met twee dieven "
            "en een keer met vier."
        ),
    )
    parser.add_argument(
        "--steal-amount",
        type=int,
        help="Goud per diefstal. Standaard zoveel als er spelers zijn.",
    )
    parser.add_argument(
        "--steal-when",
        choices=("alarm", "always"),
        default="always",
        help="alarm: stelen mag pas na het alarm. always: vanaf de eerste ronde.",
    )
    parser.add_argument(
        "--steal-plan",
        choices=("asap", "need"),
        help=(
            "Meteen stelen, of pas als het goud nodig is. Standaard de beste "
            "tactiek voor dit aantal spelers."
        ),
    )
    parser.add_argument(
        "--thief-real-pair",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="De dieven van een bende hebben hetzelfde echte voorwerp.",
    )
    parser.add_argument(
        "--loot-kept",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Een dief houdt het goud dat hij steelt.",
    )
    parser.add_argument(
        "--false-items",
        choices=("own", "shared", "both"),
        default="own",
        help=(
            "own: elke dief een eigen vals voorwerp. shared: een bende deelt er "
            "een. both: elke dief heeft alle valse kaartjes van zijn bende."
        ),
    )
    parser.add_argument(
        "--thief-search-free",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Fouilleren kost een dief niets.",
    )
    parser.add_argument(
        "--wrong-guess-public",
        action="store_true",
        help="Een fout doorgegeven vertrek wordt met de naam van de dief bekendgemaakt.",
    )
    parser.add_argument(
        "--escape-round",
        type=int,
        help="De dieven kunnen niet ontsnappen voor het einde van deze ronde.",
    )
    parser.add_argument(
        "--wrong-guess-wait",
        type=int,
        default=2,
        help="Zoveel rondes mag een dief na een fout vertrek niets doorgeven.",
    )
    parser.add_argument(
        "--wrong-guess-alarm",
        type=int,
        default=0,
        help="Zoveel extra alarmrondes krijgen de elites per fout vertrek.",
    )
    parser.add_argument(
        "--thief-guess",
        type=int,
        help=(
            "Een dief gokt een vertrek zodra er hoogstens zoveel over zijn en hij "
            "goud overhoudt voor het juiste. 0: hij gokt nooit. Standaard de "
            "beste tactiek voor dit aantal spelers."
        ),
    )
    parser.add_argument(
        "--talk",
        choices=("always", "round"),
        default="round",
        help=(
            "Wanneer bondgenoten en bendegenoten overleggen. always: op elk "
            "moment. round: tussen twee rondes of als ze in dezelfde kamer zitten."
        ),
    )
    parser.add_argument(
        "--thief-send-from",
        type=int,
        default=1,
        help="De eerste ronde waarin een dief een vertrek mag doorgeven.",
    )
    parser.add_argument(
        "--thief-free-sends",
        type=int,
        default=1,
        help="Hoe vaak een dief gratis een vertrek mag doorgeven voordat hij betaalt.",
    )
    parser.add_argument(
        "--thief-all-in",
        type=int,
        help="Een dief gokt ook met zijn laatste goud zodra er hoogstens zoveel over zijn.",
    )
    parser.add_argument(
        "--thief-send-cost",
        type=int,
        help=(
            "Wat een vertrek doorgeven een dief kost na zijn gratis poging. "
            "Standaard niets."
        ),
    )
    parser.add_argument(
        "--gold-info",
        choices=("open", "hidden", "report"),
        default="hidden",
        help=(
            "open: iedereen ziet elkaars goud. hidden: niemand. report: geheim, "
            "maar een dief koopt een overzicht voor zoveel goud als er spelers zijn."
        ),
    )
    parser.add_argument(
        "--theft-reserve",
        type=int,
        help="Goud dat een elite extra achterhoudt voor als hij bestolen wordt.",
    )
    parser.add_argument(
        "--item-copies",
        type=int,
        default=2,
        help="Op hoeveel kaartjes elk voorwerp van de elites staat.",
    )
    parser.add_argument(
        "--search-shows-location",
        action="store_true",
        help="Fouilleren toont ook het locatiekaartje.",
    )
    parser.add_argument(
        "--location-question",
        choices=("line", "room"),
        default="room",
        help="line: noem een vleugel of verdieping. room: noem een kamer.",
    )
    parser.add_argument("--own-name", action="store_true", help="Je mag je eigen naam noemen.")
    parser.add_argument("--crier", action="store_true", help="Speel met de omroeper.")
    parser.add_argument(
        "--thief-teams",
        choices=("cards", "none", "pairs"),
        default="pairs",
        help=(
            "pairs: vaste bendes die elkaar kennen (standaard). cards: via de "
            "persoonskaartjes. none: dieven werken nooit samen."
        ),
    )
    parser.add_argument(
        "--thieves-same-line",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Alle dieven hebben hetzelfde locatiekaartje.",
    )
    parser.add_argument(
        "--thieves-know",
        action="store_true",
        help="De dieven weten vanaf de start wie de andere dieven zijn.",
    )
    parser.add_argument(
        "--alarm",
        type=int,
        help=(
            "Rondes die de elites nog krijgen nadat de dieven de kamer doorgaven "
            "(standaard: de afgestelde waarde per spelersaantal)."
        ),
    )
    parser.add_argument(
        "--race",
        choices=("gang", "all", "any", "off"),
        default="gang",
        help=(
            "De dieven zoeken de kamer ook. gang: beide dieven van een bende "
            "moeten hem doorgeven (standaard). all: alle dieven. any: een dief "
            "is genoeg. off: geen race."
        ),
    )
    parser.add_argument(
        "--limit", type=int, default=6, help="De ronde waarin de dieven stelen."
    )
    parser.add_argument("--horizon", type=int, default=16)
    parser.add_argument(
        "--json", type=str, help="Een losse bestandsnaam komt in de map results."
    )
    parser.add_argument("--self-test", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    if args.self_test:
        _self_test()
        print("self-test: ok")
        return
    report: dict[str, Any] = {}
    for players in args.players:
        level_gold, level_escape = LEVELS[args.level][players]
        config = GameConfig(
            players,
            round_limit=args.limit,
            horizon=args.horizon,
            double_from=args.double_from,
            room_actions=args.actions,
            elite_gold=level_gold if args.elite_gold is None else args.elite_gold,
            thief_gold=args.thief_gold,
            thief_count=args.thieves,
            steals=args.steals,
            steal_amount=args.steal_amount,
            gold_info=args.gold_info,
            steal_when=args.steal_when,
            steal_plan=args.steal_plan,
            wrong_guess_public=args.wrong_guess_public,
            thief_search_free=args.thief_search_free,
            false_items=args.false_items,
            thief_real_pair=args.thief_real_pair,
            loot_kept=args.loot_kept,
            wrong_guess_wait=args.wrong_guess_wait,
            escape_round=level_escape if args.escape_round is None else args.escape_round,
            wrong_guess_alarm=args.wrong_guess_alarm,
            thief_guess=args.thief_guess,
            thief_all_in=args.thief_all_in,
            thief_free_sends=args.thief_free_sends,
            thief_send_from=args.thief_send_from,
            talk=args.talk,
            thief_send_cost=args.thief_send_cost,
            theft_reserve=args.theft_reserve,
            item_copies=args.item_copies,
            search_shows_location=args.search_shows_location,
            location_question=args.location_question,
            own_name=args.own_name,
            crier=args.crier,
            race="" if args.race == "off" else args.race,
            alarm_rounds=args.alarm,
            thieves_know=args.thieves_know,
            thieves_same_line=args.thieves_same_line,
            thief_teams="" if args.thief_teams == "cards" else args.thief_teams,
        )
        results = [
            run_game(config, args.seed + players * 100_000 + trial)
            for trial in range(args.games)
        ]
        report[str(players)] = summarize(results, config)
    print_report(report, range(2, min(args.horizon, 12) + 1))
    if args.json:
        target = result_path(args.json)
        with open(target, "w", encoding="utf-8") as output:
            json.dump(report, output, indent=2, ensure_ascii=False)
        print(f"\nOpgeslagen in {target}")


if __name__ == "__main__":
    main()
