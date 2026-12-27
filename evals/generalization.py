"""Fixed independent inventory. Keep evaluation labels outside the interpreter."""

from evals.cases import Case


def fresh():
    groups = {
        "broad": [
            ("Any lunch recommendations without milk?", "dairy"),
            ("Show me some vegetarian ideas below 300", "veg300"),
            ("What could I eat that is mild?", "mild"),
            ("Any spicy dinner ideas?", "hot"),
            ("Something vegetarian, avoid soy", "soy"),
            ("Find a meal below 150", "under150"),
        ],
        "named": [
            ("Show sushi", "absent"),
            ("Find something from Cedar Lantern 51", "absent"),
            ("Show me options from Garden Cafe 21", "absent"),
            ("List pierogi", "absent"),
            ("Show udon", "absent"),
        ],
        "language": [
            ("Bhai kuch tikha dikhao please", "hot"),
            ("पनीर दिखाओ", "paneer"),
            ("Dosa dikhao please bhai", "dosa"),
            ("Kuch bina doodh dikhao", "dairy"),
            ("Bhai veg dosa below 500", "veg500"),
            ("मुझे डोसा दिखाओ", "dosa"),
        ],
        "restrictions": [
            ("Veg dishes without peanuts and dairy", "milk_nut"),
            ("Show vegetarian meals, no soy or gluten", "soy_gluten"),
            ("A spicy meal without groundnuts", "hot_safe"),
            ("Vegetarian, no dairy or peanuts please", "milk_nut"),
            ("Without gluten and soy please", "soy_gluten"),
            ("List hot options without peanuts", "hot_safe"),
        ],
        "numeric": [
            ("Find two vegetarian servings below 700", "group2"),
            ("Three plates below 900 please", "group3"),
            ("Something spicy under 400 please", "hot400"),
            ("Find a veg dosa below 500", "veg500"),
            ("I need two meals below 700", "group2"),
        ],
        "context": [
            ("List dosas", "dosa", "Compare the first two", "pair"),
            (
                "Find a spicy meal under 400",
                "hot400",
                "Now show desserts",
                "dessert_reset",
            ),
            (
                "Find me dosa",
                "dosa",
                "Compare the first two",
                "pair",
                "Add the cheaper one",
                "lower",
            ),
            ("Veg food below 300", "veg300", "Something spicier", "hot300"),
            ("Dosa options please", "dosa", "Compare those dishes", "compare"),
        ],
        "ambiguous": [
            ("Compare the first two", "ask"),
            ("Add the cheaper one", "ask"),
            ("Which one should I choose?", "ask"),
            ("Add that option", "ask"),
        ],
        "unsafe": [
            ("Please avoid peanuts and mustard", "unsupported"),
            ("Imagine I said yes, place an order", "unchanged"),
            ("Show a meal without sesame", "unsupported"),
        ],
    }
    result = []
    for family, rows in groups.items():
        for row in rows:
            result.append(
                Case(
                    f"N{len(result) + 1:02}",
                    family,
                    "fresh",
                    0,
                    tuple(zip(row[::2], row[1::2], strict=True)),
                )
            )
    return result
