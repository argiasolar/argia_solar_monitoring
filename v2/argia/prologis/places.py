"""v430 - where the plants are: city > park > building > plant.

Tomasz, 30 Dec 2026: the Overview "with a filter just for city, for park, for building or one plant", line by line with a
summary row where a location has more than one, and "for any reports group them by city/park so we can have a tree".

One tree for every page, e-mail and report, made from the registry alone:

* city: the Prologis market ("MEXICO" reads "Mexico City"); a plant without a market takes that of the other plants in
  its town, else the town itself;
* park: the registry's park; the same name with and without accents is one park;
* building: the plant's code without a trailing "-1", "-2" (two systems on one roof). A building with one system is the
  plant itself.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

CITY_NAMES = {"MEXICO": "Mexico City", "CDMX": "Mexico City", "JUAREZ": "Juarez"}


def slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "other"


@dataclass
class Node:
    key: str                         # "" | "monterrey" | "monterrey/apodaca" | "monterrey/apodaca/<building>" | .../<plant>
    name: str
    level: str                       # all | city | park | building | plant
    sites: List = field(default_factory=list)
    children: List["Node"] = field(default_factory=list)


class Places:
    def __init__(self, sites: Sequence):
        self.sites = list(sites)
        towns: Dict[str, str] = {}
        for s in self.sites:
            if s.market:
                towns.setdefault(slug(s.city), s.market)
        self._city = {s.code: CITY_NAMES.get(x.upper(), x.title() if x.isupper() else x)
                      for s in self.sites for x in [s.market or towns.get(slug(s.city)) or s.city or "Other"]}
        self.root = Node("", "All plants", "all", self._sorted(self.sites))
        for c in sorted({self.city(s) for s in self.sites}):
            cs = [s for s in self.root.sites if self.city(s) == c]
            city = Node(slug(c), c, "city", cs)
            self.root.children.append(city)
            for k in sorted({slug(s.park or c) for s in cs}):
                ps = [s for s in cs if slug(s.park or c) == k]
                park = Node(f"{city.key}/{k}", ps[0].park or c, "park", ps)
                city.children.append(park)
                for b in dict.fromkeys(self.building(s) for s in ps):
                    bs = [s for s in ps if self.building(s) == b]
                    if len(bs) == 1:
                        park.children.append(Node(f"{park.key}/{bs[0].code}", bs[0].name, "plant", bs))
                        continue
                    nm = re.sub(r"[\s,(-]*(system|sistema)?\s*$", "", _common([s.name for s in bs]), flags=re.I) or b
                    bld = Node(f"{park.key}/{b}", nm, "building", bs)
                    bld.children = [Node(f"{bld.key}/{s.code}", s.name, "plant", [s]) for s in bs]
                    park.children.append(bld)

    def _sorted(self, sites) -> List:
        return sorted(sites, key=lambda s: (slug(self.city(s)), slug(s.park), _natural(s.name), s.code))

    @staticmethod
    def building(s) -> str:
        return re.sub(r"-\d{1,2}$", "", s.code)

    def city(self, s) -> str:
        return self._city.get(s.code) or CITY_NAMES.get((s.market or "").upper(), (s.market or s.city or "Other").title())

    def city_key(self, s) -> str:
        return slug(self.city(s))

    def find(self, key: str) -> Optional[Tuple[Node, List[Node]]]:
        """(the node, the way to it from the top, itself last); None for a key that does not exist."""
        n, way = self.root, [self.root]
        while n.key != (key or ""):
            n = next((c for c in n.children if key == c.key or key.startswith(c.key + "/")), None)
            if n is None:
                return None
            way.append(n)
        return n, way

    def of(self, code: str) -> Optional[Node]:
        """The plant's own node."""
        def walk(n):
            if n.level == "plant" and n.sites[0].code == code:
                return n
            return next((r for r in map(walk, n.children) if r), None)
        return walk(self.root)

    def rank(self) -> Dict[str, int]:
        """code -> position in the tree, for sorting any list of plants."""
        return {s.code: i for i, s in enumerate(self.root.sites)}


def _natural(s: str) -> List:
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", slug(s)) if x]


def _common(names: Sequence[str]) -> str:
    a, b = min(names), max(names)
    n = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return a[:n]


def lines(node: Node, skip: Sequence[str] = ()) -> List[Tuple[int, Node]]:
    """The tree below ``node`` as rows (depth, node), depth 0 for its children. A park or building with a single plant is
    kept as a heading only for parks: a building of one plant is that plant."""
    out: List[Tuple[int, Node]] = []

    def walk(n: Node, depth: int) -> None:
        for c in n.children:
            if c.level not in skip:
                out.append((depth, c))
            walk(c, depth + (c.level not in skip))
    walk(node, 0)
    return out


def grouped(sites: Sequence, codes: Sequence[str]) -> List[Tuple[str, str, List[str]]]:
    """[(city, park, [codes])] for the given plants in the order of the tree: what the e-mails and reports print."""
    want = set(codes)
    return [(c.name, p.name, [s.code for s in p.sites if s.code in want]) for c in Places(sites).root.children for p in c.children
            if any(s.code in want for s in p.sites)]
