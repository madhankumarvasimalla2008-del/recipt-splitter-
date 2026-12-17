from receiptsplitter.ai_assist import AssistantItem, SplitRequest, run_ai_split


def _sample_items() -> list[AssistantItem]:
    return [
        AssistantItem(item_id=0, item="Margherita Pizza", line_total=14.00),
        AssistantItem(item_id=1, item="Garlic Bread", line_total=6.00),
        AssistantItem(item_id=2, item="Classic Caesar Salad", line_total=10.00),
        AssistantItem(item_id=3, item="Lemonade", line_total=4.00),
        AssistantItem(item_id=4, item="Chicken Pasta", line_total=16.00),
        AssistantItem(item_id=5, item="Chocolate Brownie", line_total=7.00),
    ]


def test_direct_ownership_and_auto_add_person() -> None:
    req = SplitRequest(
        items=_sample_items(),
        people=["Alex", "Sam"],
        prompt="Alex had the pizza and lemonade, Sam had the pasta, Rishi had the brownie",
    )
    res = run_ai_split(req)
    assert res["mode"] == "local-prototype"
    assert res["proposed_assignments"]["0"] == {"Alex": 1}
    assert res["proposed_assignments"]["3"] == {"Alex": 1}
    assert res["proposed_assignments"]["4"] == {"Sam": 1}
    assert res["proposed_assignments"]["5"] == {"Rishi": 1}
    assert "Rishi" in res["proposed_people"]


def test_fuzzy_typo_and_unmatched_warning() -> None:
    req = SplitRequest(
        items=_sample_items(),
        people=["Alex", "Sam"],
        prompt="Alex had margerita piza, Sam had taco",
    )
    res = run_ai_split(req)
    assert res["proposed_assignments"]["0"] == {"Alex": 1}
    assert any("did you mean" in w for w in res["warnings"])


def test_shared_weighted_and_percentage_splits() -> None:
    req = SplitRequest(
        items=_sample_items(),
        people=["Alex", "Sam"],
        prompt=(
            "Split garlic bread and salad between Alex and Sam; "
            "Alex pays 2 shares of pizza, Sam pays 1; "
            "split pasta 60/40 between Alex and Sam"
        ),
    )
    res = run_ai_split(req)
    assert res["proposed_assignments"]["1"] == {"Alex": 1, "Sam": 1}
    assert res["proposed_assignments"]["2"] == {"Alex": 1, "Sam": 1}
    assert res["proposed_assignments"]["0"] == {"Alex": 2, "Sam": 1}
    assert res["proposed_assignments"]["4"] == {"Alex": 3, "Sam": 2}


def test_exclusions_and_category_tax_free() -> None:
    req = SplitRequest(
        items=_sample_items(),
        people=["Alex", "Sam"],
        prompt=(
            "Split everything evenly except Alex didn't have the brownie; "
            "no drinks for Sam; mark drinks tax-free"
        ),
    )
    res = run_ai_split(req)
    assert res["proposed_assignments"]["5"] == {"Sam": 1}
    assert res["proposed_assignments"]["3"] == {"Alex": 1}
    assert res["proposed_tax_applies"]["3"] is False


def test_tip_discount_and_payer() -> None:
    req = SplitRequest(
        items=_sample_items(),
        people=["Alex", "Sam"],
        prompt="Add 10% tip, add 50 discount, Sam paid the bill",
    )
    res = run_ai_split(req)
    assert res["proposed_extras"]["tip_mode"] == "percent"
    assert res["proposed_extras"]["tip_value"] == 10.0
    assert res["proposed_extras"]["discount_mode"] == "flat"
    assert res["proposed_extras"]["discount_value"] == 50.0
    assert res["proposed_extras"]["paid_by"] == "Sam"


def test_strategies_smart_auto_and_fairness_and_veg() -> None:
    items = _sample_items()
    smart = run_ai_split(SplitRequest(items=items, people=["Alex", "Sam"], strategy="smart_auto"))
    assert len(smart["proposed_assignments"]) == len(items)
    assert smart["proposed_assignments"]["1"] == {"Alex": 1, "Sam": 1}
    assert smart["proposed_assignments"]["5"] == {"Alex": 1, "Sam": 1}

    fair = run_ai_split(
        SplitRequest(items=items, people=["Alex", "Sam"], strategy="fairness_balance")
    )
    assert len(fair["proposed_assignments"]) == len(items)

    veg = run_ai_split(SplitRequest(items=items, people=["Alex", "Sam"], strategy="veg_vs_nonveg"))
    assert veg["proposed_assignments"]["4"] == {"Sam": 1}
    assert any(exp["confidence"] == "low" for exp in veg["explanations"])


def test_corner_bistro_rest_clause_does_not_overwrite_lemonade() -> None:
    items = [
        AssistantItem(item_id=0, item="Margherita Pizza", line_total=14.00),
        AssistantItem(item_id=1, item="Garlic Bread", line_total=6.00),
        AssistantItem(item_id=2, item="Classic Caesar Salad", line_total=10.00),
        AssistantItem(item_id=3, item="Fresh Lemonade", line_total=4.00),
        AssistantItem(item_id=4, item="Chicken Pasta", line_total=16.00),
        AssistantItem(item_id=5, item="Chocolate Brownie", line_total=7.00),
    ]
    req = SplitRequest(
        items=items,
        people=["Alex", "Sam"],
        prompt=(
            "Alex had the pizza and lemonade, split garlic bread evenly, "
            "Sam had the rest, add 10% tip"
        ),
    )
    res = run_ai_split(req)
    assert res["proposed_assignments"]["0"] == {"Alex": 1}
    assert res["proposed_assignments"]["3"] == {"Alex": 1}
    assert res["proposed_assignments"]["1"] == {"Alex": 1, "Sam": 1}
    assert res["proposed_assignments"]["2"] == {"Sam": 1}
    assert res["proposed_assignments"]["4"] == {"Sam": 1}
    assert res["proposed_assignments"]["5"] == {"Sam": 1}
    assert res["proposed_extras"]["tip_mode"] == "percent"
    assert res["proposed_extras"]["tip_value"] == 10.0
    assert not res["warnings"]

