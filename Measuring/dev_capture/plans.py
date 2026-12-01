"""Trial allocations for the 370-preparation bench study."""

FILLS = (0.5, 1.0, 1.5, 2.0, 2.5)
AIR_BENCHMARK_ML = 0.10
AIR_BANDS = {
    'none': ('No air', 'Prepare a water-filled syringe with no visible air.', 0, 0),
    'below': ('Small bubble', 'Aim below 0.10 mL of air.', 0, AIR_BENCHMARK_ML),
    'near': ('Near-threshold bubble', 'Aim for 0.10 to under 0.15 mL of air.', AIR_BENCHMARK_ML, 0.15),
    'above': ('Larger bubble', 'Aim for at least 0.15 mL of air.', 0.15, None),
}
EDGE_CASES = {
    'empty': ('Empty syringe', 'Dock the empty syringe without water.'),
    'lighting': ('Lighting or glare', 'Use a 1.5 mL air-free fill and introduce glare or uneven lighting.'),
    'alignment': ('Partial seating or misalignment', 'Use a 1.5 mL air-free fill and leave the syringe partly seated or misaligned.'),
}
QUICK_TEST_SLOT = 'test-short'
QUICK_TEST = ('Held-out test · 60 trials', 'evaluate', (6, 2, 2, 2))

STUDY_SESSIONS = {
    'train-1': ('Training 1', 'train', (6, 2, 2, 2)),
    'train-2': ('Training 2', 'train', (6, 2, 2, 2)),
    'train-3': ('Training 3', 'train', (6, 2, 2, 2)),
    'test-1': ('Held-out test 1', 'evaluate', (8, 2, 3, 3)),
    'test-2': ('Held-out test 2', 'evaluate', (8, 2, 3, 3)),
    'edge-1': ('Edge cases', 'edge', (10, 10, 10)),
}


def study_plan(split, counts):
    if split == 'edge':
        return [
            {'fill_ml': 0 if case == 'empty' else 1.5, 'condition': case,
             'condition_name': name, 'instruction': instruction, 'replicate': replicate}
            for (case, (name, instruction)), count in zip(EDGE_CASES.items(), counts)
            for replicate in range(1, count + 1)
        ]
    return [
        {'fill_ml': fill, 'label': 'no_air' if band == 'none' else 'air', 'condition': band,
         'condition_name': name, 'instruction': instruction, 'replicate': replicate}
        for fill in FILLS
        for (band, (name, instruction, _, _)), count in zip(AIR_BANDS.items(), counts)
        for replicate in range(1, count + 1)
    ]


def matches_air_band(condition, value):
    _, _, low, high = AIR_BANDS[condition]
    if condition == 'none':
        return value == 0
    if condition == 'below':
        return 0 < value < high
    return low <= value and (high is None or value < high)


def remaining_by_condition(plan, completed):
    groups = {}
    for index, trial in enumerate(plan):
        condition = trial.get('condition', trial.get('label'))
        name = trial.get('condition_name', 'Visible air' if condition == 'air' else 'No visible air')
        key = trial['fill_ml'], condition
        row = groups.setdefault(key, {'fill_ml': key[0], 'condition': name, 'total': 0, 'left': 0})
        row['total'] += 1
        row['left'] += index not in completed
    order = [*AIR_BANDS, *EDGE_CASES, 'no_air', 'air']
    return [groups[key] for key in sorted(groups, key=lambda key: (key[0], order.index(key[1])))]
