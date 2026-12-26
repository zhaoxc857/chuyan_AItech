from career_sim.usecases import practice_targets as targets


def test_rehearsal_matches_the_behavior_not_just_dimension(monkeypatch):
    def rubric(code):
        return [{"code": "D6", "behaviors": [{"code": code, "bound": True}]}]

    monkeypatch.setattr(targets, "_published_scenarios", lambda _: [
        ("i01", rubric("D6.3")), ("c01", rubric("D6.3")), ("i03", rubric("D6.3")),
        ("p03", rubric("D6.1")), ("p04", rubric("D6.3")), ("c06", rubric("D6.3")),
    ])
    note = {"scenarioStableKey": "i03", "criterionCode": "D6.3", "planned": True}
    items = [note, {**note, "scenarioStableKey": "P04"}, {**note, "criterionCode": "D6.2"},
             {**note, "planned": False}]
    targets.attach_targets(None, items)
    assert [i.get("nextScenarioKey") for i in items] == ["p04", "c06", None, None]
