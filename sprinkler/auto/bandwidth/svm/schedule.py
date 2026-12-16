"""SVM 卡对/OS 对的轮转与分组调度。"""


def normalized_cards(cards):
    """Accept a device count or an explicit card/rank list."""
    if isinstance(cards, int):
        return list(range(cards))
    return sorted(set(cards))


def _ordered(left, right):
    return (left, right) if left < right else (right, left)


def round_robin_pairs(count):
    """Return N-1 rounds of disjoint pairs covering all unordered pairs.

    Used for both local card scheduling (mode2) and multi-machine OS pairs.
    Each pair is ordered (smaller index first); odd counts get one bye per round.
    """
    if count < 2:
        return []
    players = list(range(count))
    if len(players) % 2:
        players.append(None)
    fixed = players[0]
    rotating = players[1:]
    rounds = []
    for _ in range(len(players) - 1):
        pairs = []
        if fixed is not None and rotating[0] is not None:
            pairs.append(_ordered(fixed, rotating[0]))
        for index in range(1, len(players) // 2):
            first, second = rotating[index], rotating[-index]
            if first is not None and second is not None:
                pairs.append(_ordered(first, second))
        rounds.append(sorted(pairs))
        rotating = rotating[1:] + rotating[:1]
    return rounds


def greedy_disjoint_groups(pairs):
    """Pack directed pairs into groups where no card repeats within a group."""
    groups = []
    used = []
    for source, destination in pairs:
        for index, cards in enumerate(used):
            if source not in cards and destination not in cards:
                groups[index].append((source, destination))
                cards.update((source, destination))
                break
        else:
            groups.append([(source, destination)])
            used.append({source, destination})
    return groups


def greedy_disjoint_sides(pairs):
    """Pack cross-machine pairs so no source and no destination repeats.

    A card index may appear as a source and as a destination in the same
    group because they live on different machines.
    """
    groups = []
    used = []
    for source, destination in pairs:
        for index, (sources, destinations) in enumerate(used):
            if source not in sources and destination not in destinations:
                groups[index].append((source, destination))
                sources.add(source)
                destinations.add(destination)
                break
        else:
            groups.append([(source, destination)])
            used.append(({source}, {destination}))
    return groups
